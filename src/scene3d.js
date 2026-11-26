// 三维场景：GLB 温室 + 设备热区 + 点击联动
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';

// 设备热区（glTF 坐标 = Blender x, z, -y）
const MARKERS = [
  { id: 'vents',   name: '顶开窗',   icon: '窗', pos: [36, 7.6, -28],  kind: 'act' },
  { id: 'fans',    name: '负压风机', icon: '风', pos: [0.6, 3.6, -20], kind: 'act' },
  { id: 'pad',     name: '湿帘',     icon: '帘', pos: [72, 3.3, -28],  kind: 'act' },
  { id: 'shade',   name: '内遮阳',   icon: '遮', pos: [36, 5.9, -8],   kind: 'act' },
  { id: 'lights',  name: 'LED补光',  icon: '灯', pos: [35.8, 2.8, -22], kind: 'act' },
  { id: 'fert',    name: '水肥机',   icon: '肥', pos: [32, 1.4, -10],  kind: 'act' },
  { id: 'cabinet', name: '控制柜',   icon: '控', pos: [37.1, 2.1, -1.6], kind: 'mon' },
  { id: 'spore',   name: '孢子捕捉仪', icon: '孢', pos: [32, 1.8, -26], kind: 'mon' },
  { id: 'pest',    name: '虫情测报灯', icon: '虫', pos: [40, 1.8, -30], kind: 'mon' },
  { id: 'trap',    name: '杀虫灯',   icon: '杀', pos: [8, 2.7, -14],   kind: 'mon' },
  { id: 'weather', name: '气象站',   icon: '气', pos: [-6, 3.2, 6],    kind: 'mon' },
];

const COLORS = {
  on: '#3ddc97', off: '#5b7494', mon: '#4cc9f0', warn: '#ffb454',
};

function b64ToBuf(b64) {
  const bin = atob(b64);
  const len = bin.length;
  const buf = new Uint8Array(len);
  for (let i = 0; i < len; i++) buf[i] = bin.charCodeAt(i);
  return buf.buffer;
}

function makeIconTexture(label, color) {
  const c = document.createElement('canvas');
  c.width = c.height = 96;
  const ctx = c.getContext('2d');
  ctx.beginPath(); ctx.arc(48, 48, 30, 0, Math.PI * 2);
  ctx.fillStyle = 'rgba(10,20,34,.92)'; ctx.fill();
  ctx.lineWidth = 4; ctx.strokeStyle = color; ctx.stroke();
  ctx.beginPath(); ctx.arc(48, 48, 34, 0, Math.PI * 2);
  ctx.strokeStyle = color + '55'; ctx.lineWidth = 2; ctx.stroke();
  ctx.fillStyle = color;
  ctx.font = '600 34px "Microsoft YaHei",sans-serif';
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ctx.fillText(label, 48, 50);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

export class Scene3D {
  constructor(canvas, onPick) {
    this.canvas = canvas;
    this.onPick = onPick;
    this.markers = new Map();
    this.hovered = null;
    this.anim = { vents: [], fans: [], shade: null, lights: [], vAngle: 0, fanSpin: 0 };
    this.states = null;
    this.texCache = new Map();

    const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(devicePixelRatio || 1, 2));
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 0.85;
    this.renderer = renderer;

    const scene = new THREE.Scene();
    scene.fog = new THREE.Fog('#0c1728', 160, 420);
    this.scene = scene;

    const camera = new THREE.PerspectiveCamera(42, 1, 0.5, 900);
    camera.position.set(92, 40, 30);
    this.camera = camera;

    const controls = new OrbitControls(camera, canvas);
    controls.target.set(36, 3, -26);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.minDistance = 18;
    controls.maxDistance = 280;
    controls.maxPolarAngle = Math.PI * 0.48;
    controls.update();
    this.controls = controls;

    scene.add(new THREE.HemisphereLight('#cfe3ff', '#16212e', 0.55));
    const sun = new THREE.DirectionalLight('#fff3e0', 1.35);
    sun.position.set(90, 110, 60);
    scene.add(sun);
    const rim = new THREE.DirectionalLight('#4cc9f0', 0.35);
    rim.position.set(-80, 40, -90);
    scene.add(rim);

    this.raycaster = new THREE.Raycaster();
    this.pointer = new THREE.Vector2();
    canvas.addEventListener('pointerdown', (e) => this.pick(e));
    canvas.addEventListener('pointermove', (e) => this.hover(e));

    new ResizeObserver(() => this.resize()).observe(canvas.parentElement);
    this.resize();
    this.load();
    this.animate();
  }

  resize() {
    const el = this.canvas.parentElement;
    const w = el.clientWidth, h = this.canvas.clientHeight || 480;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  async load() {
    const loader = new GLTFLoader();
    let buf;
    if (window.__GLB_B64) {
      buf = b64ToBuf(window.__GLB_B64);
      window.__GLB_B64 = null;
    } else {
      const res = await fetch('assets/greenhouse.glb');
      buf = await res.arrayBuffer();
    }
    loader.parse(buf, '', (gltf) => {
      const root = gltf.scene;
      // 场地/地面压暗，薄膜调冷，突出温室主体
    root.traverse((o) => {
      if (!o.isMesh) return;
      o.frustumCulled = false;
      const mats = Array.isArray(o.material) ? o.material : [o.material];
      mats.forEach((m) => {
        if (!m) return;
        m.side = THREE.DoubleSide;
        const n = m.name || '';
        if (n.includes('场地') || n.includes('散水')) {
          m.color.set('#101d2c'); m.roughness = 1; m.metalness = 0;
        } else if (n.includes('室内地面')) {
          m.color.set('#151f26'); m.roughness = 1;
        } else if (n.includes('基础')) {
          m.color.set('#33404f'); m.roughness = 0.9;
        } else if (n.includes('薄膜') || n.includes('PO')) {
          m.color.set('#a8c4d6'); m.opacity = 0.16; m.roughness = 0.25;
        } else if (n.includes('内遮阳')) {
          m.transparent = true; m.opacity = 0.38; m.depthWrite = false;
        } else if (n.includes('遮阳网')) {
          m.opacity = 0.3;
        }
        if (m.transparent) m.depthWrite = false;
      });
    });
      this.scene.add(root);
      this.buildAnim(root);
      this.buildMarkers();
    });
  }

  // 按跨/按台拆分出来的对象挂到枢轴上，便于原地旋转/缩放
  pivot(mesh, x, y, z) {
    const parent = mesh.parent;
    const g = new THREE.Group();
    g.position.set(x, y, z);
    parent.add(g);
    parent.remove(mesh);
    mesh.position.set(-x, -y, -z);
    g.add(mesh);
    return g;
  }

  buildAnim(root) {
    const fanZ = { 1: 6, 2: 20, 3: 34, 4: 48 };
    root.traverse((o) => {
      if (!o.isMesh) return;
      const n = o.name || '';
      let m = n.match(/顶开窗(骨架|薄膜扇)-(\d+)/);
      if (m) {
        const k = +m[2] - 1;
        this.anim.vents.push(this.pivot(o, k * 8 + 4, 7.02, 0));
        return;
      }
      m = n.match(/风机叶轮-(\d+)/);
      if (m) {
        const fy = fanZ[+m[1]] ?? 6;
        this.anim.fans.push(this.pivot(o, -0.24, 1.7, -fy));
        return;
      }
      if (n.includes('内遮阳幕')) { this.anim.shade = o; return; }
      if (n.includes('LED补光灯')) {
        const glowMat = (mm) => {
          const c = mm.clone();
          c.emissive = new THREE.Color('#ffc06a');
          c.emissiveIntensity = 0;
          this.anim.lights.push(c);
          return c;
        };
        o.material = Array.isArray(o.material) ? o.material.map(glowMat) : glowMat(o.material);
      }
    });
    // 补光开启时的虚拟点光源（照亮棚内，演示用）
    this.anim.lampLights = [-6, -16, -26, -36, -46].map((z) => {
      const pl = new THREE.PointLight('#ffb066', 0, 16, 2);
      pl.position.set(35.8, 2.3, z);
      this.scene.add(pl);
      return pl;
    });
  }

  setStates(act) { this.states = act; }

  buildMarkers() {
    for (const mk of MARKERS) {
      const tex = makeIconTexture(mk.icon, COLORS[mk.kind] || COLORS.off);
      const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, depthTest: false, transparent: true }));
      sp.position.set(...mk.pos);
      sp.scale.set(3.8, 3.8, 1);
      sp.renderOrder = 10;
      sp.userData = { id: mk.id, name: mk.name, icon: mk.icon, kind: mk.kind, base: 3.8, tex };
      this.scene.add(sp);
      this.markers.set(mk.id, sp);
    }
  }

  textureFor(icon, color) {
    const key = icon + color;
    if (!this.texCache.has(key)) this.texCache.set(key, makeIconTexture(icon, color));
    return this.texCache.get(key);
  }

  setDeviceState(id, running, mode, warn) {
    const sp = this.markers.get(id);
    if (!sp) return;
    const kind = sp.userData.kind;
    const color = warn ? COLORS.warn : kind === 'mon' ? COLORS.mon : running ? COLORS.on : COLORS.off;
    if (sp.userData.color === color) return;
    sp.userData.color = color;
    sp.material.map = this.textureFor(sp.userData.icon, color);
    sp.material.needsUpdate = true;
  }

  pick(e) {
    const hit = this.raycast(e);
    if (hit) this.onPick(hit.userData.id);
  }

  hover(e) {
    const hit = this.raycast(e);
    this.canvas.style.cursor = hit ? 'pointer' : 'grab';
  }

  raycast(e) {
    const r = this.canvas.getBoundingClientRect();
    this.pointer.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    this.raycaster.setFromCamera(this.pointer, this.camera);
    const hits = this.raycaster.intersectObjects([...this.markers.values()], false);
    return hits.length ? hits[0].object : null;
  }

  animate() {
    requestAnimationFrame(() => this.animate());
    const now = performance.now() / 1000;
    const dt = Math.min(0.05, now - (this.lastT || now));
    this.lastT = now;
    this.tick(dt);
    this.controls.update();
    this.renderer.render(this.scene, this.camera);
  }

  tick(dt) {
    this.t = (this.t || 0) + dt;
    const t = this.t;
    for (const [id, sp] of this.markers) {
      const pulse = 1 + Math.sin(t * 2.2 + sp.position.x) * 0.06;
      const dist = this.camera.position.distanceTo(sp.position);
      const sf = Math.min(1, Math.max(0.32, dist / 58));
      sp.scale.set(sp.userData.base * pulse * sf, sp.userData.base * pulse * sf, 1);
    }

    const st = this.states;
    if (st) {
      // 开窗：0 = 打开（建模初始角），-0.72 rad ≈ 关闭
      const vTarget = st.vents ? 0 : -0.72;
      this.anim.vAngle += (vTarget - this.anim.vAngle) * Math.min(1, dt * 3.2);
      this.anim.vents.forEach((g) => { g.rotation.z = this.anim.vAngle; });
      // 风机叶轮
      if (st.fans) this.anim.fanSpin = Math.min(26, this.anim.fanSpin + dt * 40);
      else this.anim.fanSpin = Math.max(0, this.anim.fanSpin - dt * 26);
      this.anim.fans.forEach((g) => { g.rotation.x += this.anim.fanSpin * dt; });
      // 内遮阳展开/收拢（沿温室长度方向缩放）
      if (this.anim.shade) {
        const sTarget = st.shade ? 1 : 0.15;
        const s = this.anim.shade.scale.z + (sTarget - this.anim.shade.scale.z) * Math.min(1, dt * 2.2);
        this.anim.shade.scale.z = s;
      }
      // 补光灯发光
      const glow = this.anim.lights.length ? 2.8 : 0;
      this.anim.lights.forEach((mm) => {
        const gTarget = st.lights ? glow : 0;
        mm.emissiveIntensity += (gTarget - mm.emissiveIntensity) * Math.min(1, dt * 6);
      });
      this.anim.lampLights?.forEach((pl) => {
        const target = st.lights ? 26 : 0;
        pl.intensity += (target - pl.intensity) * Math.min(1, dt * 5);
      });
    }
  }
}