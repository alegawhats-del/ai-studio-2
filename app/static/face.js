/* Лицо студии: неоновая мордочка с мимикой в реальном времени (SVG + JS, без библиотек).

   Работает непрерывным циклом кадров. Каждый кадр складывается из слоёв:
     1) выражение (idle, think, work, ask, smirk, happy, angry, sad) — плавно перетекает одно в другое;
     2) речь — рот двигается синхронно с потоком текста ответа: каждый пришедший кусок добавляет «энергию»,
        она затухает, поэтому быстрый поток — активная речь, пауза — рот закрывается;
     3) мысль — волна по точкам глаз бежит со скоростью, с которой модель пишет рассуждение;
     4) жизнь — дыхание, микродвижения бровей, моргание, взгляд за курсором или на текст.
   По ходу ответа лицо реагирует на смысл того, что пишется прямо сейчас («уязвимость» — ухмылка, «ошибка» — хмурится).

     Face.set(state)              — держать выражение
     Face.pulse(state, ms)        — показать на время и вернуться
     Face.feed(text, kind)        — кусок потока: kind = "text" (речь) или "think" (рассуждение)
     Face.react(text)             — итоговая реакция на весь ответ
     Face.mount(el, {size})       — ещё одно лицо; все лица двигаются вместе */
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const W = 200, H = 140;
  // пропорции сняты с референса: глаза широко расставлены, улыбка уходит вверх под правый глаз
  const EYES = [[54, 66], [144, 66]];
  const ROWS = [4, 5, 6, 5, 4], DX = 8.7, DY = 8.2, R = 3.35;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;

  const E = {
    idle:  { lb: [20, 21, 70, 38], rb: [128, 38, 178, 21], m: [46, 101, 78, 122, 138, 121, 172, 91], sy: [1, 1], gx: 0, gy: 0 },
    think: { lb: [24, 34, 70, 39], rb: [128, 39, 174, 34], m: [78, 110, 92, 112, 108, 112, 122, 108], sy: [0.62, 0.62], gx: 0, gy: -3 },
    work:  { lb: [24, 29, 70, 39], rb: [128, 39, 174, 29], m: [68, 108, 88, 114, 112, 114, 132, 106], sy: [0.85, 0.85], gx: 0, gy: 1 },
    talk:  { lb: [22, 25, 70, 37], rb: [128, 37, 176, 25], m: [54, 104, 82, 120, 118, 120, 146, 102], sy: [1, 1], gx: 0, gy: 0 },
    ask:   { lb: [22, 29, 70, 37], rb: [128, 24, 176, 13], m: [70, 110, 90, 110, 112, 110, 132, 110], sy: [1, 1], gx: 3, gy: -2 },
    smirk: { lb: [20, 15, 72, 41], rb: [126, 41, 180, 13], m: [50, 106, 84, 124, 146, 118, 178, 84], sy: [0.9, 0.9], gx: 0, gy: 0 },
    happy: { lb: [22, 18, 70, 24], rb: [128, 24, 176, 18], m: [40, 98, 68, 134, 130, 134, 158, 98], sy: [0.8, 0.8], gx: 0, gy: 0 },
    angry: { lb: [24, 14, 72, 46], rb: [128, 46, 176, 14], m: [62, 120, 84, 104, 116, 104, 138, 120], sy: [0.78, 0.78], gx: 0, gy: 0 },
    sad:   { lb: [24, 40, 70, 28], rb: [130, 28, 176, 40], m: [66, 118, 88, 106, 112, 106, 134, 118], sy: [0.9, 0.9], gx: 0, gy: 3 },
  };
  const faces = [];
  let cur = clone(E.idle), from = clone(E.idle), to = clone(E.idle), t0 = 0, dur = 1;
  let held = "idle", shown = "idle", pulseTimer = 0;
  let speech = 0, thought = 0, wavePhase = 0, last = performance.now();
  let blink = [1, 1], blinkUntil = 0, nextBlink = performance.now() + 2500, winkUntil = 0;
  let look = [0, 0], lookTarget = [0, 0], pointer = null, pointerTimer = 0, nextGlance = performance.now() + 3000;
  let tail = "", reactCool = 0;

  function clone(e) { return { lb: [...e.lb], rb: [...e.rb], m: [...e.m], sy: [...e.sy], gx: e.gx, gy: e.gy }; }
  const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
  const mix = (a, b, k) => a + (b - a) * k;
  // гладкий шум для живых движений
  const noise = (t, s) => Math.sin(t * 1.7 + s) * 0.5 + Math.sin(t * 2.9 + s * 2.3) * 0.3 + Math.sin(t * 5.3 + s * 0.7) * 0.2;

  function build(size) {
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.setAttribute("class", "face st-idle");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "Лицо студии");
    if (size) svg.style.width = size + "px";
    const mk = (tag, attrs, parent) => {
      const n = document.createElementNS(NS, tag);
      for (const k in attrs) n.setAttribute(k, attrs[k]);
      (parent || svg).appendChild(n);
      return n;
    };
    const f = { svg, lb: mk("line", { class: "f-line" }), rb: mk("line", { class: "f-line" }), eyes: [], dots: [], mouth: mk("path", { class: "f-line f-mouth" }) };
    EYES.forEach(([cx, cy], side) => {
      const g = mk("g", { class: "f-eye" });
      let row = 0;
      for (const n of ROWS) {
        const y = (row - (ROWS.length - 1) / 2) * DY;
        for (let i = 0; i < n; i++) {
          const x = (i - (n - 1) / 2) * DX;
          const d = mk("circle", { cx: x, cy: y, r: R, class: "f-dot" }, g);
          f.dots.push({ d, k: (x + 30) / 60 + row * 0.12 + side * 0.35 });
        }
        row++;
      }
      f.eyes.push({ g, cx, cy });
    });
    svg.addEventListener("click", () => pulse(Math.random() < 0.5 ? "wink" : "smirk", 1400));
    return f;
  }

  function setClass(state) {
    for (const f of faces) {
      f.svg.classList.remove(...Object.keys(E).map((k) => "st-" + k));
      f.svg.classList.add("st-" + state);
    }
  }
  function go(state, ms = 320) {
    shown = state;
    setClass(state);
    from = clone(cur); to = clone(E[state] || E.idle); t0 = performance.now(); dur = reduce ? 1 : ms;
  }
  function show(state) {
    if (state === "wink") { winkUntil = performance.now() + 420; go("smirk", 220); return; }
    go(state);
  }
  function set(state) {
    if (!E[state]) state = "idle";
    held = state;
    clearTimeout(pulseTimer); pulseTimer = 0;
    show(state);
  }
  function pulse(state, ms = 1800) {
    clearTimeout(pulseTimer);
    show(state);
    pulseTimer = setTimeout(() => { pulseTimer = 0; show(held === "idle" && speech > 0.15 ? "talk" : held); }, ms);
  }

  // ---------- поток ответа в реальном времени
  const LIVE = [
    [/уязвим|эксплойт|exploit|vulnerab|\bxss\b|sqli|инъекц|bypass|утечк|нашёл|нашел|поймал/i, "smirk", 1500],
    [/ошибк|не удалось|не получилось|traceback|exception|failed|критич/i, "angry", 1100],
    [/готово|работает|успешно|получилось|passed|✅|исправил|сделал/i, "happy", 1100],
    [/к сожалению|не могу|невозможно|unfortunately/i, "sad", 1100],
  ];
  function feed(text, kind = "text") {
    if (!text) return;
    if (kind === "think") {
      thought = Math.min(1, thought + text.length / 60);
      if (held !== "think" && !pulseTimer) set("think");
      return;
    }
    speech = Math.min(1, speech + 0.25 + text.length / 50);
    if (held === "think" || held === "work") held = "idle";
    if (!pulseTimer && shown !== "talk") go("talk", 180);
    // реакция на смысл того, что пишется прямо сейчас: слово могло прийти кусками, поэтому смотрим хвост
    tail = (tail + text).slice(-160);
    const now = performance.now();
    if (now < reactCool) return;
    for (const [rx, st, ms] of LIVE) {
      const m = tail.match(rx);
      if (m && m.index + m[0].length > tail.length - text.length - 1) {
        pulse(st, ms);
        reactCool = now + ms + 1600;
        tail = "";
        break;
      }
    }
  }

  // ---------- итоговая реакция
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
    let best = "", v = 0;
    for (const k in s) if (s[k] > v) { v = s[k]; best = k; }
    held = "idle";
    pulse(best || "smirk", best === "smirk" ? 4200 : best ? 3200 : 1600);
  }

  // ---------- кадр
  function frame(now) {
    requestAnimationFrame(frame);
    if (!faces.length || document.hidden) { last = now; return; }
    const dt = Math.min(0.1, (now - last) / 1000);
    last = now;
    const t = now / 1000;

    // 1) выражение
    const k = Math.min(1, (now - t0) / dur), e = ease(k);
    for (const key of ["lb", "rb", "m", "sy"]) for (let i = 0; i < to[key].length; i++) cur[key][i] = mix(from[key][i], to[key][i], e);
    cur.gx = mix(from.gx, to.gx, e); cur.gy = mix(from.gy, to.gy, e);

    // 2) речь: энергия затухает, рот открывается «слогами»
    speech *= Math.pow(0.12, dt);
    if (shown === "talk" && speech < 0.06 && !pulseTimer) go(held, 260);
    const syll = reduce ? 0 : speech * (0.55 + 0.45 * Math.abs(Math.sin(t * 17 + Math.sin(t * 5.1) * 2)));
    const open = syll * 11;

    // 3) мысль: скорость волны — от того, как быстро модель рассуждает
    thought *= Math.pow(0.35, dt);
    const thinking = shown === "think" || (held === "think" && !pulseTimer);
    wavePhase += dt * (thinking ? 2.2 + thought * 9 : 0);

    // 4) жизнь: дыхание, брови, моргание, взгляд
    const breath = reduce ? 0 : Math.sin(t * 1.5) * 0.9;
    const browL = reduce ? 0 : noise(t * 0.6, 1) * 1.1 + speech * Math.sin(t * 9) * 1.6;
    const browR = reduce ? 0 : noise(t * 0.6, 4) * 1.1 + speech * Math.sin(t * 9 + 1) * 1.6;
    if (now > nextBlink && !thinking) { blinkUntil = now + 120; nextBlink = now + 2200 + Math.random() * 4200; }
    const bl = now < blinkUntil ? 0.08 : 1;
    blink = [bl, now < winkUntil ? 0.08 : bl];
    if (!reduce) {
      if (shown === "work") {
        // читает: глаза бегут по строке и возвращаются в начало
        const p = (t * 0.9) % 1;
        lookTarget = [p < 0.8 ? -5 + p * 12.5 : 5 - (p - 0.8) * 50, Math.floor(t * 0.9) % 2 ? 1.5 : -0.5];
      } else if (speech > 0.2) {
        lookTarget = [2.5 + noise(t, 7) * 1.5, 2]; // говорит — смотрит на текст ответа
      } else if (pointer) {
        lookTarget = pointer;
      } else if (now > nextGlance) {
        lookTarget = [(Math.random() - 0.5) * 8, (Math.random() - 0.5) * 3];
        nextGlance = now + 1800 + Math.random() * 3500;
      }
      const ls = 1 - Math.pow(0.0005, dt);
      look = [mix(look[0], lookTarget[0], ls), mix(look[1], lookTarget[1], ls)];
    }

    for (const f of faces) {
      const L = (n, v, dy) => {
        n.setAttribute("x1", v[0].toFixed(2)); n.setAttribute("y1", (v[1] + dy).toFixed(2));
        n.setAttribute("x2", v[2].toFixed(2)); n.setAttribute("y2", (v[3] + dy).toFixed(2));
      };
      L(f.lb, cur.lb, breath * 0.5 - browL);
      L(f.rb, cur.rb, breath * 0.5 - browR);
      const m = cur.m, by = breath * 0.4;
      f.mouth.setAttribute("d", `M${m[0].toFixed(2)} ${(m[1] + by).toFixed(2)} C${m[2].toFixed(2)} ${(m[3] + by + open).toFixed(2)} ${m[4].toFixed(2)} ${(m[5] + by + open).toFixed(2)} ${m[6].toFixed(2)} ${(m[7] + by).toFixed(2)}`);
      f.eyes.forEach((ey, i) => {
        const sy = Math.max(0.08, cur.sy[i] * blink[i]);
        ey.g.setAttribute("transform", `translate(${(ey.cx + cur.gx + look[0]).toFixed(2)} ${(ey.cy + cur.gy + look[1] + breath * 0.3).toFixed(2)}) scale(1 ${sy.toFixed(3)})`);
      });
      // точки глаз: волна при раздумье, мерцание при речи
      if (thinking || speech > 0.05) {
        for (const dd of f.dots) {
          const w = thinking ? 0.5 + 0.5 * Math.sin(wavePhase * 2 - dd.k * 5) : 1 - speech * 0.25 * (0.5 + 0.5 * Math.sin(t * 13 + dd.k * 9));
          dd.d.setAttribute("opacity", (thinking ? 0.3 + 0.7 * w : w).toFixed(2));
          dd.d.setAttribute("r", (thinking ? R * (0.72 + 0.4 * w) : R).toFixed(2));
        }
        f.dotsDirty = true;
      } else if (f.dotsDirty) {
        for (const dd of f.dots) { dd.d.setAttribute("opacity", "1"); dd.d.setAttribute("r", R); }
        f.dotsDirty = false;
      }
    }
  }

  addEventListener("pointermove", (ev) => {
    if (!faces.length) return;
    const r = faces[0].svg.getBoundingClientRect();
    const dx = (ev.clientX - (r.left + r.width / 2)) / innerWidth, dy = (ev.clientY - (r.top + r.height / 2)) / innerHeight;
    pointer = [Math.max(-4, Math.min(4, dx * 10)), Math.max(-2.5, Math.min(2.5, dy * 6))];
    clearTimeout(pointerTimer);
    pointerTimer = setTimeout(() => { pointer = null; }, 2500);
  }, { passive: true });

  function mount(el, opt = {}) {
    if (!el) return null;
    const f = build(opt.size);
    el.appendChild(f.svg);
    faces.push(f);
    setClass(shown);
    return f.svg;
  }

  window.Face = {
    mount, set, pulse, feed, react,
    get state() { return held; },
  };
  requestAnimationFrame(frame);
})();
