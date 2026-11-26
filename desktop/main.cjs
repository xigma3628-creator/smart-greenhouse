// Electron 桌面壳（打包版）：演示窗口 + 一键启动真实链路（内嵌 broker + server.exe + edge.exe）
const { app, BrowserWindow, Menu, dialog, shell } = require('electron');
const path = require('node:path');
const fs = require('node:fs');
const net = require('node:net');
const { spawn } = require('node:child_process');

const isPackaged = app.isPackaged;
const RES = isPackaged ? process.resourcesPath : path.join(__dirname, '..', 'pack');
const WEB = path.join(RES, 'web');
const BIN = path.join(RES, 'bin');
const EDGE_EXE = path.join(BIN, 'edge.exe');
const MEDIA_EXE = path.join(RES, 'media', 'mediamtx.exe');

const BROKER_PORT = 18830;
const SERVER_PORT = 18880;
const ADMIN_TOKEN = 'gh-demo-admin';
const GUEST_TOKEN = 'gh-demo-guest';

let demoWin = null;
let liveWin = null;
let broker = null;
let brokerServer = null;
let procs = [];
let stackStarting = false;

function userDir() {
  return app.getPath('userData');
}
function userFile(name) {
  return path.join(userDir(), name);
}

function ensureUserFiles() {
  fs.mkdirSync(path.join(userDir(), 'data'), { recursive: true });
  fs.mkdirSync(path.join(userDir(), 'rules'), { recursive: true });
  const pairs = [
    ['server-config.yaml', path.join(RES, 'server', 'server-config.yaml')],
    ['edge-config.yaml', path.join(RES, 'edge', 'edge-config.yaml')],
    [path.join('rules', 'default_rules.json'), path.join(RES, 'edge', 'rules', 'default_rules.json')],
  ];
  for (const [dst, src] of pairs) {
    if (!fs.existsSync(userFile(dst)) && fs.existsSync(src)) fs.copyFileSync(src, userFile(dst));
  }
  const mt = path.join(RES, 'media', 'mediamtx.yml');
  if (fs.existsSync(mt) && !fs.existsSync(userFile('mediamtx.yml'))) {
    fs.copyFileSync(mt, userFile('mediamtx.yml'));
  }
}

function createDemoWindow() {
  if (demoWin && !demoWin.isDestroyed()) {
    demoWin.focus();
    return demoWin;
  }
  demoWin = new BrowserWindow({
    width: 1600, height: 950, minWidth: 960, minHeight: 680,
    backgroundColor: '#0b1220', autoHideMenuBar: true,
    title: '草莓大棚 · 智能温室（演示）',
    webPreferences: { contextIsolation: true, nodeIntegration: false },
  });
  demoWin.loadFile(path.join(WEB, 'index.html'));
  demoWin.on('closed', () => { demoWin = null; });
  return demoWin;
}

async function startBroker() {
  if (broker) return;
  const { Aedes } = await import('aedes');
  broker = Aedes.createBroker ? await Aedes.createBroker() : new Aedes();
  brokerServer = net.createServer(broker.handle);
  await new Promise((resolve, reject) => {
    brokerServer.once('error', reject);
    brokerServer.listen(BROKER_PORT, '127.0.0.1', resolve);
  });
}

function spawnTracked(name, cmd, args, env) {
  const p = spawn(cmd, args, {
    env: { ...process.env, ...env },
    cwd: userDir(),
    windowsHide: true,
    stdio: ['ignore', fs.openSync(userFile(`${name}.out.log`), 'a'), fs.openSync(userFile(`${name}.err.log`), 'a')],
  });
  p.on('exit', () => { procs = procs.filter((x) => x.pid !== p.pid); });
  procs.push(p);
  return p;
}

function killProc(pid) {
  return new Promise((resolve) => {
    const k = spawn('taskkill', ['/PID', String(pid), '/T', '/F'], { windowsHide: true });
    k.on('exit', resolve);
    k.on('error', resolve);
  });
}

async function waitHealth(timeoutMs = 25000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    try {
      const r = await fetch(`http://127.0.0.1:${SERVER_PORT}/api/health`, {
        headers: { Authorization: `Bearer ${ADMIN_TOKEN}` },
      });
      if (r.ok) {
        const j = await r.json();
        if (j.ok && j.mqtt === 'up') return j;
      }
    } catch (e) { /* retry */ }
    await new Promise((r) => setTimeout(r, 700));
  }
  return null;
}

async function startStack() {
  if (stackStarting) return null;
  stackStarting = true;
  try {
    ensureUserFiles();
    await startBroker();
    if (fs.existsSync(path.join(BIN, 'server.exe'))) {
      spawnTracked('server', path.join(BIN, 'server.exe'), [], {
        P2_PROJECT_ROOT: WEB,
        P2_CONFIG: userFile('server-config.yaml'),
        P2_DB_PATH: path.join(userDir(), 'data', 'server.db'),
        P2_RULES_PATH: path.join(userDir(), 'data', 'rules.json'),
        GH_SERVER_PORT: String(SERVER_PORT),
        ADMIN_TOKEN,
        GUEST_TOKEN,
      });
    }
    if (fs.existsSync(EDGE_EXE)) {
      spawnTracked('edge', EDGE_EXE, ['--config', userFile('edge-config.yaml')], {});
    }
    if (fs.existsSync(MEDIA_EXE)) {
      spawnTracked('media', MEDIA_EXE, [userFile('mediamtx.yml')], {});
    }
    const health = await waitHealth();
    return health;
  } finally {
    stackStarting = false;
  }
}

async function stopStack() {
  for (const p of [...procs]) await killProc(p.pid);
  procs = [];
  if (brokerServer) { brokerServer.close(); brokerServer = null; }
  if (broker) { try { await broker.close(); } catch (e) {} broker = null; }
  if (liveWin && !liveWin.isDestroyed()) liveWin.close();
  liveWin = null;
}

function openLiveWindow() {
  if (liveWin && !liveWin.isDestroyed()) { liveWin.focus(); return liveWin; }
  liveWin = new BrowserWindow({
    width: 1600, height: 950, minWidth: 960, minHeight: 680,
    backgroundColor: '#0b1220', autoHideMenuBar: true,
    title: '草莓大棚 · 智能温室（真实链路）',
    webPreferences: { contextIsolation: true, nodeIntegration: false },
  });
  liveWin.loadURL(`http://127.0.0.1:${SERVER_PORT}/?source=live&token=${encodeURIComponent(ADMIN_TOKEN)}`);
  liveWin.on('closed', () => { liveWin = null; });
  return liveWin;
}

async function startStackAndShow() {
  const health = await startStack();
  if (!health) {
    dialog.showMessageBox({
      type: 'error',
      title: '真实链路启动失败',
      message: '后端未在 25 秒内就绪，请查看数据目录日志。',
      detail: `数据目录：${userDir()}`,
    });
    return;
  }
  openLiveWindow();
}

function buildMenu() {
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    {
      label: '运行',
      submenu: [
        { label: '演示模式窗口', accelerator: 'CmdOrCtrl+1', click: () => createDemoWindow() },
        { label: '启动真实链路', accelerator: 'CmdOrCtrl+2', click: () => startStackAndShow() },
        { label: '停止真实链路', click: () => stopStack() },
        { type: 'separator' },
        { label: '打开数据目录', click: () => shell.openPath(userDir()) },
        { type: 'separator' },
        { label: '退出', role: 'quit' },
      ],
    },
    {
      label: '帮助',
      submenu: [
        {
          label: '关于 / 令牌说明',
          click: () => dialog.showMessageBox({
            type: 'info',
            title: '关于',
            message: '草莓大棚 · 智能温室 v1.0.0',
            detail: `演示管理员令牌：${ADMIN_TOKEN}\n访客令牌：${GUEST_TOKEN}\n\n真实链路端口：MQTT ${BROKER_PORT} / Web ${SERVER_PORT}\n数据与日志：${userDir()}`,
          }),
        },
      ],
    },
  ]));
}

async function runSmoke() {
  const out = process.env.GH_SMOKE_OUT || userDir();
  fs.mkdirSync(out, { recursive: true });
  const log = [];
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const shot = async (win, name) => {
    let lastErr = null;
    for (let i = 0; i < 3; i++) {
      try {
        if (!win.isVisible()) win.show();
        await wait(1200);
        const img = await win.webContents.capturePage();
        if (!img.isEmpty()) {
          fs.writeFileSync(path.join(out, name), img.toPNG());
          log.push(name);
          return;
        }
      } catch (e) { lastErr = e; }
      await wait(1500);
    }
    throw lastErr || new Error('empty capture: ' + name);
  };
  try {
    const demo = createDemoWindow();
    await wait(6000);
    await shot(demo, '安装包-demo.png');

    const health = await startStack();
    log.push('health=' + JSON.stringify(health));
    if (health) {
      const live = openLiveWindow();
      await Promise.race([
        new Promise((r) => live.webContents.once('did-finish-load', r)),
        wait(12000),
      ]);
      await wait(5000);
      await shot(live, '安装包-live.png');
    }
    await stopStack();
    fs.writeFileSync(path.join(out, 'smoke.json'), JSON.stringify({ ok: !!health, log }, null, 1));
    app.exit(health ? 0 : 2);
  } catch (e) {
    fs.writeFileSync(path.join(out, 'smoke.json'), JSON.stringify({ ok: false, error: String(e), log }, null, 1));
    app.exit(3);
  }
}

app.whenReady().then(() => {
  buildMenu();
  if (process.env.GH_SMOKE === '1') {
    runSmoke();
    return;
  }
  createDemoWindow();
});

app.on('window-all-closed', async () => {
  await stopStack();
  app.quit();
});