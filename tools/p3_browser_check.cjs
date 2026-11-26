const { app, BrowserWindow } = require('electron');
const fs = require('fs');
const path = require('path');

const args = process.argv.slice(process.argv.includes('--') ? process.argv.indexOf('--') + 1 : 2);
const base = args[0];
const evidence = args[1];
const admin = args[2];
const guest = args[3];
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
  await waitFor(win.webContents, `!document.getElementById('live-token-panel').classList.contains('hidden')`);
  const prompt = await win.webContents.executeJavaScript(`({ visible: !document.getElementById('live-token-panel').classList.contains('hidden'), stored: localStorage.getItem('gh_live_token') })`);
  await win.webContents.executeJavaScript(`document.getElementById('live-token').value = ${JSON.stringify(admin)}; document.getElementById('live-token-panel').requestSubmit()`);
  await waitFor(win.webContents, `Boolean(window.__live && window.__live.connected && window.__live.envTs)`);
  await sleep(500);
  const adminState = await win.webContents.executeJavaScript(`({ connected: window.__live.connected, edgeOnline: window.__live.edgeOnline, tokenPanelHidden: document.getElementById('live-token-panel').classList.contains('hidden'), stored: localStorage.getItem('gh_live_token') })`);
  const permissions = await win.webContents.executeJavaScript(`(async () => {
    const before = window.__live.act.fans;
    const guestGet = await fetch('/api/overview', { headers: { Authorization: 'Bearer ' + ${JSON.stringify(guest)} } });
    const guestPost = await fetch('/api/cmd', { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + ${JSON.stringify(guest)} }, body: JSON.stringify({ device: 'fans', action: before ? 'off' : 'on' }) });
    return { guestGet: guestGet.status, guestPost: guestPost.status };
  })()`);
  win.restore();
  win.show();
  win.focus();
  await sleep(250);
  await win.webContents.capturePage().then((image) => fs.writeFileSync(path.join(evidence, 'live-token-admin.png'), image.toPNG()));

  await win.webContents.executeJavaScript(`window.__live.setToken(${JSON.stringify(guest)})`);
  await waitFor(win.webContents, `Boolean(window.__live && window.__live.connected)`);
  const guestControl = await win.webContents.executeJavaScript(`(async () => {
    const before = window.__live.act.fans;
    try { await window.__live.toggle('fans'); return { rejected: false, before, after: window.__live.act.fans }; }
    catch (err) { return { rejected: true, before, after: window.__live.act.fans, error: err.message }; }
  })()`);

  await win.webContents.executeJavaScript(`localStorage.removeItem('gh_live_token'); window.__live.setToken('')`);
  await waitFor(win.webContents, `!document.getElementById('live-token-panel').classList.contains('hidden')`);
  await win.webContents.loadURL(base + '/');
  await waitFor(win.webContents, `Boolean(window.__demo && window.__demo.engine && !window.__demo.engine.isLive)`);
  const demo = await win.webContents.executeJavaScript(`({ isLive: Boolean(window.__demo.engine.isLive), tokenPanel: Boolean(document.getElementById('live-token-panel')), devices: document.querySelectorAll('.dev').length })`);
  await win.close();
  return { prompt, adminState, permissions, guestControl, demo, errors };
}

app.whenReady().then(async () => {
  try {
    const result = await run();
    console.log('P3_BROWSER_RESULT ' + JSON.stringify(result));
    app.exit(result.errors.length ? 1 : 0);
  } catch (err) {
    console.error(err.stack || err);
    app.exit(1);
  }
});
