// The 3D sky. Everything here is driven by real inputs:
//   sun + moon: computed for the station's lat/lon and the current time
//   sky colour: Preetham scattering model, turbidity from humidity / haze / cloud
//   clouds:     cover from the station's solar sensor vs. clear-sky (daytime) or the
//               model (night); base height from the temperature/dew point spread (LCL)
//   wind:       windsock and cloud drift follow the station's 3-second rapid wind
//   rain/snow:  particle count from the measured rain rate; snow when <= 34 °F
//   lightning:  bolts on real strike events, placed at the reported distance
//   fog/haze:   Koschmieder extinction from visibility; fog when spread is tiny
// Units: 1 scene unit = 1 metre. North = -Z, East = +X.
import * as THREE from "three";
import { Sky } from "three/addons/objects/Sky.js";
import { sunPosition, moonPosition, now as clockNow } from "./common.js";

const DEG = Math.PI / 180;
const dirVec = (azDeg, elDeg, r = 1) => new THREE.Vector3(
  Math.sin(azDeg * DEG) * Math.cos(elDeg * DEG) * r,
  Math.sin(elDeg * DEG) * r,
  -Math.cos(azDeg * DEG) * Math.cos(elDeg * DEG) * r);

function rng(seed) { let s = seed >>> 0; return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296); }

function puffTexture() {
  const c = document.createElement("canvas");
  c.width = c.height = 128;
  const g = c.getContext("2d");
  const r = rng(7);
  for (let i = 0; i < 26; i++) {
    const x = 64 + (r() - 0.5) * 50, y = 64 + (r() - 0.5) * 36, rad = 18 + r() * 30;
    const grad = g.createRadialGradient(x, y, 0, x, y, rad);
    grad.addColorStop(0, "rgba(255,255,255,0.55)");
    grad.addColorStop(0.6, "rgba(255,255,255,0.2)");
    grad.addColorStop(1, "rgba(255,255,255,0)");
    g.fillStyle = grad;
    g.beginPath(); g.arc(x, y, rad, 0, Math.PI * 2); g.fill();
  }
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

function deckTexture() {
  const c = document.createElement("canvas");
  c.width = c.height = 256;
  const g = c.getContext("2d");
  const r = rng(11);
  g.fillStyle = "rgba(255,255,255,0.35)";
  g.fillRect(0, 0, 256, 256);
  for (let i = 0; i < 220; i++) {
    const x = r() * 256, y = r() * 256, rad = 10 + r() * 40;
    const grad = g.createRadialGradient(x, y, 0, x, y, rad);
    grad.addColorStop(0, `rgba(255,255,255,${0.25 + r() * 0.3})`);
    grad.addColorStop(1, "rgba(255,255,255,0)");
    g.fillStyle = grad;
    for (const dx of [-256, 0, 256]) for (const dy of [-256, 0, 256]) { g.beginPath(); g.arc(x + dx, y + dy, rad, 0, Math.PI * 2); g.fill(); }
  }
  const t = new THREE.CanvasTexture(c);
  t.wrapS = t.wrapT = THREE.RepeatWrapping;
  t.repeat.set(6, 6);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

function textSprite(text, color = "#ffffff") {
  const c = document.createElement("canvas");
  c.width = 128; c.height = 64;
  const g = c.getContext("2d");
  g.font = "700 40px Inter, system-ui, sans-serif";
  g.textAlign = "center"; g.textBaseline = "middle";
  g.shadowColor = "rgba(0,0,0,0.85)"; g.shadowBlur = 10;
  g.fillStyle = color;
  g.fillText(text, 64, 34);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, toneMapped: false, depthWrite: false, opacity: 0.9, fog: false }));
  s.scale.set(44, 22, 1);
  return s;
}

function moonTexture(phase) {
  const c = document.createElement("canvas");
  c.width = c.height = 128;
  const g = c.getContext("2d");
  const glow = g.createRadialGradient(64, 64, 20, 64, 64, 64);
  glow.addColorStop(0, "rgba(220,230,255,0.35)");
  glow.addColorStop(1, "rgba(220,230,255,0)");
  g.fillStyle = glow; g.fillRect(0, 0, 128, 128);
  // lit disc
  g.save();
  g.beginPath(); g.arc(64, 64, 26, 0, Math.PI * 2); g.clip();
  g.fillStyle = "#30343f"; g.fillRect(0, 0, 128, 128);
  // terminator: an ellipse whose width follows the phase
  const k = Math.cos(phase * 2 * Math.PI); // 1 new, -1 full
  const waxing = phase < 0.5;
  g.fillStyle = "#eef1f8";
  g.beginPath();
  g.arc(64, 64, 26, -Math.PI / 2, Math.PI / 2, !waxing);
  g.ellipse(64, 64, Math.abs(k) * 26, 26, 0, Math.PI / 2, -Math.PI / 2, (k > 0) === waxing);
  g.fill();
  g.restore();
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

export class WeatherScene {
  constructor(container, opts = {}) {
    this.container = container;
    this.lat = opts.lat ?? 32.9;
    this.lon = opts.lon ?? -96.8;
    this.facing = opts.facing ?? 180; // camera looks south so the sun's arc is in view
    this.state = { cloud: 0.3, cloudBaseM: 1200, windMs: 2, windDir: 180, gustMs: 3, rainRate: 0, snow: false,
                   visM: 16000, fog: false, storm: false, humidity: 50 };
    this.windNow = { ms: 2, dir: 180 };
    this.clock = new THREE.Clock();
    this.flashes = [];
    this.visible = true;

    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: "high-performance" });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.75));
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 0.5;
    container.prepend(renderer.domElement);
    this.renderer = renderer;

    const scene = new THREE.Scene();
    this.scene = scene;
    const camera = new THREE.PerspectiveCamera(62, 1, 0.1, 60000);
    camera.position.set(0, 1.7, 0);
    this.camera = camera;
    this.lookTarget = new THREE.Vector3();

    // sky
    const sky = new Sky();
    sky.scale.setScalar(450000);
    scene.add(sky);
    this.sky = sky;

    // lights
    this.sun = new THREE.DirectionalLight(0xffffff, 2.5);
    this.sun.position.set(0, 100, 0);
    scene.add(this.sun);
    this.hemi = new THREE.HemisphereLight(0xbcd4ff, 0x4a4030, 0.9);
    scene.add(this.hemi);
    this.moonLight = new THREE.DirectionalLight(0x9fb4ff, 0);
    scene.add(this.moonLight);
    this.boltLight = new THREE.PointLight(0xcfe0ff, 0, 0, 0);
    scene.add(this.boltLight);

    scene.fog = new THREE.FogExp2(0xbfd1e5, 0.00008);

    this._buildGround();
    this._buildTrees();
    this._buildMast();
    this._buildWindsock();
    this._buildCompass();
    this._buildStars();
    this._buildMoon();
    this._buildClouds();
    this._buildPrecip();

    this.flashEl = container.querySelector(".bolt-flash");
    const ro = new ResizeObserver(() => this.resize());
    ro.observe(container);
    this.resize();
    new IntersectionObserver((e) => { this.visible = e[0].isIntersecting; }).observe(container);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) this.clock.getDelta(); });
    this.updateAstronomy();
    setInterval(() => this.updateAstronomy(), 30000);
    renderer.setAnimationLoop(() => this.frame());
  }

  resize() {
    const w = this.container.clientWidth, h = this.container.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    // Wider view on portrait phones so the sky still fits.
    this.camera.fov = w / h < 1 ? 78 : 62;
    this.camera.updateProjectionMatrix();
  }

  // ---------- builders ----------
  _buildGround() {
    const geo = new THREE.PlaneGeometry(40000, 40000, 160, 160);
    geo.rotateX(-Math.PI / 2);
    const pos = geo.attributes.position;
    for (let i = 0; i < pos.count; i++) {
      const x = pos.getX(i), z = pos.getZ(i);
      const d = Math.hypot(x, z);
      const hills = (Math.sin(x * 0.0021) * Math.cos(z * 0.0017) * 18 + Math.sin(x * 0.0007 + 1) * Math.sin(z * 0.0009) * 40);
      const w = Math.min(1, Math.max(0, (d - 250) / 1500));
      pos.setY(i, hills * w - 0.02);
    }
    geo.computeVertexNormals();
    const month = new Date().getMonth();
    const summer = month >= 3 && month <= 9;
    this.groundDry = new THREE.Color(summer ? 0x5f7a3a : 0x8a7d52);
    this.groundWet = this.groundDry.clone().multiplyScalar(0.62);
    this.groundMat = new THREE.MeshStandardMaterial({ color: this.groundDry, roughness: 0.96, metalness: 0 });
    const ground = new THREE.Mesh(geo, this.groundMat);
    this.scene.add(ground);
  }

  _buildTrees() {
    const r = rng(3);
    const n = 900;
    const crown = new THREE.ConeGeometry(1, 2.2, 7);
    crown.translate(0, 1.6, 0);
    const mat = new THREE.MeshStandardMaterial({ color: 0x3d5a34, roughness: 1 });
    const mesh = new THREE.InstancedMesh(crown, mat, n);
    const m = new THREE.Matrix4(), q = new THREE.Quaternion(), s = new THREE.Vector3(), p = new THREE.Vector3();
    for (let i = 0; i < n; i++) {
      // tree lines along a few field edges + scattered clumps
      const ang = r() * Math.PI * 2;
      const dist = 120 + Math.pow(r(), 0.6) * 2600;
      const h = 5 + r() * 9;
      p.set(Math.sin(ang) * dist, 0, Math.cos(ang) * dist);
      s.set(h * 0.38, h * 0.55, h * 0.38);
      q.setFromAxisAngle(new THREE.Vector3(0, 1, 0), r() * 6);
      m.compose(p, q, s);
      mesh.setMatrixAt(i, m);
    }
    this.scene.add(mesh);
  }

  _buildMast() {
    // A Tempest on its pole, a few metres to the left.
    const g = new THREE.Group();
    const metal = new THREE.MeshStandardMaterial({ color: 0x9aa3ad, metalness: 0.6, roughness: 0.4 });
    const white = new THREE.MeshStandardMaterial({ color: 0xf4f6f8, roughness: 0.35 });
    const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.03, 0.03, 3, 10), metal);
    pole.position.y = 1.5;
    const body = new THREE.Mesh(new THREE.CylinderGeometry(0.09, 0.075, 0.32, 24), white);
    body.position.y = 3.12;
    const cap = new THREE.Mesh(new THREE.SphereGeometry(0.09, 24, 12, 0, Math.PI * 2, 0, Math.PI / 2), white);
    cap.position.y = 3.28;
    g.add(pole, body, cap);
    const p = dirVec(this.facing - 34, 0, 14);
    g.position.set(p.x, 0, p.z);
    this.scene.add(g);
  }

  _buildWindsock() {
    // FAA-style windsock: five stripes, fully extended at 15 kt.
    const g = new THREE.Group();
    const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.05, 0.06, 6, 10),
      new THREE.MeshStandardMaterial({ color: 0xdedede, roughness: 0.5 }));
    pole.position.y = 3;
    g.add(pole);
    const pivot = new THREE.Group();
    pivot.position.y = 5.9;
    g.add(pivot);
    const sock = new THREE.Group();
    pivot.add(sock);
    this.sockSegs = [];
    const len = 3.6, segs = 5;
    for (let i = 0; i < segs; i++) {
      const r0 = 0.45 - i * 0.05, r1 = 0.45 - (i + 1) * 0.05;
      const geo = new THREE.CylinderGeometry(r1, r0, len / segs, 20, 1, true);
      geo.rotateZ(-Math.PI / 2);
      geo.translate(len / segs / 2, 0, 0);
      const mat = new THREE.MeshStandardMaterial({ color: i % 2 ? 0xffffff : 0xff6a13, roughness: 0.7, side: THREE.DoubleSide });
      const seg = new THREE.Mesh(geo, mat);
      const holder = new THREE.Group();
      holder.add(seg);
      if (this.sockSegs.length) this.sockSegs[this.sockSegs.length - 1].add(holder);
      else sock.add(holder);
      holder.position.x = i ? len / segs : 0;
      this.sockSegs.push(holder);
    }
    this.sockPivot = pivot;
    const p = dirVec(this.facing + 22, 0, 16);
    g.position.set(p.x, 0, p.z);
    this.scene.add(g);
  }

  _buildCompass() {
    for (const [lbl, az] of [["N", 0], ["NE", 45], ["E", 90], ["SE", 135], ["S", 180], ["SW", 225], ["W", 270], ["NW", 315]]) {
      const s = textSprite(lbl);
      const p = dirVec(az, 0, 380);
      s.position.set(p.x, 14, p.z);
      if (lbl.length === 2) s.scale.multiplyScalar(0.75);
      this.scene.add(s);
    }
  }

  _buildStars() {
    const r = rng(99);
    const n = 2600;
    const pos = new Float32Array(n * 3);
    const col = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) {
      const az = r() * 360, el = Math.asin(r()) / DEG;
      const v = dirVec(az, el, 30000);
      pos.set([v.x, v.y, v.z], i * 3);
      const b = 0.5 + r() * 0.5;
      col.set([b, b, b * (0.9 + r() * 0.2)], i * 3);
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    geo.setAttribute("color", new THREE.BufferAttribute(col, 3));
    this.starMat = new THREE.PointsMaterial({ size: 1.6, sizeAttenuation: false, vertexColors: true, transparent: true, opacity: 0, toneMapped: false, depthWrite: false, fog: false });
    this.stars = new THREE.Points(geo, this.starMat);
    this.scene.add(this.stars);
  }

  _buildMoon() {
    this.moon = new THREE.Sprite(new THREE.SpriteMaterial({ transparent: true, toneMapped: false, depthWrite: false, fog: false }));
    this.moon.scale.set(1400, 1400, 1);
    this.scene.add(this.moon);
  }

  _buildClouds() {
    this.puffTex = puffTexture();
    this.cloudGroup = new THREE.Group();
    this.scene.add(this.cloudGroup);
    this.cloudMats = [];
    this.clouds = [];
    const r = rng(5);
    const MAX = 70;
    for (let i = 0; i < MAX; i++) {
      const cloud = new THREE.Group();
      const puffs = 8 + Math.floor(r() * 10);
      const w = 500 + r() * 900;
      for (let j = 0; j < puffs; j++) {
        const mat = new THREE.SpriteMaterial({ map: this.puffTex, transparent: true, depthWrite: false, toneMapped: false, fog: true, opacity: 0.9 });
        mat.rotation = r() * Math.PI * 2;
        this.cloudMats.push(mat);
        const s = new THREE.Sprite(mat);
        const sz = (0.35 + r() * 0.45) * w;
        s.scale.set(sz, sz * 0.72, 1);
        s.position.set((r() - 0.5) * w, (r() * 0.6) * w * 0.35 + (j / puffs) * w * 0.12, (r() - 0.5) * w * 0.6);
        s.userData.shade = 0.78 + r() * 0.22 - (s.position.y < w * 0.08 ? 0.12 : 0); // darker undersides
        cloud.add(s);
      }
      const ang = r() * Math.PI * 2, dist = 300 + Math.sqrt(r()) * 9000;
      cloud.position.set(Math.sin(ang) * dist, 0, Math.cos(ang) * dist);
      cloud.userData.order = r();
      cloud.userData.alt = r();
      this.cloudGroup.add(cloud);
      this.clouds.push(cloud);
    }
    // Overcast / stratus deck
    this.deckMat = new THREE.MeshBasicMaterial({ map: deckTexture(), transparent: true, opacity: 0, depthWrite: false, side: THREE.DoubleSide, toneMapped: false, fog: true });
    const deck = new THREE.Mesh(new THREE.PlaneGeometry(60000, 60000), this.deckMat);
    deck.rotation.x = Math.PI / 2;
    this.deck = deck;
    this.scene.add(deck);
    // High cirrus
    this.cirrus = [];
    for (let i = 0; i < 10; i++) {
      const mat = new THREE.SpriteMaterial({ map: this.puffTex, transparent: true, depthWrite: false, toneMapped: false, opacity: 0, fog: false });
      const s = new THREE.Sprite(mat);
      s.scale.set(6000 + r() * 5000, 600, 1);
      const ang = r() * Math.PI * 2, dist = 2000 + r() * 12000;
      s.position.set(Math.sin(ang) * dist, 8500 + r() * 2000, Math.cos(ang) * dist);
      this.cirrus.push(s);
      this.scene.add(s);
    }
  }

  _buildPrecip() {
    const N = 9000;
    this.rainN = N;
    const pos = new Float32Array(N * 2 * 3);
    this.rainSeeds = new Float32Array(N * 3);
    const r = rng(17);
    for (let i = 0; i < N; i++) this.rainSeeds.set([r() * 70 - 35, r() * 36, r() * 70 - 35], i * 3);
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    this.rainMat = new THREE.LineBasicMaterial({ color: 0xaec4dd, transparent: true, opacity: 0.55, toneMapped: false, depthWrite: false });
    this.rain = new THREE.LineSegments(geo, this.rainMat);
    this.rain.frustumCulled = false;
    this.scene.add(this.rain);

    const sp = new Float32Array(N * 3);
    const sgeo = new THREE.BufferGeometry();
    sgeo.setAttribute("position", new THREE.BufferAttribute(sp, 3));
    this.snowMat = new THREE.PointsMaterial({ color: 0xffffff, size: 0.09, transparent: true, opacity: 0.9, toneMapped: false, depthWrite: false });
    this.snow = new THREE.Points(sgeo, this.snowMat);
    this.snow.frustumCulled = false;
    this.scene.add(this.snow);
    this.precipT = 0;
  }

  // ---------- inputs ----------
  /** Called with merged station + model data. */
  update(s) {
    Object.assign(this.state, s);
    const st = this.state;
    // cloud base: LCL for low cloud; clamp to something believable.
    const base = Math.min(3500, Math.max(150, st.cloudBaseM || 1200));
    const cover = Math.max(0, Math.min(1, st.cloud ?? 0.3));
    let shown = 0;
    this.clouds.forEach((c) => {
      const on = c.userData.order < cover * 1.05;
      c.visible = on;
      if (on) shown++;
      c.position.y = base + c.userData.alt * Math.min(900, base * 0.6) + (st.storm ? 200 : 0);
      const tall = st.storm ? 2.2 : 1 + cover * 0.4;
      c.scale.set(1, tall, 1);
    });
    this.deck.position.y = base + 400;
    this.deckTarget = Math.max(0, (cover - 0.65) / 0.35) * 0.95;
    const highCover = st.cloudHigh != null ? st.cloudHigh / 100 : cover * 0.4;
    this.cirrus.forEach((c, i) => { c.material.opacity = i / this.cirrus.length < highCover ? 0.35 : 0; });
    // Precip
    this.rainCount = Math.round(Math.min(1, Math.sqrt(st.rainRate / 1.2)) * this.rainN);
    if (st.rainRate > 0 && this.rainCount < 400) this.rainCount = 400;
    this.isSnow = st.snow && st.rainRate > 0;
    // Wet ground
    this.wetTarget = st.rainRate > 0 ? 1 : (st.recentRain ? 0.6 : 0);
    // Fog / haze (Koschmieder: visibility = 3.912 / extinction)
    const vis = st.fog ? Math.min(st.visM || 800, 800) : (st.visM || 16000);
    this.fogTarget = 3.912 / Math.max(300, vis) * (st.fog ? 1 : 0.35);
    this.updateAstronomy();
  }

  setWind(ms, dir) {
    if (Number.isFinite(ms)) this.windNow.ms = ms;
    if (Number.isFinite(dir)) this.windNow.dir = dir;
  }

  strike(distanceSm) {
    const dist = Math.min(14000, Math.max(800, (distanceSm || 5) * 1609));
    // Tempest reports distance only, so the bearing is random within view.
    const az = this.facing + (Math.random() - 0.5) * 70;
    const target = dirVec(az, 0, dist);
    const top = (this.state.cloudBaseM || 1200) + 300;
    const pts = [];
    let p = new THREE.Vector3(target.x + (Math.random() - 0.5) * 300, top, target.z + (Math.random() - 0.5) * 300);
    const steps = 22;
    for (let i = 0; i <= steps; i++) {
      const t = i / steps;
      pts.push(p.clone());
      p = new THREE.Vector3(
        THREE.MathUtils.lerp(p.x, target.x, 1 / (steps - i + 1)) + (Math.random() - 0.5) * 90,
        top * (1 - t) - top / steps,
        THREE.MathUtils.lerp(p.z, target.z, 1 / (steps - i + 1)) + (Math.random() - 0.5) * 90);
    }
    pts[pts.length - 1].y = 0;
    const geo = new THREE.BufferGeometry().setFromPoints(pts);
    const mat = new THREE.LineBasicMaterial({ color: 0xf2f6ff, transparent: true, opacity: 1, toneMapped: false, fog: false });
    const line = new THREE.Line(geo, mat);
    this.scene.add(line);
    this.boltLight.position.set(target.x, top * 0.6, target.z);
    this.flashes.push({ line, t: 0, strength: Math.max(0.25, 1 - dist / 16000) });
  }

  updateAstronomy() {
    const now = clockNow();
    const sun = sunPosition(now, this.lat, this.lon);
    const moon = moonPosition(now, this.lat, this.lon);
    this.sunPos = sun;
    this.moonPos = moon;
    const st = this.state;
    const cover = Math.max(0, Math.min(1, st.cloud ?? 0.3));
    const u = this.sky.material.uniforms;
    const sunDir = dirVec(sun.azimuth, sun.elevation);
    u.sunPosition.value.copy(sunDir);
    // Haze: more turbidity with humidity and cloud; overcast flattens the sky.
    u.turbidity.value = 2 + (st.humidity || 50) / 100 * 4 + cover * 8 + (st.fog ? 8 : 0);
    u.rayleigh.value = THREE.MathUtils.lerp(1.6, 0.4, cover) * (sun.elevation < 6 ? 1.6 : 1);
    u.mieCoefficient.value = 0.004 + cover * 0.01;
    u.mieDirectionalG.value = 0.8 - cover * 0.25;

    const day = THREE.MathUtils.smoothstep(sun.elevation, -6, 8);
    const golden = 1 - THREE.MathUtils.smoothstep(sun.elevation, 0, 14);
    const storm = st.storm ? 1 : 0;
    const dim = 1 - cover * 0.55 - storm * 0.25;
    this.renderer.toneMappingExposure = THREE.MathUtils.lerp(0.18, 0.52, day) * (0.7 + 0.3 * dim);

    this.sun.position.copy(sunDir).multiplyScalar(1000);
    this.sun.intensity = Math.pow(Math.max(0, Math.sin(Math.max(0, sun.elevation) * DEG)), 0.6) * 7 * (1 - cover * 0.7);
    this.sun.color.setHSL(0.09, 0.9 * golden + 0.1, 0.55 + 0.4 * (1 - golden));
    this.hemi.intensity = 0.25 + 2.6 * day * (0.6 + 0.4 * dim);
    this.hemi.color.setRGB(0.62 + 0.2 * cover, 0.72 + 0.12 * cover, 0.92);

    const moonUp = moon.elevation > -2;
    this.moon.visible = moonUp;
    if (moonUp) {
      if (this._moonPhase === undefined || Math.abs(this._moonPhase - moon.phase) > 0.01) {
        this.moon.material.map?.dispose();
        this.moon.material.map = moonTexture(moon.phase);
        this.moon.material.needsUpdate = true;
        this._moonPhase = moon.phase;
      }
      const mp = dirVec(moon.azimuth, moon.elevation, 28000);
      this.moon.position.copy(mp);
      this.moon.material.opacity = (1 - day * 0.75) * (1 - cover * 0.85);
      this.moonLight.position.copy(mp);
      this.moonLight.intensity = (1 - day) * moon.illumination * 0.35 * (1 - cover * 0.7);
    } else {
      this.moonLight.intensity = 0;
    }
    this.starMat.opacity = (1 - THREE.MathUtils.smoothstep(sun.elevation, -14, -4)) * (1 - cover);

    // Cloud colour: lit by the sun when up, warm at golden hour, grey/blue at night,
    // and darker for storms and thick overcast.
    const c = new THREE.Color();
    const nightC = new THREE.Color(0.11, 0.12, 0.16).multiplyScalar(1 + moon.illumination * 0.6 * (moonUp ? 1 : 0));
    const dayC = new THREE.Color(1, 1, 1);
    const goldC = new THREE.Color(1.0, 0.72, 0.55);
    c.copy(nightC).lerp(dayC, day).lerp(goldC, golden * day * 0.75);
    c.multiplyScalar(1 - storm * 0.5 - Math.max(0, cover - 0.6) * 0.5);
    this.cloudBase = c;
    this.clouds.forEach((cl) => cl.children.forEach((s) => s.material.color.copy(c).multiplyScalar(s.userData.shade)));
    this.deckMat.color.copy(c).multiplyScalar(0.82);
    this.cirrus.forEach((s) => s.material.color.copy(c));

    // Fog colour tracks the horizon brightness.
    const fogDay = new THREE.Color(0.74, 0.8, 0.88).lerp(new THREE.Color(0.55, 0.57, 0.6), cover);
    const fogNight = new THREE.Color(0.03, 0.04, 0.07);
    this.scene.fog.color.copy(fogNight).lerp(fogDay, day).lerp(new THREE.Color(0.85, 0.6, 0.45), golden * day * 0.4);
    this.dayFactor = day;
  }

  // ---------- animation ----------
  frame() {
    const dt = Math.min(0.1, this.clock.getDelta());
    if (!this.visible || document.hidden) return;
    const t = this.clock.elapsedTime;
    const st = this.state;

    // Camera: gentle breathing pan around the facing direction.
    const look = dirVec(this.facing + Math.sin(t * 0.03) * 9, 9 + Math.sin(t * 0.021) * 2, 100);
    this.lookTarget.lerp(look, 0.05);
    this.camera.lookAt(this.lookTarget.x, this.lookTarget.y + 1.7, this.lookTarget.z);

    // Wind: smooth toward the latest 3-second sample; add a little turbulence.
    const w = this.windNow;
    this._wMs = THREE.MathUtils.lerp(this._wMs ?? w.ms, w.ms, dt * 0.8);
    let dd = ((w.dir - (this._wDir ?? w.dir) + 540) % 360) - 180;
    this._wDir = ((this._wDir ?? w.dir) + dd * dt * 0.8 + 360) % 360;
    const kt = this._wMs * 1.943844;
    const gustiness = Math.max(0, (st.gustMs || 0) - (st.windMs || 0));
    const flutter = Math.sin(t * 7.3) * 0.5 + Math.sin(t * 11.7) * 0.3;
    // Sock points downwind: (from-direction + 180). Rotation about Y from +X axis.
    const downAz = (this._wDir + 180) % 360;
    this.sockPivot.rotation.y = -(downAz - 90) * DEG + flutter * 0.03 * (1 + gustiness * 0.2);
    // 0 kt hangs straight down, 15 kt fully horizontal (FAA AC 150/5345-27).
    const lift = Math.min(1, kt / 15);
    const droop = (1 - lift) * 80 * DEG;
    this.sockSegs.forEach((seg, i) => {
      seg.rotation.z = -(i === 0 ? droop : droop * 0.12 * (1 - lift)) + flutter * 0.04 * (i + 1) * (0.3 + lift);
      seg.rotation.y = Math.sin(t * 5 + i) * 0.03 * (0.5 + gustiness * 0.15);
    });

    // Clouds drift downwind. Surface wind is scaled up (winds aloft are stronger)
    // and time-lapsed 25x so motion is perceptible.
    const drift = dirVec(downAz, 0, this._wMs * 1.6 * 25 * dt);
    for (const c of this.clouds) {
      if (!c.visible) continue;
      c.position.x += drift.x; c.position.z += drift.z;
      const d = Math.hypot(c.position.x, c.position.z);
      if (d > 9500) { c.position.x *= -0.95; c.position.z *= -0.95; }
    }
    if (this.deckMat.map) {
      this.deckMat.map.offset.x += drift.x / 10000;
      this.deckMat.map.offset.y -= drift.z / 10000;
    }
    this.deckMat.opacity = THREE.MathUtils.lerp(this.deckMat.opacity, this.deckTarget ?? 0, dt);

    // Ground wetness and fog
    this._wet = THREE.MathUtils.lerp(this._wet ?? 0, this.wetTarget ?? 0, dt * 0.2);
    this.groundMat.color.copy(this.groundDry).lerp(this.groundWet, this._wet);
    this.groundMat.roughness = 0.96 - this._wet * 0.5;
    this.scene.fog.density = THREE.MathUtils.lerp(this.scene.fog.density, this.fogTarget ?? 0.00008, dt * 0.5);

    this._precip(dt, t);
    this._flashes(dt);
    this.renderer.render(this.scene, this.camera);
  }

  _precip(dt) {
    const n = this.rainCount || 0;
    const windV = dirVec((this._wDir + 180) % 360, 0, this._wMs || 0);
    const cam = this.camera.position;
    this.precipT += dt;
    const T = this.precipT;
    const rp = this.rain.geometry.attributes.position.array;
    const sp = this.snow.geometry.attributes.position.array;
    const seeds = this.rainSeeds;
    const H = 36, B = 70;
    const wrap = (v) => ((v % B) + B) % B - B / 2;
    if (!this.isSnow) {
      const fall = 9; // m/s terminal velocity for ~2 mm drops
      const len = 0.5;
      for (let i = 0; i < n; i++) {
        const sx = seeds[i * 3], sy = seeds[i * 3 + 1], sz = seeds[i * 3 + 2];
        const y = H - ((sy + T * fall) % H);
        const x = cam.x + wrap(sx + windV.x * T);
        const z = cam.z + wrap(sz + windV.z * T);
        const o = i * 6;
        rp[o] = x; rp[o + 1] = y; rp[o + 2] = z;
        rp[o + 3] = x - windV.x * len / fall; rp[o + 4] = y - len; rp[o + 5] = z - windV.z * len / fall;
      }
      this.rain.geometry.setDrawRange(0, n * 2);
      this.snow.geometry.setDrawRange(0, 0);
      this.rainMat.color.setRGB(0.55 + this.dayFactor * 0.3, 0.62 + this.dayFactor * 0.3, 0.72 + this.dayFactor * 0.2);
    } else {
      const fall = 1.0;
      for (let i = 0; i < n; i++) {
        const sx = seeds[i * 3], sy = seeds[i * 3 + 1], sz = seeds[i * 3 + 2];
        const y = H - ((sy + T * fall) % H);
        sp[i * 3] = cam.x + wrap(sx + windV.x * T + Math.sin(T * 1.3 + i) * 0.4);
        sp[i * 3 + 1] = y;
        sp[i * 3 + 2] = cam.z + wrap(sz + windV.z * T + Math.cos(T * 1.1 + i) * 0.4);
      }
      this.snow.geometry.setDrawRange(0, n);
      this.rain.geometry.setDrawRange(0, 0);
    }
    this.rain.geometry.attributes.position.needsUpdate = true;
    this.snow.geometry.attributes.position.needsUpdate = true;
  }

  _flashes(dt) {
    let flash = 0;
    this.flashes = this.flashes.filter((f) => {
      f.t += dt;
      const life = 0.6;
      // return strokes: a few flickers in the first ~0.3 s
      const k = f.t < 0.08 ? 1 : f.t < 0.14 ? 0.3 : f.t < 0.22 ? 0.9 : f.t < 0.3 ? 0.2 : Math.max(0, 0.6 - f.t);
      f.line.material.opacity = k;
      flash = Math.max(flash, k * f.strength);
      if (f.t > life) { this.scene.remove(f.line); f.line.geometry.dispose(); f.line.material.dispose(); return false; }
      return true;
    });
    this.boltLight.intensity = flash * 3;
    if (this.flashEl) this.flashEl.style.opacity = (flash * 0.35).toFixed(3);
  }
}

/** Kasten & Czeplak inverted: cloud fraction from measured vs. clear-sky GHI. */
export function cloudFromSolar(solarWm2, sunElevationDeg) {
  if (!Number.isFinite(solarWm2) || sunElevationDeg < 12) return null;
  const cz = Math.sin(sunElevationDeg * DEG);
  const clear = 1098 * cz * Math.exp(-0.057 / cz); // Haurwitz clear-sky model
  const ratio = Math.min(1, Math.max(0, solarWm2 / clear));
  const n = Math.pow(Math.max(0, (1 - ratio) / 0.75), 1 / 3.4);
  return Math.min(1, n);
}
