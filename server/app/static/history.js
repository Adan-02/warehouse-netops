'use strict';

const measures = [['temperature','temperature_c'], ['humidity','humidity_pct']];
const inspected = new WeakMap();
let historyRows = [];
let historySelection = null;
let downloading = false;
const displayNumber = value => Number.isFinite(value) ? value.toFixed(1) : '未上报';

function captureHistorySelection() {
  const mode = $('history-range').value;
  const duration = {'10m':600000, '24h':86400000, '7d':604800000}[mode];
  const end = Date.now() + clockOffset;
  return {mode, start: new Date(end-duration).toISOString(), end: new Date(end).toISOString()};
}

function rangeParameters({start, end}) {
  return {start, end};
}

function fetchHistory(replace = false) {
  const selection = captureHistorySelection();
  const raw = selection.mode === '10m';
  const query = new URLSearchParams(rangeParameters(selection));
  if (raw) query.set('limit', '240');
  const path = (raw ? '/api/history?' : '/api/history/range?') + query;
  return request('history', path, result => {
    if ($('history-range').value !== selection.mode) return;
    historyRows = raw ? result.readings : result.buckets.map(bucket => ({
      received_at: bucket.started_at, seq: null, bucket,
      temperature_c: bucket.temperature_c?.avg ?? null,
      humidity_pct: bucket.humidity_pct?.avg ?? null,
    }));
    historySelection = selection;
    const note = $('history-note');
    note.classList.remove('bad');
    const mode = raw ? (result.truncated ? '图表仅含最近 240 条，CSV 包含整个时段' : '原始样本')
      : result.resolution_seconds / 60 + ' 分钟均值 · 浅色为极值范围';
    note.textContent = timeLabel(selection.start) + ' – ' + timeLabel(selection.end) + ' · '
      + Intl.DateTimeFormat().resolvedOptions().timeZone + ' · ' + mode + ' · 缺测处断线';
    renderRows(historyRows);
    drawCharts();
    $('export-csv').disabled = downloading;
  }, () => {
    $('history-note').classList.add('bad');
    $('history-note').textContent = historySelection
      ? '历史更新失败，保留截至 ' + timeLabel(historySelection.end) + ' 的记录。'
      : '历史暂不可读，正在重试。';
    $('export-csv').disabled = true;
  }, replace);
}

function renderRows(rows) {
  const raw = historySelection.mode === '10m';
  $('readings-title').textContent = raw ? '最近上报' : '分时统计';
  $('readings-mode').textContent = raw ? '原始样本' : '按非空时段 · 均值';
  const labels = raw ? ['接收时间','序号','温度 °C','湿度 %RH'] : ['时段起点','条数','均温 °C','均湿 %RH'];
  Array.from($('readings-head').cells).forEach((cell, i) => { cell.textContent = labels[i]; });
  const body = $('readings');
  body.replaceChildren();
  const latest = rows.filter(row => !row.bucket || row.bucket.count > 0).slice(-6).reverse();
  if (!latest.length) emptyRow(body, '该时段没有上报');
  for (const row of latest) {
    setCellRow(body, [timeLabel(row.received_at), raw ? row.seq : row.bucket.count,
      displayNumber(row.temperature_c), displayNumber(row.humidity_pct)]);
  }
}

function statistics(rows, field) {
  let low = Infinity, high = -Infinity, count = 0;
  for (const row of rows) {
    if (!Number.isFinite(row[field])) continue;
    const bucket = row.bucket?.[field];
    low = Math.min(low, bucket?.min ?? row[field]);
    high = Math.max(high, bucket?.max ?? row[field]);
    count += bucket?.count ?? 1;
  }
  return {low, high, count};
}

function drawChart(key, field) {
  const canvas = $(key+'-chart');
  const ctx = canvas.getContext('2d');
  canvas.onpointermove = canvas.onpointerdown = canvas.onkeydown = null;
  const {width, height} = canvas.getBoundingClientRect();
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width*ratio);
  canvas.height = Math.round(height*ratio);
  ctx.scale(ratio, ratio);
  $(key+'-tip').hidden = true;
  const stats = statistics(historyRows, field);
  $(key+'-stats').textContent = stats.count
    ? '最低 ' + displayNumber(stats.low) + '　最高 ' + displayNumber(stats.high) + '　' + stats.count + ' 条' : '';
  const empty = $(key+'-empty');
  empty.hidden = stats.count > 0;
  empty.textContent = historyRows.some(row => !row.bucket || row.bucket.count)
    ? '该时段未上报湿度' : '该时段没有上报';
  if (!stats.count || !historySelection) {
    inspected.delete(canvas);
    return;
  }
  if (!width) return;

  const accent = getComputedStyle(canvas).getPropertyValue('--accent').trim();
  const start = Date.parse(historySelection.start), end = Date.parse(historySelection.end);
  const aggregate = historySelection.mode !== '10m';
  const padding = Math.max(0.5, (stats.high-stats.low)*0.12);
  let low = Math.floor(stats.low-padding), high = Math.ceil(stats.high+padding);
  if (field === 'humidity_pct') { low = Math.max(0, low); high = Math.min(100, high); }
  const left = 38, right = width-6, top = 10, bottom = height-27;
  const x = t => left + (right-left)*(t-start)/(end-start);
  const y = v => top + (bottom-top)*(high-v)/(high-low);
  ctx.font = '11px "Segoe UI",system-ui,sans-serif';
  ctx.fillStyle = '#556f6a';
  ctx.lineWidth = 1;
  ctx.strokeStyle = '#e2eae8';
  for (let i = 0; i <= 4; i++) {
    const value = high - (high-low)*i/4;
    ctx.beginPath();
    ctx.moveTo(left, y(value)); ctx.lineTo(right, y(value)); ctx.stroke();
    ctx.fillText(value.toFixed(1), 1, y(value)+4);
  }

  // Keep both endpoints fixed to the requested window. Empty buckets and
  // missing humidity break the path; isolated samples still get a marker.
  const points = [];
  let previous = null;
  ctx.strokeStyle = accent;
  ctx.fillStyle = accent;
  ctx.lineWidth = 2;
  ctx.lineJoin = 'round';
  ctx.beginPath();
  for (const row of historyRows) {
    if (!Number.isFinite(row[field])) { previous = null; continue; }
    const t = Date.parse(row.received_at);
    const mid = row.bucket ? (Math.max(start,t)+Math.min(end,Date.parse(row.bucket.ended_at)))/2 : t;
    const px = x(mid), py = y(row[field]);
    const gap = previous === null || (!aggregate && sampleBreak(previous, row));
    if (gap) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
    points.push({px, py, row});
    previous = row;
  }
  ctx.stroke();
  for (const {px, py, row} of points) {
    const range = row.bucket?.[field];
    if (range && range.max > range.min) {
      const size = Math.max(1, (right-left)/historyRows.length);
      ctx.globalAlpha = .2;
      ctx.fillRect(px-size/2, y(range.max), size, y(range.min)-y(range.max));
      ctx.globalAlpha = 1;
    }
    ctx.beginPath(); ctx.arc(px, py, points.length > 180 ? 1.1 : 2, 0, Math.PI*2); ctx.fill();
  }
  ctx.fillStyle = '#556f6a';
  const divisions = aggregate ? (width < 450 ? 1 : 3) : (width < 420 ? 2 : 4);
  for (let i = 0; i <= divisions; i++) {
    const t = start+(end-start)*i/divisions;
    ctx.textAlign = i === 0 ? 'left' : i === divisions ? 'right' : 'center';
    const label = timeLabel(t, aggregate);
    ctx.fillText(aggregate ? label.slice(0,-3) : label, x(t), height-5);
  }
  bindInspection(canvas, $(key+'-tip'), points, field, width);
}

function sampleBreak(previous, row) {
  const interval = Date.parse(row.received_at) - Date.parse(previous.received_at);
  return interval < 0 || interval >= offlineAfterSeconds*1000 ||
    previous.boot_id !== row.boot_id || row.seq !== previous.seq+1;
}

function bindInspection(canvas, tip, points, field, width) {
  let index = points.length-1;
  function hide() {
    inspected.delete(canvas);
    tip.hidden = true;
  }
  function show(at) {
    index = at;
    const {row, px} = points[at];
    inspected.set(canvas, row);
    const range = row.bucket?.[field];
    tip.textContent = timeLabel(row.received_at) + (range
      ? ' 起 · ' + range.count + ' 条\n均值 ' + displayNumber(range.avg) + ' · ' + displayNumber(range.min) + ' – ' + displayNumber(range.max)
      : ' · #' + row.seq + '\n' + displayNumber(row[field]));
    tip.hidden = false;
    tip.style.left = Math.max(0, Math.min(width-tip.offsetWidth, px-tip.offsetWidth/2)) + 'px';
  }
  canvas.onpointerdown = canvas.onpointermove = event => {
    const position = event.clientX - canvas.getBoundingClientRect().left;
    let nearest = 0;
    for (let i = 1; i < points.length; i++) {
      if (Math.abs(points[i].px-position) < Math.abs(points[nearest].px-position)) nearest = i;
    }
    if (Math.abs(points[nearest].px-position) < 14) show(nearest);
    else hide();
  };
  canvas.onblur = canvas.onpointerleave = hide;
  canvas.onkeydown = event => {
    if (event.key === 'Escape') hide();
    if (!['ArrowLeft','ArrowRight'].includes(event.key)) return;
    event.preventDefault();
    show(Math.min(points.length-1, Math.max(0, index + (event.key === 'ArrowLeft' ? -1 : 1))));
  };
  // Polling advances the window. Keep the inspected sample, not its old offset.
  const selected = inspected.get(canvas);
  if (selected) {
    const at = points.findIndex(({row}) => row.received_at === selected.received_at &&
      row.seq === selected.seq && row.boot_id === selected.boot_id);
    if (at >= 0) show(at);
    else hide();
  }
}

function drawCharts() {
  for (const [key, field] of measures) drawChart(key, field);
}

async function downloadCsv() {
  if (!historySelection || historySelection.mode !== $('history-range').value || $('export-csv').disabled) return;
  const query = new URLSearchParams(rangeParameters(historySelection));
  const message = $('export-error');
  message.hidden = true;
  downloading = true;
  $('export-csv').disabled = true;
  try {
    const response = await fetch('/api/history/export.csv?' + query,
      {cache:'no-store', signal:AbortSignal.timeout(60000)});
    if (!response.ok || !response.headers.get('Content-Type')?.startsWith('text/csv')) {
      throw Error(response.status === 400 ? 'range' : 'offline');
    }
    const link = document.createElement('a');
    link.href = URL.createObjectURL(await response.blob());
    link.download = 'warehouse-readings.csv';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  } catch (error) {
    message.textContent = error.message === 'range' ? '导出范围超限，请缩短时间范围。' : 'CSV 导出失败，请稍后重试。';
    message.hidden = false;
  } finally {
    downloading = false;
    $('export-csv').disabled = !historySelection || $('history-note').classList.contains('bad');
  }
}

function bindHistory() {
  $('history-range').addEventListener('change', () => {
    historySelection = null;
    historyRows = [];
    $('export-csv').disabled = true;
    $('export-error').hidden = true;
    $('history-note').textContent = '正在切换时间范围';
    emptyRow($('readings'), '正在读取');
    drawCharts();
    fetchHistory(true);
  });
  $('export-csv').addEventListener('click', downloadCsv);
  window.addEventListener('resize', drawCharts);
}
