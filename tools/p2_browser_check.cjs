const { app, BrowserWindow } = require('electron');
const fs = require('fs');
const path = require('path');

app.commandLine.appendSwitch('no-sandbox');
app.disableHardwareAcceleration();

const args = process.argv.slice(process.argv.includes('--') ? process.argv.indexOf('--') + 1 : 2);
const base = args[0];
const evidence = args[1];
const errors = [];

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function waitFor(page, fn, timeout = 15000) {
  const start = Date.now();
  while (Date.now() - start < timeout) {
    if (await page.executeJavaScript(fn)) return;
    await sleep(100);
  }
  throw new Error('waitFor timeout: ' + fn);
}

async function run() {
  const win = new BrowserWindow({ width: 1600, height: 950, show: true });
  win.webContents.on('pageerror', (err) => errors.push(String(err)));

  await win.loadURL(base + '/?source=live');
  await waitFor(win.webContents, `Boolean(window.__live && window.__live.envTs && document.getElementById('k-temp').textContent !== '--')`);
  await waitFor(win.webContents, `Boolean(window.__live && window.__live.connected)`);
  const live = await win.webContents.executeJavaScript(`(async () => {
    const aligned = () => {
      const e = window.__live.env;
      return Number(document.getElementById('k-temp').textContent) === Number(e.temp.toFixed(1)) &&
        ['hum', 'lux', 'co2', 'moist'].every((k) => Number(document.getElementById('k-' + k).textContent) === Math.round(e[k]));
    };
    const start = Date.now();
    while (!aligned() && Date.now() - start < 10000) await new Promise((resolve) => setTimeout(resolve, 50));
    if (!aligned()) throw new Error('KPI render did not catch up with latest telemetry');
    const e = window.__live.env;
    return {
      connected: window.__live.connected,
      status: window.__live.status,
      kpi: { temp: Number(document.getElementById('k-temp').textContent), hum: Number(document.getElementById('k-hum').textContent), lux: Number(document.getElementById('k-lux').textContent), co2: Number(document.getElementById('k-co2').textContent), moist: Number(document.getElementById('k-moist').textContent) },
      env: { temp: e.temp, hum: e.hum, lux: e.lux, co2: e.co2, moist: e.moist },
      historyPoints: window.__live.historyX.length,
      seriesPoints: window.__live.series.temp.length,
      deviceCount: document.querySelectorAll('.dev').length,
      scene: Boolean(window.__demo.scene)
    };
  })()`);
  let liveCaptureError = null;
  try {
    await win.webContents.capturePage().then((image) => fs.writeFileSync(path.join(evidence, 'live大屏.png'), image.toPNG()));
  } catch (err) {
    liveCaptureError = String(err);
  }

  const beforeReconnect = live.historyPoints;
  const beforeEnvTs = await win.webContents.executeJavaScript(`window.__live.envTs`);
  const reconnectStart = Date.now();
  await win.webContents.executeJavaScript(`window.__live.ws.close()`);
  await waitFor(win.webContents, `Boolean(window.__live && window.__live.connected && window.__live.ws && window.__live.ws.readyState === 1)`, 20000);
  await waitFor(win.webContents, `window.__live.envTs && window.__live.envTs !== ${JSON.stringify(beforeEnvTs)}`, 8000);
  await sleep(300);
  const reconnectMs = Date.now() - reconnectStart;
  const afterReconnect = await win.webContents.executeJavaScript(`window.__live.historyX.length`);
  const afterEnvTs = await win.webContents.executeJavaScript(`window.__live.envTs`);

  await win.webContents.executeJavaScript(`document.querySelector('.tab[data-tab="report"]').click()`);
  await waitFor(win.webContents, `document.querySelectorAll('#rpt-table tbody tr').length === 7`);
  await sleep(300);
  const report = await win.webContents.executeJavaScript(`(async () => {
    const rows = [...document.querySelectorAll('#rpt-table tbody tr')].map((tr) => [...tr.cells].map((td) => td.textContent));
    const api = await (await fetch('/api/report/daily?days=7')).json();
    const now = new Date();
    const p = (n) => String(n).padStart(2, '0');
    const today = now.getFullYear() + '-' + p(now.getMonth() + 1) + '-' + p(now.getDate());
    const expected = api.map((r) => [
      r.date + (r.date === today ? '（今日）' : ''),
      Number(r.tmax).toFixed(1) + '℃', Number(r.tmin).toFixed(1) + '℃', String(Math.round(r.humAvg)) + '%',
      Number(r.lightH).toFixed(1) + ' h', String(Math.round(r.irrig)) + ' 次', String(Math.round(r.alarms))
    ]);
    const numOf = (s) => parseFloat(String(s).replace(/[^0-9.-]/g, ''));
    // 日期取前 10 位、单元格只比数值，避免全角单位/括号的编码差异
    const rowNums = (row) => row.slice(1).map(numOf);
    // 今日行实时累积，按容差比较；历史行严格相等
    const tol = [0.2, 0.2, 2, 0.1, 0, 0];
    const rowOk = (row, exp, isToday) => {
      if (!exp || String(row[0]).slice(0, 10) !== String(exp[0]).slice(0, 10)) return false;
      const a = rowNums(row), b = rowNums(exp);
      if (a.length !== b.length) return false;
      if (!isToday) return a.every((v, i) => v === b[i]);
      return a.every((v, i) => Math.abs(v - b[i]) <= tol[i]);
    };
    const match = rows.length === expected.length &&
      rows.every((r, i) => rowOk(r, expected[i], r[0].endsWith('（今日）')));
    const diffs = [];
    rows.forEach((r, i) => {
      if (!rowOk(r, expected[i] || [], r[0].endsWith('（今日）'))) diffs.push({ i, row: r, exp: expected[i] });
    });
    const codes = (s) => Array.from(String(s)).map((c) => c.codePointAt(0).toString(16)).join('.');
    const debug = rows.map((r, i) => ({
      row: r.map(codes), exp: (expected[i] || []).map(codes),
      a: r.slice(1).map(numOf), b: (expected[i] || []).slice(1).map(numOf),
      isToday: r[0].endsWith('（今日）')
    }));
    return { rows, api, match, diffs, debug };
  })()`);
  let reportCaptureError = null;
  try {
    await win.webContents.capturePage().then((image) => fs.writeFileSync(path.join(evidence, 'live报表.png'), image.toPNG()));
  } catch (err) {
    reportCaptureError = String(err);
  }

  await win.webContents.executeJavaScript(`document.querySelector('.tab[data-tab="overview"]').click()`);
  await waitFor(win.webContents, `Boolean(window.__live && window.__live.connected && window.__live.safeMode === false)`, 20000);
  await sleep(200);
  const control = await win.webContents.executeJavaScript(`(async () => {
    const engine = window.__live;
    const before = engine.act.fans;
    const start = Date.now();
    document.querySelector('.dev[data-id="fans"] .sw').click();
    while (Date.now() - start < 6000 && (engine.pending.has('fans') || engine.act.fans === before)) await new Promise((r) => setTimeout(r, 50));
    return { before, after: engine.act.fans, ms: Date.now() - start, pending: engine.pending.has('fans') };
  })()`);

  await win.loadURL(base + '/');
  await waitFor(win.webContents, `Boolean(window.__demo && window.__demo.engine && document.querySelectorAll('.dev').length === 6)`);
  await sleep(1200);
  const demo = await win.webContents.executeJavaScript(`(() => {
    const engine = window.__demo.engine;
    const before = engine.act.fans;
    document.querySelector('.dev[data-id="fans"] .sw').click();
    const toggled = engine.act.fans !== before;
    document.querySelector('.tab[data-tab="report"]').click();
    return {
      isLive: Boolean(engine.isLive), toggled, reportRows: engine.rows7().length,
      seriesPoints: engine.series.temp.length, scene: Boolean(window.__demo.scene),
      build: document.getElementById('build-tag').textContent
    };
  })()`);
  await sleep(300);
  win.restore();
  win.show();
  win.focus();
  await sleep(250);
  let captureError = null;
  try {
    await win.webContents.capturePage().then((image) => fs.writeFileSync(path.join(evidence, 'demo回归.png'), image.toPNG()));
  } catch (err) {
    captureError = String(err);
  }
  await win.close();

  return { live, reconnectMs, afterReconnect, beforeEnvTs, afterEnvTs, report, control, demo, liveCaptureError, reportCaptureError, captureError, errors };
}

app.whenReady().then(async () => {
  try {
    const result = await run();
    console.log('P2_BROWSER_RESULT ' + JSON.stringify(result));
    app.exit(result.errors.length ? 1 : 0);
  } catch (err) {
    console.error(err.stack || err);
    app.exit(1);
  }
});
