const { app, BrowserWindow, screen } = require('electron');
const { execFileSync, spawn, spawnSync } = require('child_process');
const fs = require('fs');
const path = require('path');

app.commandLine.appendSwitch('no-sandbox');
app.commandLine.appendSwitch('autoplay-policy', 'no-user-gesture-required');

const args = process.argv.slice(process.argv.includes('--') ? process.argv.indexOf('--') + 1 : 2);
const base = args[0];
const evidence = args[1];
const errors = [];
const requests = [];
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function waitFor(page, expression, timeout = 15000) {
  const start = Date.now();
  while (Date.now() - start < timeout) {
    if (await page.executeJavaScript(expression)) return;
    await sleep(50);
  }
  throw new Error('waitFor timeout: ' + expression);
}

function ffmpegProcesses() {
  const command = "Get-CimInstance Win32_Process -Filter \"Name LIKE 'ffmpeg%'\" | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress";
  const raw = execFileSync('powershell.exe', ['-NoProfile', '-Command', command], { encoding: 'utf8' });
  if (!raw.trim()) return [];
  const value = JSON.parse(raw);
  return Array.isArray(value) ? value : [value];
}

function cam1Process() {
  return ffmpegProcesses().find((item) => String(item.CommandLine || '').includes('testsrc2') && String(item.CommandLine || '').includes('rtsp://127.0.0.1:8554/cam1'));
}

function startCam1(ffmpeg) {
  const filter = "drawtext=font='Arial':text='CAM 01 %{localtime}':fontsize=42:fontcolor=white:x=24:y=70:box=1:boxcolor=black@0.82,drawtext=font='Arial':text='PTS %{pts\\:hms}':fontsize=42:fontcolor=white:x=24:y=116";
  const child = spawn(ffmpeg, [
    '-hide_banner', '-loglevel', 'warning', '-re', '-f', 'lavfi', '-i', 'testsrc2=size=960x540:rate=15',
    '-vf', filter, '-an', '-c:v', 'libx264', '-preset', 'ultrafast', '-tune', 'zerolatency',
    '-pix_fmt', 'yuv420p', '-g', '30', '-keyint_min', '30', '-sc_threshold', '0',
    '-f', 'rtsp', '-rtsp_transport', 'tcp', 'rtsp://127.0.0.1:8554/cam1',
  ], { detached: true, stdio: 'ignore', windowsHide: true });
  child.unref();
  return child;
}

async function videoTiming(page) {
  return page.executeJavaScript(`(async () => {
    const player = window.__video.players.get('cam1');
    const payload = await (await fetch('http://127.0.0.1:9997/v3/paths/list')).json();
    const item = payload.items.find((entry) => entry.name === 'cam1');
    return { mediaTime: player.lastFrameMediaTime ?? player.video.currentTime, readyTime: item.readyTime, state: player.state };
  })()`);
}

async function clickCard(page, selector) {
  const target = await page.executeJavaScript(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); const r = el.getBoundingClientRect(); const point = {x:r.x+r.width/2,y:r.y+r.height/2}; const hit = document.elementFromPoint(point.x, point.y); return { ...point, dpr: window.devicePixelRatio, hitId: hit?.closest('.video-tile')?.dataset.id || null, selector: ${JSON.stringify(selector)} }; })()`);
  console.log('P4_CLICK_TARGET ' + JSON.stringify(target));
  page.sendInputEvent({ type: 'mouseDown', x: target.x, y: target.y, button: 'left', clickCount: 1 });
  page.sendInputEvent({ type: 'mouseUp', x: target.x, y: target.y, button: 'left', clickCount: 1 });
  return target;
}

async function capture(win, filename) {
  await sleep(100);
  let bounds = win.getContentBounds();
  if (win.isMinimized() || bounds.width <= 0 || bounds.height <= 0 || bounds.x < -20000) {
    win.restore();
    win.show();
    win.focus();
    win.moveTop();
    await sleep(150);
    bounds = win.getContentBounds();
  }
  const image = await win.webContents.capturePage();
  const output = path.join(evidence, filename);
  fs.writeFileSync(output, image.toPNG());
  const size = image.getSize();
  const geometry = {
    bounds: { x: bounds.x, y: bounds.y, width: bounds.width, height: bounds.height },
    scale: size.width / bounds.width,
    width: size.width,
    height: size.height,
  };
  console.log('P4_CAPTURE_GEOMETRY ' + JSON.stringify({ display: screen.getDisplayMatching(bounds), geometry }));
  return geometry;
}
async function timingRegions(page, geometry) {
  return page.executeJavaScript(`(() => {
    const { scale } = ${JSON.stringify(geometry)};
    const video = document.querySelector('.video-tile[data-id="cam1"] video');
    const rect = video.getBoundingClientRect();
    const reference = document.getElementById('latency-reference').getBoundingClientRect();
    const clock = document.getElementById('reference-clock').getBoundingClientRect();
    const sourceScaleX = rect.width / video.videoWidth;
    const sourceScaleY = rect.height / video.videoHeight;
    const pixel = (box) => {
      const pad = 4 * scale;
      return {
        x: Math.max(0, box.left * scale - pad),
        y: Math.max(0, box.top * scale - pad),
        width: box.width * scale + pad * 2,
        height: box.height * scale + pad * 2,
      };
    };
    return {
      source: {
        x: Math.max(0, (rect.left + 14 * sourceScaleX) * scale - 4 * scale),
        y: Math.max(0, (rect.top + 60 * sourceScaleY) * scale - 4 * scale),
        width: 880 * sourceScaleX * scale + 8 * scale,
        height: 112 * sourceScaleY * scale + 8 * scale,
      },
      sourceTime: {
        x: Math.max(0, (rect.left + 416 * sourceScaleX) * scale - 4 * scale),
        y: Math.max(0, (rect.top + 64 * sourceScaleY) * scale - 4 * scale),
        width: 190 * sourceScaleX * scale + 8 * scale,
        height: 44 * sourceScaleY * scale + 8 * scale,
      },
      sourcePts: {
        x: Math.max(0, (rect.left + 120 * sourceScaleX) * scale - 4 * scale),
        y: Math.max(0, (rect.top + 110 * sourceScaleY) * scale - 4 * scale),
        width: 280 * sourceScaleX * scale + 8 * scale,
        height: 54 * sourceScaleY * scale + 8 * scale,
      },
      referenceClock: pixel(clock),
      reference: pixel(reference),
    };
  })()`);
}

async function run() {
  const work = screen.getPrimaryDisplay().workArea;
  const height = Math.max(720, Math.min(980, work.height - 40));
  const width = Math.max(1024, Math.min(1500, work.width - 40, Math.floor((height - 180) * 16 / 9) + 60));
  const win = new BrowserWindow({
    x: Math.round(work.x + (work.width - width) / 2),
    y: Math.round(work.y + (work.height - height) / 2),
    width,
    height,
    show: true,
    alwaysOnTop: true,
    backgroundColor: '#0b1220',
    webPreferences: { backgroundThrottling: false },
  });
  win.setAlwaysOnTop(true);
  win.webContents.setBackgroundThrottling(false);
  win.webContents.on('pageerror', (error) => errors.push(String(error)));
  win.webContents.session.webRequest.onBeforeRequest((details, callback) => {
    requests.push(details.url);
    callback({});
  });

  await win.loadURL(base + '/?video=1');
  await waitFor(win.webContents, `Boolean(window.__video && window.__video.players.size === 4)`);
  try {
    await waitFor(win.webContents, `window.__video.snapshots().length === 4 && window.__video.snapshots().every((item) => item.state === 'live')`, 35000);
  } catch (error) {
    const diagnostic = await win.webContents.executeJavaScript(`({ snapshots: window.__video.snapshots(), events: window.__video.events, videos: [...document.querySelectorAll('video')].map((v) => ({state:v.dataset.state, readyState:v.readyState, error:v.error && v.error.message})) })`);
    console.error('P4_PLAYBACK_DIAGNOSTIC ' + JSON.stringify(diagnostic));
    throw error;
  }
  const a1 = await win.webContents.executeJavaScript(`(() => ({
    cards: document.querySelectorAll('.video-tile').length,
    videos: [...document.querySelectorAll('.video-tile video')].map((video) => ({ width: video.videoWidth, height: video.videoHeight, readyState: video.readyState, paused: video.paused })),
    snapshots: window.__video.snapshots(),
    summary: document.getElementById('video-summary').textContent,
  }))()`);
  const captureStarted = Date.now();
  await capture(win, 'P4-四宫格.png');
  console.log('P4_CAPTURE_MS ' + (Date.now() - captureStarted));
  try {
    await waitFor(win.webContents, `window.__video.snapshots().every((item) => item.state === 'live')`, 10000);
  } catch (error) {
    const diagnostic = await win.webContents.executeJavaScript(`({ snapshots: window.__video.snapshots(), events: window.__video.events, videos: [...document.querySelectorAll('video')].map((v) => ({state:v.dataset.state, readyState:v.readyState, error:v.error && v.error.message, currentTime:v.currentTime, paused:v.paused})) })`);
    console.error('P4_POST_CAPTURE_DIAGNOSTIC ' + JSON.stringify(diagnostic));
    throw error;
  }

  await win.webContents.executeJavaScript(`(() => {
    const el = document.createElement('div');
    el.id = 'latency-reference';
    el.style.cssText = 'position:fixed;right:18px;bottom:18px;z-index:200;padding:8px 12px;background:rgba(0,0,0,.82);color:#fff;font:700 32px Arial;border:1px solid #4cc9f0;border-radius:6px';
    el.innerHTML = '<span>REF </span><span id="reference-clock"></span>';
    const tick = () => { const d = new Date(); const p = (n) => String(n).padStart(2,'0'); el.querySelector('#reference-clock').textContent = p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds()) + '.' + String(d.getMilliseconds()).padStart(3,'0'); };
    tick(); setInterval(tick, 40); document.body.appendChild(el);
  })()`);
  const latencyCaptures = [];
  try {
    for (let index = 1; index <= 3; index += 1) {
      await sleep(700);
      const beforeSample = await videoTiming(win.webContents);
      const before = Date.now();
      const filename = `P4-延迟-${index}.png`;
      const geometry = await capture(win, filename);
      const after = Date.now();
      const afterSample = await videoTiming(win.webContents);
      if (beforeSample.readyTime !== afterSample.readyTime || beforeSample.state !== 'live' || afterSample.state !== 'live') {
        throw new Error('cam1 timing sample crossed a reconnect: ' + JSON.stringify({ beforeSample, afterSample }));
      }
      const regions = await timingRegions(win.webContents, geometry);
      const image = path.join(evidence, filename);
      const referenceClockText = await win.webContents.executeJavaScript(`document.getElementById('reference-clock').textContent`);
      const metadata = JSON.stringify({ ...regions, readyTime: beforeSample.readyTime, referenceAt: after, referenceClockText });
      fs.writeFileSync(path.join(evidence, `P4-延迟-${index}.json`), metadata);
      const ocrRun = spawnSync('python', [path.join(__dirname, 'p4_latency_ocr.py'), image, metadata], { encoding: 'utf8' });
      if (ocrRun.status !== 0) throw new Error(`latency OCR failed: ${ocrRun.stdout || ''}${ocrRun.stderr || ''}`);
      const ocr = JSON.parse(ocrRun.stdout);
      if (!ocr.ok) throw new Error('latency OCR failed: ' + JSON.stringify(ocr));
      latencyCaptures.push({ index, before, after, captureDurationMs: after - before, beforeSample, afterSample, referenceAt: after, referenceClockText, ...ocr });
      console.log('P4_LATENCY ' + JSON.stringify(latencyCaptures[latencyCaptures.length - 1]));
    }
  } catch (error) {
    const diagnostic = await win.webContents.executeJavaScript(`({ snapshots: window.__video.snapshots(), events: window.__video.events })`);
    console.error('P4_TIMING_DIAGNOSTIC ' + JSON.stringify(diagnostic));
    throw error;
  }
  await win.webContents.executeJavaScript(`document.getElementById('latency-reference').remove()`);
  const latencyValues = latencyCaptures.map((item) => item.latencyMs).sort((a, b) => a - b);
  const medianLatencyMs = latencyValues[1];

  await clickCard(win.webContents, '.video-tile[data-id="cam1"] .video-expand');
  await waitFor(win.webContents, `document.querySelector('.video-tile[data-id="cam1"]').classList.contains('expanded')`);
  const expanded = await win.webContents.executeJavaScript(`({ id: window.__video.expandedId, backdrop: !document.querySelector('.video-backdrop').classList.contains('hidden') })`);
  await capture(win, 'P4-单机位放大.png');
  win.webContents.sendInputEvent({ type: 'keyDown', keyCode: 'Escape' });
  win.webContents.sendInputEvent({ type: 'keyUp', keyCode: 'Escape' });
  await waitFor(win.webContents, `window.__video.expandedId === null && !document.querySelector('.video-tile[data-id="cam1"]').classList.contains('expanded')`);
  const collapsed = await win.webContents.executeJavaScript(`({ id: window.__video.expandedId, backdropHidden: document.querySelector('.video-backdrop').classList.contains('hidden') })`);

  const source = cam1Process();
  if (!source) throw new Error('cam1 runOnDemand ffmpeg process not found');
  execFileSync('taskkill', ['/PID', String(source.ProcessId), '/F'], { stdio: 'ignore' });
  const outageStart = Date.now();
  const transitions = [];
  let previousState = null;
  while (Date.now() - outageStart < 3000) {
    const snapshot = await win.webContents.executeJavaScript(`window.__video.snapshots().find((item) => item.id === 'cam1')`);
    if (snapshot.state !== previousState) {
      transitions.push({ ms: Date.now() - outageStart, state: snapshot.state, message: snapshot.message, lastFrameAgeMs: snapshot.lastFrameAgeMs, mediaTime: snapshot.lastFrameMediaTime });
      previousState = snapshot.state;
      console.log('P4_OUTAGE_TRANSITION ' + JSON.stringify(transitions[transitions.length - 1]));
    }
    if (snapshot.state === 'offline' || snapshot.state === 'error') break;
    await sleep(100);
  }
  const placeholderMs = Date.now() - outageStart;
  if (placeholderMs > 3000 || !['offline', 'error'].includes(previousState)) {
    const diagnostic = await win.webContents.executeJavaScript(`({ snapshot: window.__video.snapshots().find((item) => item.id === 'cam1'), events: window.__video.events.slice(0, 20) })`);
    console.error('P4_OUTAGE_DIAGNOSTIC ' + JSON.stringify({ transitions, ...diagnostic }));
    throw new Error('cam1 placeholder did not appear within 3000ms');
  }
  const pidRecord = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'deploy', 'media.pid.json'), 'utf8'));
  const recoveryStart = Date.now();
  const replacement = startCam1(pidRecord.ffmpeg);
  try {
    await waitFor(win.webContents, `window.__video.snapshots().find((item) => item.id === 'cam1').state === 'live'`, 5000);
  } catch (error) {
    const diagnostic = await win.webContents.executeJavaScript(`({ snapshot: window.__video.snapshots().find((item) => item.id === 'cam1'), events: window.__video.events.filter((item) => item.stream === 'cam1'), paths: await (await fetch('http://127.0.0.1:9997/v3/paths/list')).json() })`);
    console.error('P4_RECOVERY_DIAGNOSTIC ' + JSON.stringify({ replacementPid: replacement.pid, ...diagnostic }));
    throw error;
  }
  const reconnectMs = Date.now() - recoveryStart;
  const a3 = await win.webContents.executeJavaScript(`({ snapshot: window.__video.snapshots().find((item) => item.id === 'cam1'), events: window.__video.events.slice(0, 12) })`);
  await capture(win, 'P4-断流恢复.png');

  requests.length = 0;
  await win.loadURL(base + '/');
  await waitFor(win.webContents, `Boolean(window.__demo && window.__demo.engine && !window.__demo.engine.isLive)`);
  await sleep(1200);
  const a5 = await win.webContents.executeJavaScript(`(() => ({
    videoWall: Boolean(window.__video),
    videoCards: document.querySelectorAll('.video-tile').length,
    videoElements: document.querySelectorAll('video').length,
    sectionHidden: document.getElementById('video-section').classList.contains('hidden'),
    demoEngine: Boolean(window.__demo.engine),
  }))()`);
  const videoRequests = requests.filter((url) => url.includes('/api/video/') || /:(8888|8889)\//.test(url));
  await capture(win, 'P4-演示模式回归.png');

  const result = {
    A1: { pass: a1.cards === 4 && a1.videos.length === 4 && a1.videos.every((video) => video.width > 0 && video.readyState >= 2 && !video.paused), ...a1 },
    A2: { pass: latencyCaptures.length === 3 && latencyValues.every((value) => Number.isFinite(value) && value >= 0) && medianLatencyMs < 3000, medianLatencyMs, captures: latencyCaptures, method: 'Three viewport screenshots show the burned-in CAM 01 wall-clock second/PTS and a live REF clock. Deterministic Arial glyph-template recognition reads the source wall-clock second; the browser-generated REF time is read directly from its DOM and the post-capture host timestamp is also retained. The conservative latency upper bound is the later REF time minus the source wall-clock second, so a median upper bound below 3000 ms proves A2.' },
    A3: { pass: placeholderMs <= 3000 && reconnectMs <= 5000, killedPid: source.ProcessId, replacementPid: replacement.pid, placeholderMs, reconnectMs, transitions, ...a3 },
    A4: { pass: expanded.id === 'cam1' && expanded.backdrop && collapsed.id === null && collapsed.backdropHidden, expanded, collapsed },
    A5: { pass: !a5.videoWall && a5.videoCards === 0 && a5.videoElements === 0 && a5.sectionHidden && videoRequests.length === 0, ...a5, videoRequests, requestCount: requests.length },
    errors,
  };
  result.pass = result.A1.pass && result.A2.pass && result.A3.pass && result.A4.pass && result.A5.pass && errors.length === 0;
  replacement.kill();
  win.close();
  return result;
}

app.whenReady().then(async () => {
  try {
    const result = await run();
    fs.writeFileSync(path.join(evidence, 'P4-browser-result.json'), JSON.stringify(result, null, 2));
    console.log('P4_BROWSER_RESULT ' + JSON.stringify(result));
    app.exit(result.pass ? 0 : 1);
  } catch (error) {
    console.error(error.stack || error);
    app.exit(1);
  }
});
