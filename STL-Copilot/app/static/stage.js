// 3D-Darstellung: ein gemeinsamer Renderer für alle Kacheln, ein eigener für die große Ansicht.
import * as THREE from './vendor/three.module.js';
import { OrbitControls } from './vendor/OrbitControls.js';

THREE.Object3D.DEFAULT_UP.set(0, 0, 1);

export async function loadGeometry(url, signal) {
  const res = await fetch(url, { signal });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.status);
  const buf = await res.arrayBuffer();
  const len = new DataView(buf).getUint32(4, true);
  const meta = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 8, len)));
  const off = 8 + len;
  const geo = new THREE.BufferGeometry();
  const size = meta.max.map((v, i) => v - meta.min[i]);
  if (meta.fmt === 'u2') {
    // Ganzzahlen bleiben auf der Grafikkarte klein, die Skalierung steckt in der Matrix
    geo.setAttribute('position', new THREE.BufferAttribute(new Uint16Array(buf, off), 3, true));
    meta.scale = size.map(v => v || 1);
  } else {
    geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(buf, off), 3));
  }
  meta.size = size;
  return { geo, meta };
}

// Druckbahnen haben keine Flächen: die Helligkeit kommt aus ihrer Richtung, dazu ein feiner Wechsel je Schicht
function shadeLines(geo) {
  const a = geo.attributes.position.array, c = new Uint8Array(a.length);
  let z = null, odd = 0;
  for (let i = 0; i < a.length; i += 6) {
    const dx = a[i + 3] - a[i], dy = a[i + 4] - a[i + 1], l = Math.hypot(dx, dy) || 1;
    if (a[i + 5] !== z) { z = a[i + 5]; odd ^= 1; }
    const v = 255 * (0.3 + 0.62 * Math.abs(dy * 0.85 + dx * 0.53) / l + 0.08 * odd);
    c.fill(v, i, i + 6);
  }
  geo.setAttribute('color', new THREE.BufferAttribute(c, 3, true));
}

function buildObject({ geo, meta }, color) {
  if (meta.fmt === 'l4') shadeLines(geo);
  const inner = meta.fmt === 'l4'
    ? new THREE.LineSegments(geo, new THREE.LineBasicMaterial({ color, vertexColors: true }))
    : new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ color, flatShading: true, roughness: 0.62, metalness: 0.05, side: THREE.DoubleSide }));
  if (meta.scale) { inner.scale.set(...meta.scale); inner.position.set(...meta.min); }
  // Mittig auf der Bauplatte: XY zentriert, Unterkante auf Z = 0
  const group = new THREE.Group();
  const shift = new THREE.Group();
  shift.position.set(-(meta.min[0] + meta.max[0]) / 2, -(meta.min[1] + meta.max[1]) / 2, -meta.min[2]);
  shift.add(inner); group.add(shift);
  inner.frustumCulled = false;
  group.userData.inner = inner;
  return group;
}

function addLights(scene, camera) {
  scene.add(new THREE.HemisphereLight(0xffffff, 0x59616d, 1.5));
  const key = new THREE.DirectionalLight(0xffffff, 2.4); key.position.set(-0.7, 1.0, 1.2);
  camera.add(key, key.target); key.target.position.set(0, 0, -1);
  scene.add(camera);
}

function place(camera, size, az, el, aspect, fill = 1.12) {
  const r = Math.hypot(...size) / 2 || 1;
  const half = THREE.MathUtils.degToRad(camera.fov / 2);
  const d = r * fill / Math.sin(Math.min(half, Math.atan(Math.tan(half) * aspect)));
  const c = new THREE.Vector3(0, 0, size[2] / 2);
  camera.position.set(c.x + d * Math.cos(el) * Math.sin(az), c.y - d * Math.cos(el) * Math.cos(az), c.z + d * Math.sin(el));
  camera.near = d / 100; camera.far = d * 20; camera.aspect = aspect;
  camera.updateProjectionMatrix(); camera.lookAt(c);
  return c;
}

// ------------------------------------------------------------ Kacheln
let shared = null;
export function webglOk() {
  if (shared === null) {
    try {
      const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
      const scene = new THREE.Scene(), camera = new THREE.PerspectiveCamera(30, 1, 0.1, 1000);
      addLights(scene, camera);
      shared = { renderer, scene, camera };
    } catch { shared = false; }
  }
  return !!shared;
}

const queue = []; let active = 0;
function limited(job) {
  return new Promise((ok, fail) => { queue.push({ job, ok, fail }); pump(); });
}
function pump() {
  while (active < 4 && queue.length) {
    const { job, ok, fail } = queue.shift(); active++;
    job().then(ok, fail).finally(() => { active--; pump(); });
  }
}

const cards = new Set(); let raf = 0, lastTime = 0;
function tick(now) {
  raf = 0; const dt = Math.min(now - lastTime, 60); lastTime = now; let again = false;
  for (const c of cards) {
    if (!c.object || !c.visible) continue;
    if (c.spinning) { c.az += dt * 0.0007; c.dirty = true; again = true; }
    if (c.dirty) { c.draw(); c.dirty = false; }
  }
  if (again) raf = requestAnimationFrame(tick);
}
function wake() { if (!raf) { lastTime = performance.now(); raf = requestAnimationFrame(tick); } }

const seen = new IntersectionObserver(list => {
  for (const e of list) e.target._stage?.setVisible(e.isIntersecting);
}, { rootMargin: '150px' });
const sized = new ResizeObserver(list => { for (const e of list) { const s = e.target._stage; if (s) { s.dirty = true; wake(); } } });

export class CardStage {
  constructor(canvas, url, { color, spin, onReady, onError }) {
    Object.assign(this, { canvas, url, color, spin, onReady, onError, az: -0.6, el: 0.45, visible: false, moved: false });
    this.ctx = canvas.getContext('2d');
    this.abort = new AbortController();
    canvas._stage = this; cards.add(this); seen.observe(canvas); sized.observe(canvas);
    this.spinning = spin === 'immer';
    let from = null;
    canvas.addEventListener('pointerenter', e => { if (spin === 'zeigen' && e.pointerType === 'mouse') { this.spinning = true; wake(); } });
    canvas.addEventListener('pointerleave', () => { if (spin === 'zeigen') this.spinning = false; });
    canvas.addEventListener('pointerdown', e => { from = [e.clientX, e.clientY, this.az, this.el]; this.moved = false; });
    canvas.addEventListener('pointermove', e => {
      if (!from) return;
      const dx = e.clientX - from[0], dy = e.clientY - from[1];
      if (!this.moved && Math.hypot(dx, dy) < 6) return;
      if (!this.moved) { this.moved = true; canvas.setPointerCapture(e.pointerId); this.spinning = false; }
      this.az = from[2] - dx * 0.012; this.el = Math.max(-1.5, Math.min(1.5, from[3] + dy * 0.012));
      this.dirty = true; wake();
    });
    const end = () => { from = null; };
    canvas.addEventListener('pointerup', end); canvas.addEventListener('pointercancel', end);
    // Nach dem Drehen nicht auch noch öffnen
    canvas.addEventListener('click', e => { if (this.moved) { e.preventDefault(); e.stopPropagation(); this.moved = false; } });
  }
  setVisible(v) {
    this.visible = v;
    if (v && !this.started) { this.started = true; this.load(); }
    if (v) { this.dirty = true; wake(); }
  }
  async load() {
    try {
      const data = await limited(() => this.dead ? Promise.reject(new Error('weg')) : loadGeometry(this.url, this.abort.signal));
      if (this.dead) return data.geo.dispose();
      this.meta = data.meta; this.object = buildObject(data, this.color);
      this.dirty = true; wake(); this.onReady?.(data.meta);
    } catch (e) { if (!this.dead) this.onError?.(e.message); }
  }
  draw() {
    const dpr = Math.min(devicePixelRatio || 1, 2);
    const w = Math.round(this.canvas.clientWidth * dpr), h = Math.round(this.canvas.clientHeight * dpr);
    if (!w || !h) return;
    const { renderer, scene, camera } = shared;
    if (this.canvas.width !== w || this.canvas.height !== h) { this.canvas.width = w; this.canvas.height = h; }
    const size = renderer.getSize(new THREE.Vector2());
    if (size.x !== w || size.y !== h) renderer.setSize(w, h, false);
    place(camera, this.meta.size, this.az, this.el, w / h, 0.86);
    scene.add(this.object); renderer.render(scene, camera); scene.remove(this.object);
    this.ctx.clearRect(0, 0, w, h); this.ctx.drawImage(renderer.domElement, 0, 0);
  }
  dispose() {
    this.dead = true; this.abort.abort(); cards.delete(this); seen.unobserve(this.canvas); sized.unobserve(this.canvas);
    if (this.object) { this.object.userData.inner.geometry.dispose(); this.object.userData.inner.material.dispose(); }
  }
}
export function clearCards(root) { for (const c of [...cards]) if (!root || root.contains(c.canvas)) c.dispose(); }

// ------------------------------------------------------------ Große Ansicht
export class Viewer {
  constructor(host, { color, dark }) {
    this.host = host; this.color = color;
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    this.renderer.setPixelRatio(Math.min(devicePixelRatio || 1, 2));
    host.append(this.renderer.domElement);
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(35, 1, 0.1, 5000);
    addLights(this.scene, this.camera);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true; this.controls.dampingFactor = 0.12;
    this.dark = dark; this.gridOn = true;
    this.ro = new ResizeObserver(() => this.resize()); this.ro.observe(host);
    this.renderer.setAnimationLoop(() => { this.controls.update(); this.renderer.render(this.scene, this.camera); });
  }
  show(data, keepView = false) {
    if (this.object) { this.scene.remove(this.object); this.free(this.object); }
    this.meta = data.meta; this.object = buildObject(data, this.color); this.scene.add(this.object);
    this.setWire(this.wire);
    if (!keepView) { this.resize(); this.buildGrid(); this.reset(); }
  }
  buildGrid() {
    if (this.grid) { this.scene.remove(this.grid); this.grid.geometry.dispose(); this.grid.material.dispose(); }
    const [x, y] = this.meta.size;
    const cells = Math.max(10, Math.ceil(Math.max(x, y) * 1.4 / 10 / 2) * 2); // 10-mm-Raster
    const step = cells > 80 ? 100 : 10; const n = Math.ceil(cells * 10 / step / 2) * 2;
    this.grid = new THREE.GridHelper(n * step, n, this.dark ? 0x5c6876 : 0x8f9aa6, this.dark ? 0x333c47 : 0xc3cad1);
    this.grid.rotation.x = Math.PI / 2; this.grid.position.z = -0.02; this.grid.visible = this.gridOn; this.scene.add(this.grid);
  }
  reset(az = -0.6, el = 0.5) {
    this.controls.target.copy(place(this.camera, this.meta.size, az, el, this.camera.aspect, 1.2)); this.controls.update();
  }
  resize() {
    const w = this.host.clientWidth, h = this.host.clientHeight; if (!w || !h) return;
    this.renderer.setSize(w, h); this.camera.aspect = w / h; this.camera.updateProjectionMatrix();
  }
  setWire(on) { this.wire = on; const m = this.object?.userData.inner.material; if (m && 'wireframe' in m && this.meta.fmt !== 'l4') m.wireframe = !!on; }
  setGrid(on) { this.gridOn = on; if (this.grid) this.grid.visible = on; }
  setColor(c) { this.color = c; this.object?.userData.inner.material.color.set(c); }
  // G-Code: nur bis zu einer Schichthöhe zeichnen
  layers() {
    const a = this.object.userData.inner.geometry.attributes.position.array, out = [];
    let z = null;
    for (let i = 0; i < a.length; i += 6) if (z === null || a[i + 5] !== z) { z = a[i + 5]; out.push({ z, start: i / 3 }); }
    // Kurze Höhensprünge (Z-Hop) gehören zur Schicht davor
    const byZ = new Map(); out.forEach((l, i) => byZ.set(l.z.toFixed(2), { z: l.z, end: out[i + 1]?.start ?? a.length / 3 }));
    return [...byZ.values()].sort((p, q) => p.z - q.z);
  }
  setEnd(n) { this.object.userData.inner.geometry.setDrawRange(0, n); }
  free(o) { o.userData.inner.geometry.dispose(); o.userData.inner.material.dispose(); }
  dispose() {
    this.renderer.setAnimationLoop(null); this.ro.disconnect(); this.controls.dispose();
    if (this.object) this.free(this.object);
    this.renderer.dispose(); this.renderer.forceContextLoss(); this.renderer.domElement.remove();
  }
}
