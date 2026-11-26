const { spawn, spawnSync } = require('child_process');
const fs = require('fs');
const http = require('http');
const path = require('path');

const args = process.argv.slice(2);
const base = (args[0] || 'http://127.0.0.1:8080').replace(/\/$/, '');
const evidence = path.resolve(args[1] || '阶段包/证据-P5');
const siteDir = path.resolve(args[2] || '.');
const chrome = process.env.CHROME_PATH || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const port = Number(process.env.P5_CDP_PORT || 0) || 9333;
const profile = path.join(process.env.TEMP || '.', 'p5-chrome-' + Date.now());
const result = { base, chrome, widths: {}, videoWidths: {}, errors: [] };
const LAYOUT_EXPR = `(() => {
  const doc = document.documentElement;
  const body = document.body;
  const nodes = [...document.querySelectorAll('button, a[href], [role="button"]')];
  const targets = nodes.filter((el) => {
    const style = getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
  }).map((el) => {
    const rect = el.getBoundingClientRect();
    return { tag: el.tagName, id: el.id, cls: el.className, text: (el.textContent || '').trim().slice(0, 20), w: Math.round(rect.width), h: Math.round(rect.height) };
  });
  return {
    viewport: { width: innerWidth, height: innerHeight, dpr: devicePixelRatio },
    scrollWidth: Math.max(doc.scrollWidth, body.scrollWidth),
    clientWidth: doc.clientWidth,
    overflow: Math.max(doc.scrollWidth, body.scrollWidth) - doc.clientWidth,
    targets,
    small: targets.filter((item) => item.w < 40 || item.h < 40),
    tabs: targets.filter((item) => String(item.cls).includes('tab')).length,
    switches: targets.filter((item) => String(item.cls).includes('sw')).length,
  };
})()`;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
fs.mkdirSync(evidence, { recursive: true });

function httpJson(url, timeout = 1500) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, (res) => {
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (chunk) => { body += chunk; });
      res.on('end', () => {
        try { resolve(JSON.parse(body)); } catch (error) { reject(error); }
      });
    });
    req.on('error', reject);
    req.setTimeout(timeout, () => req.destroy(new Error('timeout')));
  });
}

async function waitFor(fn, timeout, label, interval = 200) {
  const end = Date.now() + timeout;
  let last;
  while (Date.now() < end) {
    try {
      last = await fn();
      if (last) return last;
    } catch (error) {
      last = error;
    }
    await sleep(interval);
  }
  throw new Error('timeout waiting for ' + label + ': ' + String(last));
}

class CDP {
  constructor(url) {
    this.nextId = 0;
    this.pending = new Map();
    this.ws = new WebSocket(url);
    this.ready = new Promise((resolve, reject) => {
      this.ws.onopen = resolve;
      this.ws.onerror = reject;
    });
    this.ws.onmessage = (event) => {
      const message = JSON.parse(event.data);
      if (message.id && this.pending.has(message.id)) {
        const { resolve, reject } = this.pending.get(message.id);
        this.pending.delete(message.id);
        if (message.error) reject(new Error(message.error.message + ' ' + (message.error.data || '')));
        else resolve(message.result);
      } else if (message.method === 'Runtime.exceptionThrown') {
        result.errors.push({ type: 'exception', text: message.params?.exceptionDetails?.text || '' });
      } else if (message.method === 'Log.entryAdded') {
        const entry = message.params?.entry || {};
        if (entry.level === 'error') result.errors.push({ type: 'log', text: entry.text || '' });
      }
    };
  }

  send(method, params = {}) {
    return this.ready.then(() => new Promise((resolve, reject) => {
      const id = ++this.nextId;
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    }));
  }

  close() {
    try { this.ws.close(); } catch (_) {}
  }
}

async function main() {
  const child = spawn(chrome, [
    '--headless=new',
    '--remote-debugging-port=' + port,
    '--user-data-dir=' + profile,
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-gpu',
    '--disable-background-networking',
    '--disable-component-update',
    '--disable-sync',
    '--disable-extensions',
    '--metrics-recording-only',
    '--mute-audio',
    '--window-size=1280,900',
    'about:blank',
  ], { stdio: 'ignore', windowsHide: true });
  let cdp = null;
  try {
    const version = await waitFor(() => httpJson('http://127.0.0.1:' + port + '/json/version'), 20000, 'chrome devtools');
    const pages = await httpJson('http://127.0.0.1:' + port + '/json/list');
    const page = pages.find((item) => item.type === 'page');
    if (!page) throw new Error('no page target');
    cdp = new CDP(page.webSocketDebuggerUrl);
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');
    await cdp.send('Network.enable');
    await cdp.send('Log.enable');
    await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
      source: `window.__pwaTest = { bip: false };
        addEventListener('beforeinstallprompt', (event) => {
          window.__pwaTest.bip = true;
          window.__pwaTest.bipEvent = event;
          window.__pwaTest.bipHint = event.platforms || [];
        });`,
    });

    const evaluate = async (expression) => {
      const response = await cdp.send('Runtime.evaluate', {
        expression, awaitPromise: true, returnByValue: true, userGesture: true,
      });
      if (response.exceptionDetails) throw new Error(response.exceptionDetails.text + ' ' + (response.exceptionDetails.exception?.description || ''));
      return response.result?.value;
    };
    const waitLoad = async () => {
      await waitFor(() => evaluate('document.readyState === "complete"'), 20000, 'document ready');
      await sleep(400);
    };
    const navigate = async (url) => {
      await cdp.send('Page.navigate', { url });
      await waitLoad();
    };
    const capture = async (name) => {
      await sleep(250);
      const shot = await cdp.send('Page.captureScreenshot', { format: 'png', fromSurface: true });
      fs.writeFileSync(path.join(evidence, name), Buffer.from(shot.data, 'base64'));
    };
    const cacheState = () => evaluate(`(async () => {
      const names = await caches.keys();
      const out = {};
      for (const name of names) {
        out[name] = (await (await caches.open(name)).keys()).map((request) => request.url);
      }
      return out;
    })()`);
    const waitController = () => waitFor(
      () => evaluate(`navigator.serviceWorker.ready.then((reg) => {
        return navigator.serviceWorker.controller ? { scope: reg.scope, script: navigator.serviceWorker.controller.scriptURL } : null;
      })`),
      20000, 'service worker controller');

    await navigate(base + '/?pwa-test=1');
    const sw = await waitController();
    result.sw = sw;

    // A1 installability
    const [manifest, installability, appId] = await Promise.all([
      cdp.send('Page.getAppManifest'),
      cdp.send('Page.getInstallabilityErrors').catch((error) => ({ installabilityErrors: [{ errorId: 'cdp', errorArguments: [{ message: String(error) }] }] })),
      cdp.send('Page.getAppId').catch(() => null),
    ]);
    let parsedManifest = null;
    try { parsedManifest = JSON.parse(manifest.data || '{}'); } catch (_) {}
    const browserRuntime = await evaluate(`({
      online: navigator.onLine,
      standalone: matchMedia('(display-mode: standalone)').matches,
      bip: Boolean(window.__pwaTest && window.__pwaTest.bip),
      bipHint: window.__pwaTest ? window.__pwaTest.bipHint : [],
      manifestHref: document.querySelector('link[rel="manifest"]')?.href || '',
      theme: document.querySelector('meta[name="theme-color"]')?.content || '',
    })`);
    let installPrompt = null;
    try {
      installPrompt = await evaluate(`(async () => {
        const event = window.__pwaTest && window.__pwaTest.bipEvent;
        if (!event) return { skipped: 'beforeinstallprompt did not fire' };
        try {
          const outcome = await Promise.race([
            (async () => {
              await event.prompt();
              const choice = await event.userChoice;
              return { outcome: choice.outcome };
            })(),
            new Promise((resolve) => setTimeout(() => resolve({ outcome: 'timeout' }), 4000)),
          ]);
          return outcome;
        } catch (error) {
          return { error: String(error) };
        }
      })()`);
    } catch (error) {
      installPrompt = { error: String(error) };
    }
    result.A1 = {
      manifestUrl: manifest.url,
      manifestErrors: manifest.errors || [],
      manifest: parsedManifest ? {
        name: parsedManifest.name,
        short_name: parsedManifest.short_name,
        start_url: parsedManifest.start_url,
        display: parsedManifest.display,
        theme_color: parsedManifest.theme_color,
        icons: (parsedManifest.icons || []).map((icon) => ({ src: icon.src, sizes: icon.sizes, type: icon.type, purpose: icon.purpose })),
      } : null,
      installabilityErrors: installability.installabilityErrors || [],
      appId,
      installPrompt,
      runtime: browserRuntime,
      sw,
    };
    await capture('P5-可安装.png');

    // A2 offline shell
    await cdp.send('Network.emulateNetworkConditions', { offline: true, latency: 0, downloadThroughput: 0, uploadThroughput: 0 });
    await navigate(base + '/?pwa-test=1&offline=1');
    const offline = await evaluate(`(async () => {
      const badge = document.getElementById('pwa-offline-badge');
      const cached = await caches.keys();
      const urls = [];
      for (const name of cached) for (const request of await (await caches.open(name)).keys()) urls.push(request.url);
      return {
        online: navigator.onLine,
        badgeVisible: Boolean(badge) && getComputedStyle(badge).display !== 'none',
        badgeText: badge ? badge.textContent : '',
        scene: Boolean(document.getElementById('scene3d')) && document.getElementById('scene3d').width > 0,
        kpi: document.getElementById('k-temp')?.textContent || '',
        caches: cached,
        cachedHasApi: urls.some((url) => url.includes('/api/')),
        apiInCache: Boolean(await caches.match('/api/overview')),
        apiFetchFails: await fetch('/api/overview').then(() => false).catch(() => true),
        controller: Boolean(navigator.serviceWorker.controller),
      };
    })()`);
    result.A2 = offline;
    await capture('P5-离线.png');
    await navigate(base + '/?source=live&pwa-test=1&offline=1');
    result.A2_live = await evaluate(`({
      online: navigator.onLine,
      badgeVisible: getComputedStyle(document.getElementById('pwa-offline-badge')).display !== 'none',
      shell: Boolean(document.getElementById('scene3d')) && document.getElementById('scene3d').width > 0,
      status: document.querySelector('.conn')?.textContent.trim() || '',
    })`);
    await capture('P5-离线-live.png');
    await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
    await navigate(base + '/?pwa-test=1&online=1');
    await waitController();

    // A3 update prompt
    const swPath = path.join(siteDir, 'sw.js');
    const before = fs.readFileSync(swPath, 'utf8');
    if (!before.includes("'p5-v1'")) throw new Error('sw.js version token p5-v1 missing');
    fs.writeFileSync(swPath, before.replace("'p5-v1'", "'p5-v2'"));
    await evaluate(`navigator.serviceWorker.getRegistration().then((reg) => reg.update()).then(() => true).catch((error) => String(error))`);
    const toast = await waitFor(() => evaluate(`(() => {
      const el = document.getElementById('pwa-update-toast');
      const ready = Boolean(window.__pwa && window.__pwa.updateReady);
      return el && getComputedStyle(el).display !== 'none' ? { visible: true, ready, text: el.textContent.trim() } : null;
    })()`), 20000, 'update toast');
    result.A3 = { toast, before: await cacheState() };
    await capture('P5-更新提示.png');
    const rect = await evaluate(`(() => { const r = document.getElementById('pwa-update-btn').getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height }; })()`);
    await evaluate('window.__beforeReload = true');
    await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: rect.x, y: rect.y, button: 'left', clickCount: 1 });
    await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: rect.x, y: rect.y, button: 'left', clickCount: 1 });
    await waitFor(() => evaluate('typeof window.__beforeReload === "undefined" && document.readyState === "complete"'), 20000, 'reload after update');
    await waitFor(async () => {
      const names = await evaluate('caches.keys()');
      return names.includes('gh-shell-p5-v2');
    }, 20000, 'new cache version');
    await waitController();
    await sleep(300);
    result.A3.after = await cacheState();
    result.A3.reloaded = await evaluate(`(async () => ({
      toastVisible: getComputedStyle(document.getElementById('pwa-update-toast')).display !== 'none',
      controller: navigator.serviceWorker.controller ? navigator.serviceWorker.controller.scriptURL : '',
      cacheNames: await caches.keys(),
    }))()`);

    // A4 widths and touch targets
    for (const [width, height] of [[390, 844], [360, 800], [768, 1024]]) {
      await cdp.send('Emulation.setDeviceMetricsOverride', {
        width, height, deviceScaleFactor: 1, mobile: width < 700, screenWidth: width, screenHeight: height,
      });
      await navigate(base + '/?pwa-test=1&w=' + width);
      const layout = await evaluate(LAYOUT_EXPR);
      result.widths[width + 'x' + height] = layout;
      await capture('P5-' + width + 'x' + height + '.png');
    }

    // A4b video wall at the same widths
    for (const [width, height] of [[390, 844], [360, 800], [768, 1024]]) {
      await cdp.send('Emulation.setDeviceMetricsOverride', {
        width, height, deviceScaleFactor: 1, mobile: width < 700, screenWidth: width, screenHeight: height,
      });
      await navigate(base + '/?video=1&pwa-test=1&w=' + width);
      await waitFor(() => evaluate(`document.querySelectorAll('.video-tile').length === 4`), 15000, 'video tiles');
      await sleep(800);
      const layout = await evaluate(LAYOUT_EXPR);
      layout.videoTiles = await evaluate(`document.querySelectorAll('.video-tile').length`);
      result.videoWidths[width + 'x' + height] = layout;
      await capture('P5-video-' + width + 'x' + height + '.png');
    }

    console.log('P5_BROWSER_RESULT ' + JSON.stringify(result));
    fs.writeFileSync(path.join(evidence, 'P5-browser-result.json'), JSON.stringify(result, null, 2));
    return 0;
  } finally {
    if (cdp) cdp.close();
    if (child && child.pid) {
      if (process.platform === 'win32') {
        spawnSync('taskkill', ['/F', '/T', '/PID', String(child.pid)], { stdio: 'ignore' });
      } else {
        try { process.kill(-child.pid, 'SIGKILL'); } catch (_) {}
      }
    }
    await sleep(300);
    try { fs.rmSync(profile, { recursive: true, force: true }); } catch (_) {}
  }
}

main().then((code) => process.exit(code)).catch((error) => {
  console.error('P5_BROWSER_ERROR ' + (error && error.stack ? error.stack : String(error)));
  process.exit(1);
});