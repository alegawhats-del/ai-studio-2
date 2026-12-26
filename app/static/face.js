/* Лицо студии: живая неоновая мордочка (SVG + JS, без библиотек).

   Каждый кадр складывается из слоёв, и ни один из них не повторяется по кругу:
     • выражение — idle, think, work, focus, inspect, skeptic, talk, ask, smirk, happy, angry, sad; перетекают одно в другое;
     • голова — следит за курсором: сдвиг и наклон на пружине, с перелётом и успокоением, как у живого;
     • глаза — прыгают к цели рывками (саккады), при курсоре рядом «зрачки» расширяются и брови поднимаются;
     • жизнь — случайные события вместо циклов: взгляды в сторону, вскинутая бровь, полуулыбка, прищур, двойное моргание,
       дыхание с плавающим темпом;
     • речь — рот открывается слогами под поток текста (случайные цели, а не синус), пауза — рот закрывается;
     • мысль — волна по точкам глаз со скоростью рассуждения; у Архитектора идёт по диагонали и медленнее, у Агента — бегает строками;
     • роль — кто сейчас работает: Архитектор светится фиолетовым, Агент — лаймовым, в покое лицо голубое.

     Face.mount(el, {size})   Face.set(state)   Face.pulse(state, ms)   Face.feed(text, kind)
     Face.react(text)         Face.role("architect" | "agent" | null)    Face.state */
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const W = 200, H = 140, CX = 100, CY = 70;
  const EYES = [[54, 66], [144, 66]];
  const ROWS = [4, 5, 6, 5, 4], DX = 8.7, DY = 8.2, R = 3.35;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const rnd = (a, b) => a + Math.random() * (b - a);
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const mix = (a, b, k) => a + (b - a) * k;
  const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);

  const E = {
    idle:    { lb: [20, 21, 70, 38], rb: [128, 38, 178, 21], m: [46, 101, 78, 122, 138, 121, 172, 91], sy: [1, 1], gx: 0, gy: 0 },
    think:   { lb: [24, 34, 70, 39], rb: [128, 39, 174, 34], m: [78, 110, 92, 112, 108, 112, 122, 108], sy: [0.62, 0.62], gx: -3, gy: -4 },
    work:    { lb: [24, 29, 70, 39], rb: [128, 39, 174, 29], m: [68, 108, 88, 114, 112, 114, 132, 106], sy: [0.85, 0.85], gx: 0, gy: 1 },
    focus:   { lb: [24, 32, 70, 42], rb: [128, 42, 174, 32], m: [72, 110, 90, 113, 110, 113, 128, 109], sy: [0.7, 0.7], gx: 0, gy: 2 },
    inspect: { lb: [24, 34, 70, 40], rb: [126, 30, 178, 14], m: [70, 112, 90, 112, 112, 110, 132, 106], sy: [0.72, 0.95], gx: 2, gy: 0 },
    skeptic: { lb: [24, 36, 70, 40], rb: [126, 28, 178, 16], m: [66, 114, 88, 110, 114, 112, 136, 116], sy: [0.7, 0.9], gx: 0, gy: 1 },
    talk:    { lb: [22, 25, 70, 37], rb: [128, 37, 176, 25], m: [54, 104, 82, 120, 118, 120, 146, 102], sy: [1, 1], gx: 0, gy: 0 },
    ask:     { lb: [22, 29, 70, 37], rb: [128, 24, 176, 13], m: [70, 110, 90, 110, 112, 110, 132, 110], sy: [1, 1], gx: 3, gy: -2 },
    smirk:   { lb: [20, 15, 72, 41], rb: [126, 41, 180, 13], m: [50, 106, 84, 124, 146, 118, 178, 84], sy: [0.9, 0.9], gx: 0, gy: 0 },
    happy:   { lb: [22, 18, 70, 24], rb: [128, 24, 176, 18], m: [40, 98, 68, 134, 130, 134, 158, 98], sy: [0.8, 0.8], gx: 0, gy: 0 },
    angry:   { lb: [24, 14, 72, 46], rb: [128, 46, 176, 14], m: [62, 120, 84, 104, 116, 104, 138, 120], sy: [0.78, 0.78], gx: 0, gy: 0 },
    sad:     { lb: [24, 40, 70, 28], rb: [130, 28, 176, 40], m: [66, 118, 88, 106, 112, 106, 134, 118], sy: [0.9, 0.9], gx: 0, gy: 3 },
  };
  // цвета ролей: покой — голубой, Архитектор — фиолетовый, Агент — лаймовый, злость — красный
  const COLORS = { idle: [60, 202, 255], architect: [167, 139, 250], agent: [198, 242, 78], angry: [255, 90, 110] };

  const faces = [];
  const live = { users: 0, /* сколько объёмных лиц берут отсюда мимику */ shown: "idle", role: null, speech: 0, mouth: 0, wave: 0, thinking: false, blink: [1, 1], ex: 0, ey: 0 };
  let voiceLevel = null;  // громкость озвучки 0..1: рот двигается под настоящий звук; null — как обычно, под поток текста
  const clone = (e) => ({ lb: [...e.lb], rb: [...e.rb], m: [...e.m], sy: [...e.sy], gx: e.gx, gy: e.gy });
  let cur = clone(E.idle), from = clone(E.idle), to = clone(E.idle), t0 = 0, dur = 1;
  let held = "idle", shown = "idle", pulseTimer = 0, roleName = null, roleTimer = 0;
  let speech = 0, mouthT = 0, mouthTarget = 0, mouthNext = 0, thought = 0, wave = 0, last = performance.now();
  let blinkUntil = 0, nextBlink = performance.now() + rnd(1500, 4000), doubleAt = 0, winkUntil = 0;
  // пружины: голова (сдвиг и наклон) и взгляд
  const spring = () => ({ x: 0, v: 0, t: 0 });
  const hx = spring(), hy = spring(), tilt = spring(), ex = spring(), ey = spring(), brow = spring(), dil = spring(), smile = spring();
  let pointer = null, pointerAt = 0, near = 0;
  let glanceUntil = 0, glance = [0, 0], nextEvent = performance.now() + rnd(2000, 5000);
  let browFlick = [0, 0], browFlickUntil = 0, squintUntil = 0, breathRate = 1.4, breathPhase = 0;
  let color = [...COLORS.idle], colorTarget = COLORS.idle;
  let tail = "", reactCool = 0, micro = [0, 0], microAt = 0;

  function step(s, k, d, dt) {  // пружина к цели: жёсткость k, затухание d
    s.v += ((s.t - s.x) * k - s.v * d) * dt;
    s.x += s.v * dt;
  }

  // ---------- построение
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
      parent.appendChild(n);
      return n;
    };
    const head = mk("g", { class: "f-head" }, svg);
    const f = { svg, head, lb: mk("line", { class: "f-line" }, head), rb: mk("line", { class: "f-line" }, head), eyes: [], dots: [],
      mouth: mk("path", { class: "f-line f-mouth" }, head), colorKey: "" };
    EYES.forEach(([cx, cy], side) => {
      const g = mk("g", { class: "f-eye" }, head);
      let row = 0;
      for (const n of ROWS) {
        const y = (row - (ROWS.length - 1) / 2) * DY;
        for (let i = 0; i < n; i++) {
          const x = (i - (n - 1) / 2) * DX;
          const d = mk("circle", { cx: x, cy: y, r: R, class: "f-dot" }, g);
          f.dots.push({ d, x, y, side, k: (x + 30) / 60 + row * 0.12 + side * 0.35, row });
        }
        row++;
      }
      f.eyes.push({ g, cx, cy });
    });
    svg.addEventListener("click", () => { pulse(Math.random() < 0.5 ? "wink" : "smirk", 1400); dil.v += 6; });
    svg.addEventListener("pointerenter", () => { brow.v += 25; dil.v += 4; });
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
  // как выглядит «думает» и «работает» у каждой роли
  function styled(state) {
    if (state === "work" && roleName === "agent") return "focus";
    if (state === "think" && roleName === "architect") return "think";
    return state;
  }
  function show(state) {
    if (state === "wink") { winkUntil = performance.now() + 420; go("smirk", 220); return; }
    go(styled(state));
  }
  function set(state) {
    if (state !== "wink" && !E[state]) state = "idle";
    held = state;
    clearTimeout(pulseTimer); pulseTimer = 0;
    show(state);
  }
  function pulse(state, ms = 1800) {
    clearTimeout(pulseTimer);
    show(state);
    pulseTimer = setTimeout(() => { pulseTimer = 0; show(held === "idle" && speech > 0.15 ? "talk" : held); }, ms);
  }
  function role(name) {
    clearTimeout(roleTimer);
    roleName = name === "architect" || name === "agent" ? name : null;
    colorTarget = COLORS[roleName || "idle"];
    if (shown === "work" || shown === "focus" || shown === "think") go(styled(held), 260);
  }

  // ---------- поток ответа
  const LIVE = [
    [/ВЕРДИКТ[\s*_:：\-—]*ГОТОВ/i, "happy", 1800],
    [/ВЕРДИКТ[\s*_:：\-—]*ДОРАБОТ/i, "skeptic", 2200],
    [/уязвим|эксплойт|exploit|vulnerab|\bxss\b|sqli|инъекц|bypass|утечк|нашёл|нашел|поймал/i, "smirk", 1500],
    [/ошибк|не удалось|не получилось|traceback|exception|failed|критич/i, "angry", 1100],
    [/готово|работает|успешно|получилось|passed|✅|исправил|сделал/i, "happy", 1100],
    [/к сожалению|не могу|невозможно|unfortunately/i, "sad", 1100],
    [/хм+|странно|подозрительн|не уверен|проверю/i, "inspect", 1200],
  ];
  function feed(text, kind = "text") {
    if (!text) return;
    if (kind === "think") {
      thought = Math.min(1, thought + text.length / 60);
      if (held !== "think" && !pulseTimer) set("think");
    } else {
      speech = Math.min(1, speech + 0.25 + text.length / 50);
      if (held === "think" || held === "work") held = "idle";
      if (!pulseTimer && shown !== "talk") go("talk", 180);
    }
    tail = (tail + text).slice(-200);
    const now = performance.now();
    if (now < reactCool) return;
    for (const [rx, st, ms] of LIVE) {
      const m = tail.match(rx);
      if (m && m.index + m[0].length > tail.length - text.length - 1) {
        pulse(st, ms);
        if (st === "happy" || st === "smirk") dil.v += 5;
        reactCool = now + ms + 1600;
        tail = "";
        break;
      }
    }
  }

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
    clearTimeout(roleTimer);
    roleTimer = setTimeout(() => role(null), 4500);  // доработали — через пару секунд снова в покое
  }

  // ---------- случайная жизнь: события вместо циклов
  function lifeEvent(now) {
    const busy = held !== "idle" || speech > 0.2;
    const r = Math.random();
    if (r < 0.34) {  // взгляд в сторону и обратно
      glance = [rnd(-9, 9), rnd(-4, 3)];
      glanceUntil = now + rnd(500, 1500);
    } else if (r < 0.52) {  // вскинутая бровь
      browFlick = Math.random() < 0.5 ? [rnd(3, 6), 0] : [0, rnd(3, 6)];
      browFlickUntil = now + rnd(350, 700);
    } else if (r < 0.66 && !busy) {  // полуулыбка
      smile.v += rnd(18, 30);
    } else if (r < 0.78) {  // прищур
      squintUntil = now + rnd(400, 900);
    } else if (r < 0.9) {  // голова чуть меняет наклон
      tilt.v += rnd(-30, 30);
    } else {  // двойное моргание
      blinkUntil = now + 110; doubleAt = now + 260;
    }
    breathRate = clamp(breathRate + rnd(-0.25, 0.25), 1.0, 1.9);
    nextEvent = now + (busy ? rnd(3000, 7000) : rnd(1800, 5200));
  }

  // ---------- кадр
  function frame(now) {
    requestAnimationFrame(frame);
    for (let i = faces.length - 1; i >= 0; i--) if (!faces[i].svg.isConnected) faces.splice(i, 1);  // лицо убрали со страницы
    if ((!faces.length && !live.users) || document.hidden) { last = now; return; }
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    const t = now / 1000;

    // выражение
    const k = Math.min(1, (now - t0) / dur), e = ease(k);
    for (const key of ["lb", "rb", "m", "sy"]) for (let i = 0; i < to[key].length; i++) cur[key][i] = mix(from[key][i], to[key][i], e);
    cur.gx = mix(from.gx, to.gx, e); cur.gy = mix(from.gy, to.gy, e);

    if (!reduce) {
      if (now > nextEvent) lifeEvent(now);
      // курсор: куда смотреть и куда повернуть голову — относительно самого крупного видимого лица
      let r0 = null;
      for (const f of faces) { const r = f.svg.getBoundingClientRect(); if (r.width && (!r0 || r.width > r0.width)) r0 = r; }
      r0 = r0 || { left: 0, top: 0, width: 0, height: 0 };
      if (now > microAt) { micro = [rnd(-1.3, 1.3), rnd(-0.8, 0.8)]; microAt = now + rnd(250, 1100); }  // микросаккады: живые глаза не стоят на месте
      let tx = 0, ty = 0;
      const fresh = pointer && now - pointerAt < 6000;
      if (fresh) {
        const dx = pointer[0] - (r0.left + r0.width / 2), dy = pointer[1] - (r0.top + r0.height / 2);
        const dist = Math.hypot(dx, dy);
        tx = clamp(dx / 90, -1, 1); ty = clamp(dy / 120, -1, 1);
        near = clamp(1 - dist / 260, 0, 1);
      } else near = 0;
      const working = shown === "work" || shown === "focus";
      if (working) {  // Агент читает строки: глаза бегут слева направо и возвращаются
        const p = (t * (roleName === "agent" ? 1.3 : 0.9)) % 1;
        ex.t = p < 0.82 ? -7 + p * 17 : 7 - (p - 0.82) * 78; ey.t = (Math.floor(t * 1.3) % 3) - 1;
      } else if (now < glanceUntil) {
        ex.t = glance[0]; ey.t = glance[1];
      } else if (speech > 0.2) {
        ex.t = 3 + tx * 3; ey.t = 2.5;
      } else {
        ex.t = tx * 8; ey.t = ty * 5;
      }
      ex.t += micro[0]; ey.t += micro[1];
      hx.t = tx * 4.5; hy.t = ty * 3; tilt.t = tx * 4 + (shown === "inspect" || shown === "skeptic" ? 3 : 0) + (shown === "think" && roleName === "architect" ? -2 : 0);
      brow.t = near * 4 + (shown === "ask" ? 2 : 0);
      dil.t = near * 0.16 + (shown === "happy" ? 0.08 : 0);
      smile.t = 0;
      step(ex, 380, 30, dt); step(ey, 380, 30, dt);   // глаза — быстро, рывками
      step(hx, 60, 11, dt); step(hy, 60, 11, dt); step(tilt, 50, 9, dt);  // голова — плавно, с перелётом
      step(brow, 120, 14, dt); step(dil, 90, 12, dt); step(smile, 70, 10, dt);
    }

    // речь: слоги — случайные цели раз в 70–150 мс, сглаженные
    speech *= Math.pow(0.12, dt);
    if (shown === "talk" && speech < 0.06 && !pulseTimer) go(held, 260);
    if (now > mouthNext) { mouthTarget = speech * rnd(0.25, 1); mouthNext = now + rnd(70, 150); }
    mouthT = mix(mouthT, voiceLevel === null ? mouthTarget : voiceLevel, 1 - Math.pow(voiceLevel === null ? 0.0001 : 1e-9, dt));
    if (voiceLevel !== null) speech = Math.max(speech, voiceLevel * 0.7);
    const open = reduce ? 0 : mouthT * 11;

    // мысль
    thought *= Math.pow(0.35, dt);
    const thinking = shown === "think" || shown === "inspect" || (held === "think" && !pulseTimer);
    wave += dt * (thinking ? (roleName === "architect" ? 1.6 : 2.4) + thought * 8 : 0);

    // дыхание с плавающим темпом
    breathPhase += dt * breathRate;
    const breath = reduce ? 0 : Math.sin(breathPhase) * 0.9;

    // моргание: случайные интервалы, иногда двойное
    if (now > nextBlink && !thinking) { blinkUntil = now + 115; if (Math.random() < 0.2) doubleAt = now + 280; nextBlink = now + rnd(1800, 6500); }
    if (doubleAt && now > doubleAt) { blinkUntil = now + 100; doubleAt = 0; }
    const bl = now < blinkUntil ? 0.08 : 1;
    const sq = now < squintUntil ? 0.72 : 1;
    const blink = [bl * sq, (now < winkUntil ? 0.08 : bl) * sq];
    const flick = now < browFlickUntil ? browFlick : [0, 0];

    // цвет роли
    let ck = shown === "angry" ? COLORS.angry : colorTarget;
    for (let i = 0; i < 3; i++) color[i] = mix(color[i], ck[i], 1 - Math.pow(0.02, dt));
    const dim = document.documentElement.dataset.theme === "light" ? 0.72 : 1;  // на светлой теме цвета темнее, иначе не видно
    const rgb = color.map((v) => Math.round(v * dim)).join(",");

    // то же состояние — для второй маски (face3d.js)
    live.shown = shown; live.role = roleName; live.speech = speech; live.mouth = reduce ? 0 : mouthT; live.wave = wave;
    live.thinking = thinking; live.blink = blink; live.ex = now < glanceUntil || shown === "work" || shown === "focus" ? ex.x : 0; live.ey = 0;

    const s = smile.x;
    for (const f of faces) {
      if (f.colorKey !== rgb) {
        f.svg.style.setProperty("--face", `rgb(${rgb})`);
        f.svg.style.setProperty("--face-glow", `rgba(${rgb},.55)`);
        f.colorKey = rgb;
      }
      f.head.setAttribute("transform", `translate(${hx.x.toFixed(2)} ${(hy.x + breath * 0.4).toFixed(2)}) rotate(${tilt.x.toFixed(2)} ${CX} ${CY})`);
      const L = (n, v, dy) => {
        n.setAttribute("x1", v[0].toFixed(2)); n.setAttribute("y1", (v[1] + dy).toFixed(2));
        n.setAttribute("x2", v[2].toFixed(2)); n.setAttribute("y2", (v[3] + dy).toFixed(2));
      };
      L(f.lb, cur.lb, -brow.x - flick[0] - speech * Math.sin(t * 9) * 1.2);
      L(f.rb, cur.rb, -brow.x - flick[1] - speech * Math.sin(t * 9 + 1) * 1.2);
      const m = cur.m;
      f.mouth.setAttribute("d", `M${m[0].toFixed(2)} ${(m[1] - s * 0.18).toFixed(2)} C${m[2].toFixed(2)} ${(m[3] + open + s * 0.12).toFixed(2)} ${m[4].toFixed(2)} ${(m[5] + open + s * 0.12).toFixed(2)} ${m[6].toFixed(2)} ${(m[7] - s * 0.22).toFixed(2)}`);
      f.eyes.forEach((ey_, i) => {
        const sy = Math.max(0.08, cur.sy[i] * blink[i]);
        ey_.g.setAttribute("transform", `translate(${(ey_.cx + cur.gx + ex.x).toFixed(2)} ${(ey_.cy + cur.gy + ey.x).toFixed(2)}) scale(${(1 + dil.x).toFixed(3)} ${(sy * (1 + dil.x)).toFixed(3)})`);
      });
      if (thinking || speech > 0.05) {
        const arch = roleName === "architect";
        for (const dd of f.dots) {
          const ph = arch ? dd.k * 4 + dd.row * 0.9 : dd.k * 5;
          const w = thinking ? 0.5 + 0.5 * Math.sin(wave * 2 - ph) : 1 - speech * 0.25 * (0.5 + 0.5 * Math.sin(t * 13 + dd.k * 9));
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

  addEventListener("pointermove", (ev) => { pointer = [ev.clientX, ev.clientY]; pointerAt = performance.now(); }, { passive: true });
  document.addEventListener("pointerleave", () => { pointerAt = 0; });

  function mount(el, opt = {}) {
    if (!el) return null;
    const f = build(opt.size);
    el.appendChild(f.svg);
    faces.push(f);
    setClass(shown);
    return f.svg;
  }

  window.Face = {
    mount, set, pulse, feed, react, role, live,
    voice(level) { voiceLevel = level; },
    get state() { return held; },
    get roleName() { return roleName; },
  };
  requestAnimationFrame(frame);
})();
