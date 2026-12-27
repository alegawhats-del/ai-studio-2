/* Голос студии: диктовка в поле ввода, чтение ответов вслух и голосовой чат.

   Микрофон слушает браузер, звук уходит только на сервер студии, там распознаётся и сразу забывается. Конец фразы ловится по тишине.
   Ответ озвучивается по предложениям, пока модель ещё пишет. Заговорил поверх — голос замолкает и слушает. */
(function () {
  const RATE = 16000, FRAME = 1024;
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const prefs = Object.assign({ voice: "butler", speed: 1 }, (() => { try { return JSON.parse(localStorage.getItem("ap_voice") || "{}"); } catch (_) { return {}; } })());
  const savePrefs = () => { try { localStorage.setItem("ap_voice", JSON.stringify(prefs)); } catch (_) {} };
  let status = null, ctx = null;
  async function getStatus(fresh) {
    if (!status || fresh) { try { status = await api("/api/voice"); } catch (e) { status = null; throw e; } }
    if (status.voices.length && !status.voices.some((v) => v.id === prefs.voice)) prefs.voice = status.voices[0].id;
    return status;
  }
  function audio() {
    if (!ctx) ctx = new (window.AudioContext || window.webkitAudioContext)();
    if (ctx.state !== "running") ctx.resume().catch(() => {});
    return ctx;
  }
  const INSTALL = "cd /workspace/ai-studio-2 && ./scripts/install_voice.sh && ./ctl.sh restart app";
  const missing = () => toast(state.me && state.me.is_owner ? "Голос ещё не установлен. Команда — в Настройках → Голос" : "Голос на сервере ещё не установлен", true);

  /* ---------- микрофон ---------- */
  const WORKLET = `registerProcessor("mic-tap",class extends AudioWorkletProcessor{constructor(){super();this.b=new Float32Array(${FRAME});this.n=0}
    process(i){const c=i[0][0];if(c)for(let k=0;k<c.length;k++){this.b[this.n++]=c[k];if(this.n===${FRAME}){this.port.postMessage(this.b.slice());this.n=0}}return true}})`;
  async function openMic(onFrame) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error("Браузер не даёт доступ к микрофону. Открой студию по https");
    const ac = audio();
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } }); }
    catch (e) { throw new Error(e.name === "NotFoundError" ? "Микрофон не найден" : e.name === "NotAllowedError" ? "Доступ к микрофону запрещён. Разреши его: значок слева от адреса сайта" : "Микрофон не включился: " + e.message); }
    const src = ac.createMediaStreamSource(stream), mute = ac.createGain();
    mute.gain.value = 0; mute.connect(ac.destination);
    let node;
    try {
      const url = URL.createObjectURL(new Blob([WORKLET], { type: "text/javascript" }));
      if (!ac._tap) { await ac.audioWorklet.addModule(url); ac._tap = true; }
      URL.revokeObjectURL(url);
      node = new AudioWorkletNode(ac, "mic-tap");
      node.port.onmessage = (e) => onFrame(e.data, ac.sampleRate);
    } catch (_) {
      node = ac.createScriptProcessor(FRAME, 1, 1);
      node.onaudioprocess = (e) => onFrame(e.inputBuffer.getChannelData(0).slice(), ac.sampleRate);
    }
    src.connect(node); node.connect(mute);
    return { close() { try { src.disconnect(); node.disconnect(); mute.disconnect(); if (node.port) node.port.onmessage = null; } catch (_) {} stream.getTracks().forEach((t) => t.stop()); } };
  }
  const rms = (f) => { let s = 0; for (let i = 0; i < f.length; i++) s += f[i] * f[i]; return Math.sqrt(s / f.length); };
  function toWav(frames, rate) {
    const n = frames.reduce((a, f) => a + f.length, 0), all = new Float32Array(n);
    let o = 0; for (const f of frames) { all.set(f, o); o += f.length; }
    // понижаем до 16 кГц усреднением: простого пропуска отсчётов мало, шипящие превращаются в шум
    const k = rate / RATE, m = Math.floor(n / k), buf = new DataView(new ArrayBuffer(44 + m * 2));
    const str = (p, s) => { for (let i = 0; i < s.length; i++) buf.setUint8(p + i, s.charCodeAt(i)); };
    str(0, "RIFF"); buf.setUint32(4, 36 + m * 2, true); str(8, "WAVEfmt "); buf.setUint32(16, 16, true); buf.setUint16(20, 1, true); buf.setUint16(22, 1, true);
    buf.setUint32(24, RATE, true); buf.setUint32(28, RATE * 2, true); buf.setUint16(32, 2, true); buf.setUint16(34, 16, true); str(36, "data"); buf.setUint32(40, m * 2, true);
    for (let i = 0; i < m; i++) {
      const a = Math.floor(i * k), b = Math.max(a + 1, Math.min(n, Math.floor((i + 1) * k)));
      let s = 0; for (let j = a; j < b; j++) s += all[j];
      buf.setInt16(44 + i * 2, clamp(s / (b - a), -1, 1) * 32767, true);
    }
    return new Blob([buf], { type: "audio/wav" });
  }
  async function recognize(frames, rate) {
    const r = await fetch("/api/voice/stt", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "audio/wav" }, body: toWav(frames, rate) });
    if (!r.ok) { let m = "Не удалось распознать"; try { m = (await r.json()).detail || m; } catch (_) {} throw new Error(m); }
    return ((await r.json()).text || "").trim();
  }

  /* ---------- озвучка: предложения встают в очередь и звучат без пауз ---------- */
  const out = { gen: 0, items: [], playing: null, gain: null, an: null, buf: "", first: true, said: 0, limit: 0, raf: 0, onIdle: null, data: null };
  function chain() {
    const ac = audio();
    if (!out.gain) {
      out.gain = ac.createGain(); out.an = ac.createAnalyser(); out.an.fftSize = 512; out.data = new Float32Array(512);
      out.gain.connect(out.an); out.an.connect(ac.destination);
    }
    return ac;
  }
  const speaking = () => !!out.playing || out.items.length > 0;
  function duck(on) { if (out.gain) out.gain.gain.setTargetAtTime(on ? 0.12 : 1, ctx.currentTime, 0.04); }
  function cut() {  // замолчать и забыть всё, что не успел сказать
    out.gen++;
    out.items = []; out.buf = ""; out.first = true; out.said = 0;
    if (out.playing) { try { out.playing.onended = null; out.playing.stop(); } catch (_) {} out.playing = null; }
    if (window.speechSynthesis) speechSynthesis.cancel();
    duck(false);
    mouthOff();
    if (V.active && window.Face && Face.state === "talk") Face.set("idle");
    caption("");
  }
  function say(text) {
    text = text.trim();
    if (!/[\p{L}\p{N}]/u.test(text)) return;
    if (out.limit) {
      if (out.said > out.limit) return;
      out.said += text.length;
      if (out.said > out.limit) text += " Остальное на экране.";
    }
    out.items.push({ text, gen: out.gen, audio: null });
    pump();
  }
  async function load(it) {
    const r = await fetch("/api/voice/tts", postJSON({ text: it.text, voice: prefs.voice, speed: prefs.speed }));
    if (r.status === 204) return null;
    if (!r.ok) throw new Error("tts " + r.status);
    if (r.headers.get("X-Voice-Spare") && !out.spare) { out.spare = true; toast("Свой голос сейчас не запустился, говорю запасным", true); }
    return chain().decodeAudioData(await r.arrayBuffer());
  }
  function pump() {
    out.items.slice(0, 2).forEach((it) => { if (!it.audio) it.audio = load(it).catch(() => null); });
    if (out.playing || !out.items.length || out.waiting) return;
    const it = out.items[0];
    out.waiting = true;
    it.audio.then((b) => {
      out.waiting = false;
      if (it.gen !== out.gen) return pump();
      out.items.shift();
      if (!b) { if (!out.items.length) idle(); return pump(); }
      const ac = chain(), s = ac.createBufferSource();
      s.buffer = b; s.connect(out.gain);
      s.onended = () => { if (out.playing !== s) return; out.playing = null; if (out.items.length) pump(); else idle(); };
      out.playing = s;
      s.start();
      out.recent = ((out.recent || "") + " " + it.text).slice(-500);
      caption(it.text);
      if (window.Face) Face.set("talk");
      if (!out.raf) mouth();
      phase();
      pump();
    });
  }
  function mouth() {
    out.raf = 0;
    if (!out.playing) return;
    out.an.getFloatTimeDomainData(out.data);
    if (window.Face) Face.voice(clamp(rms(out.data) * 5.5, 0, 1));
    out.raf = requestAnimationFrame(mouth);
  }
  function mouthOff() { cancelAnimationFrame(out.raf); out.raf = 0; if (window.Face) Face.voice(V.active ? 0 : null); }
  function idle() {
    mouthOff();
    if (window.Face && Face.state === "talk") Face.set(state.busy ? "think" : "idle");
    out.said = 0;
    phase();
    if (out.onIdle) { const f = out.onIdle; out.onIdle = null; f(); }
  }
  /* из потока текста вырезаем законченные предложения. Код и документы вслух не читаем */
  function feed(text, end) {
    out.buf += text;
    out.buf = out.buf.replace(/(^|\n)(`{3,})[^\n]*\n[\s\S]*?\n\2[ \t]*(?=\n|$)/g, "$1");
    if (end) out.buf = splitActs(out.buf).text;
    const hidden = ACTS_RE.exec(out.buf);  // служебный список действий вслух не читаем
    const fence = out.buf.search(/(?:^|\n)`{1,}[^`]*$/);
    const open = /(?:^|\n)`{3,}/.exec(out.buf);
    let safe = open ? open.index : end || fence < 0 ? out.buf.length : fence;
    if (hidden && !end) safe = Math.min(safe, hidden.index);
    if (end && open) { out.buf = out.buf.slice(0, open.index); safe = out.buf.length; }
    for (;;) {
      const min = out.first ? (prefs.voice.startsWith("own:") ? 20 : 8) : 50, part = out.buf.slice(0, safe);
      const rx = /[.!?…]+["»)*_]*(?=\s)|\n+/g;
      let m, cutAt = -1;
      while ((m = rx.exec(part))) if (m.index + m[0].length >= min && !/(?:^|\s)(?:\d+|т|г|ул|им|др|пр|см|напр)\.$/i.test(part.slice(0, m.index + m[0].length).trimEnd())) { cutAt = m.index + m[0].length; break; }
      if (cutAt < 0 && part.length > 220) { const c = part.lastIndexOf(", ", 200); cutAt = c > 60 ? c + 1 : part.lastIndexOf(" ", 200); }
      if (cutAt <= 0) break;
      say(part.slice(0, cutAt)); out.first = false;
      out.buf = out.buf.slice(cutAt); safe -= cutAt;
    }
    if (end) { say(out.buf.slice(0, safe)); out.buf = ""; out.first = true; }
  }

  /* ---------- «прочитать вслух» под ответом ---------- */
  let reading = null;
  function stopReading() { if (!reading) return; reading.innerHTML = icon("volume"); reading.title = "Прочитать вслух"; reading.classList.remove("on"); reading = null; }
  async function read(text, btn) {
    const same = reading === btn;
    cut(); stopReading();
    if (same) return;
    audio();
    try { await getStatus(); } catch (e) { return toast(e.message, true); }
    reading = btn; btn.innerHTML = icon("stop"); btn.title = "Остановить"; btn.classList.add("on");
    out.limit = 0;
    if (!status.tts) {  // движка на сервере нет — читает голос браузера
      if (!window.speechSynthesis) { stopReading(); return missing(); }
      const u = new SpeechSynthesisUtterance(plainMarks(text).replace(/```[\s\S]*?```/g, " ").replace(/[*_`#>|]/g, " "));
      u.lang = "ru-RU"; u.onend = u.onerror = stopReading; speechSynthesis.speak(u);
      return;
    }
    out.onIdle = stopReading;
    feed(text, true);
    if (!speaking()) { out.onIdle = null; stopReading(); toast("Здесь нечего читать вслух"); }
  }

  /* ---------- диктовка ---------- */
  let dict = null;
  async function dictate() {
    const b = $("#micBtn");
    if (dict) return dict.stop();
    try { await getStatus(); } catch (e) { return toast(e.message, true); }
    if (!status.stt) return missing();
    cut(); stopReading();
    const frames = []; let rate = 48000, t0 = 0, closed = false;
    const me = dict = { stop: () => {}, cancel: () => {} };
    let mic;
    try { mic = await openMic((f, r) => { rate = r; frames.push(f); b.style.setProperty("--lv", clamp(rms(f) * 9, 0, 1).toFixed(2)); if (performance.now() - t0 > 590000) me.stop(); }); }
    catch (e) { dict = null; return toast(e.message, true); }
    t0 = performance.now();
    b.classList.add("rec"); b.innerHTML = icon("stop"); b.title = "Готово, вставить текст (Esc — отменить)";
    const tick = setInterval(() => { const s = Math.floor((performance.now() - t0) / 1000); $("#hint").textContent = `Говори, записываю ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; }, 250);
    const done = () => { closed = true; clearInterval(tick); mic.close(); dict = null; b.classList.remove("rec"); b.innerHTML = icon("mic"); b.title = "Надиктовать сообщение"; updateHint(); };
    me.cancel = () => { if (!closed) done(); };
    me.stop = async () => {
      if (closed) return;
      done();
      b.classList.add("wait");
      try {
        const text = await recognize(frames, rate);
        if (!text) toast("Не расслышал. Попробуй ещё раз, поближе к микрофону");
        else { input.value = (input.value.trim() ? input.value.replace(/\s+$/, "") + " " : "") + text; autosize(); input.dispatchEvent(new Event("input")); input.focus(); }
      } catch (e) { toast(e.message, true); }
      b.classList.remove("wait");
    };
  }

  /* ---------- голосовой чат ---------- */
  const V = { active: false, muted: false };
  let box = null, mic = null, mask = null, wake = null, draft = "", vad = null, stt = 0, approve = null, closing = 0;
  const q = (s) => box && box.querySelector(s);
  function caption(t) { const n = q(".vc-say"); if (n) n.textContent = t ? plainMarks(t) : ""; }
  function phase() {
    if (!V.active) return;
    const p = approve ? "approve" : vad && vad.on ? "hear" : stt ? "stt" : speaking() ? "speak" : state.busy ? "think" : V.muted ? "muted" : "listen";
    if (box.dataset.p === p) return;
    box.dataset.p = p;
    q(".vc-st").textContent = { approve: "Нужно твоё разрешение", hear: "Слушаю тебя", stt: "Разбираю", speak: "Говорю", think: "Думаю", muted: "Микрофон выключен", listen: "Говори" }[p];
    q(".vc-cut").hidden = !(p === "speak" || p === "think");
    if (window.Face && p !== "speak") Face.set({ hear: "ask", stt: "inspect", think: "think", approve: "ask" }[p] || "idle");
  }
  function newVad() { return { floor: 0.006, on: false, up: 0, down: 0, pre: [], buf: [], barge: false }; }
  function onFrame(f, rate) {
    if (!V.active || !vad) return;
    const lv = rms(f), ms = f.length / rate * 1000;
    box.style.setProperty("--lv", (V.muted ? 0 : clamp(lv * 9, 0, 1)).toFixed(2));
    if (V.muted || approve) { vad.on = false; vad.up = 0; vad.pre = []; return; }
    const loud = !!out.playing;
    // порог подстраивается под шум комнаты; пока звучит ответ, нужен голос погромче, чтобы не среагировать на колонки
    const thr = loud ? Math.max(0.03, vad.floor * 5) : Math.max(0.011, vad.floor * 3.2);
    if (!vad.on) {
      if (!loud) vad.floor = lv < vad.floor ? vad.floor * 0.8 + lv * 0.2 : vad.floor + Math.min(lv - vad.floor, 0.02) * 0.01;
      vad.pre.push(f); if (vad.pre.length * ms > (loud ? 1000 : 420)) vad.pre.shift();
      vad.up = lv > thr ? vad.up + ms : Math.max(0, vad.up - ms * 1.5);
      if (vad.up >= (loud ? 200 : 100)) { vad.on = true; vad.barge = speaking(); vad.buf = vad.pre.slice(); vad.pre = []; vad.down = 0; vad.up = 0; if (vad.barge) duck(true); phase(); }
      return;
    }
    vad.buf.push(f);
    vad.down = lv < thr * (loud ? 0.5 : 0.6) ? vad.down + ms : 0;
    const len = vad.buf.length * ms;
    if (vad.down >= 850 || len > 60000) { const buf = vad.buf, barge = vad.barge; vad = Object.assign(newVad(), { floor: vad.floor }); heard(buf, rate, barge); }
  }
  /* колонки попали в микрофон: распознали собственные слова студии */
  function isEcho(text) {
    const w = (t) => t.toLowerCase().match(/[\p{L}\p{N}]{3,}/gu) || [], mine = new Set(w(out.recent || "")), got = w(text);
    return got.length > 1 && got.filter((x) => mine.has(x)).length / got.length > 0.7;
  }
  async function heard(frames, rate, barge) {
    stt++; phase();
    let text = "";
    try { text = await recognize(frames, rate); } catch (e) { toast(e.message, true); }
    stt--;
    if (!V.active) return;
    if (!/[\p{L}\p{N}]{2,}/u.test(text) || (barge && isEcho(text))) { duck(false); return phase(); }  // кашель, стук, шум
    cut();
    q(".vc-me").textContent = text;
    if (/^(?:стоп|хватит|замолчи|помолчи|тихо|стой)[.!]*$/i.test(text)) { if (state.busy) stopReply(); return phase(); }
    if (/^(?:пока|до свидания|закончим|выключи голос|конец связи)[.!]*$/i.test(text)) return close();
    if (state.mode !== "text") setMode("text");
    out.limit = 1200;
    input.value = text;
    phase();
    send(state.busy).catch(() => {}).finally(phase);
  }
  async function open() {
    if (V.active) return close();
    audio();
    try { await getStatus(true); } catch (e) { return toast(e.message, true); }
    if (!(status.stt && status.tts)) return missing();
    if (dict) dict.cancel();
    cut(); stopReading();
    const me = ++closing;
    let m;
    try { m = await openMic(onFrame); } catch (e) { return toast(e.message, true); }
    if (me !== closing) return m.close();
    mic = m; V.active = true; V.muted = false; vad = newVad(); draft = input.value; input.value = "";
    box = el("div", "vc"); box.setAttribute("role", "dialog"); box.setAttribute("aria-label", "Голосовой чат");
    box.innerHTML = `<div class="vc-face"></div><div class="vc-st" aria-live="polite"></div><div class="vc-me"></div><div class="vc-say"></div><div class="vc-ap" hidden></div>
      <div class="vc-bar"><button class="vc-b vc-mute" type="button"></button><button class="vc-b vc-cut" type="button" hidden></button><button class="vc-b vc-end" type="button"></button></div>`;
    const b = (s, ic, t, fn) => { const n = q(s); n.innerHTML = icon(ic) + `<span>${t}</span>`; n.setAttribute("aria-label", t); n.onclick = fn; };
    b(".vc-mute", "mic", "Микрофон", () => { V.muted = !V.muted; if (vad) { vad.on = false; vad.up = 0; } q(".vc-mute").classList.toggle("off", V.muted); q(".vc-mute .ico").outerHTML = icon(V.muted ? "micoff" : "mic"); phase(); });
    b(".vc-cut", "stop", "Прервать", () => { cut(); if (state.busy) stopReply(); phase(); });
    b(".vc-end", "x", "Закончить", close);
    document.body.appendChild(box);
    const holder = q(".vc-face");
    if (state.me.face !== "neon" && window.Face3D) mask = Face3D.mount(holder, { stars: true });
    if (!mask && window.Face) Face.mount(holder);
    holder.classList.toggle("neon", !mask);
    if (window.Face) Face.voice(0);
    try { wake = await navigator.wakeLock.request("screen"); } catch (_) {}
    phase();
    api("/api/voice/warm", { json: { text: "", voice: prefs.voice } }).catch((e) => toast(e.message, true));
    checkApprove();
  }
  function close() {
    closing++;
    if (!V.active) return;
    V.active = false;
    if (mic) mic.close(); mic = null; vad = null; approve = null;
    cut();
    if (mask) mask.destroy(); mask = null;
    if (box) box.remove(); box = null;
    if (wake) wake.release().catch(() => {}); wake = null;
    if (window.Face) { Face.voice(null); Face.set(state.busy ? "think" : "idle"); }
    input.value = draft; draft = ""; autosize(); updateSendBtn();
    scrollBottom(true);
  }
  /* модель просит разрешение: показываем, на что, и ждём нажатия. Голосом разрешить нельзя: распознавание может ошибиться */
  function checkApprove() {
    const c = [...document.querySelectorAll("#thread .approve")].pop(), ap = q(".vc-ap");
    if (!c || state.busy) { approve = null; if (ap) ap.hidden = true; return phase(); }
    approve = c; ap.hidden = false; ap.innerHTML = "";
    ap.append(el("b", "", (c.querySelector(".approve-head") || c).textContent.trim()));
    const pre = c.querySelector("pre"); if (pre) ap.append(el("pre", "", pre.textContent.slice(0, 1200)));
    const row = el("div", "row"), btns = [...c.querySelectorAll("button")].filter((x) => /^(Разрешить|Всегда|Отклонить)/.test(x.textContent.trim()));
    for (const x of btns) { const y = el("button", x.className, x.textContent.trim()); y.type = "button"; y.onclick = () => { approve = null; ap.hidden = true; cut(); x.click(); setTimeout(phase, 50); }; row.append(y); }
    ap.append(row);
    phase();
  }

  /* ---------- связь с потоком ответа (app.js) ---------- */
  V.onText = (t) => { if (V.active) { if (out.limit === 0) out.limit = 1200; feed(t, false); phase(); } };
  V.onPart = (p) => {
    if (!V.active) return;
    if (p.type === "user_note") cut();
    else if (p.type === "tool") { if (out.buf.trim()) feed("", true); }  // перед работой договариваем начатую фразу
    phase();
  };
  V.onEnd = (type) => {
    if (!V.active) return;
    feed("", true);
    if (type === "awaiting") say("Нужно твоё разрешение, посмотри на экран.");
    else if (type === "error") say("Ответ прервался с ошибкой, подробности в чате.");
    setTimeout(() => { if (V.active) checkApprove(); }, 80);
    const t = setInterval(() => { if (!V.active || !state.busy) { clearInterval(t); phase(); } }, 150);
  };
  V.read = read; V.open = open; V.close = close;

  /* ---------- настройки ---------- */
  function ownForm(body) {
    const d = el("details", "vs-own"); d.append(el("summary", "", "Добавить свой голос"));
    if (!status.hd) {
      const m = el("div", "md");
      renderMarkdown(m, "Нужен движок живой речи, он работает на видеокарте. Команда сама проверит память: если её мало, остановится и ничего не изменит.\n\n```bash\ncd /workspace/ai-studio-2 && ./scripts/install_voice_hd.sh && ./ctl.sh restart app\n```");
      d.append(m); return d;
    }
    const name = el("input", "field"); name.placeholder = "Мориарти"; name.maxLength = 40;
    const file = el("input"); file.type = "file"; file.accept = "audio/*,.wav,.mp3,.m4a,.ogg";
    const ok = el("input"); ok.type = "checkbox";
    const lab = el("label", "vs-ok"); lab.append(ok, el("span", "", "Это мой голос, или человек согласен, чтобы его копировали"));
    const go = el("button", "btn btn-accent", "Добавить голос"); go.type = "button";
    go.onclick = async () => {
      if (!file.files[0]) return toast("Выбери запись", true);
      if (!ok.checked) return toast("Подтверди, что голос можно копировать", true);
      const fd = new FormData(); fd.append("file", file.files[0]); fd.append("name", name.value.trim() || "Мориарти"); fd.append("consent", "1");
      go.disabled = true; go.textContent = "Готовлю образец…";
      try {
        const r = await fetch("/api/voice/own", { method: "POST", credentials: "same-origin", body: fd }), j = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(j.detail || "Не получилось добавить голос");
        prefs.voice = j.id; savePrefs(); toast("Голос добавлен и выбран"); return V.renderSettings(body);
      } catch (e) { toast(e.message, true); }
      go.disabled = false; go.textContent = "Добавить голос";
    };
    d.append(el("p", "help", "Запись от 8 до 15 секунд: один человек, без музыки и шума. Лишнее обрежется само. Добавленный голос смогут выбрать все пользователи студии."), field("Название", name), field("Запись", file), lab, go);
    return d;
  }
  V.renderSettings = async (body) => {
    body.innerHTML = "";
    const f = el("div", "form"); body.appendChild(f);
    try { await getStatus(true); } catch (e) { return toast(e.message, true); }
    if (!(status.stt && status.tts)) {
      f.appendChild(el("p", "help", state.me.is_owner ? "Голос ещё не установлен. Выполни на сервере одну команду: скачается около 300 МБ. Всё работает на процессоре, видеокарту не занимает." : "Голос на сервере ещё не установлен."));
      if (state.me.is_owner) { const m = el("div", "md"); renderMarkdown(m, "```bash\n" + INSTALL + "\n```"); f.appendChild(m); }
      return;
    }
    f.appendChild(el("p", "help", "Микрофон у поля ввода превращает речь в текст. Кнопка с волной открывает голосовой чат. Динамик под ответом читает его вслух. Записи обрабатывает только сервер студии и не хранит их."));
    const list = el("div", "vs-list"); f.appendChild(list);
    const draw = () => {
      list.innerHTML = "";
      for (const v of status.voices) {
        const row = el("div", "vs-row" + (prefs.voice === v.id ? " on" : ""));
        const pick = el("button", "vs-pick"); pick.type = "button"; pick.setAttribute("aria-pressed", prefs.voice === v.id);
        pick.append(el("b", "", v.title), el("span", "", v.hint));
        pick.onclick = () => { prefs.voice = v.id; savePrefs(); draw(); demo(); };
        if (v.own && state.me.is_owner) row.append(pick, iconBtn("trash", "Удалить голос", async () => {
          if (!(await dialog({ text: `Удалить голос «${v.title}»? Образец сотрётся с сервера.`, ok: "Удалить", danger: true }))) return;
          try { await api("/api/voice/own/" + v.id.slice(4), { method: "DELETE" }); if (prefs.voice === v.id) { prefs.voice = "butler"; savePrefs(); } V.renderSettings(body); } catch (e) { toast(e.message, true); }
        }));
        const play = el("button", "btn btn-sm", "Прослушать"); play.type = "button"; play.onclick = () => demo(v.id);
        if (!pick.parentNode) row.append(pick); row.append(play); list.appendChild(row);
      }
    };
    const demo = (id = prefs.voice) => { const old = prefs.voice; cut(); stopReading(); audio(); out.limit = 0; prefs.voice = id; const it = { text: "Добрый день. Все системы работают нормально. Чем займёмся сегодня?", gen: out.gen, audio: null }; it.audio = load(it).catch(() => { toast("Не удалось озвучить", true); return null; }); prefs.voice = old; out.items.push(it); pump(); };
    draw();
    if (state.me.is_owner) f.appendChild(ownForm(body));
    const sp = dropdown({ value: String(prefs.speed), cls: "field", title: "Скорость речи", options: [["0.85", "Медленнее"], ["1", "Обычная"], ["1.15", "Быстрее"], ["1.3", "Ещё быстрее"]] });
    sp.onchange = () => { prefs.speed = Number(sp.value) || 1; savePrefs(); demo(); };
    f.appendChild(field("Скорость речи", sp));
  };

  $("#micBtn").onclick = dictate;
  $("#voiceBtn").onclick = open;
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !(V.active || dict)) return;
    e.stopImmediatePropagation(); e.preventDefault();
    if (dict) dict.cancel(); else close();
  }, true);
  document.addEventListener("visibilitychange", async () => { if (V.active && !document.hidden) { audio(); try { wake = await navigator.wakeLock.request("screen"); } catch (_) {} } });
  V._t = { feed, out, prefs };
  window.Voice = V;
})();
