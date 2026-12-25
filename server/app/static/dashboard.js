'use strict';

const $ = id => document.getElementById(id);
const nodes = Array.from(document.querySelectorAll('[data-component]'));
const roles = Array.from(document.querySelectorAll('[data-zone]'));
const inflight = new Map();
let observed = null;
let lastHealth = null;
let selectedNode = null;
const serverTime = Number($('dashboard').dataset?.now);
let clockOffset = Number.isFinite(serverTime) ? serverTime - Date.now() : 0;
let offlineAfterSeconds = 20;

// A slow history or log request cannot hold up readings or live incidents.
// Replacement cancels both the previous request and its right to update the UI.
async function request(key, path, render, unavailable, replace = false) {
  const previous = inflight.get(key);
  if (previous && !replace) return;
  previous?.abort();
  const controller = new AbortController();
  inflight.set(key, controller);
  const timer = setTimeout(() => controller.abort(), key === 'history' ? 8000 : 4500);
  try {
    const response = await fetch(path, {cache: 'no-store', signal: controller.signal});
    if (!response.ok) throw Error('HTTP ' + response.status);
    const value = await response.json();
    if (inflight.get(key) === controller) {
      if (controller.signal.aborted) unavailable();
      else render(value);
    }
  } catch (error) {
    if (inflight.get(key) === controller) unavailable();
  } finally {
    clearTimeout(timer);
    if (inflight.get(key) === controller) inflight.delete(key);
  }
}

function timeLabel(value, date = true) {
  if (!value) return '—';
  const time = new Date(value);
  const two = n => String(n).padStart(2, '0');
  const stamp = [time.getHours(), time.getMinutes(), time.getSeconds()].map(two).join(':');
  return date ? two(time.getMonth()+1) + '/' + two(time.getDate()) + ' ' + stamp : stamp;
}

function duration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return '—';
  if (seconds < 60) return Math.floor(seconds) + ' 秒';
  if (seconds < 3600) return Math.floor(seconds/60) + ' 分';
  if (seconds < 86400) return (seconds/3600).toFixed(1) + ' 小时';
  return (seconds/86400).toFixed(1) + ' 天';
}

function setCellRow(body, values) {
  const row = body.insertRow();
  for (const text of values) row.insertCell().textContent = text;
  return row;
}

function emptyRow(body, message) {
  body.replaceChildren();
  const cell = body.insertRow().insertCell();
  cell.colSpan = 4;
  cell.textContent = message;
}

function renderStatus(data) {
  if (Number.isFinite(Date.parse(data.observed_at))) clockOffset = Date.parse(data.observed_at) - Date.now();
  offlineAfterSeconds = data.offline_after_seconds || 20;
  for (const [key, value] of [['temperature', data.temperature_c], ['humidity', data.humidity_pct]]) {
    $(key).textContent = displayNumber(value);
    $(key).classList.toggle('missing', !Number.isFinite(value));
    $(key+'-unit').hidden = !Number.isFinite(value);
  }
  const seen = data.last_seen_at;
  $('last-seen').textContent = seen ? timeLabel(seen, false) : '等待数据';
  $('last-seen').classList.toggle('missing', !seen);
  const waiting = data.data_status === 'awaiting_data';
  $('device-age').textContent = waiting ? (seen ? '历史读数 · 等待新样本' : '等待首条有效采样')
    : (data.data_status === 'stale' ? timeLabel(seen).slice(0,5) + ' · 已过期' : duration(data.age_seconds)+'前')
      + ' · #' + data.seq;
  $('device-age').classList.toggle('bad', data.data_status === 'stale');
  $('updated').textContent = timeLabel(data.observed_at, false) + ' 更新';
  $('http-error').hidden = true;
}

const eventNames = {
  broker_subscription_unavailable:'订阅不可用', telemetry_stale:'采样过期', storage_write_failed:'写入失败',
  temperature_c_high:'温度偏高', temperature_c_low:'温度偏低', humidity_pct_high:'湿度偏高',
  humidity_pct_low:'湿度偏低', threshold_exceeded:'环境越限', threshold_violation:'环境越限',
  temperature_high:'温度偏高', temperature_low:'温度偏低', humidity_high:'湿度偏高', humidity_low:'湿度偏低',
};
const eventName = row => eventNames[row.rule_id?.replace('.', '_')] || eventNames[row.event_type] || row.event_type;

function renderIncidents(data, previous) {
  const events = data?.active_events;
  const known = Array.isArray(events);
  const count = known ? events.length : null;
  $('events-state').textContent = known ? String(count) : '未知';
  $('events-state').className = 'value ' + (!known ? 'unknown' : count ? 'bad' : 'good');
  $('event-detail').textContent = !known ? '健康观测暂不可读' : count ? '请查看下方事件' : '当前无活动事件';
  const box = $('incidents');
  box.replaceChildren();
  function line(text) {
    const message = document.createElement('p');
    message.textContent = text;
    box.append(message);
  }
  if (known) {
    for (const item of events) {
      const recovery = item.recovery_observation === 'unknown' ? ' · 缺少新样本，无法确认恢复' : '';
      line(eventName(item) + ' · ' + timeLabel(item.detected_at) + ' 检测到' + recovery);
    }
    if (data.events_pending_persistence) line('尚有 ' + data.events_pending_persistence + ' 条事件变化未写入数据库');
    if (data.event_buffer_lost) line('事件缓冲区已丢失 ' + data.event_buffer_lost + ' 条变化，记录可能不完整');
  } else if (previous?.active_events?.length) {
    line('上次观测仍有' + previous.active_events.map(eventName).join('、') + '，当前状态待确认。');
  }
  box.hidden = !box.childElementCount;
}

// The log is a bounded page. It never supplies the live incident count.
function renderEvents(data) {
  const body = $('events');
  body.replaceChildren();
  const rows = data.events.slice().reverse();
  if (!rows.length) emptyRow(body, '暂无事件记录');
  for (const item of rows) {
    const open = !item.ended_at;
    const interrupted = item.end_reason === 'observation_interrupted';
    const end = open ? Date.now() + clockOffset : Date.parse(item.ended_at);
    const seconds = (end - Date.parse(item.started_at || item.detected_at))/1000;
    const row = setCellRow(body, [timeLabel(item.detected_at), eventName(item),
      open ? '未关闭' : interrupted ? '观测中断' : '已恢复', duration(seconds)]);
    row.cells[2].className = open ? 'bad' : interrupted ? 'unknown' : 'good';
  }
  $('log-state').textContent = rows.length ? '最近 ' + rows.length + ' 条' : '';
}

const sourceNames = {service:'服务机', site:'现场观测器', guangzhou:'广州观测器'};
const tunnelStates = ['近期握手','检查异常','未知'];
const nodeStates = {
  telemetry:['样本新鲜','采样过期','等待数据'], broker:['已订阅','订阅中断','未知'],
  storage:['上次写入成功','写入失败','待写入'], wan:['路由匹配','检查异常','未知'],
  wireguard:tunnelStates, remote_wireguard:tunnelStates, remote_http:['接口可达','未获响应','未知'],
};
const color = state => state === 'healthy' ? 'good' : state === 'unhealthy' ? 'bad' : 'unknown';
function describe(key, {state, evidence}) {
  if (key === 'remote_http' && state === 'unhealthy' && Number.isInteger(evidence?.http_status)) {
    return 'HTTP ' + evidence.http_status;
  }
  return nodeStates[key][state === 'healthy' ? 0 : state === 'unhealthy' ? 1 : 2];
}

function explain(key, row) {
  const evidence = row.evidence || {};
  const healthy = row.state === 'healthy';
  if (row.state === 'unknown') {
    if (key === 'storage') return '本次服务启动后尚无成功写入，等待有效读数。';
    if (key === 'telemetry') return '等待本次启动后的有效采样。';
    if (typeof evidence.reason === 'string' && evidence.reason.includes('expired')) return '观测已过期或无效，请检查观测器及快照回送时间。';
    if (key === 'wan' && evidence.interface_up === true && !evidence.l3_device) {
      return '出口接口已启用，请核对三层设备名和默认路由。';
    }
    return '缺少有效观测，请检查快照和观测器。';
  }
  switch (key) {
    case 'telemetry': {
      const totals = evidence.counters;
      return '最近接收 ' + timeLabel(evidence.last_seen_at) + '，' + (evidence.offline_after_seconds || offlineAfterSeconds)
        + ' 秒无新读数即过期。' + (healthy ? '' : '请检查采集器、订阅和入库。')
        + (totals ? '本次进程已收 ' + totals.accepted + '，重复 ' + totals.duplicates + '，无效 '
          + totals.rejected + '，序号缺口 ' + totals.gaps + '。' : '');
    }
    case 'broker':
      return healthy ? '消息服务已确认看板订阅。'
        : '尚未确认 MQTT 订阅。请核对消息服务、登录凭据和主题权限。';
    case 'storage':
      return '最近成功写入 ' + timeLabel(evidence.last_success_at) + '，本次进程写入失败 ' + (evidence.persist_errors || 0) + ' 次。'
        + (healthy ? '' : '请检查磁盘空间和数据卷写入权限。');
    case 'wan':
      return '出口接口 ' + (typeof evidence.l3_device === 'string' && evidence.l3_device || '未记录') + '，'
        + (evidence.interface_up === true ? '接口已启用' : evidence.interface_up === false ? '接口未启用' : '启用状态未知') + '，'
        + (evidence.default_route_present === true ? '存在匹配的默认路由。' : '未确认默认路由。');
    case 'remote_http':
      if (healthy) return '观测时广州端已收到健康接口的 HTTP 200 响应。';
      return Number.isInteger(evidence.http_status)
        ? '已收到 HTTP ' + evidence.http_status + ' 响应，请检查服务机的健康接口。'
        : '未确认 HTTP 响应，请对照两侧隧道与服务机状态。';
    default:
      return (Number.isFinite(evidence.handshake_age_seconds) ? '观测时距握手 ' + duration(evidence.handshake_age_seconds) : '未确认有效握手')
        + (healthy ? '，对端和路由符合预期。' : '。请核对对端、握手时间和隧道路由。');
  }
}

function renderEvidence() {
  const box = $('evidence');
  const key = selectedNode || ['storage', 'broker', 'telemetry', 'wan', 'wireguard', 'remote_wireguard', 'remote_http']
    .find(id => observed?.components[id]?.state === 'unhealthy');
  const row = observed?.components[key];
  for (const button of nodes) button.setAttribute('aria-pressed', String(button.dataset.component === key));
  box.hidden = !key;
  if (!key) return;
  const text = document.createElement('p');
  text.className = color(row?.state);
  text.textContent = row ? explain(key, row) : '当前没有新的健康观测，正在重试。';
  const info = document.createElement('small');
  const age = (Date.parse(observed?.observed_at) - Date.parse(row?.observed_at))/1000;
  info.textContent = (sourceNames[row?.source] || '观测来源未知') + ' · ' +
    (row?.observed_at ? timeLabel(row.observed_at) + ' · 快照间隔 ' + duration(Math.max(0, age)) : '暂无有效时间');
  box.replaceChildren(text, info);
}

function renderHealth(data) {
  observed = data?.components ? data : null;
  for (const button of nodes) {
    const key = button.dataset.component;
    const row = observed?.components[key];
    const status = $('health-'+key);
    status.className = 'state ' + color(row?.state);
    status.textContent = row ? describe(key, row) : '未知';
    if (button.closest('.remote')) $('detail-'+key).textContent = row?.observed_at
      ? timeLabel(row.observed_at, false) + ' 观测' : '尚无新观测';
  }
  $('health-observed').textContent = observed
    ? '观测于 ' + timeLabel(data.observed_at, false) + ' · 选择节点查看依据' : '健康观测暂不可读，正在重试';
  if (data?.version) $('version-info').textContent = data.version.version + ' · ' + data.version.git_commit.slice(0,12);
  renderEvidence();
  renderIncidents(observed, lastHealth);
  if (observed) lastHealth = observed;
}

function showPlan(enabled) {
  $('plan').hidden = !enabled;
  $('live').hidden = enabled;
  $('show-live').setAttribute('aria-pressed', String(!enabled));
  $('show-plan').setAttribute('aria-pressed', String(enabled));
}

function chooseSource(button) {
  for (const item of roles) item.setAttribute('aria-pressed', String(item === button));
  $('router-address').textContent = '入口 ' + button.dataset.router;
  const ports = button.dataset.ports.split(',');
  for (const service of document.querySelectorAll('[data-port]')) {
    const grant = ports.includes(service.dataset.port);
    const result = service.querySelector('strong');
    result.textContent = grant ? '允许' : '拒绝';
    result.className = grant ? 'good' : 'bad';
  }
  $('plan-detail').textContent = button.dataset.note;
}

function fetchStatus(force) {
  return request('status', '/api/status', renderStatus, () => {
    $('http-error').hidden = false;
    $('device-age').textContent = '实时数据暂不可读';
  }, force);
}

function fetchHealth(force) {
  return request('health', '/api/health', renderHealth, () => renderHealth(null), force);
}

function fetchEvents(force) {
  return request('events', '/api/events?limit=6', renderEvents, () => {
    $('log-state').textContent = '历史记录暂不可读';
    emptyRow($('events'), '等待重新连接');
  }, force);
}

function refresh() {
  fetchStatus(true);
  fetchHealth(true);
  fetchEvents(true);
  fetchHistory(true);
}

for (const button of nodes) button.addEventListener('click', () => {
  const key = button.dataset.component;
  selectedNode = selectedNode === key ? null : key;
  renderEvidence();
});
for (const button of roles) button.addEventListener('click', () => chooseSource(button));
if (roles.length) chooseSource(roles[0]);
$('show-live').addEventListener('click', () => showPlan(false));
$('show-plan').addEventListener('click', () => showPlan(true));
$('refresh').addEventListener('click', refresh);
bindHistory();
refresh();
setInterval(fetchStatus, 2000);
setInterval(fetchHealth, 5000);
setInterval(fetchEvents, 10000);
setInterval(() => fetchHistory(), 10000);
