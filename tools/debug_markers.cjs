// 调试：读取 demo 页热区 sprites 的材质状态
const { app, BrowserWindow } = require('electron');
const path = require('node:path');

const RES = path.join(__dirname, '..', 'pack');

app.whenReady().then(async () => {
  const win = new BrowserWindow({ width: 1400, height: 900, show: true });
  await win.loadFile(path.join(RES, 'web', 'index.html'));
  await new Promise((r) => setTimeout(r, 6000));
  const data = await win.webContents.executeJavaScript(`(() => {
    const s = window.__demo && window.__demo.scene;
    if (!s) return { error: 'no scene' };
    return [...s.markers].map(([id, sp]) => ({
      id,
      color: sp.userData.color || null, time: null,
      kind: sp.userData.kind,
      hasMap: !!sp.material.map,
      img: sp.material.map && sp.material.map.image ? [sp.material.map.image.width, sp.material.map.image.height] : null,
      opacity: sp.material.opacity,
      visible: sp.visible,
    }));
  })()`);
  console.log(JSON.stringify(data, null, 1));
  app.exit(0);
});