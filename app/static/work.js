/* Рабочая панель справа от чата: Терминал, Браузер, Превью, Файлы.
   Всё общее с ИИ: в терминале вы работаете в одной сессии, браузер агента виден вживую и им можно управлять,
   превью показывает сайт и отправляет замечания в чат, правки в редакторе ИИ видит на следующем шаге.
   Панель следует за открытым чатом: у чатов одного проекта общие терминал и файлы (общая папка). */
(function () {
  const W = { open: false, tab: "term", chatId: null, inited: {} };
  const ss = { get(k) { try { return sessionStorage.getItem(k); } catch (_) { return null; } }, set(k, v) { try { sessionStorage.setItem(k, v); } catch (_) {} } };
  const ls = { get(k) { try { return localStorage.getItem(k); } catch (_) { return null; } }, set(k, v) { try { localStorage.setItem(k, v); } catch (_) {} } };
  const wsUrl = (p) => (location.protocol === "https:" ? "wss://" : "ws://") + location.host + p;
  const panel = $("#work"), body = $("#workBody");
  const light = () => document.documentElement.dataset.theme === "light";

  /* ---------------- каркас ---------------- */
  function setOpen(on) {
    W.open = on;
    panel.hidden = !on;
    document.body.classList.toggle("work-open", on);
    $("#workBtn").classList.toggle("active", on);
    ss.set("ap_work", on ? "1" : "");
    if (on) { follow(true); showTab(W.tab); }
  }
  function showTab(t) {
    W.tab = t;
    ss.set("ap_work_tab", t);
    $$(".work-tabs button").forEach((b) => b.classList.toggle("active", b.dataset.wt === t));
    $$(".work-pane").forEach((p) => { p.hidden = p.dataset.wp !== t; });
    if (!state.chatId) { emptyNote(); return; }
    const init = { term: Term.init, browser: Brow.init, preview: Prev.init, files: Files.init }[t];
    if (!W.inited[t]) { W.inited[t] = true; init(); }
    ({ term: Term.shown, browser: Brow.shown, preview: Prev.shown, files: Files.shown }[t] || (() => {}))();
  }
  function emptyNote() {
    const p = $(`.work-pane[data-wp="${W.tab}"]`);
    if (p && !state.chatId) p.innerHTML = `<div class="work-empty">Открой или начни чат — панель работает в его рабочей папке.</div>`;
  }
  // панель следует за открытым чатом
  function follow(force) {
    if (!W.open) return;
    const id = state.chatId || null;
    if (!force && id === W.chatId) return;
    const prev = W.chatId;
    W.chatId = id;
    if (prev !== id) {
      Term.reset(); Brow.reset(); Prev.reset(); Files.reset();
      W.inited = {};
      $$(".work-pane").forEach((p) => { p.innerHTML = ""; });
    }
    showTab(W.tab);
  }
  setInterval(() => follow(false), 500);

  // ширина панели: перетаскивание за левый край
  (function resizer() {
    const h = $("#workResize");
    const setW = (w) => document.documentElement.style.setProperty("--work-w", Math.round(w) + "px");
    const saved = Number(ls.get("ap_work_w") || 0);
    if (saved) setW(Math.min(saved, innerWidth * 0.78));
    let x0 = 0, w0 = 0, cur = saved;
    const move = (e) => { cur = Math.max(360, Math.min(innerWidth * 0.78, w0 + (x0 - e.clientX))); setW(cur); };
    const up = () => { document.removeEventListener("pointermove", move); document.removeEventListener("pointerup", up); document.body.classList.remove("work-resizing"); ls.set("ap_work_w", String(Math.round(cur))); Term.fit(); };
    h.addEventListener("pointerdown", (e) => { x0 = e.clientX; w0 = panel.getBoundingClientRect().width; document.body.classList.add("work-resizing"); document.addEventListener("pointermove", move); document.addEventListener("pointerup", up); e.preventDefault(); });
  })();

  $("#workBtn").onclick = () => setOpen(!W.open);
  $("#workClose").onclick = () => setOpen(false);
  $$(".work-tabs button").forEach((b) => { b.onclick = () => showTab(b.dataset.wt); });
  W.tab = ss.get("ap_work_tab") || "term";
  window.Work = { open: (tab) => { if (tab) W.tab = tab; setOpen(true); }, isOpen: () => W.open };

  const pane = (t) => $(`.work-pane[data-wp="${t}"]`);
  const tool = (...kids) => { const d = el("div", "work-tool"); d.append(...kids.filter(Boolean)); return d; };
  const btn = (label, fn, cls = "btn btn-sm btn-ghost", title = "") => { const b = el("button", cls); b.type = "button"; b.innerHTML = label; if (title) b.title = title; b.onclick = fn; return b; };

  /* буфер обмена: работает и без https (запасной путь через скрытое поле) */
  function copyText(t) {
    if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(t).catch(() => fallbackCopy(t)); return; }
    fallbackCopy(t);
  }
  function fallbackCopy(t) {
    const ta = document.createElement("textarea");
    ta.value = t; ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); } catch (_) {}
    ta.remove();
  }
  async function readClip() {
    try {
      if (navigator.clipboard && navigator.clipboard.readText) return await navigator.clipboard.readText();
    } catch (_) {}
    toast("Браузер не дал прочитать буфер — вставь через Ctrl+V", true);
    return "";
  }

  /* ---------------- ТЕРМИНАЛ ---------------- */
  const Term = (function () {
    const sess = {}; // target -> {term, fit, ws, box}
    let cur = null, targets = [], bar, tabs, host, sel, warn, statePoll = 0, aiBtn;
    async function toggleAi() {
      const t = targets.find((x) => x.id === cur);
      if (!t || t.kind !== "server") return;
      const off = !(t.state && t.state.ai_off);
      if (off && !(await dialog({ text: `Отключить ИИ от сервера «${t.title}»? То, что он сейчас выполняет, прервётся (Ctrl+C), подключение закроется, и ИИ не сможет зайти туда снова, пока ты не нажмёшь «Вернуть ИИ».`, ok: "Отключить", danger: true }))) return;
      try {
        await api(`/api/servers/${t.id.slice(4)}/ai`, { json: { on: !off } });
        toast(off ? "ИИ отключён от сервера" : "ИИ снова может работать на сервере");
        if (off && sess[cur]) drop(cur);
        await loadTargets(); fillSelect(); drawTabs(); drawWarn();
      } catch (e) { toast(e.message, true); }
    }
    // предупреждение про единственное подключение к серверу
    function drawWarn() {
      if (!warn) return;
      const t = targets.find((x) => x.id === cur);
      if (aiBtn) aiBtn.hidden = !t || t.kind !== "server";
      if (!t || t.kind !== "server") { warn.hidden = true; return; }
      const st = t.state || {};
      aiBtn.textContent = st.ai_off ? "Вернуть ИИ" : "Отключить ИИ";
      aiBtn.className = st.ai_off ? "btn btn-sm btn-accent" : "btn btn-sm btn-danger";
      warn.hidden = false;
      warn.classList.toggle("busy", !!st.ai);
      warn.classList.toggle("off", !!st.ai_off);
      if (st.ai_off) {
        warn.innerHTML = `<b>ИИ отключён от сервера «${esc(t.title)}».</b> Он не может туда зайти, пока ты не нажмёшь «Вернуть ИИ». Подключение студии свободно — можно заходить своей программой. Работать здесь в терминале самому тоже можно.`;
        return;
      }
      warn.innerHTML = (st.ai
        ? `<b>Сейчас на сервере «${esc(t.title)}» работает ИИ.</b> Не подключайся к этому серверу из другой программы (PuTTY, Termius, MobaXterm, консоль хостера) — у сервера может быть только одно подключение, и ты собьёшь ИИ. Смотреть и помогать можно прямо здесь: это то же подключение.`
        : `<b>К серверу — одно подключение на всех.</b> Этот терминал, ты и ИИ работают в одном подключении. Пока ИИ работает на сервере, не заходи на него из другой программы (PuTTY, Termius, MobaXterm). Хочешь подключиться сам снаружи — сначала закрой здесь сессию кнопкой ✕, и не давай ИИ заданий на этот сервер, пока не отключишься.`);
    }
    function pollState() {
      clearInterval(statePoll);
      statePoll = setInterval(async () => {
        if (!W.open || W.tab !== "term" || document.hidden || !cur || !cur.startsWith("srv:")) return;
        try { const r = await api(`/api/term/targets?chat_id=${state.chatId}`); targets = r.targets || targets; drawWarn(); } catch (_) {}
      }, 5000);
    }
    function theme() {
      return light()
        ? { background: "#FBFBF9", foreground: "#1F2328", cursor: "#1F2328", selectionBackground: "#CFE3FF", black: "#1F2328", green: "#1A7F37", blue: "#0550AE", yellow: "#9A6700", red: "#CF222E", cyan: "#1B7C83", magenta: "#8250DF", white: "#6E7781", brightBlack: "#57606A" }
        : { background: "#0B0D12", foreground: "#E6E8EE", cursor: "#C6F24E", selectionBackground: "#2B3445", green: "#9BE36B", blue: "#7AA7FF", yellow: "#F5C451", red: "#FF6B7A", cyan: "#5FD7E6", magenta: "#C4A3FF" };
    }
    async function loadTargets() {
      try { const r = await api(`/api/term/targets?chat_id=${state.chatId}`); targets = r.targets || []; return r; } catch (e) { toast(e.message, true); return { targets: [], open: [] }; }
    }
    async function init() {
      const p = pane("term");
      p.innerHTML = "";
      sel = el("select", "field work-sel");
      sel.onchange = () => { if (sel.value === "__servers") { sel.value = cur || "local"; Servers.open(); } else open(sel.value); };
      tabs = el("div", "term-tabs");
      aiBtn = btn("Отключить ИИ", toggleAi, "btn btn-sm btn-danger", "Прервать то, что ИИ делает на этом сервере, закрыть подключение и не пускать ИИ обратно, пока не вернёшь");
      aiBtn.hidden = true;
      bar = tool(sel, tabs, aiBtn,
        btn(icon("refresh"), () => cur && restart(cur), "icon-btn", "Новая сессия: закрыть эту и открыть заново"),
        btn(icon("x"), () => cur && closeSess(cur), "icon-btn", "Закрыть сессию"));
      host = el("div", "term-host");
      warn = el("div", "term-warn"); warn.hidden = true;
      p.append(bar, warn, host);
      const r = await loadTargets();
      if (!targets.length) {
        bar.hidden = true;
        const box = el("div", "work-empty");
        box.innerHTML = "Добавь свой сервер — по SSH к нему будете подключаться и ты, и ИИ: можно дать задание «зайди на сервер и настрой…».<br><br>";
        box.append(btn("+ Добавить сервер", () => Servers.open(), "btn btn-accent"));
        host.append(box);
        return;
      }
      fillSelect();
      const want = (r.open || []).map((x) => x.target);
      const first = want.includes(ss.get("ap_term_t")) ? ss.get("ap_term_t") : (want[0] || targets[0].id);
      for (const t of want) if (t !== first) connect(t, false);
      open(first);
    }
    function fillSelect() {
      sel.innerHTML = "";
      for (const t of targets) sel.append(new Option((t.kind === "server" ? "Сервер: " : "") + t.title + (t.host ? ` (${t.host})` : ""), t.id));
      sel.append(new Option("Серверы: добавить или настроить…", "__servers"));
      if (cur) sel.value = cur;
    }
    function drawTabs() {
      tabs.innerHTML = "";
      for (const id of Object.keys(sess)) {
        const t = targets.find((x) => x.id === id) || { title: id };
        const b = el("button", "term-tab" + (id === cur ? " active" : "") + (sess[id].dead ? " dead" : ""), t.title);
        b.onclick = () => open(id);
        tabs.append(b);
      }
    }
    function connect(target, show) {
      if (sess[target]) return sess[target];
      const box = el("div", "term-box");
      box.hidden = !show;
      host.append(box);
      const term = new Terminal({ fontFamily: '"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace', fontSize: 13, lineHeight: 1.15,
        cursorBlink: true, scrollback: 5000, theme: theme(), allowProposedApi: false, convertEol: false });
      const fit = new FitAddon.FitAddon();
      term.loadAddon(fit);
      term.open(box);
      const s = { term, fit, box, ws: null, dead: false, target };
      sess[target] = s;
      const ws = new WebSocket(wsUrl(`/api/term/ws?chat_id=${state.chatId}&target=${encodeURIComponent(target)}`));
      ws.binaryType = "arraybuffer";
      s.ws = ws;
      ws.onmessage = (e) => {
        if (typeof e.data === "string") {
          const m = JSON.parse(e.data);
          if (m.t === "error") term.write(`\r\n\x1b[31m${m.text}\x1b[0m\r\n`);
          return;
        }
        term.write(new Uint8Array(e.data));
      };
      ws.onopen = () => { s.dead = false; doFit(s); drawTabs(); };
      ws.onclose = () => { s.dead = true; drawTabs(); term.write("\r\n\x1b[2m[нет связи с терминалом — нажми ⟳, чтобы переподключиться]\x1b[0m\r\n"); };
      term.onData((d) => { if (ws.readyState === 1) ws.send(JSON.stringify({ t: "in", d })); });
      // копирование и вставка: Ctrl+V / Ctrl+Shift+V / Shift+Insert — вставка из буфера,
      // Ctrl+C при выделенном тексте и Ctrl+Shift+C — копирование, правая кнопка — копировать выделенное или вставить
      const copySel = () => { const t = term.getSelection(); if (t) { copyText(t); term.clearSelection(); return true; } return false; };
      term.attachCustomKeyEventHandler((e) => {
        if (e.type !== "keydown") return true;
        const k = (e.key || "").toLowerCase(), mod = e.ctrlKey || e.metaKey;
        if ((mod && k === "v") || (e.shiftKey && k === "insert")) return false;   // браузер сам вставит (событие paste)
        if (mod && e.shiftKey && k === "c") { copySel(); e.preventDefault(); return false; }
        if (mod && k === "c" && term.hasSelection()) { copySel(); e.preventDefault(); return false; }
        if (e.metaKey && k === "c") return false;
        return true;
      });
      box.addEventListener("contextmenu", async (e) => {
        e.preventDefault();
        if (copySel()) return toast("Скопировано");
        const text = await readClip();
        if (text) { term.paste(text); term.focus(); }
      });
      term.onResize(({ cols, rows }) => { if (ws.readyState === 1) ws.send(JSON.stringify({ t: "resize", c: cols, r: rows })); });
      new ResizeObserver(() => doFit(s)).observe(box);
      drawTabs();
      return s;
    }
    function doFit(s) { if (!s.box.hidden && s.box.offsetWidth) { try { s.fit.fit(); } catch (_) {} } }
    function open(target) {
      cur = target;
      ss.set("ap_term_t", target);
      const s = connect(target, true);
      for (const [id, x] of Object.entries(sess)) x.box.hidden = id !== target;
      if (s.dead || (s.ws && s.ws.readyState > 1)) { drop(target); connect(target, true); }
      if (sel) sel.value = target;
      drawTabs();
      drawWarn();
      pollState();
      setTimeout(() => { const x = sess[target]; if (x) { doFit(x); x.term.focus(); } }, 30);
    }
    function drop(target) {
      const s = sess[target];
      if (!s) return;
      try { s.ws.close(); } catch (_) {}
      s.term.dispose(); s.box.remove();
      delete sess[target];
    }
    function restart(target) {
      const s = sess[target];
      if (s && s.ws.readyState === 1) { s.term.reset(); s.ws.send(JSON.stringify({ t: "restart" })); }
      else { drop(target); open(target); }
    }
    async function closeSess(target) {
      try { await api("/api/term/close", { json: { chat_id: state.chatId, target } }); } catch (_) {}
      drop(target);
      const rest = Object.keys(sess);
      if (rest.length) open(rest[0]); else { cur = null; drawTabs(); host.querySelectorAll(".work-empty").forEach((x) => x.remove()); host.append(el("div", "work-empty", "Сессия закрыта. Выбери, где открыть терминал, в списке сверху.")); }
    }
    function reset() { clearInterval(statePoll); for (const t of Object.keys(sess)) drop(t); cur = null; }
    function fit() { for (const s of Object.values(sess)) doFit(s); }
    async function refreshTargets() { if (!sel) return; if (bar.hidden) { init(); return; } await loadTargets(); fillSelect(); drawTabs(); }
    return { init, reset, fit, shown: fit, refreshTargets, open, retheme: () => { for (const s of Object.values(sess)) s.term.options.theme = theme(); } };
  })();

  /* ---------------- СЕРВЕРЫ (SSH) ---------------- */
  const Servers = (function () {
    function open() { openSheet([{ id: "servers", label: "Серверы", render }], "servers"); }
    /* выбрать файл ключа на компьютере и сохранить его. Возвращает ключ или null */
    function pickKey() {
      return new Promise((resolve) => {
        const f = el("input"); f.type = "file"; f.className = "key-file"; f.hidden = true;
        document.body.append(f);
        f.oncancel = () => { f.remove(); resolve(null); };
        f.onchange = async () => {
          const file = f.files[0]; f.remove();
          if (!file) return resolve(null);
          if (file.size > 20000) { toast("Слишком большой файл: это не SSH-ключ", true); return resolve(null); }
          try { resolve(await addSshKey(await file.text(), file.name)); } catch (e) { toast(e.message, true); resolve(null); }
        };
        f.click();
      });
    }
    async function render(b) {
      b.innerHTML = "";
      if (!state.me.is_owner) {
        const w = el("div", "term-warn boxed");
        w.innerHTML = "<b>Важно: к серверу может быть только одно подключение.</b> Когда даёшь ИИ задание на сервере — отключись от этого сервера в своей программе (PuTTY, Termius, MobaXterm, консоль хостера), иначе вы будете выбивать друг друга. Смотреть, что делает ИИ, и помогать ему — в панели «Терминал»: это то же подключение. Хочешь поработать сам через свою программу — дождись, пока ИИ закончит, и закрой сессию в панели кнопкой ✕.";
        b.append(w);
      }
      b.append(el("p", "muted", "Серверы, к которым ИИ и ты подключаетесь по SSH из панели «Терминал». Ключ хранится на сервере студии в зашифрованном виде и в разговор с моделью не попадает. Команды ИИ на сервере подтверждаешь ты, если не включить «без подтверждений»."));
      let d;
      let keys = [];
      try { [d, { keys }] = await Promise.all([api("/api/servers"), api("/api/ssh-keys")]); } catch (e) { b.append(el("div", "muted", e.message)); return; }
      const list = el("div", "srv-list");
      const form = (srv) => {
        const box = el("div", "srv-form");
        const f = (label, input) => { const w = el("label", "srv-field"); w.append(el("span", "", label), input); return w; };
        const name = el("input", "field"); name.value = srv ? srv.name : ""; name.placeholder = "СУОТО";
        const host = el("input", "field"); host.value = srv ? srv.host : ""; host.placeholder = "1.2.3.4 или домен";
        const port = el("input", "field"); port.type = "number"; port.value = srv ? srv.port : 22;
        const user = el("input", "field"); user.value = srv ? srv.username : "root";
        const mode = el("select", "field");
        if (srv) mode.append(new Option("Ключ: оставить как есть", ""));
        for (const k of keys) mode.append(new Option(`Ключ: «${k.name}»`, "key:" + k.id));
        mode.append(new Option("Ключ: загрузить из файла…", "file"), new Option("Ключ: создать новый (покажу публичную часть)", "generate"), new Option("Ключ: вставить текстом", "paste"));
        if (!keys.length && !srv) mode.value = "generate";
        let last = mode.value;
        const key = el("textarea", "field mono-field"); key.rows = 5; key.placeholder = "-----BEGIN OPENSSH PRIVATE KEY-----\n…"; key.hidden = true;
        mode.onchange = async () => {
          if (mode.value === "file") {
            mode.value = last;
            const k = await pickKey();
            if (k) {
              if (![...mode.options].some((o) => o.value === "key:" + k.id)) mode.prepend(new Option(`Ключ: «${k.name}»`, "key:" + k.id));
              mode.value = "key:" + k.id;
            }
          }
          last = mode.value;
          key.hidden = mode.value !== "paste";
        };
        const auto = el("label", "task-auto"); const cb = el("input"); cb.type = "checkbox"; cb.checked = !!(srv && srv.auto);
        auto.append(cb, el("span", "", "Команды ИИ на этом сервере без подтверждения"));
        const note = el("input", "field"); note.value = srv ? srv.note : ""; note.placeholder = "Заметка: что за сервер (необязательно)";
        const row = el("div", "srv-grid"); row.append(f("Имя", name), f("Адрес", host), f("Порт", port), f("Пользователь", user));
        const save = btn("Сохранить", async () => {
          const payload = { name: name.value, host: host.value, port: Number(port.value || 22), username: user.value, auto: cb.checked, note: note.value, key_mode: mode.value, private_key: key.value };
          if (mode.value.startsWith("key:")) Object.assign(payload, { key_mode: "saved", key_id: Number(mode.value.slice(4)), private_key: "" });
          const send = () => srv ? api(`/api/servers/${srv.id}`, { method: "PUT", json: payload }) : api("/api/servers", { json: payload });
          try {
            const r = await send().catch(async (e) => {
              if (payload.key_mode !== "paste" || !/под паролем/.test(e.message)) throw e;
              payload.passphrase = await dialog({ text: "Ключ защищён паролем. Введи пароль от ключа: он нужен один раз и не сохраняется", input: "", inputType: "password", ok: "Открыть ключ" });
              if (!payload.passphrase) throw e;
              return send();
            });
            toast("Сервер сохранён");
            await render(b);
            Term.refreshTargets();
            if (payload.key_mode === "generate") showPub(b, r.server);
          } catch (e) { toast(e.message, true); }
        }, "btn btn-accent");
        const cancel = btn("Отмена", () => render(b));
        const acts = el("div", "task-acts"); acts.append(save, cancel);
        box.append(row, mode, key, auto, note, acts);
        return box;
      };
      const top = el("div", "task-acts");
      top.append(btn("+ Добавить сервер", () => { list.prepend(form(null)); }, "btn btn-sm"),
        btn("+ Загрузить SSH-ключ", async () => { if (await pickKey()) render(b); }, "btn btn-sm"));
      b.append(top);
      if (keys.length) {
        const kl = el("div", "key-list");
        kl.append(el("h4", "form-h", "Мои SSH-ключи"));
        for (const k of keys) {
          const row = el("div", "key-row"), g = el("div", "key-g");
          g.append(el("b", "", k.name), el("span", "", `${k.kind} · ${k.fingerprint.slice(0, 19)}…` + (k.servers.length ? ` · серверы: ${k.servers.join(", ")}` : "")));
          row.append(g,
            btn("Публичная часть", () => navigator.clipboard.writeText(k.pub).then(() => toast("Публичная часть скопирована")), "btn btn-sm btn-ghost", "Скопировать строку для ~/.ssh/authorized_keys"),
            btn("Удалить", async () => {
              const used = k.servers.length ? ` Серверы, куда он уже добавлен (${k.servers.join(", ")}), продолжат по нему работать: чтобы закрыть и их, удали сам сервер.` : "";
              if (!(await dialog({ text: `Удалить ключ «${k.name}» из студии?${used}`, ok: "Удалить", danger: true }))) return;
              try { await api(`/api/ssh-keys/${k.id}`, { method: "DELETE" }); render(b); } catch (e) { toast(e.message, true); }
            }, "btn btn-sm btn-danger"));
          kl.append(row);
        }
        b.append(kl);
      }
      let headed = false;
      for (const s of d.servers) {
        if (s.foreign && !headed) { headed = true; list.append(el("h4", "form-h", "Серверы сотрудников")); }
        const card = el("div", "srv-card");
        card.innerHTML = `<div class="task-top"><span class="task-title">${esc(s.name)}${s.foreign ? ` <span class="task-meta">· ${esc(s.user)}</span>` : ""}</span><span class="task-meta">${esc(s.username)}@${esc(s.host)}:${s.port}${s.auto ? " · без подтверждений" : ""}${s.ai_off ? " · ИИ отключён" : ""}</span></div>${s.note ? `<div class="skill-desc">${esc(s.note)}</div>` : ""}`;
        const out = el("pre", "srv-out"); out.hidden = true;
        const acts = el("div", "task-acts");
        acts.append(
          btn("Проверить", async (e) => { e.target.disabled = true; out.hidden = false; out.textContent = "Подключаюсь…"; try { const r = await api(`/api/servers/${s.id}/test`, { method: "POST" }); out.textContent = (r.ok ? "✓ Работает\n" : "✗ Не подключается\n") + r.text; out.classList.toggle("bad", !r.ok); } catch (er) { out.textContent = er.message; } e.target.disabled = false; }),
          btn("Открыть терминал", () => { closeSheet(); Work.open("term"); setTimeout(() => Term.open(`srv:${s.id}`), 300); }),
          btn(s.ai_off ? "Вернуть ИИ" : "Отключить ИИ", async () => {
            if (!s.ai_off && !(await dialog({ text: `Отключить ИИ от сервера «${s.name}»? Его текущая команда прервётся, подключение закроется, и ИИ не зайдёт туда, пока не вернёшь.`, ok: "Отключить", danger: true }))) return;
            try { await api(`/api/servers/${s.id}/ai`, { json: { on: !!s.ai_off } }); toast(s.ai_off ? "ИИ снова может работать на сервере" : "ИИ отключён от сервера"); render(b); Term.refreshTargets(); } catch (e) { toast(e.message, true); }
          }, s.ai_off ? "btn btn-sm btn-accent" : "btn btn-sm"),
          btn("Публичный ключ", () => showPub(b, s)),
          btn("Изменить", () => card.replaceWith(form(s))),
          btn("Удалить", async () => { if (!(await dialog({ text: `Удалить сервер «${s.name}» из студии? На самом сервере ничего не изменится.`, ok: "Удалить", danger: true }))) return; await api(`/api/servers/${s.id}`, { method: "DELETE" }); render(b); Term.refreshTargets(); }, "btn btn-sm btn-danger"));
        card.append(acts, out);
        list.append(card);
      }
      if (!d.servers.length) list.append(el("div", "muted task-empty", "Серверов пока нет."));
      b.append(list);
    }
    function showPub(b, s) {
      const box = el("div", "srv-pub");
      const cmd = `mkdir -p ~/.ssh && echo '${s.pub}' >> ~/.ssh/authorized_keys && chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys`;
      box.innerHTML = `<b>Добавь ключ студии на сервер «${esc(s.name)}»</b><p class="muted">Проще всего — пароль от ${esc(s.username)}@${esc(s.host)}: студия один раз зайдёт по нему, добавит свой ключ и дальше будет входить по ключу. Пароль нигде не сохраняется.</p>`;
      const pass = el("input", "field"); pass.type = "password"; pass.placeholder = `Пароль ${s.username}`; pass.autocomplete = "off";
      const out = el("pre", "srv-out"); out.hidden = true;
      const go = btn("Добавить ключ по паролю", async () => {
        if (!pass.value) return toast("Введи пароль", true);
        go.disabled = true; out.hidden = false; out.classList.remove("bad"); out.textContent = "Подключаюсь…";
        try {
          const r = await api(`/api/servers/${s.id}/install-key`, { json: { password: pass.value } });
          out.textContent = (r.ok ? "✓ Готово\n" : "✗ Не получилось\n") + r.text; out.classList.toggle("bad", !r.ok);
          if (r.ok) { pass.value = ""; Term.refreshTargets(); }
        } catch (e) { out.textContent = e.message; out.classList.add("bad"); }
        go.disabled = false;
      }, "btn btn-sm btn-accent");
      pass.onkeydown = (e) => { if (e.key === "Enter") go.click(); };
      const row = el("div", "work-tool"); row.style.padding = "0"; row.style.border = "0"; row.append(pass, go);
      const pre = el("pre", "srv-out", cmd);
      const copy = btn(icon("copy") + "Скопировать", () => { navigator.clipboard.writeText(cmd).then(() => toast("Скопировано")); }, "btn btn-sm");
      box.append(row, out, el("p", "muted", "Или без пароля: зайди на сервер сам и выполни эту команду один раз, потом нажми «Проверить»:"), pre, copy);
      b.prepend(box);
      box.scrollIntoView({ behavior: "smooth" });
    }
    return { open };
  })();
  window.openServers = Servers.open;

  /* ---------------- БРАУЗЕР ---------------- */
  const Brow = (function () {
    let ws = null, img, stage, urlIn, takeBtn, statusEl, banner, st = { open: false }, url = null, lastMove = 0;
    function init() {
      const p = pane("browser");
      p.innerHTML = "";
      urlIn = el("input", "field work-url"); urlIn.placeholder = "Адрес или файл из рабочей папки (site/index.html)";
      urlIn.onkeydown = (e) => { if (e.key === "Enter") send({ t: "goto", url: urlIn.value }); };
      takeBtn = btn("Взять управление", () => send({ t: st.human ? "release" : "take" }), "btn btn-sm btn-accent");
      p.append(tool(
        btn(icon("back"), () => send({ t: "back" }), "icon-btn", "Назад"),
        btn(icon("refresh"), () => send({ t: "reload" }), "icon-btn", "Обновить"),
        urlIn, takeBtn));
      banner = el("div", "brow-banner"); banner.hidden = true;
      stage = el("div", "brow-stage");
      img = el("img", "brow-img"); img.alt = ""; img.draggable = false;
      stage.tabIndex = 0;
      statusEl = el("div", "brow-status", "Подключаюсь…");
      stage.append(img, statusEl);
      p.append(banner, stage);
      bindInput();
      connect();
    }
    function connect() {
      ws = new WebSocket(wsUrl(`/api/browser/ws?chat_id=${state.chatId}`));
      ws.binaryType = "blob";
      ws.onmessage = (e) => {
        if (typeof e.data !== "string") {
          const u = URL.createObjectURL(e.data);
          img.onload = () => { if (url) URL.revokeObjectURL(url); url = u; };
          img.src = u;
          statusEl.hidden = true;
          return;
        }
        const m = JSON.parse(e.data);
        if (m.t === "state") { st = m; draw(); }
        if (m.t === "error") toast(m.text, true);
      };
      ws.onclose = () => { statusEl.hidden = false; statusEl.textContent = "Нет связи с браузером. Открой вкладку заново."; };
    }
    function draw() {
      if (!st.open) {
        statusEl.hidden = false;
        statusEl.innerHTML = "Браузер ещё не открыт. Введи адрес сверху — или попроси ИИ открыть сайт, и ты увидишь его здесь.";
        img.removeAttribute("src");
      }
      if (st.url && document.activeElement !== urlIn) urlIn.value = st.url.startsWith("about:") ? "" : st.url;
      takeBtn.textContent = st.human ? "Отдать управление ИИ" : "Взять управление";
      takeBtn.classList.toggle("btn-accent", !st.human);
      stage.classList.toggle("human", !!st.human);
      banner.hidden = !st.handoff;
      if (st.handoff) {
        banner.innerHTML = `<b>ИИ просит:</b> ${esc(st.handoff)}`;
        if (!st.human) banner.append(btn("Взять управление", () => send({ t: "take" }), "btn btn-sm btn-accent"));
        else banner.append(el("span", "muted", " — когда закончишь, нажми «Отдать управление ИИ»."));
        if (!W.open || W.tab !== "browser") toast("ИИ просит помочь в браузере: " + st.handoff);
      }
    }
    function send(m) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(m)); }
    function pt(e) {
      const r = img.getBoundingClientRect();
      return { x: (e.clientX - r.left) / r.width * (st.w || 1366), y: (e.clientY - r.top) / r.height * (st.h || 860) };
    }
    const SPECIAL = { Enter: "Enter", Backspace: "Backspace", Tab: "Tab", Escape: "Escape", ArrowUp: "ArrowUp", ArrowDown: "ArrowDown", ArrowLeft: "ArrowLeft", ArrowRight: "ArrowRight", Delete: "Delete", Home: "Home", End: "End", PageUp: "PageUp", PageDown: "PageDown" };
    function bindInput() {
      img.addEventListener("click", (e) => { if (!st.human) return toast("Чтобы кликать, нажми «Взять управление»"); stage.focus(); send({ t: "click", ...pt(e) }); });
      img.addEventListener("dblclick", (e) => { if (st.human) send({ t: "click", ...pt(e), dbl: true }); });
      img.addEventListener("contextmenu", (e) => { if (st.human) { e.preventDefault(); send({ t: "click", ...pt(e), b: 2 }); } });
      img.addEventListener("mousemove", (e) => { if (!st.human) return; const now = Date.now(); if (now - lastMove > 120) { lastMove = now; send({ t: "move", ...pt(e) }); } });
      stage.addEventListener("wheel", (e) => { if (!st.human) return; e.preventDefault(); send({ t: "wheel", dy: e.deltaY }); }, { passive: false });
      stage.addEventListener("keydown", (e) => {
        if (!st.human) return;
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "v") return; // вставка — через paste
        e.preventDefault();
        if (SPECIAL[e.key]) return send({ t: "key", key: SPECIAL[e.key] });
        if (e.ctrlKey || e.metaKey) return send({ t: "key", key: (e.metaKey ? "Meta+" : "Control+") + e.key });
        if (e.key.length === 1) send({ t: "text", text: e.key });
      });
      stage.addEventListener("paste", (e) => { if (!st.human) return; const t = e.clipboardData.getData("text"); if (t) send({ t: "text", text: t }); e.preventDefault(); });
    }
    function reset() { if (ws) { try { ws.close(); } catch (_) {} } ws = null; st = { open: false }; }
    return { init, reset, shown: () => {} };
  })();

  /* ---------------- ПРЕВЬЮ ---------------- */
  const Prev = (function () {
    let frame, wrap, src, pathIn, portIn, srvSel, devSel, pinBtn, info, cur = null, pin = false, poll = 0, sig = "", lastY = 0;
    function init() {
      const p = pane("preview");
      p.innerHTML = "";
      src = el("select", "field work-sel");
      src.append(new Option("Файлы рабочей папки", "files"), new Option("Порт на сервере студии", "port"), new Option("Порт на удалённом сервере", "remote"));
      pathIn = el("input", "field"); pathIn.placeholder = "index.html"; pathIn.value = ss.get("ap_pv_path") || "index.html";
      portIn = el("input", "field pv-port"); portIn.type = "number"; portIn.placeholder = "3000"; portIn.value = ss.get("ap_pv_port") || "";
      srvSel = el("select", "field work-sel");
      const go = btn("Открыть", openIt, "btn btn-sm btn-accent");
      [pathIn, portIn].forEach((x) => { x.onkeydown = (e) => { if (e.key === "Enter") openIt(); }; });
      src.onchange = sync;
      devSel = el("select", "field work-sel pv-dev");
      devSel.append(new Option("Компьютер", "100%"), new Option("Планшет 768", "768"), new Option("Телефон 390", "390"));
      devSel.value = ss.get("ap_pv_dev") || "100%";
      devSel.onchange = () => { ss.set("ap_pv_dev", devSel.value); size(); };
      pinBtn = btn(icon("edit") + "Ткнуть и написать", () => setPin(!pin), "btn btn-sm", "Кликни по элементу на странице и напиши, что поправить — замечание уйдёт в чат");
      p.append(tool(src, pathIn, portIn, srvSel, go), tool(devSel, pinBtn,
        btn(icon("refresh"), () => reload(), "icon-btn", "Обновить"),
        btn(icon("globe"), () => cur && window.open(cur.url, "_blank", "noopener"), "icon-btn", "Открыть в новой вкладке")));
      info = el("div", "pv-info");
      wrap = el("div", "pv-wrap");
      frame = el("iframe", "pv-frame");
      frame.setAttribute("sandbox", "allow-scripts allow-forms allow-popups allow-modals allow-downloads");
      frame.setAttribute("referrerpolicy", "no-referrer");
      wrap.append(frame);
      p.append(info, wrap);
      info.textContent = "Покажу сайт из рабочей папки или запущенный на порту (например, после npm run dev в терминале).";
      sync();
      loadServers();
      if (ss.get("ap_pv_src") === "files" || !ss.get("ap_pv_src")) openIt(true);
    }
    async function loadServers() {
      srvSel.innerHTML = "";
      try { const d = await api("/api/servers"); for (const s of d.servers) srvSel.append(new Option(s.name + (s.foreign ? ` (${s.user})` : ""), s.id)); } catch (_) {}
      if (!srvSel.options.length) srvSel.append(new Option("Нет серверов", ""));
    }
    function sync() {
      const v = src.value;
      pathIn.hidden = v !== "files"; portIn.hidden = v === "files"; srvSel.hidden = v !== "remote";
    }
    async function openIt(quiet) {
      const v = src.value;
      ss.set("ap_pv_src", v);
      const payload = v === "files" ? { source: "files", path: pathIn.value || "index.html" } : { source: v, port: Number(portIn.value || 0), server_id: Number(srvSel.value || 0) };
      if (v === "files") ss.set("ap_pv_path", payload.path); else ss.set("ap_pv_port", String(payload.port));
      try {
        cur = await api(`/api/chats/${state.chatId}/preview`, { json: payload });
        cur.source = v;
        frame.src = cur.url;
        info.innerHTML = `Превью: <b>${esc(cur.label)}</b>` + (v === "files" ? " · обновляется само, когда файлы меняются" : "");
        size();
        startPoll();
      } catch (e) {
        if (quiet === true) info.textContent = "Сайта в рабочей папке пока нет. Когда ИИ сверстает его, укажи файл (например site/index.html) и нажми «Открыть».";
        else toast(e.message, true);
      }
    }
    function size() {
      const v = devSel.value;
      frame.style.width = v === "100%" ? "100%" : v + "px";
      wrap.classList.toggle("device", v !== "100%");
    }
    function reload() { if (cur) { const y = lastY; frame.src = cur.url; frame.onload = () => { if (y) frame.contentWindow.postMessage({ pv: "scroll", y }, "*"); setPin(pin); }; } }
    function setPin(on) {
      pin = on;
      pinBtn.classList.toggle("btn-accent", on);
      try { frame.contentWindow.postMessage({ pv: "pin", on }, "*"); } catch (_) {}
      if (on) info.textContent = "Кликни по элементу на странице — потом напишешь, что с ним сделать.";
    }
    // автообновление превью файлов, когда ИИ (или ты) меняет файлы
    function startPoll() {
      clearInterval(poll);
      sig = "";
      if (!cur || cur.source !== "files") return;
      poll = setInterval(async () => {
        if (!W.open || W.tab !== "preview" || document.hidden) return;
        try {
          const list = await api(`/api/chats/${state.chatId}/files`);
          const root = cur.root && cur.root !== "." ? cur.root + "/" : "";
          const s = list.filter((f) => !root || f.path.startsWith(root)).filter((f) => /\.(html?|css|js|mjs|json|svg|png|jpe?g|webp|gif|woff2?)$/i.test(f.path)).map((f) => f.path + ":" + f.mtime).join("|");
          if (sig && s !== sig) reload();
          sig = s;
        } catch (_) {}
      }, 2500);
    }
    addEventListener("message", async (e) => {
      if (!frame || e.source !== frame.contentWindow) return;
      const d = e.data || {};
      if (d.pv === "scrolled") lastY = d.y;
      if (d.pv === "ready") setTimeout(() => { if (pin) setPin(true); }, 50);
      if (d.pv !== "picked") return;
      setPin(false);
      const what = d.text ? `«${d.text.slice(0, 80)}»` : `<${d.tag}>`;
      const comment = await dialog({ text: `Что сделать с элементом ${what}?`, input: "", ok: "Отправить в чат" });
      if (!comment) return;
      const base = cur ? "/" + cur.label.split("/").pop() : "";
      const where = cur ? `${cur.label}${d.path && d.path !== "/" && d.path !== base ? " → " + d.path : ""}` : "";
      const msg = `[Замечание к превью ${where}, экран ${devSel.value === "100%" ? "компьютер" : devSel.value + " px"}]\n` +
        `Элемент: \`${d.selector}\`${d.text ? ` — текст «${d.text}»` : ""}\nКод элемента: \`\`\`html\n${d.html}\n\`\`\`\n${comment}`;
      const input = $("#input");
      input.value = msg;
      input.dispatchEvent(new Event("input"));
      send();
      toast(state.busy ? "Замечание в очереди: ИИ возьмёт после текущего ответа" : "Замечание отправлено в чат");
    });
    function reset() { clearInterval(poll); cur = null; pin = false; }
    return { init, reset, shown: () => {} };
  })();

  /* ---------------- ФАЙЛЫ И РЕДАКТОР ---------------- */
  const Files = (function () {
    let sortSel;
    window.addEventListener("filesort", (e) => { if (sortSel) sortSel.value = e.detail; if (tree && W.files) drawTree(); });
    let tree, ed, cm, head, filter, cur = null, known = {}, mine = {}, aiChanged = new Set(), poll = 0, dirty = false, collapsed = new Set();
    const MODES = { js: "javascript", mjs: "javascript", cjs: "javascript", ts: "javascript", tsx: "javascript", jsx: "javascript", json: { name: "javascript", json: true },
      css: "css", scss: "css", html: "htmlmixed", htm: "htmlmixed", vue: "htmlmixed", xml: "xml", svg: "xml", py: "python", sh: "shell", bash: "shell", md: "markdown",
      yml: "yaml", yaml: "yaml", sql: "sql", c: "text/x-csrc", cpp: "text/x-c++src", java: "text/x-java", go: "text/x-go", conf: "nginx", env: "shell", toml: "yaml" };
    function modeFor(p) { const n = p.toLowerCase(); if (n.endsWith("dockerfile")) return "dockerfile"; const ext = n.split(".").pop(); return MODES[ext] || "null"; }
    function init() {
      const p = pane("files");
      p.innerHTML = "";
      filter = el("input", "field"); filter.placeholder = "Найти файл";
      filter.oninput = drawTree;
      sortSel = FileSort.select("field work-sel files-sort");
      p.append(tool(filter, sortSel,
        btn(icon("plus"), newFile, "icon-btn", "Новый файл"),
        btn(icon("refresh"), () => load(), "icon-btn", "Обновить"),
        btn(icon("download"), () => window.open(`/api/chats/${state.chatId}/files/zip`, "_blank"), "icon-btn", "Скачать всё архивом")));
      const split = el("div", "fe-split");
      tree = el("div", "fe-tree");
      ed = el("div", "fe-ed");
      head = el("div", "fe-head");
      const host = el("div", "fe-host");
      ed.append(head, host);
      split.append(tree, ed);
      p.append(split);
      cm = CodeMirror(host, { lineNumbers: true, theme: "studio", indentUnit: 2, tabSize: 2, lineWrapping: false, matchBrackets: true, autoCloseBrackets: true,
        extraKeys: { "Ctrl-S": save, "Cmd-S": save, "Ctrl-F": "findPersistent", "Cmd-F": "findPersistent" } });
      cm.on("change", (_, ch) => { if (ch.origin !== "setValue") { dirty = true; drawHead(); } });
      drawHead();
      load();
      clearInterval(poll);
      poll = setInterval(() => { if (W.open && W.tab === "files" && !document.hidden) load(true); }, 3000);
    }
    async function load(bg) {
      let list;
      try { list = await api(`/api/chats/${state.chatId}/files`); } catch (e) { if (!bg) toast(e.message, true); return; }
      const first = !Object.keys(known).length;
      for (const f of list) {
        const was = known[f.path];
        if (!first && (was === undefined || was !== f.mtime) && mine[f.path] !== f.mtime) aiChanged.add(f.path);
        known[f.path] = f.mtime;
      }
      for (const k of Object.keys(known)) if (!list.some((f) => f.path === k)) { delete known[k]; aiChanged.delete(k); }
      W.files = list;
      drawTree();
      if (cur && known[cur.path] !== undefined && known[cur.path] !== cur.mtime && mine[cur.path] !== known[cur.path]) {
        if (!dirty) { await openFile(cur.path, true); flash("ИИ изменил этот файл — показываю новую версию"); }
        else drawHead("ИИ изменил этот файл, пока ты правил. Сохранить — перезапишешь его версию.", true);
      }
    }
    function drawTree() {
      const q = (filter.value || "").toLowerCase();
      const files = (W.files || []).filter((f) => !q || f.path.toLowerCase().includes(q));
      tree.innerHTML = "";
      if (!files.length) { tree.append(el("div", "fe-empty", q ? "Ничего не нашлось" : "В рабочей папке пока пусто")); return; }
      // дерево: внутри каждой папки свой порядок, а у папки — время самого свежего (или самого старого) файла в ней и общий размер
      const mode = FileSort.get(), kids = { "": [] }, dirs = {};
      const put = (it) => { const up = it.path.split("/").slice(0, -1).join("/"); (kids[up] = kids[up] || []).push(it); };
      for (const f of files) {
        const parts = f.path.split("/");
        for (let i = 1; i < parts.length; i++) {
          const d = parts.slice(0, i).join("/");
          if (!dirs[d]) { dirs[d] = { dir: true, path: d, mtime: f.mtime, size: 0 }; put(dirs[d]); }
          dirs[d].mtime = Math[mode === "old" ? "min" : "max"](dirs[d].mtime, f.mtime);
          dirs[d].size += f.size;
        }
        put(f);
      }
      const items = [], cmp = FileSort.cmp(mode);
      const walk = (p) => { for (const it of (kids[p] || []).sort(cmp)) { items.push(it); if (it.dir) walk(it.path); } };
      walk("");
      for (const it of items) {
        const parts = it.path.split("/");
        const parent = parts.slice(0, -1).join("/");
        if (!q && [...collapsed].some((c) => it.path !== c && it.path.startsWith(c + "/"))) continue;
        const row = el("div", "fe-row" + (it.dir ? " dir" : "") + (cur && cur.path === it.path ? " active" : "") + (aiChanged.has(it.path) ? " ai" : ""));
        row.style.paddingLeft = 8 + (parts.length - 1) * 14 + "px";
        row.textContent = (it.dir ? (collapsed.has(it.path) ? "▸ " : "▾ ") : "") + parts[parts.length - 1];
        row.title = it.path + (aiChanged.has(it.path) ? " — изменён ИИ" : "");
        row.onclick = () => { if (it.dir) { collapsed.has(it.path) ? collapsed.delete(it.path) : collapsed.add(it.path); drawTree(); } else guardOpen(it.path); };
        tree.append(row);
        void parent;
      }
    }
    async function guardOpen(path) {
      if (dirty && cur && cur.path !== path && !(await dialog({ text: `В «${cur.path}» есть несохранённые правки. Открыть другой файл без сохранения?`, ok: "Открыть", danger: true }))) return;
      openFile(path);
    }
    async function openFile(path, keepScroll) {
      let d;
      try { d = await api(`/api/chats/${state.chatId}/files/text?path=${encodeURIComponent(path)}`); } catch (e) { return toast(e.message, true); }
      const scroll = keepScroll ? cm.getScrollInfo() : null;
      cur = { path, mtime: d.mtime, binary: d.binary };
      aiChanged.delete(path);
      dirty = false;
      if (d.binary) {
        cm.setOption("readOnly", true);
        cm.setValue(d.too_big ? "Файл больше 3 МБ — открой его через «Скачать»." : "Это двоичный файл (картинка, архив, шрифт) — в редакторе не показываю.");
      } else {
        cm.setOption("readOnly", false);
        cm.setOption("mode", modeFor(path));
        cm.setValue(d.text);
        cm.clearHistory();
      }
      if (scroll) cm.scrollTo(scroll.left, scroll.top);
      drawHead();
      drawTree();
      setTimeout(() => cm.refresh(), 10);
    }
    function drawHead(warn, bad) {
      head.innerHTML = "";
      if (!cur) { head.append(el("span", "muted", "Выбери файл слева. Правки сохраняются Ctrl+S, ИИ увидит их на следующем шаге.")); return; }
      head.append(el("span", "fe-name", cur.path + (dirty ? " •" : "")));
      if (warn) head.append(el("span", bad ? "fe-warn" : "muted", warn));
      if (!cur.binary) head.append(btn("Сохранить", save, dirty ? "btn btn-sm btn-accent" : "btn btn-sm"));
      head.append(btn(icon("download"), () => window.open(`/api/chats/${state.chatId}/files/raw?path=${encodeURIComponent(cur.path)}&download=1`, "_blank"), "icon-btn", "Скачать"));
    }
    async function save() {
      if (!cur || cur.binary) return;
      try {
        const r = await api(`/api/chats/${state.chatId}/files/raw`, { method: "PUT", json: { path: cur.path, content: cm.getValue() } });
        cur.mtime = r.mtime; mine[cur.path] = r.mtime; known[cur.path] = r.mtime;
        dirty = false; drawHead(); flash("Сохранено. ИИ увидит правку на следующем шаге");
      } catch (e) { toast(e.message, true); }
    }
    async function newFile() {
      const p = await dialog({ text: "Путь нового файла в рабочей папке", input: "", ok: "Создать" });
      if (!p) return;
      try {
        const r = await api(`/api/chats/${state.chatId}/files/raw`, { method: "PUT", json: { path: p, content: "" } });
        mine[r.path] = r.mtime; known[r.path] = r.mtime;
        await load(); openFile(r.path);
      } catch (e) { toast(e.message, true); }
    }
    function flash(t) { const n = el("span", "fe-flash", t); head.append(n); setTimeout(() => n.remove(), 2600); }
    function reset() { clearInterval(poll); cur = null; known = {}; mine = {}; aiChanged = new Set(); dirty = false; }
    return { init, reset, shown: () => { if (cm) setTimeout(() => cm.refresh(), 10); } };
  })();

  // смена темы — перекрасить терминал
  new MutationObserver(() => Term.retheme()).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  if (ss.get("ap_work") === "1") setTimeout(() => { if (state.me) setOpen(true); }, 800);
})();
