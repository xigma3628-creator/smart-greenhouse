// 入口：UI 接线（引擎 1s 步进 / live WS → 面板刷新）
import { Engine, DEVICES } from './engine.js';
import { LiveEngine } from './live.js';
import { sparkline, lineChart, barChart } from './charts.js';
import { Scene3D } from './scene3d.js';
import { mountVideoWall } from './video.js';
import { initPwa } from './pwa.js';

const $ = (id) => document.getElementById(id);
const liveMode = new URLSearchParams(location.search).get('source') === 'live';
const videoMode = new URLSearchParams(location.search).get('video') === '1';
const engine = liveMode ? new LiveEngine() : new Engine();
if (liveMode) {
  const panel = document.createElement('form');
  panel.id = 'live-token-panel';
  panel.className = 'hidden';
  panel.innerHTML = `<label for="live-token">实时访问令牌</label><input id="live-token" type="password" autocomplete="off" placeholder="admin 或 guest token"><button type="submit">连接</button><span>令牌仅保存在本机浏览器</span>`;
  document.body.appendChild(panel);
  engine.authHandler = () => panel.classList.remove('hidden');
  panel.addEventListener('submit', (event) => {
    event.preventDefault();
    engine.setToken($('live-token').value);
    panel.classList.add('hidden');
  });
  const urlToken = new URLSearchParams(location.search).get('token');
  if (urlToken) {
    localStorage.setItem('gh_live_token', urlToken);
    const clean = new URL(location.href);
    clean.searchParams.delete('token');
    history.replaceState(null, '', clean);
  }
}
const buf = { co2: [], moist: [], spore: [], pest: [] };
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const num = (value, digits = 0) => (value === null || value === undefined || value === '' || !Number.isFinite(Number(value))) ? '--' : Number(value).toFixed(digits);

const MON_NAMES = {
  cabinet: '环境控制柜', spore: '智能孢子捕捉仪', pest: '智能虫情测报灯',
  trap: '风吸式杀虫灯', weather: '棚外气象站',
};

let scene3d = null;
let activeTab = 'overview';
let selectedDev = null;
let sceneSignature = '';

// ---------------- 设备控制列表 ----------------
const devList = $('dev-list');
for (const d of DEVICES) {
  const el = document.createElement('div');
  el.className = 'dev';
  el.dataset.id = d.id;
  el.innerHTML = `<div class="ico">${d.icon}</div>
    <div class="nm"><b>${d.name}</b><span>${d.note}</span></div>
    <button class="sw" aria-label="${d.name}"><i></i></button>`;
  el.querySelector('.sw').addEventListener('click', () => toggleDevice(d.id));
  devList.appendChild(el);
}

function toggleDevice(id) {
  if (!liveMode && engine.mode === 'auto') engine.setMode('manual');
  const result = engine.toggle(id);
  if (result && typeof result.catch === 'function') result.catch(() => {});
  render();
  return result;
}

// ---------------- 模式切换 ----------------
$('mode-switch').addEventListener('click', () => {
  engine.setMode(engine.mode === 'auto' ? 'manual' : 'auto');
  render();
});

// ---------------- Tab ----------------
document.querySelectorAll('.tab').forEach((btn) => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach((b) => b.classList.remove('active'));
    btn.classList.add('active');
    activeTab = btn.dataset.tab;
    $('view-overview').classList.toggle('active', activeTab === 'overview');
    $('view-report').classList.toggle('active', activeTab === 'report');
    render();
    if (liveMode && activeTab === 'report') engine.refreshReport().then(() => render());
  });
});

// ---------------- 三维热区 ----------------
function onPick(id) {
  selectedDev = id;
  showPop(id);
}
function showPop(id) {
  const pop = $('dev-pop');
  const dev = DEVICES.find((d) => d.id === id);
  if (dev) {
    const on = engine.act[id];
    pop.innerHTML = `<button class="dp-close">×</button><h4>${dev.name}</h4>
      <div class="dp-row"><span>类型</span><b>执行设备</b></div>
      <div class="dp-row"><span>状态</span><b>${on ? '运行中' : '停止'}</b></div>
      <div class="dp-row"><span>控制方式</span><b>${engine.mode === 'auto' ? '策略自动' : '手动'}</b></div>
      <div class="dp-act"><button data-act="toggle" class="${on ? 'on' : ''}">${on ? '关闭' : '开启'}</button></div>`;
    pop.querySelector('[data-act="toggle"]').addEventListener('click', () => {
      const result = toggleDevice(id);
      if (liveMode && result && typeof result.then === 'function') result.then(() => showPop(id), () => showPop(id));
      else showPop(id);
    });
  } else {
    let extra = '';
    if (id === 'weather') extra = liveMode
      ? `<div class="dp-row"><span>数据源</span><b>边缘遥测</b></div><div class="dp-row"><span>状态</span><b>${engine.connected ? '在线' : '离线'}</b></div>`
      : `<div class="dp-row"><span>气温</span><b>${engine.out.temp}℃</b></div><div class="dp-row"><span>风速</span><b>${engine.out.wind} m/s</b></div>`;
    if (id === 'cabinet') extra = liveMode
      ? `<div class="dp-row"><span>数据源</span><b>MQTT / SQLite</b></div><div class="dp-row"><span>接入策略</span><b>${engine.rules.length} 条</b></div>`
      : `<div class="dp-row"><span>在线节点</span><b>12 / 12</b></div><div class="dp-row"><span>接入策略</span><b>${engine.rules.length} 条</b></div>`;
    if (id === 'spore') extra = liveMode
      ? '<div class="dp-row"><span>数据状态</span><b>未接入</b></div>'
      : `<div class="dp-row"><span>今日捕捉</span><b>${Math.round(engine.today.spore)} 个</b></div>`;
    if (id === 'pest') extra = liveMode
      ? '<div class="dp-row"><span>数据状态</span><b>未接入</b></div>'
      : `<div class="dp-row"><span>今日计数</span><b>${Math.round(engine.today.pest)} 头</b></div>`;
    if (id === 'trap') extra = liveMode
      ? '<div class="dp-row"><span>数据状态</span><b>未接入</b></div>'
      : `<div class="dp-row"><span>今日诱杀</span><b>${Math.round(engine.today.trap)} 头</b></div>`;
    pop.innerHTML = `<button class="dp-close">×</button><h4>${MON_NAMES[id] || id}</h4>
      <div class="dp-row"><span>类型</span><b>监测设备</b></div>
      ${extra}
      <div class="dp-row"><span>状态</span><b>${liveMode ? (engine.connected ? '在线' : '离线') : '在线'}</b></div>`;
  }
  pop.classList.remove('hidden');
  pop.querySelector('.dp-close').addEventListener('click', () => pop.classList.add('hidden'));
}

// ---------------- 渲染 ----------------
function render() {
  const e = engine.env;
  $('k-temp').textContent = num(e.temp, 1);
  $('k-hum').textContent = num(e.hum);
  $('k-lux').textContent = num(e.lux);
  $('k-co2').textContent = num(e.co2);
  $('k-moist').textContent = num(e.moist);
  $('sim-time').textContent = engine.fmt();
  $('sim-speed').textContent = liveMode ? '实时' : `×${engine.speed}`;
  $('mode-label').textContent = engine.mode === 'auto' ? '自动' : '手动';
  $('mode-switch').classList.toggle('on', engine.mode === 'auto');
  $('mode-switch').disabled = liveMode;
  $('mode-switch').title = liveMode ? '实时模式由边缘机策略控制，单设备手动指令接管 60 秒' : '自动/手动切换';
  $('ctl-mode').textContent = liveMode ? (engine.safeMode ? '安全降级' : '边缘策略') : engine.mode === 'auto' ? '策略自动' : '手动接管';
  $('ctl-mode').className = 'tag ' + (engine.mode === 'auto' ? 'auto' : 'manual');
  const liveStatus = liveMode && engine.edgeOnline === false ? '边缘离线' : liveMode && engine.stale?.length ? `${engine.status} · 数据过期: ${engine.stale.join(',')}` : liveMode ? engine.status : '控制柜在线';
  document.querySelector('.conn').innerHTML = `<span class="dot ${liveMode ? (engine.connected ? 'ok' : '') : 'ok'}"></span>${esc(liveStatus)}`;

  document.querySelectorAll('.dev').forEach((el) => {
    const id = el.dataset.id;
    const on = engine.act[id];
    const pending = Boolean(engine.pending?.has(id));
    el.classList.toggle('on', on);
    el.classList.toggle('pending', pending);
    const sw = el.querySelector('.sw');
    sw.classList.toggle('on', on);
    sw.classList.toggle('lock', pending);
    sw.disabled = pending;
  });

  if (scene3d && scene3d.markers.size > 0) {
    const signature = DEVICES.map((d) => `${d.id}:${engine.act[d.id]}:${engine.mode}`).join('|');
    if (signature !== sceneSignature) {
      scene3d.setStates(engine.act);
      for (const d of DEVICES) scene3d.setDeviceState(d.id, engine.act[d.id], engine.mode, false);
      scene3d.setDeviceState('vents', engine.act.vents && engine.env.temp >= 30, engine.mode, false);
      sceneSignature = signature;
    }
  }

  const items = [...engine.alarmList.map((a) => ({ ...a, kind: a.level })), ...engine.events.slice(0, 12).map((x) => ({ t: x.t, level: x.level, msg: x.msg, kind: x.level }))];
  items.sort((a, b) => (a.t < b.t ? 1 : -1));
  $('alarm-list').innerHTML = items.slice(0, 10).map((a) =>
    `<li class="${a.level === 'err' ? 'err' : a.level === 'warn' ? 'warn' : ''}"><span class="t">${esc(a.t)}</span><span class="m">${esc(a.msg)}</span></li>`
  ).join('');
  $('alarm-count').textContent = engine.alarmList.length;

  $('rule-list').innerHTML = engine.rules.map((r) =>
    `<li class="${engine.mode === 'auto' && engine.ruleHit[r.id] ? 'hit' : ''}"><span class="rs"></span>${esc(r.label || r.id)}</li>`
  ).join('');

  $('pp-spore').textContent = liveMode ? '—' : Math.round(engine.today.spore);
  $('pp-pest').textContent = liveMode ? '—' : Math.round(engine.today.pest);
  $('pp-trap').textContent = liveMode ? '—' : Math.round(engine.today.trap);
  $('wx-temp').textContent = liveMode ? '—' : engine.out.temp;
  $('wx-hum').textContent = liveMode ? '—' : engine.out.hum;
  $('wx-wind').textContent = liveMode ? '—' : engine.out.wind;
  $('wx-rad').textContent = liveMode ? '—' : engine.out.rad;

  sparkline($('sp-temp'), engine.series.temp.slice(-60).map(Number), '#ff5d73');
  sparkline($('sp-hum'), engine.series.hum.slice(-60).map(Number), '#4cc9f0');
  sparkline($('sp-lux'), engine.series.lux.slice(-60).map(Number), '#ffb454');
  sparkline($('sp-co2'), (liveMode ? engine.series.co2 : buf.co2).slice(-60), '#9d8cff');
  sparkline($('sp-moist'), (liveMode ? engine.series.moist : buf.moist).slice(-60), '#3ddc97');
  sparkline($('chart-pp'), liveMode ? [] : engine.ppHistory.map((p) => p.spore).slice(-14).concat([engine.today.spore]), '#ffb454');

  if (activeTab === 'overview') drawToday();
  else drawReport();
}

function drawToday() {
  const ser = liveMode ? engine.historySeries : engine.series;
  const norm = (arr) => {
    const valid = arr.filter((v) => v !== null && Number.isFinite(Number(v)));
    if (!valid.length) return arr.map(() => null);
    const min = Math.min(...valid), max = Math.max(...valid), span = max - min || 1;
    return arr.map((v) => v === null || !Number.isFinite(Number(v)) ? null : ((Number(v) - min) / span) * 100);
  };
  lineChart($('chart-today'), [
    { data: norm(ser.temp), color: '#ff5d73', fill: true },
    { data: norm(ser.hum), color: '#4cc9f0' },
    { data: norm(ser.lux), color: '#ffb454' },
  ], { yMin: 0, yMax: 100, fmtY: (v) => `${v.toFixed(0)}%`, ...(liveMode && engine.historyX.length ? { xLabels: engine.historyX.map((ts) => String(ts).slice(11, 16)) } : {}) });
}

function drawReport() {
  const rows = engine.rows7();
  document.querySelector('#rpt-table tbody').innerHTML = rows.map((r) =>
    `<tr class="${r.today ? 'today' : ''}"><td>${esc(r.date)}${r.today ? '（今日）' : ''}</td><td>${num(r.tmax, 1)}℃</td><td>${num(r.tmin, 1)}℃</td><td>${num(r.humAvg)}%</td><td>${num(r.lightH, 1)} h</td><td>${num(r.irrig)} 次</td><td>${num(r.alarms)}</td></tr>`
  ).join('');
  const tot = {
    irrig: rows.reduce((a, r) => a + Number(r.irrig || 0), 0),
    alarms: rows.reduce((a, r) => a + Number(r.alarms || 0), 0),
    hum: rows.length ? Math.round(rows.reduce((a, r) => a + Number(r.humAvg || 0), 0) / rows.length) : 0,
    light: rows.reduce((a, r) => a + Number(r.lightH || 0), 0).toFixed(1),
  };
  $('rpt-sum').innerHTML =
    `<div class="si"><b>${tot.irrig} 次</b><span>7 天灌溉总次数</span></div>
     <div class="si"><b>${tot.light} h</b><span>7 天补光总时长</span></div>
     <div class="si"><b>${tot.hum}%</b><span>平均湿度</span></div>
     <div class="si"><b>${tot.alarms}</b><span>告警总数</span></div>`;
  const barSeries = [{ data: rows.map((r) => +r.lightsH), color: '#ffb454' }];
  if (!liveMode) {
    barSeries.push({ data: rows.map((r) => +r.fansH), color: '#4cc9f0' });
    barSeries.push({ data: rows.map((r) => +r.padH), color: '#3ddc97' });
  }
  const barLegend = document.getElementById('bar-legend');
  if (barLegend) barLegend.style.display = liveMode ? 'none' : '';
  barChart($('chart-rpt-bars'), rows.map((r) => liveMode ? r.date.slice(5) : r.date), barSeries);
  lineChart($('chart-rpt-pp'), [
    { data: liveMode ? [] : rows.map((r) => r.spore), color: '#ffb454', fill: true },
    { data: liveMode ? [] : rows.map((r) => r.pest), color: '#4cc9f0' },
  ], { xLabels: rows.map((r) => liveMode ? r.date.slice(5) : r.date) });
}

// ---------------- 启动 ----------------
scene3d = new Scene3D($('scene3d'), onPick);
engine.onTick((en) => {
  if (!liveMode) {
    buf.co2.push(en.env.co2); buf.moist.push(en.env.moist);
    if (buf.co2.length > 120) { buf.co2.shift(); buf.moist.shift(); }
  }
  render();
});
engine.start();
render();
initPwa();
window.__demo = { engine, get scene() { return scene3d; } };
let videoWall = null;
if (videoMode) {
  document.body.classList.add('video-mode');
  $('video-section').classList.remove('hidden');
  videoWall = mountVideoWall($('video-section'), localStorage.getItem('gh_live_token') || '');
}
if (liveMode) {
  window.__live = engine;
  document.querySelector('.foot span').textContent = '实时数据：边缘 agent → MQTT → 后端 → 大屏';
  document.querySelector('.report-chart').style.display = 'none';
  document.querySelector('.report-pp').style.display = 'none';
  document.querySelector('.report-table').style.gridColumn = '1 / -1';
  window.addEventListener('beforeunload', () => engine.stop());
} else {
  document.querySelector('.foot span').textContent = '演示数据为模拟生成 · 设备清单依据现场实拍';
}
if (videoWall) {
  document.querySelector('.foot span').textContent = '局域网视频：MediaMTX → WebRTC(WHEP) / HLS';
  window.addEventListener('beforeunload', () => videoWall.stop());
}
const devParam = new URLSearchParams(location.search).get('dev');
if (!liveMode && devParam) {
  engine.setMode('manual');
  devParam.split(',').forEach((id) => { if (id in engine.act && !engine.act[id]) engine.toggle(id); });
}
const camParam = new URLSearchParams(location.search).get('cam');
if (camParam && scene3d) {
  const presets = {
    overview: [[92, 40, 30], [36, 3, -26]],
    interior: [[28, 2.4, -4], [38, 3.2, -34]],
    entrance: [[20, 6, 22], [36, 2.5, -4]],
  };
  const p = presets[camParam];
  if (p) {
    scene3d.camera.position.set(...p[0]);
    scene3d.controls.target.set(...p[1]);
    scene3d.controls.update();
  }
}
const tabParam = new URLSearchParams(location.search).get('tab');
if (tabParam) document.querySelector(`.tab[data-tab="${tabParam}"]`)?.click();
window.addEventListener('resize', () => { if (activeTab === 'overview') drawToday(); else drawReport(); });
$('build-tag').textContent = videoMode ? 'P4 · 视频监控（MediaMTX / WHEP）' : liveMode ? 'P2 · live 模式（MQTT / SQLite / WS）' : 'v0.1 · 演示模式（模拟数据）';