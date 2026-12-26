/* Вторая маска студии: объёмное лицо из светящихся частиц (WebGL, без библиотек).

   Форма лица посчитана формулами: овал головы, лоб, нос, скулы, губы, подбородок. Свет стоит слева, поэтому при повороте
   головы за курсором тени на лице честно меняются. Эмоции, цвет роли, речь и моргание берутся из Face.live (face.js),
   так что обе маски ведут себя одинаково.

     Face3D.supported()   Face3D.mount(el, {points, stars})   →  {canvas, burst(), destroy()} или null */
(function () {
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const mix = (a, b, k) => a + (b - a) * k;
  const g2 = (x, y, cx, cy, sx, sy) => Math.exp(-(((x - cx) / sx) ** 2) - (((y - cy) / sy) ** 2));

  /* ---------- форма ---------- */
  // плавная кривая по точкам [y, значение], y по убыванию
  function curve(pts) {
    return (y) => {
      if (y >= pts[0][0]) return pts[0][1];
      for (let i = 1; i < pts.length; i++) {
        if (y >= pts[i][0]) { const t = (pts[i - 1][0] - y) / (pts[i - 1][0] - pts[i][0]); return mix(pts[i - 1][1], pts[i][1], t * t * (3 - 2 * t)); }
      }
      return pts[pts.length - 1][1];
    };
  }
  const width = curve([[1.25, 0.62], [0.95, 0.8], [0.55, 0.89], [0.15, 0.9], [-0.25, 0.85], [-0.6, 0.75], [-0.88, 0.6], [-1.08, 0.44], [-1.2, 0.3], [-1.28, 0.16]]);
  const depth = curve([[1.25, 0.5], [0.95, 0.72], [0.6, 0.84], [0.42, 0.87], [0.25, 0.8], [-0.1, 0.8], [-0.45, 0.83], [-0.8, 0.79], [-1.02, 0.84], [-1.28, 0.5]]);
  function surface(u, y) {
    const w = width(y), x = w * Math.sin(u), c = Math.cos(u);
    let z = depth(y) * Math.sign(c) * Math.pow(Math.abs(c), 0.85);
    if (c > 0) {
      const a = Math.abs(x);
      let f = 0;
      const n = clamp((0.36 - y) / 0.5, 0, 1);                                       // нос: спинка от переносицы к кончику
      if (y > -0.3) f += mix(0.04, 0.3, n * n * 0.5 + n * 0.5) * Math.exp(-((x / mix(0.07, 0.105, n)) ** 2)) * (y < -0.14 ? Math.max(0, 1 - ((-0.14 - y) / 0.13) ** 2) : 1) * (y > 0.36 ? Math.exp(-(((y - 0.36) / 0.1) ** 2)) : 1);
      f += 0.13 * g2(a, y, 0.15, -0.17, 0.065, 0.065);                               // крылья носа
      f -= 0.15 * g2(a, y, 0.35, 0.24, 0.18, 0.11);                                  // глазницы
      f += 0.05 * g2(a, y, 0.36, 0.23, 0.11, 0.05);
      f += 0.07 * g2(a, y, 0.34, 0.45, 0.24, 0.065);                                 // надбровья
      f += 0.09 * g2(a, y, 0.52, -0.02, 0.18, 0.13);                                 // скулы
      f -= 0.05 * g2(a, y, 0.5, -0.45, 0.16, 0.2);                                   // щёки под скулами
      f -= 0.03 * g2(a, y, 0.3, -0.36, 0.05, 0.14);                                  // носогубная складка
      f += 0.09 * g2(x, y, 0, -0.52, 0.27, 0.05) * (1 - 0.25 * g2(x, y, 0, -0.47, 0.035, 0.05));  // верхняя губа
      f += 0.11 * g2(x, y, 0, -0.69, 0.22, 0.055);                                   // нижняя губа
      f -= 0.07 * g2(x, y, 0, -0.605, 0.3, 0.022);                                   // линия рта
      f -= 0.06 * g2(x, y, 0, -0.82, 0.22, 0.05);
      f += 0.08 * g2(x, y, 0, -1.02, 0.2, 0.1);                                      // подбородок
      z += f;
    }
    return [x, y, z];
  }
  function noise(x, y, z) {  // дешёвый гладкий шум: сгустки частиц
    const a = Math.sin(x * 9.1 + Math.sin(y * 7.3 + z * 3) * 1.7) * Math.sin(y * 11.7 + Math.sin(x * 5.9) * 2.1);
    const b = Math.sin(x * 21.3 + Math.sin(y * 17.1) * 1.3 + z * 9) * Math.sin(y * 24.7 + Math.sin(x * 19.3 + z * 7) * 1.5);
    return 0.5 + 0.28 * a + 0.22 * b;
  }
  const gauss = () => { let s = 0; for (let i = 0; i < 6; i++) s += Math.random(); return (s - 3) / 0.707; };

  const STRIDE = 11;  // p3 n3 r4(порог, размер, фаза, сгусток) eye1
  function points(total) {
    const eyeN = Math.round(total * 0.011), n = total - eyeN * 2;
    const a = new Float32Array(total * STRIDE);
    let o = 0;
    const put = (p, nr, r, eye) => { a.set(p, o); a.set(nr, o + 3); a.set(r, o + 6); a[o + 10] = eye; o += STRIDE; };
    for (let i = 0; i < n; i++) {
      const y = -1.27 + Math.random() * 2.42, u = Math.asin(clamp(Math.random() * 2 - 1, -0.9999, 0.9999)) * 1.12;
      const p = surface(u, y), e = 0.012, pu = surface(u + e, y), py = surface(u, y + e);
      const A = [pu[0] - p[0], pu[1] - p[1], pu[2] - p[2]], B = [py[0] - p[0], py[1] - p[1], py[2] - p[2]];
      let nx = A[1] * B[2] - A[2] * B[1], ny = A[2] * B[0] - A[0] * B[2], nz = A[0] * B[1] - A[1] * B[0];
      const l = Math.hypot(nx, ny, nz) || 1;
      put(p, [nx / l, ny / l, nz / l], [Math.random(), 0.6 + Math.random() ** 3 * 1.1, Math.random(), noise(p[0], p[1], p[2])], 0);
    }
    for (const s of [-1, 1]) for (let i = 0; i < eyeN; i++) {
      put([gauss() * 0.06, gauss() * 0.032, 0], [0, 0, 1], [Math.random(), 0.8 + Math.random() * 0.8, Math.random(), 0], s);
    }
    return a;
  }

  /* ---------- шейдеры ---------- */
  const VS = `
attribute vec3 p; attribute vec3 n; attribute vec4 r; attribute float eye;
uniform vec3 rot; uniform vec2 scale; uniform float px, t, smile, open_, burst, wave, think; uniform mediump float light;
uniform vec4 brow; uniform vec2 gaze, lid; uniform vec3 col;
varying vec4 vc;
float gs(float v, float s) { v /= s; return exp(-v * v); }
void main() {
  vec3 q = p; float ax = abs(p.x), lum = 0.0, isEye = abs(eye);
  if (isEye > 0.5) {
    float L = eye < 0.0 ? lid.x : lid.y;
    q = vec3(eye * 0.35 + p.x + gaze.x * 0.055, 0.245 + p.y * max(L, 0.1) + gaze.y * 0.035, 0.80 - p.x * p.x * 3.0);
    q.y += smile * 0.012;
  } else {
    float m = gs(p.y + 0.605, 0.2) * smoothstep(0.58, 0.3, ax), c = ax / 0.3;                 // рот: уголки
    q.y += m * smile * (0.135 * c * c - 0.045); q.x += m * smile * 0.055 * sign(p.x) * min(c, 1.0);
    q.y += smile * 0.035 * gs(ax - 0.46, 0.2) * gs(p.y + 0.12, 0.2);                           // щёки
    q.y -= open_ * 0.15 * smoothstep(-0.585, -0.63, p.y) * smoothstep(0.95, 0.3, ax);          // челюсть
    q.y += open_ * 0.025 * gs(p.y + 0.53, 0.05) * smoothstep(0.35, 0.1, ax);
    float b = gs(p.y - 0.46, 0.13) * smoothstep(0.03, 0.16, ax), k = clamp((ax - 0.1) / 0.45, 0.0, 1.0);
    q.y += b * 0.13 * (p.x < 0.0 ? mix(brow.x, brow.y, k) : mix(brow.z, brow.w, k));           // брови
  }
  q += 0.005 * vec3(sin(t * 1.3 + r.z * 40.0), cos(t * 1.1 + r.z * 57.0), sin(t * 0.9 + r.z * 23.0));
  float loose = step(0.965, r.z) * (1.0 - isEye), life = fract(t * 0.07 + r.x);                // отлетающие искры
  q += loose * life * (n * 0.45 + vec3(0.25 * sin(r.y * 30.0), 0.18 * life, 0.0));
  // правый край рассыпается: чем дальше в тень, тем сильнее частицы разлетаются
  float far = smoothstep(0.25, 0.85, p.x) * (1.0 - isEye);
  q += far * (0.03 + 0.16 * r.x * r.x) * vec3(0.5 + 0.5 * sin(r.z * 61.0), 0.7 * sin(r.z * 37.0 + r.y * 11.0), 0.0);
  q += (1.0 - isEye) * 0.030 * r.x * r.x * vec3(sin(r.z * 71.0), cos(r.z * 43.0), 0.0);
  vec3 dir = vec3(sin(r.z * 91.0), cos(r.x * 77.0), sin(r.x * 53.0 + r.z * 31.0));
  q += dir * burst * (0.12 + 0.55 * r.x);                                                       // рассыпаться и собраться

  float cy = cos(rot.y), sy = sin(rot.y), cx = cos(rot.x), sx = sin(rot.x), cz = cos(rot.z), sz = sin(rot.z);
  mat3 Y = mat3(cy, 0., -sy, 0., 1., 0., sy, 0., cy), X = mat3(1., 0., 0., 0., cx, sx, 0., -sx, cx), Z = mat3(cz, sz, 0., -sz, cz, 0., 0., 0., 1.);
  mat3 M = Z * X * Y;
  q = M * q; vec3 N = normalize(M * n);
  if (isEye > 0.5) {
    lum = 1.0;
  } else {
    float d = max(dot(N, normalize(vec3(-0.70, 0.22, 0.62))), 0.0);
    // акценты, чтобы черты читались при любом повороте: спинка и кончик носа, губы, подбородок, брови, лоб
    float side = smoothstep(0.30, -0.18, p.x);
    float acc = 0.50 * gs(p.x + 0.035, 0.065) * smoothstep(-0.16, 0.0, p.y) * smoothstep(0.55, 0.3, p.y)
      + 0.60 * gs(p.x, 0.085 + 0.07 * r.z) * gs(p.y + 0.135 - 3.2 * p.x * p.x, 0.055 + 0.02 * r.z)
      + 0.42 * gs(p.y + 0.525 - 0.02 * gs(ax - 0.07, 0.05), 0.036) * smoothstep(0.38, 0.12, ax)
      + 0.62 * gs(p.y + 0.69, 0.045) * smoothstep(0.30, 0.06, ax)
      + 0.50 * gs(p.x, 0.26) * gs(p.y + 1.04, 0.085)
      + 0.46 * gs(p.y - 0.47 + 0.16 * (ax - 0.3) * (ax - 0.3), 0.045) * smoothstep(0.08, 0.2, ax) * smoothstep(0.66, 0.4, ax)
      + 0.34 * gs(p.x + 0.05, 0.34) * gs(p.y - 0.72, 0.13);
    // теневая сторона: не контур по краю, а рыхлые облачка частиц на щеке, скуле и виске
    float shade = smoothstep(-0.15, 0.40, N.x) * smoothstep(0.12, 0.72, N.z);
    float fog = shade * (0.35 + 0.95 * r.w) * (0.045 + 0.17 * gs(p.y + 0.06, 0.20) * smoothstep(0.15, 0.4, p.x) + 0.12 * gs(p.y + 0.95, 0.30) + 0.05 * gs(p.y - 0.62, 0.2));
    lum = pow(d, 3.2) * 0.92 + acc * mix(0.55, 1.0, side) + fog + 0.010;
    lum *= 0.72 + 0.5 * r.w;
    lum *= 1.0 - 0.97 * gs(p.y + 0.605, 0.034) * smoothstep(0.36, 0.27, ax);                   // щель рта
    lum *= 1.0 - 0.92 * gs(ax - 0.35, 0.19) * gs(p.y - 0.27, 0.10);                            // тёмные глазницы
    lum *= 1.0 - 0.80 * gs(p.y + 0.82, 0.055) * smoothstep(0.36, 0.1, ax);                      // тень под губой
    lum *= 1.0 - 0.9 * smoothstep(-0.145, -0.20, p.y - 2.4 * p.x * p.x) * gs(p.y + 0.24, 0.10) * smoothstep(0.24, 0.12, ax);   // низ носа скруглён
    lum *= 1.0 - 0.75 * gs(p.y + 0.34, 0.07) * smoothstep(0.2, 0.05, ax);                       // тень под носом
    lum *= smoothstep(1.16, 0.7, p.y + 0.28 * r.x);                                             // лоб растворяется вверху
    lum *= smoothstep(0.0, mix(0.30, 0.62, smoothstep(-0.2, 0.5, N.x)), N.z + 0.12 * (r.y - 0.9));   // край лица тает, а не обрывается линией
  }
  float th = isEye > 0.5 ? -1.0 : r.x * 0.92;
  float a = smoothstep(th, th + 0.10, lum) * (0.42 + 0.58 * lum);
  float w = 0.5 + 0.5 * sin(p.y * 7.0 - wave * 3.0 + p.x * 2.0);
  a *= mix(1.0, 0.35 + 1.15 * w, think * (1.0 - isEye));
  a *= 1.0 - loose * life;
  a *= 0.82 + 0.18 * sin(t * 2.0 + r.z * 80.0);
  if (isEye > 0.5) { float L = eye < 0.0 ? lid.x : lid.y; a *= mix(0.15, 0.95, smoothstep(0.05, 0.6, L)) * gs(length(p.xy / vec2(1.0, 0.55)), 0.17) * (0.2 + 0.8 * r.x * r.x); }
  a *= 1.0 - 0.5 * clamp(burst, 0.0, 1.0);
  vec3 base = mix(col, vec3(1.0), 0.10 + 0.30 * r.z * r.z * lum);
  vec3 eyec = mix(vec3(0.93, 0.98, 1.0), col, 0.12);
  if (light > 0.5) { base = col * mix(0.85, 0.5, lum); eyec = col * 0.34; a = min(1.0, a * 1.35); }
  vc = vec4(isEye > 0.5 ? eyec : base, clamp(a, 0.0, 1.0));
  float P = 3.6 / (3.6 - q.z);
  gl_Position = vec4((q.xy + vec2(0.0, 0.07)) * P * scale, 0.0, 1.0);
  gl_PointSize = max(1.0, px * r.y * P * (isEye > 0.5 ? 1.15 : 0.9 + 0.35 * lum));
}`;
  const FS = `
precision mediump float; varying vec4 vc; uniform mediump float light;
void main() { float d = length(gl_PointCoord - 0.5) * 2.0; float a = smoothstep(1.0, 0.25, d) * vc.a; if (a < 0.01) discard; gl_FragColor = vec4(vc.rgb * a, light > 0.5 ? a : a * 0.6); }`;

  function program(gl) {
    const pr = gl.createProgram();
    for (const [type, src] of [[gl.VERTEX_SHADER, VS], [gl.FRAGMENT_SHADER, FS]]) {
      const s = gl.createShader(type);
      gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      gl.attachShader(pr, s);
    }
    gl.linkProgram(pr);
    if (!gl.getProgramParameter(pr, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(pr));
    return pr;
  }

  /* ---------- эмоции: smile, брови [левая внутр., внеш., правая внутр., внеш.], веки [л, п], наклон, кивок ---------- */
  const X = {
    idle:    { s: 0.12, b: [0, 0, 0, 0], l: [1, 1], z: 0, x: 0 },
    think:   { s: -0.1, b: [-0.25, 0.1, -0.25, 0.1], l: [0.62, 0.62], z: 0.05, x: -0.1 },
    work:    { s: 0, b: [-0.2, 0, -0.2, 0], l: [0.8, 0.8], z: 0, x: 0.06 },
    focus:   { s: 0, b: [-0.35, -0.1, -0.35, -0.1], l: [0.66, 0.66], z: 0, x: 0.09 },
    inspect: { s: 0, b: [-0.3, -0.1, 0.5, 0.9], l: [0.6, 1.05], z: -0.09, x: 0.03 },
    skeptic: { s: -0.4, b: [-0.4, -0.2, 0.5, 0.8], l: [0.62, 0.9], z: -0.08, x: 0 },
    talk:    { s: 0.25, b: [0.15, 0.1, 0.15, 0.1], l: [1, 1], z: 0, x: 0 },
    ask:     { s: 0.1, b: [0.6, 0.5, 0.8, 0.9], l: [1.18, 1.18], z: 0.1, x: -0.03 },
    smirk:   { s: 0.6, b: [-0.3, 0.4, -0.2, 0.7], l: [0.75, 0.85], z: 0.07, x: 0 },
    happy:   { s: 1.05, b: [0.45, 0.35, 0.45, 0.35], l: [0.68, 0.68], z: 0, x: -0.05 },
    angry:   { s: -0.75, b: [-1, 0.35, -1, 0.35], l: [0.66, 0.66], z: 0, x: 0.12 },
    sad:     { s: -0.85, b: [0.8, -0.5, 0.8, -0.5], l: [0.72, 0.72], z: 0.06, x: 0.14 },
  };
  const COLORS = { idle: [0.16, 0.52, 1], architect: [0.60, 0.44, 1], agent: [0.66, 0.92, 0.2], angry: [1, 0.24, 0.34] };
  const flat = (e) => [e.s, ...e.b, ...e.l, e.z, e.x];

  let pointer = null, pointerAt = 0;
  addEventListener("pointermove", (e) => { pointer = [e.clientX, e.clientY]; pointerAt = performance.now(); }, { passive: true });
  document.addEventListener("pointerleave", () => { pointerAt = 0; });

  function supported() {
    try { const c = document.createElement("canvas"); const gl = c.getContext("webgl"); if (!gl) return false; const x = gl.getExtension("WEBGL_lose_context"); if (x) x.loseContext(); return true; } catch (_) { return false; }
  }

  function mount(el, opt = {}) {
    const canvas = document.createElement("canvas");
    canvas.className = "face3d";
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", "Лицо студии");
    const gl = canvas.getContext("webgl", { alpha: true, premultipliedAlpha: true, antialias: false, powerPreference: "low-power" });
    if (!gl) return null;
    const total = opt.points || 60000;
    let pr, U;
    function init() {
      pr = program(gl);
      gl.useProgram(pr);
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ARRAY_BUFFER, points(total), gl.STATIC_DRAW);
      let off = 0;
      for (const [name, size] of [["p", 3], ["n", 3], ["r", 4], ["eye", 1]]) {
        const loc = gl.getAttribLocation(pr, name);
        gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, size, gl.FLOAT, false, STRIDE * 4, off * 4); off += size;
      }
      U = {};
      for (const k of ["rot", "scale", "px", "t", "smile", "open_", "burst", "wave", "think", "light", "brow", "gaze", "lid", "col"]) U[k] = gl.getUniformLocation(pr, k);
      gl.enable(gl.BLEND);
      gl.disable(gl.DEPTH_TEST);
    }
    try { init(); } catch (e) { console.warn("Face3D:", e); return null; }
    el.appendChild(canvas);

    // редкие мерцающие точки позади лица
    let sky = null, sc = null, nodes = [];
    if (opt.stars) {
      sky = document.createElement("canvas"); sky.className = "face3d-sky"; sky.setAttribute("aria-hidden", "true");
      el.insertBefore(sky, canvas); sc = sky.getContext("2d");
      nodes = Array.from({ length: 26 }, () => ({ x: Math.random(), y: Math.random(), vx: (Math.random() - 0.5) * 0.012, vy: (Math.random() - 0.5) * 0.012, r: 0.8 + Math.random() * 1.3, p: Math.random() * 7 }));
    }
    function drawSky(t, dt, dpr, light) {
      const r = sky.getBoundingClientRect(), W = Math.round(r.width * dpr), H = Math.round(r.height * dpr);
      if (sky.width !== W || sky.height !== H) { sky.width = W; sky.height = H; }
      sc.clearRect(0, 0, W, H);
      const c = col.map((v) => Math.round((light ? v * 0.7 : mix(v, 0.6, 0.35)) * 255)).join(",");
      for (const n of nodes) { if (!reduce) { n.x += n.vx * dt; n.y += n.vy * dt; } if (n.x < 0 || n.x > 1) n.vx *= -1; if (n.y < 0 || n.y > 1) n.vy *= -1; }
      for (const n of nodes) { sc.fillStyle = `rgba(${c},${(0.35 + 0.2 * Math.sin(t + n.p)).toFixed(2)})`; sc.beginPath(); sc.arc(n.x * W, n.y * H, n.r * dpr, 0, 7); sc.fill(); }
    }

    let raf = 0, dead = false, lost = false, last = performance.now(), burst = reduce ? 0 : 1.5, think = 0, open = 0, state = "";
    const v = flat(X.idle), col = [...COLORS.idle];
    const spr = () => ({ x: 0, v: 0 }), yaw = spr(), pitch = spr(), gx = spr(), gy = spr();
    const step = (s, to, k, d, dt) => { s.v += ((to - s.x) * k - s.v * d) * dt; s.x += s.v * dt; };
    canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); lost = true; });
    canvas.addEventListener("webglcontextrestored", () => { try { init(); lost = false; } catch (_) {} });
    canvas.addEventListener("click", () => { burst = Math.max(burst, 0.9); if (window.Face) Face.pulse(Math.random() < 0.5 ? "happy" : "smirk", 1600); });

    function frame(now) {
      if (dead) return;
      if (!canvas.isConnected) return destroy();
      raf = requestAnimationFrame(frame);
      const r = canvas.getBoundingClientRect();
      if (lost || document.hidden || !r.width || r.bottom < 0 || r.top > innerHeight) { last = now; return; }
      const dt = Math.min(0.05, (now - last) / 1000), t = now / 1000;
      last = now;
      const dpr = Math.min(2, devicePixelRatio || 1), W = Math.round(r.width * dpr), H = Math.round(r.height * dpr);
      if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }

      const live = (window.Face && Face.live) || { shown: "idle", role: null, speech: 0, mouth: 0, wave: 0, thinking: false, blink: [1, 1], ex: 0, ey: 0 };
      // резкая смена эмоции слегка «встряхивает» частицы
      if (live.shown !== state) { if (state && !reduce && ["happy", "angry", "ask", "sad"].includes(live.shown)) burst = Math.max(burst, 0.16); state = live.shown; }
      const to = flat(X[live.shown] || X.idle), kk = 1 - Math.pow(0.004, dt);
      for (let i = 0; i < v.length; i++) v[i] = mix(v[i], to[i], reduce ? 1 : kk);
      const ck = COLORS[live.shown === "angry" ? "angry" : live.role || "idle"] || COLORS.idle;
      for (let i = 0; i < 3; i++) col[i] = mix(col[i], ck[i], 1 - Math.pow(0.03, dt));
      think = mix(think, live.thinking ? 1 : 0, 1 - Math.pow(0.05, dt));
      open = mix(open, live.mouth, 1 - Math.pow(0.0005, dt));
      burst *= Math.pow(0.07, dt);

      // курсор: голова поворачивается плавно, глаза успевают раньше
      let tx = Math.sin(t * 0.23) * 0.35 + Math.sin(t * 0.61) * 0.12, ty = Math.sin(t * 0.31) * 0.2;
      if (pointer && now - pointerAt < 8000) {
        tx = clamp((pointer[0] - (r.left + r.width / 2)) / (innerWidth * 0.42), -1, 1);
        ty = clamp((pointer[1] - (r.top + r.height * 0.42)) / (innerHeight * 0.55), -1, 1);
      }
      if (reduce) tx = ty = 0;
      step(yaw, tx * 0.42, 34, 9, dt); step(pitch, ty * 0.3, 34, 9, dt);
      step(gx, tx + live.ex * 0.05, 260, 26, dt); step(gy, -ty - live.ey * 0.05, 260, 26, dt);

      const light = document.documentElement.dataset.theme === "light" ? 1 : 0;
      gl.viewport(0, 0, W, H);
      gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
      gl.blendFunc(gl.ONE, light ? gl.ONE_MINUS_SRC_ALPHA : gl.ONE);
      const k = 0.62 * (opt.zoom || 1);
      gl.uniform2f(U.scale, k * H / W, k);
      gl.uniform3f(U.rot, pitch.x + v[8] + Math.sin(t * 0.9) * 0.012, 0.13 + yaw.x, v[7] - yaw.x * 0.07);
      gl.uniform1f(U.px, Math.max(1.35 * dpr, (H / 400) * 1.62 * (total < 20000 ? 1.35 : 1)) * (opt.dot || 1));
      gl.uniform1f(U.t, reduce ? 0 : t % 1000);
      gl.uniform1f(U.smile, v[0]);
      gl.uniform1f(U.open_, open + (live.shown === "ask" ? 0.18 : 0));
      gl.uniform1f(U.burst, burst);
      gl.uniform1f(U.wave, live.wave);
      gl.uniform1f(U.think, think);
      gl.uniform1f(U.light, light);
      gl.uniform4f(U.brow, v[1], v[2], v[3], v[4]);
      gl.uniform2f(U.gaze, clamp(gx.x, -1.3, 1.3), clamp(gy.x, -1.3, 1.3));
      gl.uniform2f(U.lid, v[5] * live.blink[0], v[6] * live.blink[1]);
      gl.uniform3f(U.col, col[0], col[1], col[2]);
      gl.drawArrays(gl.POINTS, 0, total);
      if (sky) drawSky(t, dt, dpr, light);
    }
    function destroy() {
      if (dead) return;
      dead = true;
      if (window.Face) Face.live.users--;
      cancelAnimationFrame(raf);
      canvas.remove();
      if (sky) sky.remove();
      const x = gl.getExtension("WEBGL_lose_context");
      if (x) x.loseContext();
    }
    if (window.Face) Face.live.users++;
    raf = requestAnimationFrame(frame);
    return { canvas, burst: (n = 1) => { burst = Math.max(burst, n); }, destroy };
  }

  window.Face3D = { supported, mount };
})();
