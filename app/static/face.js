/* Лицо студии: неоновая мордочка с мимикой (SVG + JS, без библиотек).
   Брови — две линии, глаза — шестиугольники из точек, рот — кривая. Каждое выражение — набор чисел,
   переходы между ними плавные. Мимикой управляет студия по событиям, а не модель:

     Face.set(state)            — держать выражение: idle | think | work | talk | ask | smirk | happy | angry | sad
     Face.pulse(state, ms)      — показать выражение на время и вернуться
     Face.react(text)           — финальная реакция на ответ (ухмылка, радость или хмурость по смыслу)
     Face.mount(el, {size})     — ещё одно лицо (например, крупное на пустом экране), все двигаются вместе

   Сама по себе: моргает, иногда косится, глаза чуть следят за курсором. Клик — подмигивает или ухмыляется. */
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const W = 200, H = 140;
  // пропорции сняты с референса: глаза широко расставлены, улыбка уходит вверх под правый глаз
  const EYES = [[54, 66], [144, 66]];
  const ROWS = [4, 5, 6, 5, 4], DX = 8.7, DY = 8.2, R = 3.35;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;

  // выражение: брови (x1,y1,x2,y2 левой и правой), рот (кубическая кривая), глаза (сжатие по вертикали, взгляд)
  const E = {
    idle:  { lb: [20, 21, 70, 38], rb: [128, 38, 178, 21], m: [46, 101, 78, 122, 138, 121, 172, 91], sy: [1, 1], gx: 0, gy: 0 },
    think: { lb: [26, 36, 70, 40], rb: [130, 40, 174, 36], m: [78, 112, 92, 114, 108, 114, 122, 110], sy: [0.62, 0.62], gx: 0, gy: -3 },
    work:  { lb: [26, 30, 70, 40], rb: [130, 40, 174, 30], m: [70, 110, 90, 116, 112, 116, 132, 108], sy: [0.85, 0.85], gx: 0, gy: 1 },
    talk:  { lb: [24, 26, 70, 38], rb: [130, 38, 176, 26], m: [56, 106, 84, 126, 118, 126, 146, 104], sy: [1, 1], gx: 0, gy: 0 },
    ask:   { lb: [24, 30, 70, 38], rb: [130, 24, 176, 14], m: [70, 112, 90, 112, 112, 112, 132, 112], sy: [1, 1], gx: 3, gy: -2 },
    smirk: { lb: [20, 15, 72, 41], rb: [126, 41, 180, 13], m: [50, 106, 84, 124, 146, 118, 178, 84], sy: [0.9, 0.9], gx: 0, gy: 0 },
    happy: { lb: [22, 18, 70, 24], rb: [128, 24, 176, 18], m: [40, 98, 68, 134, 130, 134, 158, 98], sy: [0.8, 0.8], gx: 0, gy: 0 },
    angry: { lb: [24, 14, 72, 46], rb: [128, 46, 176, 14], m: [62, 122, 84, 106, 116, 106, 138, 122], sy: [0.78, 0.78], gx: 0, gy: 0 },
    sad:   { lb: [24, 40, 70, 28], rb: [130, 28, 176, 40], m: [66, 120, 88, 108, 112, 108, 134, 120], sy: [0.9, 0.9], gx: 0, gy: 3 },
  };
  const faces = [];
  let cur = clone(E.idle), from = clone(E.idle), to = clone(E.idle), t0 = 0, dur = 1, raf = 0;
  let held = "idle", pulseTimer = 0, talkTimer = 0, talkPhase = 0, talkAnim = 0;
  let blinkL = 1, blinkR = 1, look = [0, 0];

  function clone(e) { return { lb: [...e.lb], rb: [...e.rb], m: [...e.m], sy: [...e.sy], gx: e.gx, gy: e.gy }; }
  const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
  const mix = (a, b, k) => a + (b - a) * k;

  function build(size) {
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.setAttribute("class", "face");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "Лицо студии");
    if (size) svg.style.width = size + "px";
    const mk = (tag, attrs, parent) => {
      const n = document.createElementNS(NS, tag);
      for (const k in attrs) n.setAttribute(k, attrs[k]);
      (parent || svg).appendChild(n);
      return n;
    };
    const f = { svg, lb: mk("line", { class: "f-line" }), rb: mk("line", { class: "f-line" }), eyes: [], mouth: mk("path", { class: "f-line f-mouth" }) };
    EYES.forEach(([cx, cy], side) => {
      const g = mk("g", { class: "f-eye" });
      let row = 0;
      for (const n of ROWS) {
        const y = (row - (ROWS.length - 1) / 2) * DY;
        for (let i = 0; i < n; i++) {
          const x = (i - (n - 1) / 2) * DX;
          const d = mk("circle", { cx: x, cy: y, r: R, class: "f-dot" }, g);
          // волна для «думаю»: задержка по диагонали
          d.style.animationDelay = `${((x + 30) / 60 + row * 0.08 + side * 0.15).toFixed(2)}s`;
        }
        row++;
      }
      f.eyes.push({ g, cx, cy });
    });
    svg.addEventListener("click", () => pulse(Math.random() < 0.5 ? "wink" : "smirk", 1400));
    return f;
  }

  function paint() {
    const c = cur;
    for (const f of faces) {
      const L = (n, v) => { n.setAttribute("x1", v[0]); n.setAttribute("y1", v[1]); n.setAttribute("x2", v[2]); n.setAttribute("y2", v[3]); };
      L(f.lb, c.lb); L(f.rb, c.rb);
      const m = c.m;
      f.mouth.setAttribute("d", `M${m[0]} ${m[1]} C${m[2]} ${m[3]} ${m[4]} ${m[5]} ${m[6]} ${m[7]}`);
      f.eyes.forEach((e, i) => {
        const sy = Math.max(0.08, c.sy[i] * (i ? blinkR : blinkL));
        const gx = c.gx + look[0], gy = c.gy + look[1];
        e.g.setAttribute("transform", `translate(${e.cx + gx} ${e.cy + gy}) scale(1 ${sy.toFixed(3)})`);
      });
    }
  }

  function tick(now) {
    const k = reduce ? 1 : Math.min(1, (now - t0) / dur);
    const e = ease(k);
    for (const key of ["lb", "rb", "m", "sy"]) for (let i = 0; i < to[key].length; i++) cur[key][i] = mix(from[key][i], to[key][i], e);
    cur.gx = mix(from.gx, to.gx, e); cur.gy = mix(from.gy, to.gy, e);
    paint();
    raf = k < 1 ? requestAnimationFrame(tick) : 0;
  }

  function go(target, ms = 320) {
    from = clone(cur); to = clone(target); t0 = performance.now(); dur = ms;
    if (!raf) raf = requestAnimationFrame(tick);
  }

  function setClass(state) {
    for (const f of faces) {
      f.svg.classList.remove(...Object.keys(E).map((k) => "st-" + k), "st-wink");
      f.svg.classList.add("st-" + state);
    }
  }

  function show(state) {
    if (state === "wink") {
      setClass("smirk");
      go(E.smirk, 220);
      blinkR = 0.08; paint();
      setTimeout(() => { blinkR = 1; paint(); }, 420);
      return;
    }
    setClass(state);
    go(E[state] || E.idle, state === "talk" ? 160 : 320);
  }

  function set(state) {
    if (!E[state]) state = "idle";
    held = state;
    clearTimeout(pulseTimer); pulseTimer = 0;
    stopTalk();
    show(state);
  }

  function pulse(state, ms = 1800) {
    clearTimeout(pulseTimer);
    stopTalk();
    show(state);
    pulseTimer = setTimeout(() => { pulseTimer = 0; show(held); }, ms);
  }

  // говорит: рот слегка «шевелится», пока идёт текст ответа
  function talk() {
    if (pulseTimer) return;
    if (!talkAnim) {
      setClass("talk");
      const step = () => {
        talkPhase++;
        const base = clone(E.talk);
        const open = talkPhase % 2 ? 7 : 0;
        base.m[3] += open; base.m[5] += open;
        go(base, 150);
        talkAnim = setTimeout(step, 170 + Math.random() * 120);
      };
      step();
    }
    clearTimeout(talkTimer);
    talkTimer = setTimeout(() => { stopTalk(); show(held); }, 700);
  }
  function stopTalk() { clearTimeout(talkAnim); talkAnim = 0; clearTimeout(talkTimer); }

  // финальная реакция по смыслу ответа
  const RX = {
    smirk: /уязвим|эксплойт|exploit|vulnerab|\bxss\b|sqli|инъекц|обход|байпас|bypass|взлом|дыр[аук]|утечк|нашёл|нашел|поймал/i,
    happy: /готово|сделал|сделано|работает|успешно|исправил|запушил|задеплоил|прош(ёл|ел|ли)|passed|✅|получилось|всё ок|все ок/i,
    angry: /не удалось|не получилось|упал[аио]?\b|ошибк|failed|traceback|exception|критич|отказ|запрещ|нет доступа/i,
    sad: /к сожалению|не могу|не смог|невозможно|unfortunately/i,
  };
  function react(text) {
    const t = (text || "").slice(-4000);
    const score = (k) => (t.match(new RegExp(RX[k].source, "gi")) || []).length;
    const s = { smirk: score("smirk") * 1.4, happy: score("happy"), angry: score("angry") * 0.8, sad: score("sad") };
    let best = "idle", v = 0;
    for (const k in s) if (s[k] > v) { v = s[k]; best = k; }
    set("idle");
    if (best !== "idle") pulse(best, best === "smirk" ? 4200 : 3200);
    else pulse("smirk", 1600);
  }

  // моргание и взгляд
  function blinkLoop() {
    const wait = 2200 + Math.random() * 4200;
    setTimeout(() => {
      if (!reduce && held !== "think") {
        const both = Math.random() > 0.12;
        blinkL = 0.08; if (both) blinkR = 0.08; paint();
        setTimeout(() => { blinkL = 1; blinkR = 1; paint(); }, 110);
      }
      blinkLoop();
    }, wait);
  }
  let scan = 0;
  function scanLoop() {
    // «работает»: глаза бегают по строкам, как при чтении
    setTimeout(() => {
      if (held === "work" && !pulseTimer && !reduce) { scan = (scan + 1) % 4; look = [[-5, 0], [5, 0], [-3, 2], [4, -1]][scan]; paint(); }
      else if (held !== "work" && Math.random() < 0.15 && !reduce) { look = [(Math.random() - 0.5) * 8, (Math.random() - 0.5) * 3]; paint(); setTimeout(() => { look = [0, 0]; paint(); }, 900); }
      scanLoop();
    }, held === "work" ? 520 : 2400);
  }
  addEventListener("pointermove", (ev) => {
    if (held === "work" || reduce || !faces.length) return;
    const r = faces[0].svg.getBoundingClientRect();
    const dx = (ev.clientX - (r.left + r.width / 2)) / innerWidth, dy = (ev.clientY - (r.top + r.height / 2)) / innerHeight;
    look = [Math.max(-4, Math.min(4, dx * 10)), Math.max(-2.5, Math.min(2.5, dy * 6))];
    if (!raf) paint();
  }, { passive: true });

  function mount(el, opt = {}) {
    if (!el) return null;
    const f = build(opt.size);
    el.appendChild(f.svg);
    faces.push(f);
    setClass(held);
    paint();
    return f.svg;
  }

  window.Face = { mount, set, pulse, talk, react, get state() { return held; } };
  blinkLoop();
  scanLoop();
})();
