// Exercise the shipped scripts against a deterministic browser stub.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function dashboard() {
  const source = ['history', 'dashboard'].map(name =>
    fs.readFileSync(path.join(__dirname, '../app/static/'+name+'.js'), 'utf8')
  ).join('\n').replace(/^refresh\(\);$/m, '');
  const nodes = new Map();
  function node(id) {
    if (nodes.has(id)) return nodes.get(id);
    const value = {value:id === 'history-range' ? '10m' : '', disabled:id === 'export-csv',
      listeners:{}, children:[], cells:[], dataset:{},
      setAttribute(name, value){ this[name]=value; },
      closest(){ return this.remote; },
      querySelector(){ return this.result; },
      get childElementCount(){ return this.children.length; },
      append(child){ this.children.push(child); },
      insertRow(){ const item=node(Symbol()); this.append(item); return item; },
      insertCell(){ const item=node(Symbol()); this.cells.push(item); return item; },
      replaceChildren(...children){ this.children=children; },
      classList:{toggle(){}, remove(){}, add(){}, contains(){ return false; }},
      click(){ this.clicked=true; },
      addEventListener(name,callback){ this.listeners[name] = callback; }};
    nodes.set(id,value);
    return value;
  }
  const groups = {
    '[data-zone]':[['office','8080'],['iot','1883'],['vpn','8080,22'],['wan','']].map(([zone,ports]) =>
      Object.assign(node('zone-'+zone),{dataset:{zone,ports,router:zone+' IP',note:zone+' policy'}})),
    '[data-port]':['22','1883','8080'].map(port =>
      Object.assign(node('port-'+port),{dataset:{port},result:node('result-'+port)})),
    '[data-component]':['telemetry','broker','storage','wan','wireguard','remote_wireguard','remote_http']
      .map((component,i) => Object.assign(node('node-'+component),{dataset:{component},remote:i>=3})),
  };
  const clock = {now:Date.parse('2026-11-19T12:00:00Z')};
  class BrowserDate extends Date {
    constructor(...values) { super(...(values.length ? values : [clock.now])); }
    static now() { return clock.now; }
  }
  const timers = new Map();
  const context = vm.createContext({
    document:{getElementById:node,createElement:() => node(Symbol()),querySelectorAll:selector => groups[selector]},
    window:{location:{href:''},addEventListener(){}},
    URLSearchParams, Date:BrowserDate, AbortController, AbortSignal, URL, setInterval(){},
    setTimeout(callback, ms){ timers.set(callback, ms); return callback; },
    clearTimeout(callback){ timers.delete(callback); },
    fetch:async () => ({ok:true,json:async () => ({version:'test'})}),
  });
  vm.runInContext(source,context);
  vm.runInContext('drawCharts=()=>{};const table=renderRows;renderRows=rows=>{globalThis.renderedRows=rows;table(rows)};',context);
  const requests = [];
  context.fetch = async url => {
    requests.push(url);
    if (url.startsWith('/api/history/export.csv'))
      return {ok:true,headers:{get:()=> 'text/csv'},blob: async () => new Blob(['seq'])};
    return {ok:true,json:async () => url.startsWith('/api/history/range')
      ? {resolution_seconds:60,buckets:[{started_at:'2026-11-19T11:59:00Z',count:3,
          temperature_c:{avg:24,min:20,max:27,count:3},humidity_pct:null}]}
      : {readings:[]}};
  };
  return {context,nodes,clock,requests,node,timers,history:() => vm.runInContext('fetchHistory()',context)};
}

test('switching the plan checks all twelve decisions without querying a real host', () => {
  const {node, requests} = dashboard();
  node('show-plan').listeners.click();
  assert.equal(node('live').hidden,true);
  for (const [zone, allowed] of [['office',[8080]],['iot',[1883]],['vpn',[22,8080]],['wan',[]]]) {
    node('zone-'+zone).listeners.click();
    assert.equal(node('router-address').textContent,'入口 '+zone+' IP');
    for (const port of [22,1883,8080])
      assert.equal(node('result-'+port).textContent,allowed.includes(port) ? '允许' : '拒绝');
  }
  node('show-live').listeners.click();
  assert.equal(node('plan').hidden,true);
  assert.deepEqual(requests,[]);
});

test('an HTTP error is distinct from no response, handshake age and expired WAN evidence', () => {
  const {node,context} = dashboard();
  const components = {
    wan:{state:'unknown',source:'site',evidence:{reason:'snapshot_expired'}},
    wireguard:{state:'healthy',source:'site',evidence:{handshake_age_seconds:54}},
    remote_http:{state:'unhealthy',source:'guangzhou',evidence:{connected:true,http_status:503}},
  };
  context.renderHealth({components,active_events:[]});
  assert.equal(node('health-remote_http').textContent,'HTTP 503');
  assert.match(node('evidence').children[0].textContent,/已收到 HTTP 503/);
  node('node-wan').listeners.click();
  assert.match(node('evidence').children[0].textContent,/已过期/);
  components.wan.evidence.reason=503;
  context.renderHealth({components,active_events:[]});
  assert.match(node('evidence').children[0].textContent,/缺少有效观测/);
  assert.equal(node('health-remote_http').textContent,'HTTP 503');
  node('node-wireguard').listeners.click();
  assert.equal(node('health-wireguard').textContent,'近期握手');
  assert.match(node('evidence').children[0].textContent,/握手 54 秒/);
  components.remote_http.evidence={};
  context.renderHealth({components,active_events:[]});
  assert.equal(node('health-remote_http').textContent,'未获响应');
  context.renderHealth(null);
  assert.equal(node('health-wireguard').textContent,'未知');
  assert.match(node('evidence').children[0].textContent,/重试/);
});

test('inspecting a sample survives a rolling window and clears when it leaves', () => {
  const {node,context}=dashboard();
  const canvas=node('chart'), tip=node('tip');
  tip.style={};
  tip.offsetWidth=10;
  function redraw(first) {
    const points=Array.from({length:6}, (_,i)=>({px:10*i,
      row:{received_at:1000*(first+i), seq:first+i, temperature_c:24}}));
    context.bindInspection(canvas,tip,points,'temperature_c',100);
  }
  const left=()=> canvas.onkeydown({key:'ArrowLeft', preventDefault(){}});
  redraw(1);
  left(); left();
  assert.match(tip.textContent,/#4\b/);
  redraw(2);
  left();
  assert.match(tip.textContent,/#3\b/);
  redraw(4);
  assert.equal(tip.hidden,true);
  left();
  assert.match(tip.textContent,/#8\b/);
  canvas.onblur();
  redraw(5);
  assert.equal(tip.hidden,true);
});

test('raw history requests a real ten-minute window and CSV keeps exactly that snapshot', async () => {
  const page = dashboard();
  await page.history();
  const historyUrl = new URL(page.requests[0], 'http://localhost');
  const query = historyUrl.searchParams;
  assert.equal(historyUrl.pathname,'/api/history');
  assert.equal(Date.parse(query.get('end')) - Date.parse(query.get('start')),600000);
  assert.equal(query.get('limit'),'240');
  page.clock.now += 90000;
  await page.node('export-csv').listeners.click();
  const exportUrl = new URL(page.requests[1],'http://localhost');
  assert.equal(exportUrl.pathname,'/api/history/export.csv');
  assert.equal(exportUrl.searchParams.get('start'),query.get('start'));
  assert.equal(exportUrl.searchParams.get('end'),query.get('end'));
  assert.equal(page.node('export-error').hidden,true);
  [...page.timers.keys()].forEach(run => run());
});

test('an oversized CSV keeps monitoring alive and reports the error in place', async () => {
  const page = dashboard();
  await page.history();
  page.context.fetch = async () => ({ok:false,status:400});
  await page.node('export-csv').listeners.click();
  assert.equal(page.context.window.location.href,'');
  assert.equal(page.node('export-error').hidden,false);
  assert.match(page.node('export-error').textContent,/范围超限/);
});

test('raw charts break on a gap, a reset, another boot, or time reversal', () => {
  const page = dashboard();
  const previous = {boot_id:'a',seq:1,received_at:'2026-11-19T11:59:00Z'};
  const next = {boot_id:'a',seq:2,received_at:'2026-11-19T11:59:05Z'};
  assert.equal(page.context.sampleBreak(previous,next),false);
  for (const patch of [{seq:1},{seq:3},{boot_id:'b'}, {received_at:'2026-11-19T11:58:59Z'},
                       {received_at:'2026-11-19T11:59:20Z'}]) {
    assert.equal(page.context.sampleBreak(previous,{...next,...patch}),true);
  }
});

test('aggregation keeps sequence null in the data model', async () => {
  const page = dashboard();
  page.node('history-range').value = '24h';
  await page.history();
  assert.equal(page.context.renderedRows[0].seq,null);
  assert.equal(page.context.renderedRows[0].temperature_c,24);
  assert.equal(page.context.renderedRows[0].humidity_pct,null);
  assert.equal(page.node('readings-title').textContent,'分时统计');
  assert.equal(page.node('readings').children[0].cells[1].textContent,3);
  const stats = page.context.statistics(page.context.renderedRows,'temperature_c');
  assert.deepEqual([stats.low,stats.high,stats.count],[20,27,3]);
  assert.equal(page.context.statistics(page.context.renderedRows,'humidity_pct').count,0);
});

test('a late response for a previous selection cannot overwrite the current chart', async () => {
  const page = dashboard();
  let complete;
  page.context.fetch = () => new Promise(resolve => { complete=resolve; });
  const pending = page.history();
  page.node('history-range').value = '7d';
  complete({ok:true,json:async () => ({readings:[{seq:99}]})});
  await pending;
  assert.equal(vm.runInContext('historySelection',page.context),null);
  assert.equal(page.node('export-csv').disabled,true);
  assert.equal(page.context.renderedRows,undefined);
});

test('changing the range invalidates an export even while another refresh is in flight', async () => {
  const page = dashboard();
  await page.history();
  assert.equal(page.node('export-csv').disabled,false);
  page.context.fetch = () => new Promise(() => {});
  page.history();
  page.node('history-range').value = '7d';
  page.node('history-range').listeners.change();
  page.node('export-csv').listeners.click();
  assert.equal(page.node('export-csv').disabled,true);
  assert.equal(page.context.window.location.href,'');
});

test('changing 10m -> 7d -> 10m ignores the older response even if it finishes last', async () => {
  const page = dashboard();
  const pending = [];
  page.context.fetch = (url, {signal}) => new Promise(resolve => pending.push({resolve,signal}));
  const old = page.history();
  page.node('history-range').value = '7d';
  const other = page.context.fetchHistory(true);
  page.node('history-range').value = '10m';
  const latest = page.context.fetchHistory(true);
  assert.deepEqual(pending.map(p=>p.signal.aborted),[true,true,false]);
  for (const i of [2,1,0]) {
    pending[i].resolve({ok:true,json:async()=>({readings:[{seq:i}]})});
    await [old,other,latest][i];
  }
  assert.equal(page.context.renderedRows[0].seq,2);
  assert.equal(page.timers.size,0);
});

test('a stalled history request does not block readings, live incidents or manual refresh', async () => {
  const page = dashboard();
  const calls = [];
  page.context.fetch = async (url, {signal}) => {
    calls.push(url);
    if (url.startsWith('/api/history')) return new Promise((_,reject) =>
      signal.addEventListener('abort',()=>reject(Error('timeout'))));
    return {ok:true,json:async()=>url === '/api/status'
      ? {temperature_c:24.5, humidity_pct:48, data_status:'online', seq:12}
      : {components:{},active_events:[{rule_id:'temperature_c_high'}],events:[]}};
  };
  const pending = page.history();
  await Promise.all([page.context.fetchHealth(), page.context.fetchStatus()]);
  assert.equal(page.node('temperature').textContent,'24.5');
  assert.equal(page.node('events-state').textContent,'1');
  assert.match(page.node('incidents').children[0].textContent,/温度偏高/);
  assert.deepEqual([...page.timers.values()],[8000]);
  [...page.timers.keys()][0]();
  await pending;
  assert.equal(page.node('export-csv').disabled,true);
  assert.match(page.node('history-note').textContent,/暂不可读/);
  page.node('refresh').listeners.click();
  assert.equal(calls.filter(url => url === '/api/status').length,2);
});

test('the event log never replaces live alerts or an unknown live state', async () => {
  const page = dashboard();
  const events = Array.from({length:50}, () => ({ended_at:'2026-11-19T11:00:00Z'}));
  page.context.renderHealth({components:{},active_events:[{rule_id:'humidity_pct_high', recovery_observation:'unknown'}],
    events_pending_persistence:1,event_buffer_lost:2});
  page.context.renderEvents({events});
  assert.equal(page.node('events-state').textContent,'1');
  assert.equal(page.node('incidents').children.length,3);
  assert.match(page.node('incidents').children[0].textContent,/湿度偏高.*无法确认恢复/);
  page.context.fetch = async () => ({ok:false,status:503});
  await page.context.fetchEvents();
  assert.equal(page.node('events-state').textContent,'1');
  await page.context.fetchHealth();
  page.context.renderEvents({events});
  assert.equal(page.node('events-state').textContent,'未知');
  page.context.renderHealth({components:{},active_events:[]});
  assert.equal(page.node('events-state').textContent,'0');
  assert.equal(page.node('incidents').hidden,true);
});
