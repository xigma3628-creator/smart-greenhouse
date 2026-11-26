// 将 GLB 内嵌为 base64，保证双击 file:// 打开也能加载三维场景
import { readFileSync, writeFileSync } from 'node:fs';

const glb = readFileSync(new URL('../assets/greenhouse.glb', import.meta.url));
const b64 = glb.toString('base64');
writeFileSync(new URL('../assets/glb_b64.js', import.meta.url), `window.__GLB_B64="${b64}";\n`);
console.log(`embedded glb ${(glb.length / 1048576).toFixed(1)} MB -> glb_b64.js ${(b64.length / 1048576).toFixed(1)} MB`);