"use strict";

/* ============ основа ============ */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
// телефон или планшет без мыши. Ноутбук с сенсорным экраном сюда не попадает: у него есть тачпад (hover)
const coarse = matchMedia("(hover: none) and (pointer: coarse)").matches;
const MODE = {
  text: { label: "Текст", color: "var(--champagne)", icon: "chat" },
  image: { label: "Фото", color: "var(--xenon)", icon: "image" },
  video: { label: "Видео", color: "var(--tail)", icon: "video" },
};
const state = {
  me: null, chats: [], chatId: null, mode: "text", attachments: [],
  usage: null, busy: false, liveId: null, runToken: 0, seen: readLS("ap_seen", {}), projects: [], projectId: null, plan: [], abort: null, pollers: new Map(), status: {}, follow: true,
  opts: Object.assign({ web: true, agent: false, style: "", think: "", aspect: "auto", duration: 5, count: 1, quality: 1, enhance: true }, readLS("ap_opts", {})),
};

function readLS(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch (_) { return d; } }
/* Режим ответа у каждого чата свой (агент, мышление, стиль, модель): хранится на сервере в самом чате.
   Новый чат начинается с последнего выбранного режима. */
const CHAT_OPT_KEYS = ["agent", "think", "style", "route", "web"];
const OPT_DEFAULTS = { web: true, agent: false, style: "", think: "", route: "" };
let optsTimer = 0;
function saveOpts() {
  localStorage.setItem("ap_opts", JSON.stringify(state.opts));
  const id = state.chatId;
  if (!id) return;
  const keep = {};
  for (const k of CHAT_OPT_KEYS) if (k in state.opts) keep[k] = state.opts[k];
  const c = state.chats.find((x) => x.id === id);
  if (c) c.opts = JSON.stringify(keep);
  clearTimeout(optsTimer);
  optsTimer = setTimeout(() => { api(`/api/chats/${id}/opts`, { method: "PUT", json: keep }).catch(() => {}); }, 400);
}
function applyChatOpts(chat) {
  let o = null;
  try { o = chat && chat.opts ? JSON.parse(chat.opts) : null; } catch (_) { o = null; }
  if (!o) return;
  for (const k of CHAT_OPT_KEYS) state.opts[k] = k in o ? o[k] : OPT_DEFAULTS[k];
  if (typeof renderOpts === "function") renderOpts();
}
/* Открытый чат, проект и режим у каждой вкладки свои: sessionStorage живёт в одной вкладке и переживает обновление.
   localStorage хранит последнее для новых вкладок. Чат ещё и в адресе: #c123, проект: #p5. */
function tabGet(k) {
  try { const v = sessionStorage.getItem(k); return v !== null ? v : localStorage.getItem(k); } catch (_) { return null; }
}
function tabSet(k, v) {
  v = v == null ? "" : String(v);
  try { sessionStorage.setItem(k, v); localStorage.setItem(k, v); } catch (_) {}
}
function syncUrl(push) {
  const want = state.chatId ? "#c" + state.chatId : state.projectId ? "#p" + state.projectId : "";
  if (location.hash === want || (!want && !location.hash)) return;
  const url = location.pathname + location.search + want;
  try { push ? history.pushState({ ap: 1 }, "", url) : history.replaceState(history.state, "", url); } catch (_) {}
}
function urlTarget() {
  // #c12 — чат, #p5 — проект, #n — новый чат, #n5 — новый чат в проекте 5
  const m = /^#([cpn])(\d*)$/.exec(location.hash);
  if (!m || (m[1] !== "n" && !m[2])) return null;
  return { kind: m[1], id: Number(m[2] || 0) };
}
/* Пункт списка — настоящая ссылка: колесо мыши, Ctrl/Cmd+клик и «Открыть в новой вкладке» открывают его отдельно.
   Каждая вкладка живёт сама по себе: свой чат, проект и режим (sessionStorage + адрес). Обычный клик — в этой вкладке. */
function navLink(node, href, open) {
  node.href = href;
  node.addEventListener("click", (e) => {
    if (e.target.closest(".acts, input, textarea")) { e.preventDefault(); return; }
    if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;  // браузер откроет новую вкладку сам
    e.preventDefault();
    open();
  });
  return node;
}
function newTab(hash) {
  const w = window.open(location.pathname + location.search + hash, "_blank");
  if (w) w.opener = null;
}

const ICONS = {
  mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3"/>',
  micoff: '<path d="M9 9v2a3 3 0 0 0 5 2.2M15 10V6a3 3 0 0 0-5.7-1.3M5.5 11.5a6.5 6.5 0 0 0 10.6 5M18.5 11.5a6.6 6.6 0 0 1-.6 2.7M12 18v3M4 4l16 16"/>',
  wave: '<path d="M4 10v4M8 7v10M12 4v16M16 7v10M20 10v4"/>',
  volume: '<path d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z"/><path d="M15.5 9a4.2 4.2 0 0 1 0 6M18 6.5a7.8 7.8 0 0 1 0 11"/>',
  info: '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5M12 7.8v.1"/>',
  pin: '<path d="M9 3h6l-1 6 3 3v2H7v-2l3-3zM12 14v7"/>',
  plug: '<path d="M9 2v5M15 2v5M6 7h12v4a6 6 0 0 1-12 0zM12 17v5"/>',
  star: '<path d="M12 3.6l2.6 5.3 5.8.8-4.2 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8-4.2-4.1 5.8-.8z"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3"/>',
  up: '<path d="M12 19V5M5 12l7-7 7 7"/>',
  down: '<path d="M12 5v14M5 12l7 7 7-7"/>',
  back: '<path d="M19 12H5M12 5l-7 7 7 7"/>',
  stop: '<rect x="7" y="7" width="10" height="10" rx="2.5" fill="currentColor" stroke="none"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2.5"/><path d="M5 15V6.5A2.5 2.5 0 0 1 7.5 4H15"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16v4z"/><path d="M13.5 6.5l4 4"/>',
  refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>',
  download: '<path d="M12 4v11M7 11l5 5 5-5M5 20h14"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18 14 14 0 0 1 0-18"/>',
  terminal: '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M7 9l3 3-3 3M13 15h4"/>',
  file: '<path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  image: '<rect x="3" y="5" width="18" height="14" rx="3"/><circle cx="8.5" cy="10" r="1.5"/><path d="M21 16l-5-5-8 8"/>',
  video: '<rect x="3" y="6" width="13" height="12" rx="3"/><path d="M16 10.5l5-3v9l-5-3"/>',
  chat: '<path d="M5 5h14a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H10l-5 4V6a1 1 0 0 1 1-1z"/>',
  chev: '<path d="M9 6l6 6-6 6"/>',
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7"/>',
  trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
  sliders: '<path d="M4 6h8M16 6h4M4 12h2M10 12h10M4 18h10M18 18h2"/><circle cx="14" cy="6" r="2"/><circle cx="8" cy="12" r="2"/><circle cx="16" cy="18" r="2"/>',
  logout: '<path d="M10 4H6a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h4M15 8l4 4-4 4M19 12H9"/>',
  shield: '<path d="M12 3l8 3v6c0 4.5-3.2 7.8-8 9-4.8-1.2-8-4.5-8-9V6z"/><path d="M9 12l2 2 4-4"/>',
  git: '<circle cx="6" cy="6" r="2.2"/><circle cx="6" cy="18" r="2.2"/><circle cx="18" cy="8" r="2.2"/><path d="M6 8.2v7.6M18 10.2c0 4-6 3-10.5 5.8"/>',
  clip: '<path d="M20 11.5l-8.2 8.2a5 5 0 0 1-7-7L13 4.4a3.4 3.4 0 0 1 4.8 4.8l-8.3 8.3a1.8 1.8 0 0 1-2.6-2.6L14.5 7.5"/>',
  bolt: '<path d="M13 2L4.5 13.5H11L10 22l8.5-11.5H12z"/>',
  spark: '<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/><path d="M19 16l.7 1.8 1.8.7-1.8.7L19 21l-.7-1.8-1.8-.7 1.8-.7z"/>',
  alert: '<path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17v.5"/>',
  layers: '<path d="M12 3l9 5-9 5-9-5 9-5z"/><path d="M3 13l9 5 9-5"/>',
  list: '<path d="M9 6h12M9 12h12M9 18h12"/><path d="M4 6h.01M4 12h.01M4 18h.01"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
  reply: '<path d="M9 14L4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 6 6v4"/>',
  eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
};
function icon(name, cls = "ico") {
  return `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ""}</svg>`;
}
function hydrateIcons(root = document) {
  $$("[data-icon]", root).forEach((n) => { n.innerHTML = icon(n.dataset.icon) + n.innerHTML; n.removeAttribute("data-icon"); });
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
function iconBtn(name, title, onClick, cls = "icon-btn") {
  const b = el("button", cls);
  b.type = "button";
  b.title = title;
  b.setAttribute("aria-label", title);
  b.innerHTML = icon(name);
  b.onclick = onClick;
  return b;
}
function fmtTime(sec) {
  sec = Math.max(0, Math.floor(sec));
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
}
function fmtSize(n) {
  if (n < 1024) return n + " Б";
  if (n < 1048576) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + " КБ";
  return (n / 1048576).toFixed(1) + " МБ";
}
function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

async function api(path, opts = {}) {
  const o = { credentials: "same-origin", ...opts };
  if (o.json !== undefined) {
    o.method = o.method || "POST";
    o.headers = { "Content-Type": "application/json", ...(o.headers || {}) };
    o.body = JSON.stringify(o.json);
    delete o.json;
  }
  let r;
  // запрос не должен висеть вечно: при смене сети или VPN старое соединение молча умирает
  const ms = o.timeout || (o.body instanceof FormData ? 600000 : 30000);
  delete o.timeout;
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), ms);
  if (!o.signal) o.signal = ctl.signal;
  try { r = await fetch(path, o); } catch (e) { if (!ctl.signal.aborted) connLost(); throw new Error(ctl.signal.aborted ? "Сервер не ответил вовремя. Проверь связь" : "Нет связи с сервером"); } finally { clearTimeout(timer); }
  if (isGatewayDown(r.status)) { connLost(); throw new Error("Сервер студии сейчас недоступен"); }
  if (r.status === 401 && !path.endsWith("/login")) { showLogin(); throw new Error("Нужно войти заново"); }
  let data = null;
  if ((r.headers.get("content-type") || "").includes("application/json")) data = await r.json();
  if (!r.ok) throw new Error((data && data.detail) || `Ошибка ${r.status}`);
  return data;
}

/* ============ связь с сервером ============
   Если студия на сервере перезапускается или недоступна, интерфейс это показывает, а не висит со старыми «Выполняю…».
   Полоса сверху, проверка каждые 3 с, после восстановления — свежий список чатов и текущий чат с сервера. */
const conn = { down: false, timer: 0, since: 0 };
function isGatewayDown(s) { return s === 502 || s === 503 || s === 504 || (s >= 520 && s <= 530); }
function connLost() {
  if (conn.down || !state.me) return;
  conn.down = true; conn.since = Date.now();
  let bar = $("#connBar");
  if (!bar) { bar = el("div", "conn-bar"); bar.id = "connBar"; document.body.appendChild(bar); }
  const tick = () => { if (conn.down) bar.innerHTML = `<span class="dot"></span>Нет связи с сервером студии — переподключаюсь… <b>${Math.round((Date.now() - conn.since) / 1000)} с</b>`; };
  tick();
  bar.hidden = false;
  document.body.classList.add("offline");
  if (window.Face) Face.set("sad");
  clearInterval(conn.timer);
  conn.timer = setInterval(() => { tick(); checkConn(); }, 3000);
}
async function checkConn() {
  let r;
  try { r = await fetch("/api/ping", postJSON({ visible: !document.hidden })); } catch (_) { return; }
  if (isGatewayDown(r.status)) return;
  connBack(r.status === 401);
}
function connBack(needLogin) {
  if (!conn.down) return;
  conn.down = false;
  clearInterval(conn.timer);
  const bar = $("#connBar"); if (bar) bar.hidden = true;
  document.body.classList.remove("offline");
  if (window.Face) Face.set("idle");
  if (needLogin) return showLogin();
  toast("Связь с сервером восстановлена. Обновляю чат");
  state.liveId = null;
  if (state.abort) { try { state.abort.abort(); } catch (_) {} state.abort = null; }
  setBusy(false);
  loadChats();
  if (state.chatId) openChat(state.chatId, true);
}

function toast(text, bad = false) {
  const t = $("#toast");
  t.textContent = text;
  t.className = "toast" + (bad ? " bad" : "");
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.hidden = true), bad ? 5200 : 2600);
}
async function copyText(text, btn) {
  try { await navigator.clipboard.writeText(text); } catch (_) {
    const ta = el("textarea"); ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove();
  }
  if (btn) {
    const old = btn.innerHTML;
    btn.innerHTML = icon("check"); btn.classList.add("done");
    setTimeout(() => { btn.innerHTML = old; btn.classList.remove("done"); }, 1300);
  } else toast("Скопировано");
}

/* диалоги вместо confirm/prompt */
function dialog({ text, ok = "Ок", danger = false, input = null, inputType = "text", inputMode = "", cancel = true }) {
  return new Promise((resolve) => {
    const d = $("#dialog"), inp = $("#dialogInput"), okB = $("#dialogOk");
    $("#dialogText").textContent = text;
    okB.textContent = ok;
    okB.className = "btn " + (danger ? "btn-danger" : "btn-accent");
    inp.hidden = input === null;
    inp.value = input || "";
    inp.type = inputType;
    inp.inputMode = inputMode;
    $("#dialogCancel").hidden = !cancel;
    d.hidden = false;
    (input === null ? okB : inp).focus();
    const done = (v) => { d.hidden = true; okB.onclick = $("#dialogCancel").onclick = inp.onkeydown = d.onclick = null; resolve(v); };
    okB.onclick = () => done(input === null ? true : inp.value);
    $("#dialogCancel").onclick = () => done(null);
    d.onclick = (e) => { if (e.target === d) done(null); };
    inp.onkeydown = (e) => { if (e.key === "Enter") done(inp.value); };
  });
}

/* ============ markdown ============ */
marked.setOptions({ gfm: true, breaks: true });
/* оформление ответов: ==маркер==, [[green:цветной текст]] и рамки > [!ВАЖНО]. Внутри кода ничего из этого не срабатывает */
/* большой текст модель отдаёт блоком ````doc Название: в чате — карточка, сам текст — в панели сбоку */
const DOC_LANG = /^(?:doc|document|документ)$/i, DOC_AUTO = 1800;
let docSlots = null;  // пока рендерим сообщение: сюда складываются найденные документы
/* вопрос пользователю: блок ```ask — карточка с кнопками-вариантами, последняя кнопка всегда «Свой вариант» */
const ASK_LANG = /^(?:ask|вопрос|question)$/i, ASK_OWN = /^(?:сво[йеёя]|друго[ейё]|ино[ейё]|other|custom|something else)(?:$|[\s.,:(…])/i;
let askSlots = null;
function parseAsk(text) {
  const q = [], opts = [];
  for (const raw of (text || "").split("\n")) {
    const l = raw.trim(), m = /^(?:[-*•–—]|\d{1,2}[.)]|[a-zа-я]\))\s+(.+)$/i.exec(l);
    const clean = (s) => s.replace(/^\*\*(.+?)\*\*$/, "$1").replace(/^[«"](.+)[»"]$/, "$1").trim();
    if (m) opts.push(clean(m[1])); else if (l && !opts.length) q.push(clean(l.replace(/^#+\s*/, "").replace(/^(?:вопрос|question)\s*:\s*/i, "")));
  }
  return { q: q.join(" "), opts: [...new Set(opts.filter((o) => o && !ASK_OWN.test(o)))].slice(0, 6) };
}
const unask = (text) => (text || "").replace(/^(`{3,})(?:ask|вопрос|question)[ \t]*\n([\s\S]*?)\n\1[ \t]*$/gim, "$2");
function askCards(target, asks, src) {
  const answers = asks.map(() => ""), cards = [];
  let sendBtn = null;
  const submit = () => {
    if (answers.some((a) => !a)) return;
    const wrap = target.closest(".msg");
    if (wrap && wrap.nextElementSibling) return toast("На этот вопрос уже был ответ. Если нужно, напиши в поле ввода");
    sendQuick(asks.length === 1 ? answers[0] : asks.map((a, i) => `${i + 1}. ${a.q} — ${answers[i]}`).join("\n"));
  };
  const done = () => { if (asks.length === 1) submit(); else if (sendBtn) sendBtn.disabled = answers.some((a) => !a); };
  $$("[data-askslot]", target).forEach((n) => {
    const i = Number(n.dataset.askslot), a = asks[i];
    if (!a) return n.remove();
    const c = el("div", "ask-card" + (src.live ? " live" : "")), q = el("div", "ask-q"), box = el("div", "ask-opts");
    q.innerHTML = icon("chat");
    q.appendChild(el("span", "", a.q || "Вопрос"));
    const pick = (b, text) => { answers[i] = text; $$(".ask-opt", box).forEach((x) => x.setAttribute("aria-pressed", x === b)); done(); };
    for (const o of a.opts) { const b = el("button", "ask-opt", o); b.type = "button"; b.onclick = () => pick(b, o); box.appendChild(b); }
    const own = el("button", "ask-opt ask-own", "Свой вариант"), form = el("div", "ask-form"), inp = el("input", "field"), ok = el("button", "btn btn-accent btn-sm", "Ответить");
    own.type = ok.type = "button"; form.hidden = true;
    inp.placeholder = "Напиши свой вариант"; inp.setAttribute("aria-label", "Свой вариант ответа");
    const set = () => { const v = inp.value.trim(); if (!v) return inp.focus(); own.textContent = v; form.hidden = true; own.hidden = false; pick(own, v); };
    own.onclick = () => { own.hidden = true; form.hidden = false; inp.value = answers[i] && own.getAttribute("aria-pressed") === "true" ? answers[i] : ""; inp.focus(); };
    inp.onkeydown = (e) => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); set(); } else if (e.key === "Escape") { e.stopPropagation(); form.hidden = true; own.hidden = false; } };
    ok.onclick = set;
    if (asks.length > 1) ok.textContent = "Ок";
    form.append(inp, ok);
    box.append(own, form);
    c.append(q, box);
    n.replaceWith(c);
    cards.push(c);
  });
  if (cards.length > 1 && !src.live) {
    sendBtn = el("button", "btn btn-accent btn-sm ask-send", "Отправить ответы");
    sendBtn.type = "button"; sendBtn.disabled = true; sendBtn.onclick = submit;
    cards[cards.length - 1].after(sendBtn);
  }
}
marked.use({ renderer: { code(t) {
  if (ASK_LANG.test((t.lang || "").trim())) {
    const a = parseAsk(t.text);
    if (askSlots) { askSlots.push(a); return `<div data-askslot="${askSlots.length - 1}"></div>`; }
    return `<div class="ask-card static"><div class="ask-q"><span>${esc(a.q || "Вопрос")}</span></div><ul>${a.opts.map((o) => `<li>${esc(o)}</li>`).join("")}</ul></div>`;
  }
  if (!docSlots) return false;
  const [lang = "", ...rest] = (t.lang || "").trim().split(/\s+/);
  const named = DOC_LANG.test(lang), kind = TEXT_BLOCKS[lang.toLowerCase()] || (/^(?:md|markdown)$/i.test(lang) ? "Документ" : "");
  if (!named && !(kind && t.text.length > DOC_AUTO)) return false;
  const h = (t.text.match(/^#{1,3}\s+(.+)$/m) || [])[1];
  docSlots.push({ title: (named && rest.join(" ").replace(/^["«]|["»]$/g, "")) || (h || "").replace(/[*_`]/g, "").trim().slice(0, 120) || kind || "Документ",
    text: t.text, named, writing: !/(?:^|\n)[ \t]*(?:`{3,}|~{3,})\s*$/.test(t.raw.replace(/^[^\n]*/, "")) });
  return `<div data-docslot="${docSlots.length - 1}"></div>`;
} } });
const unwrapDocs = (text) => unask(text).replace(/^(`{3,})(?:doc|document|документ)(?:[ \t][^\n]*)?\n([\s\S]*?)\n\1[ \t]*$/gim, "$2");
const TINTS = { red: "red", "красный": "red", amber: "amber", orange: "amber", yellow: "amber", "жёлтый": "amber", "желтый": "amber", "оранжевый": "amber",
  green: "green", "зелёный": "green", "зеленый": "green", blue: "blue", "синий": "blue", "голубой": "blue", violet: "violet", purple: "violet", "фиолетовый": "violet" };
const TINT_RE = new RegExp(`^\\[\\[(${Object.keys(TINTS).join("|")}):([^\\n]+?)\\]\\]`, "i");
const TINT_TAIL = new RegExp(`\\[\\[(?:${Object.keys(TINTS).join("|")}):([^\\]\\n]*)\\]?$`, "i");
marked.use({ extensions: [
  { name: "tint", level: "inline", start: (s) => s.indexOf("[["),
    tokenizer(s) { const m = TINT_RE.exec(s); if (m) return { type: "tint", raw: m[0], tone: TINTS[m[1].toLowerCase()], tokens: this.lexer.inlineTokens(m[2].trim()) }; },
    renderer(t) { return `<span class="tint t-${t.tone}">${this.parser.parseInline(t.tokens)}</span>`; } },
  { name: "hl", level: "inline", start: (s) => s.indexOf("=="),
    tokenizer(s) { const m = /^==(?![\s=])([^\n=]*[^\s=])==(?=$|[\s.,;:!?)»"*])/.exec(s); if (m) return { type: "hl", raw: m[0], tokens: this.lexer.inlineTokens(m[1]) }; },
    renderer(t) { return `<mark>${this.parser.parseInline(t.tokens)}</mark>`; } },
] });
// виды рамок: цвет, значок и слова, по которым узнаём
const NOTES = [
  ["red", "alert", /^(?:ошибк\S*|опасно|стоп|error|danger|caution)$/i],
  ["amber", "alert", /^(?:важно|внимание|осторожно|учти|предупреждение|warning|important|attention)$/i],
  ["green", "check", /^(?:итог\S*|готово|результат|вывод|главное|done|success|summary)$/i],
  ["violet", "spark", /^(?:совет|подсказка|идея|рекомендую|tip|hint)$/i],
  ["blue", "info", /^(?:заметка|примечание|справка|коротко|пример|note|info|example)$/i],
];
const noteKind = (w) => NOTES.find(([, , rx]) => rx.test((w || "").trim()));
const NOTE_RU = { error: "Ошибка", danger: "Опасно", caution: "Осторожно", warning: "Внимание", important: "Важно", attention: "Внимание", done: "Готово", success: "Готово",
  summary: "Итог", tip: "Совет", hint: "Подсказка", note: "Заметка", info: "Справка", example: "Пример" };
function noteBox(kind, title) {
  const box = el("div", "callout n-" + kind[0]);
  const h = el("div", "note-h");
  h.innerHTML = icon(kind[1]);
  h.append(el("span", "", title));
  box.appendChild(h);
  return box;
}
/* рамка из «> [!ВАЖНО] заголовок», из цитаты «> **Важно:** …» и из абзаца «**Важно:** …»: модель пишет по-разному, выглядит одинаково */
function renderNotes(target) {
  const clean = (s) => s.replace(/^[^\p{L}]+|[^\p{L}]+$/gu, "");
  $$("blockquote, p", target).forEach((n) => {
    if (!target.contains(n) || n.closest("li, .callout, .code, table")) return;
    const quote = n.tagName === "BLOCKQUOTE", p = quote ? n.firstElementChild : n;
    if (!p || p.tagName !== "P" || (!quote && n.closest("blockquote"))) return;
    const first = p.firstChild;
    const m = quote && first && first.nodeType === 3 && /^\s*\[!([\p{L}]+)\][ \t]*(.*)$/u.exec(first.data);
    let kind, title;
    if (m) {
      kind = noteKind(m[1]) || NOTES[4];
      title = NOTE_RU[m[1].toLowerCase()] || m[1][0].toUpperCase() + m[1].slice(1).toLowerCase();
      first.data = m[2];
      if (!first.data) { const br = first.nextSibling; first.remove(); if (br && br.tagName === "BR") br.remove(); }
    } else {
      // значок перед словом допускается: «⚠️ **Важно:** …»
      const lead = first && first.nodeType === 3 && /^[^\p{L}\p{N}]*$/u.test(first.data) ? first : null;
      const b = lead ? lead.nextSibling : first;
      if (!b || b.tagName !== "STRONG") return;
      const after = b.nextSibling, colon = /[:.!]\s*$/.test(b.textContent) || (after && after.nodeType === 3 && /^\s*[:—–-]/.test(after.data));
      kind = noteKind(clean(b.textContent));
      if (!kind || !colon) return;
      if (!quote && p.textContent.trim().length <= b.textContent.trim().length + 2) return;  // просто подзаголовок над списком
      title = clean(b.textContent);
      if (lead) lead.remove();
      if (after && after.nodeType === 3) after.data = after.data.replace(/^\s*[:—–-]?\s*/, "");
      b.remove();
      const br = p.firstChild; if (br && br.tagName === "BR") br.remove();
      if (p.firstChild && p.firstChild.nodeType === 3) p.firstChild.data = p.firstChild.data.replace(/^\s*\p{L}/u, (c) => c.trim().toUpperCase());
    }
    const box = noteBox(kind, title), body = el("div", "note-b");
    n.replaceWith(box);
    body.append(...(quote ? [...n.childNodes] : [p]));
    if (!p.textContent.trim() && !p.children.length) p.remove();
    box.appendChild(body);
  });
}
/* для копирования и вставки в другие места: без нашей разметки цвета, рамка — обычной цитатой */
function plainMarks(text) {
  return (text || "").split(/(```[\s\S]*?(?:```|$)|`[^`\n]*`)/).map((s, i) => i % 2 ? s : s
    .replace(new RegExp(TINT_RE.source.slice(1), "gi"), "$2")
    .replace(/==(?![\s=])([^\n=]*[^\s=])==(?=$|[\s.,;:!?)»"*])/gm, "$1")
    .replace(/^(\s*>\s*)\[!(\p{L}+)\]/gmu, (_, q, w) => `${q}**${NOTE_RU[w.toLowerCase()] || w[0].toUpperCase() + w.slice(1).toLowerCase()}**`)).join("");
}
function splitThink(content) {
  const m = (content || "").match(/^\s*<think>([\s\S]*?)(<\/think>|$)/);
  return m ? { think: m[1], text: content.slice(m[0].length) } : { think: "", text: content || "" };
}
/* модель иногда дописывает в ответ служебную строку «[Мои действия в этом ответе: …]». Вынимаем её из текста:
   на экране она свёрнута в конце, в копирование, документ и чтение вслух не попадает */
const ACTS_RE = /(^|\n)[ \t]*(?:[*_]{1,3})?\[(?:Мои )?действия(?: в этом ответе)?:[ \t]*/i;
const ACTS_HEAD = "[мои действия в этом ответе:";
function splitActs(text, live) {
  text = text || "";
  if (!/действия|\[[^\]\n]*$/i.test(text)) return { text, acts: [] };
  const acts = [];
  let done = "", rest = text, m;
  while ((m = ACTS_RE.exec(rest))) {
    const from = m.index + m[1].length, start = m.index + m[0].length;
    if (((done + rest.slice(0, from)).match(/^[ \t]*`{3,}/gm) || []).length % 2) { done += rest.slice(0, start); rest = rest.slice(start); continue; }  // пример внутри блока кода не трогаем
    // конец — парная скобка в конце строки; команды внутри могут быть с перекосом скобок, тогда последняя скобка абзаца, а без неё весь абзац
    const gap = rest.slice(start).search(/\n[ \t]*\n/), stop = gap < 0 ? rest.length : start + gap;
    let depth = 1, end = -1, last = -1;
    for (let i = start; i < stop && end < 0; i++) {
      if (rest[i] === "[") depth++;
      else if (rest[i] === "]") { depth--; if (/^[*_]{0,3}[ \t]*(?:\n|$)/.test(rest.slice(i + 1, i + 40))) { last = i; if (depth <= 0) end = i; } }
    }
    if (end < 0) end = last;
    acts.push(rest.slice(start, end < 0 ? stop : end).trim());
    done += rest.slice(0, m.index);
    rest = end < 0 ? rest.slice(stop) : rest.slice(end + 1).replace(/^[*_]{0,3}[ \t]*/, "");
  }
  text = done + rest;
  if (live) {  // строка только начала печататься: не мигаем её началом
    const at = text.lastIndexOf("\n") + 1, tail = text.slice(at).trim().toLowerCase();
    if (tail && ACTS_HEAD.startsWith(tail)) text = text.slice(0, at);
  }
  return { text: acts.length ? text.trimEnd() : text, acts: acts.filter(Boolean) };
}
const ACT_SPLIT = /;\s+(?=(?:создал|обновил|удалил|выполнил|склонировал|отправил|терминал|открыл|отдал|нарисовал|сделал|искал|прочитал|запомнил|обратился|пользователь дописал|… ещё)(?:\s|$))/;
const actsOpen = new Set();
function actsBlock(acts, key) {
  const items = acts.flatMap((a) => a.split(ACT_SPLIT)).map((s) => s.trim()).filter(Boolean);
  const d = el("details", "think did-list"), s = el("summary"), b = el("div", "think-body");
  s.innerHTML = icon("chev", "ico chev") + `<span class="lbl">Мои действия: ${items.length}</span>`;
  for (const t of items) b.appendChild(el("div", "act", t));
  d.open = actsOpen.has(key);
  s.onclick = () => (d.open ? actsOpen.delete(key) : actsOpen.add(key));
  d.append(s, b);
  return d;
}
/* блоки готового текста (промт, письмо, пост): читаются как текст, копируются одной кнопкой */
const TEXT_BLOCKS = { prompt: "Промт", "промт": "Промт", "промпт": "Промт", text: "Текст", txt: "Текст", plaintext: "Текст", plain: "Текст", "текст": "Текст",
  email: "Письмо", mail: "Письмо", "письмо": "Письмо", message: "Сообщение", "сообщение": "Сообщение", post: "Пост", "пост": "Пост" };
function copyBtn(getText) {
  const b = el("button", "copy-btn");
  b.type = "button";
  b.innerHTML = icon("copy") + "<span>Копировать</span>";
  b.onclick = () => { copyText(getText()); b.classList.add("ok"); b.lastChild.textContent = "Скопировано"; setTimeout(() => { b.classList.remove("ok"); b.lastChild.textContent = "Копировать"; }, 1400); };
  return b;
}
function wordsLabel(text) {
  const n = (text.match(/[\p{L}\p{N}]+/gu) || []).length, d = n % 10, h = n % 100;
  return `${n.toLocaleString("ru")} ${d === 1 && h !== 11 ? "слово" : d > 1 && d < 5 && (h < 12 || h > 14) ? "слова" : "слов"}`;
}
function saveText(text, title) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/markdown;charset=utf-8" })), a = el("a");
  a.href = url; a.download = `${(title || "Документ").replace(/[\\/:*?"<>|]/g, "_").slice(0, 100)}.md`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 20000);
}
function docCard(d, key) {
  const box = el("div", "doc-card" + (d.writing && key.live ? " writing" : ""));
  box.dataset.dockey = key.id;
  const open = el("button", "doc-main"); open.type = "button";
  open.innerHTML = `<span class="doc-ic">${icon("file")}</span>`;
  const g = el("span", "doc-g");
  g.append(el("b", "", d.title), el("span", "", (d.writing && key.live ? "Пишу… " : "") + wordsLabel(d.text)));
  open.append(g, el("span", "doc-go", "Открыть"));
  open.onclick = () => openDoc(d.text, { id: key.mid }, { title: d.title, key: key.id });
  const acts = el("span", "doc-acts");
  acts.append(iconBtn("copy", "Скопировать текст", (e) => copyText(plainMarks(d.text), e.currentTarget)), iconBtn("download", "Скачать файлом", () => saveText(plainMarks(d.text), d.title)));
  box.append(open, acts);
  return box;
}
/* сообщение чата: как обычный markdown, но документы уходят карточкой в панель сбоку. src — чьё сообщение, какой кусок, пишется ли сейчас */
function renderMessage(target, text, src) {
  const cut = splitActs(text, src.live);
  text = cut.text;
  docSlots = []; askSlots = [];
  let slots, asks;
  try { renderMarkdown(target, text); } finally { slots = docSlots; asks = askSlots; docSlots = askSlots = null; }
  if (asks.length) askCards(target, asks, src);
  $$("[data-docslot]", target).forEach((n) => {
    const i = Number(n.dataset.docslot), d = slots[i];
    if (!d) return n.remove();
    const key = { id: `${src.mid || 0}:${src.part}:${i}`, mid: src.mid, live: src.live };
    n.replaceWith(docCard(d, key));
    // модель переписывает документ, который сейчас открыт: показываем новую версию на том же месте
    if (src.live && d.named && doc.key && doc.key !== key.id && !$("#doc").hidden && !doc.auto.has(key.id) && $("#docTitle").value.trim() === d.title) { doc.key = key.id; doc.auto.add(key.id); }
    if (doc.key === key.id) syncDoc(d, src.live);
    else if (src.live && d.named && d.writing && !doc.auto.has(key.id)) {
      doc.auto.add(key.id);  // на широком экране открываем сами, один раз: закрыл — больше не лезем
      if (innerWidth >= 1100 && $("#doc").hidden && !$("#files").classList.contains("open") && !document.body.classList.contains("work-open")) openDoc(d.text, { id: src.mid }, { title: d.title, key: key.id });
    }
  });
  if (!src.live && !slots.length && text.length > 4000) {
    const b = el("button", "long-hint"); b.type = "button";
    b.innerHTML = icon("file") + "<span>Длинный ответ. Читать в панели сбоку</span>";
    b.onclick = () => openDoc(text, { id: src.mid });
    target.prepend(b);
  }
  if (cut.acts.length) target.appendChild(actsBlock(cut.acts, `${src.mid || 0}:${src.part}`));
}
function renderMarkdown(target, text) {
  // ответ ещё пишется: недописанную метку не показываем
  text = (text || "").replace(/(^|\n)[ \t]*>[ \t]*\[!?[^\]\n]{0,20}$/, "$1").replace(TINT_TAIL, "$1");
  target.innerHTML = DOMPurify.sanitize(marked.parse(text));
  renderNotes(target);
  $$("pre", target).forEach((pre) => {
    const code = $("code", pre);
    const lang = ((code && code.className.match(/language-([^\s]+)/)) || [])[1] || "";
    const plain = TEXT_BLOCKS[lang.toLowerCase()];
    if (code && !plain) { try { hljs.highlightElement(code); } catch (_) {} }
    const box = el("div", "code" + (plain ? " copy-text" : ""));
    const head = el("div", "code-head");
    head.appendChild(el("span", "", plain || lang || "код"));
    head.appendChild(copyBtn(() => (code || pre).textContent.replace(/\n$/, "")));
    pre.replaceWith(box);
    box.append(head, pre);
  });
  // модель всё же оформила текст цитатой — кнопка копирования есть и там
  $$("blockquote", target).forEach((q) => {
    const t = q.innerText.trim();
    if (t.length < 60 || q.parentElement.closest("blockquote") || $(".code", q)) return;
    q.classList.add("q-copy");
    q.appendChild(copyBtn(() => t));
  });
  $$("table", target).forEach((t) => { const w = el("div", "table-wrap"); t.replaceWith(w); w.appendChild(t); });
  $$("a", target).forEach((a) => { a.target = "_blank"; a.rel = "noopener"; });
}

/* ============ вход ============ */
function showLogin() {
  $("#app").hidden = true;
  $("#login").hidden = false;
  setTimeout(() => $("#lUser").focus(), 50);
}
$("#loginForm").onsubmit = async (e) => {
  e.preventDefault();
  $("#lErr").textContent = "";
  try {
    const r = await api("/api/login", { json: { username: $("#lUser").value, password: $("#lPass").value, code: $("#lCode").value } });
    if (r.need_code) { $("#lCodeRow").hidden = false; $("#lCode").focus(); return; }
    state.me = r;
    $("#lPass").value = ""; $("#lCode").value = ""; $("#lCodeRow").hidden = true;
    await showApp();
  } catch (err) { $("#lErr").textContent = err.message; }
};
$("#logoutBtn").onclick = async () => { await api("/api/logout", { method: "POST" }).catch(() => {}); location.reload(); };

let statusTimer = 0;
let facesMounted = false;
/* маска студии: "particles" — объёмное лицо из частиц, "neon" — неоновая мордочка. Одна и та же везде: на главном экране
   и в шапке над чатом. Выбирает главный админ */
let faceMask = "", masks3d = [];
function mountFaces(mask) {
  if (!window.Face) return;
  mask = mask === "neon" ? "neon" : "particles";
  if (mask === faceMask) return;
  masks3d.forEach((m) => m.destroy());
  masks3d = [];
  const put = (box, opts3d, optsNeon) => {
    box.innerHTML = "";
    const m = mask === "particles" && window.Face3D ? Face3D.mount(box, opts3d) : null;
    if (m) masks3d.push(m); else Face.mount(box, optsNeon);  // нет WebGL — остаётся неоновая
    box.classList.toggle("p3d", !!m);
    return !!m;
  };
  put($("#faceTop"), { points: 9000, zoom: 1.2, dot: 0.8 });
  $("#empty").classList.toggle("has3d", put($("#faceHero"), { stars: true }, { size: 170 }));
  faceMask = mask;
}
/* лицо на главном экране реагирует на человека: печатает, выбирает подсказку, просто сидит */
function homeLife() {
  const home = () => !document.hidden && $("#faceHero").offsetParent && Face.state === "idle";
  let typed = 0, next = 0;
  const MOOD = [[/спасибо|супер|круто|класс|молодец|отлично|люблю/i, "happy"], [/не работает|сломал|ошибк|упал|бля|хуй|пизд|сука/i, "sad"], [/взлом|уязвим|секрет|хитр/i, "smirk"], [/\?\s*$/, "ask"]];
  $("#input").addEventListener("input", () => {
    const now = Date.now(), v = $("#input").value;
    if (!home() || now - typed < 1400) return;
    typed = now; next = now + 9000;
    const m = v.trim() && MOOD.find(([rx]) => rx.test(v.slice(-60)));
    Face.pulse(m ? m[1] : "inspect", m ? 2600 : 1500);
  });
  $("#starters").addEventListener("pointerover", (e) => {
    const b = e.target.closest("button");
    if (b && !b.contains(e.relatedTarget) && home()) { Face.pulse("ask", 1100); next = Date.now() + 8000; }
  });
  setInterval(() => {
    const now = Date.now();
    if (!home() || now < next) return;
    if (next) Face.pulse(["smirk", "inspect", "happy", "ask", "think"][Math.floor(Math.random() * 5)], 1400 + Math.random() * 1400);
    next = now + 9000 + Math.random() * 12000;
  }, 1000);
}
async function showApp() {
  refreshTasksBadge();
  if (window.Face && !facesMounted) { facesMounted = true; homeLife(); }
  mountFaces(state.me.face);
  $("#login").hidden = true;
  $("#app").hidden = false;
  $("#meName").textContent = state.me.username;
  $("#meAvatar").textContent = state.me.username.slice(0, 2);
  $("#adminBtn").hidden = !state.me.is_admin;
  $("#hello").textContent = `Что строим, ${state.me.username}?`;
  renderStarters();
  setMode(tabGet("ap_mode") || "text", true);
  await Promise.all([loadChats(), loadProjects()]);
  const t = urlTarget();
  state.projectId = (t && (t.kind === "p" || t.kind === "n") ? t.id : Number(tabGet("ap_project") || 0)) || null;
  if (state.projectId && !curProject()) state.projectId = null;
  refreshStatus();
  tickMiniMon();
  sendPing();
  tickPresence();
  clearInterval(statusTimer);
  statusTimer = setInterval(refreshStatus, 20000);
  const last = t ? (t.kind === "c" ? t.id : 0) : Number(tabGet("ap_chat") || 0);
  if (last && state.chats.some((c) => c.id === last)) openChat(last); else enterProject(state.projectId);
}
// «Назад» и «Вперёд» в браузере переключают чаты этой вкладки
addEventListener("popstate", () => {
  if (!state.me || document.body.classList.contains("sheet-open")) return;
  const t = urlTarget();
  if (t && t.kind === "c" && t.id !== state.chatId && state.chats.some((c) => c.id === t.id)) openChat(t.id, true);
  else if ((!t || t.kind === "p") && state.chatId) { state.chatId = null; enterProject(t ? t.id : null, true); }
});

async function refreshStatus() {
  try {
    const first = !state.status || state.status.text_only === undefined;
    const s = (state.status = await api("/api/status"));
    if (first && !s.text_only) renderStarters();
    document.body.classList.toggle("split", !!s.split);
    const svc = $("#svc");
    svc.innerHTML = "";
    if (s.split) {
      // две модели: показываем обе роли отдельно
      for (const [k, ok] of [["architect", s.text], ["agent", s.agent_ok]]) {
        const sp = el("span", ok ? "on" : "", s.roles[k]);
        sp.title = ok ? "Работает" : "Недоступно";
        svc.appendChild(sp);
      }
    } else for (const k of s.text_only ? ["text"] : ["text", "image", "video"]) {
      const sp = el("span", s[k] ? "on" : "", MODE[k].label);
      sp.title = s[k] ? "Работает" : "Недоступно";
      svc.appendChild(sp);
    }
    $$(".drive-pos").forEach((b) => b.classList.toggle("off", !s[b.dataset.mode]));
    // режим без воркфлоу (например, фото убрали) не показываем вовсе
    let shown = 0, changed = false;
    for (const b of $$(".drive-pos")) {
      const hide = b.dataset.mode !== "text" && s[b.dataset.mode + "_set"] === false;
      if (b.hidden !== hide) { b.hidden = hide; changed = true; }
      if (!hide) shown++;
    }
    $(".drive").style.setProperty("--n", shown);
    $(".drive").hidden = shown < 2;
    if (changed) setMode(state.mode, true);
    updateHint();
    renderCtx();
  } catch (_) {}
}

/* ============ контекст модели ============ */
function fmtCtx(n) { return n >= 1048576 ? n / 1048576 + "M" : Math.round(n / 1024) + "k"; }
function fmtK(n) { return n >= 1000 ? (n / 1000).toFixed(n >= 10000 ? 0 : 1).replace(".0", "") + "k" : String(n); }
function setUsage(u) { state.usage = u || null; state.liveChars = 0; renderCtx(); }
let ctxRaf = 0;
function bumpUsage(chars) {
  if (!state.usage) return;
  state.liveChars = (state.liveChars || 0) + chars;
  if (!ctxRaf) ctxRaf = setTimeout(() => { ctxRaf = 0; renderCtx(); }, 400);
}
function usageFrom(msgs) {
  for (let i = msgs.length - 1; i >= 0; i--) if (msgs[i].role === "assistant" && msgs[i].mode === "text" && msgs[i].usage) return msgs[i].usage;
  return null;
}
function renderCtx() {
  const b = $("#ctxBtn"), u = state.usage, ctx = (state.status || {}).ctx || (u && u.ctx) || 0; // размер окна берём текущий, а не тот, что был при старом ответе
  b.hidden = state.mode !== "text" || !ctx;
  if (b.hidden) return;
  const used = u ? u.prompt + u.completion + Math.round((state.liveChars || 0) / 2.4) : 0, pct = Math.min(100, Math.round((used / ctx) * 100));
  $(".arc", b).style.strokeDasharray = `${100 - pct} 100`;
  b.classList.toggle("warn", pct >= 60);
  $("#ctxText").innerHTML = used ? `${100 - pct}%<span class="hide-xs"> свободно</span>` : `${fmtK(ctx)}<span class="hide-xs"> контекст</span>`;
  b.title = used ? `Свободно ${100 - pct}% контекста` : `Контекст ${fmtK(ctx)} токенов`;
  b.setAttribute("aria-label", b.title);
  b.onclick = () => openJournal(used, ctx, pct);
}

/* ============ журнал работы: что сделано, что осталось ============ */
function openJournal(used, ctx, pct) {
  openSheet([{ id: "journal", label: "Журнал работы", render: (body) => renderJournal(body, used, ctx, pct) }]);
}
async function renderJournal(body, used, ctx, pct) {
  body.innerHTML = "";
  const f = el("div", "form");
  body.appendChild(f);
  const meter = el("p", "help"); meter.style.margin = "0";
  meter.textContent = (used ? `Занято ${fmtK(used)} из ${fmtK(ctx)} токенов контекста, свободно ${100 - pct}%. ` : `Контекст модели: ${fmtK(ctx)} токенов на чат. `)
    + "Когда контекст заполняется, старая часть работы сама сворачивается в этот журнал: цель, что сделано, что не доделано, следующие шаги, решения и файлы. Модель читает журнал перед каждым ответом и продолжает с него, поэтому большой проект можно вести без ограничений по длине.";
  f.appendChild(meter);
  if (state.me.is_owner) {
    const ch = el("button", "btn btn-sm", "Изменить размер контекста");
    ch.onclick = () => {
      openAdmin("mon");
      // блок размера рисуется после загрузки данных — дождаться и прокрутить к нему
      let n = 0;
      const t = setInterval(() => { const h = $(".ctx-opts"); if (h || ++n > 40) { clearInterval(t); if (h) h.parentElement.scrollIntoView({ block: "start", behavior: "smooth" }); } }, 150);
    };
    f.appendChild(ch);
  } else f.appendChild(el("p", "help", "Размер контекста меняет главный администратор."));
  if (!state.chatId) { f.appendChild(el("p", "help", "Чат пока пуст.")); return; }
  let d;
  try { d = await api(`/api/chats/${state.chatId}/journal`); } catch (e) { return toast(e.message, true); }
  const view = el("div", "md journal");
  const draw = () => {
    view.innerHTML = "";
    if (d.journal) renderMarkdown(view, d.journal);
    else view.appendChild(el("p", "help", "Журнала ещё нет: вся переписка пока целиком помещается в контекст. Его можно собрать сейчас, например перед тем как продолжить работу в новом чате проекта."));
  };
  draw();
  f.appendChild(view);
  const row = el("div", "row");
  const refresh = el("button", "btn btn-accent", d.journal ? "Обновить журнал сейчас" : "Собрать журнал сейчас");
  refresh.onclick = async () => {
    refresh.disabled = true; refresh.textContent = "Модель пишет журнал…";
    try { const r = await api(`/api/chats/${state.chatId}/journal/refresh`, { method: "POST", timeout: 320000 }); d.journal = r.journal; toast("Журнал обновлён"); renderJournal(body, used, ctx, pct); }
    catch (e) { toast(e.message, true); refresh.disabled = false; refresh.textContent = "Обновить журнал сейчас"; }
  };
  row.appendChild(refresh);
  if (d.journal) {
    const edit = el("button", "btn", "Исправить вручную");
    edit.onclick = () => {
      const ta = el("textarea", "field mono-field"); ta.rows = 16; ta.value = d.journal; ta.spellcheck = false;
      const save = el("button", "btn btn-accent", "Сохранить журнал");
      const cancel = el("button", "btn btn-ghost", "Отмена");
      cancel.onclick = () => renderJournal(body, used, ctx, pct);
      save.onclick = async () => {
        try { await api(`/api/chats/${state.chatId}/journal`, { method: "PUT", json: { text: ta.value } }); toast("Журнал сохранён, модель будет опираться на него"); renderJournal(body, used, ctx, pct); }
        catch (e) { toast(e.message, true); }
      };
      view.replaceWith(ta); row.innerHTML = ""; row.append(save, cancel); ta.focus();
    };
    const copy = el("button", "btn btn-ghost", "Скопировать");
    copy.onclick = () => copyText(d.journal);
    row.append(edit, copy);
  }
  f.appendChild(row);
  if (d.project_journal) {
    f.appendChild(el("h3", "form-h", "Журнал из другого чата этого проекта"));
    const pv = el("div", "md journal");
    renderMarkdown(pv, d.project_journal);
    f.appendChild(pv);
    f.appendChild(el("p", "help", "Модель видит его и в этом чате, поэтому знает, что уже сделано в проекте."));
  }
}

/* ============ документ: предпросмотр, PDF и комментарии ============ */
const doc = { text: "", msgId: null, sel: "", range: null, comments: 0, key: "", path: "", auto: new Set(), drawn: 0 };
function guessTitle(text) {
  const h = (text.match(/^#{1,3}\s+(.+)$/m) || [])[1];
  if (h) return h.replace(/[*_`]/g, "").trim().slice(0, 120);
  const c = state.chats.find((x) => x.id === state.chatId);
  return c && c.title !== "Новый чат" ? c.title : "Документ";
}
function drawDoc() {
  const body = $("#docBody"), text = doc.text, title = $("#docTitle").value;
  renderMarkdown(body, text.replace(/^#{1,3}\s+.+\n+/, (h) => (title === h.replace(/^#+\s+/, "").replace(/[*_`]/g, "").trim() ? "" : h)));
  $$(".copy-btn", body).forEach((b) => b.remove());
  doc.drawn = performance.now();
}
/* opt: title — название, key — документ из сообщения (обновляется, пока модель пишет), path — файл рабочей папки */
function openDoc(text, m, opt = {}) {
  closeFiles();
  text = plainMarks(unwrapDocs(text));  // в документе — обычный текст без цветных меток студии
  doc.text = text; doc.msgId = m.id; doc.comments = 0; doc.key = opt.key || ""; doc.path = opt.path || "";
  $("#docTitle").value = opt.title || guessTitle(text);
  drawDoc();
  hideCmt();
  $("#doc").hidden = false;
  document.body.classList.add("doc-open");
  requestAnimationFrame(() => $("#doc").classList.add("open"));
  $("#docScroll").scrollTop = 0;
}
/* модель дописывает открытый документ: обновляем на месте, не сбивая прокрутку и выделение */
function syncDoc(d, live) {
  if ($("#doc").hidden) return;
  const text = plainMarks(d.text);
  if (text === doc.text) return;
  const s = window.getSelection();
  const busy = !$("#selPop").hidden || (s && !s.isCollapsed && $("#docBody").contains(s.anchorNode));
  if (live && (busy || performance.now() - doc.drawn < 350)) return;
  const sc = $("#docScroll"), stick = live && sc.scrollTop > 40 && sc.scrollHeight - sc.scrollTop - sc.clientHeight < 160, top = sc.scrollTop;
  doc.text = text;
  if (live) $("#docTitle").value = d.title;
  drawDoc();
  sc.scrollTop = stick ? sc.scrollHeight : top;
}
$("#docCopy").onclick = (e) => copyText(doc.text, e.currentTarget);
$("#docSave").onclick = () => (doc.path ? window.open(rawUrl(doc.path, true), "_self") : saveText(doc.text, $("#docTitle").value.trim()));
function closeDoc() {
  const d = $("#doc");
  d.classList.remove("open");
  doc.key = "";
  closeSidebar();
  document.body.classList.remove("doc-open");
  hideCmt();
  setTimeout(() => { if (!d.classList.contains("open")) d.hidden = true; }, 300);
}
$("#docClose").onclick = closeDoc;
$("#docPdf").onclick = async () => {
  const b = $("#docPdf"), title = $("#docTitle").value.trim() || "Документ";
  b.disabled = true; b.lastChild.textContent = "Собираю…";
  try {
    const r = await fetch("/api/docs/pdf", postJSON({ markdown: doc.text, title }));
    if (!r.ok) { let msg = `Ошибка ${r.status}`; try { msg = (await r.json()).detail || msg; } catch (_) {} throw new Error(msg); }
    const url = URL.createObjectURL(await r.blob());
    const a = el("a"); a.href = url; a.download = `${title.replace(/[\\/:*?"<>|]/g, "_")}.pdf`;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    toast("PDF готов");
  } catch (e) { toast(e.message, true); }
  b.disabled = false; b.lastChild.textContent = "PDF";
};
function hideCmt() { hideSelPop(true); }

/* вопрос или правка к выделенному фрагменту: в сообщениях чата, в документе и в файле из панели «Файлы».
   Фрагменты ложатся карточками над полем ввода, их может быть несколько; в сообщении модель видит, что это, откуда и что с этим сделать */
const QK = {
  ask: { tag: "ВОПРОС", label: "Вопрос", ic: "chat", ph: "Что спросить об этом фрагменте", quick: ["Объясни проще", "Почему так?", "Приведи пример"] },
  edit: { tag: "ПРАВКА", label: "Правка", ic: "edit", ph: "Что изменить в этом фрагменте", quick: ["Сократи", "Перепиши лучше", "Исправь ошибки"] },
};
const QTAG_RE = /^>\s*\[!(ВОПРОС|ПРАВКА)\]\s*(.*)$/i;
state.quotes = [];
const sel = { text: "", range: null, inDoc: false, src: "", kind: "ask" };
function hideSelPop(force) {
  const p = $("#selPop");
  if (!force && (document.activeElement === $("#selNote") || $("#selNote").value.trim())) return;
  p.hidden = true;
  $("#selNote").value = "";
  $("#selNote").style.height = "";
}
function setSelKind(kind) {
  sel.kind = kind;
  const k = QK[kind];
  $$("#selKind button").forEach((b) => b.setAttribute("aria-pressed", b.dataset.k === kind));
  $("#selPop").dataset.kind = kind;
  $("#selNote").placeholder = k.ph;
  const q = $("#selQuick"); q.innerHTML = "";
  for (const t of k.quick) { const b = el("button", "", t); b.type = "button"; b.onclick = () => { $("#selNote").value = t; addQuote(false); }; q.appendChild(b); }
}
function selectionSource() {
  const s = window.getSelection();
  if (!s || s.isCollapsed || !s.rangeCount) return null;
  const r = s.getRangeAt(0);
  const node = r.commonAncestorContainer.nodeType === 1 ? r.commonAncestorContainer : r.commonAncestorContainer.parentElement;
  if (!node) return null;
  const inDoc = !$("#doc").hidden && $("#docBody").contains(node);
  const pre = node.closest("#filesBody.preview pre");
  const msg = node.closest("#thread .msg");
  const inMsg = !!msg && !node.closest(".actions, .approve, .edit-box, .quick, .doc-card, textarea, input");
  const text = s.toString().trim();
  if (!(inDoc || inMsg || pre) || text.length < 2) return null;
  let src = "";
  if (inDoc) src = doc.path ? `файл ${doc.path}` : `документ «${$("#docTitle").value.trim() || "Документ"}»`;
  else if (pre) {
    const b = document.createRange(); b.selectNodeContents(pre); b.setEnd(r.startContainer, r.startOffset);
    const from = b.toString().split("\n").length, to = from + s.toString().replace(/\n+$/, "").split("\n").length - 1;
    src = `файл ${$("#filesTitle").textContent}, ${from === to ? `строка ${from}` : `строки ${from}–${to}`}`;
  } else src = msg.classList.contains("user") ? "моё сообщение" : "твой ответ";
  return { text, range: r.cloneRange(), inDoc, src, area: inDoc || pre ? "edit" : "ask", rect: r.getBoundingClientRect() };
}
function showSelPop() {
  const src = selectionSource();
  const p = $("#selPop");
  if (!src) return hideSelPop(false);
  if (document.activeElement === $("#selNote")) return;
  if (p.hidden) setSelKind(src.area);  // в документе и файле чаще правят, в чате чаще спрашивают
  Object.assign(sel, src);
  $("#selQuote").textContent = src.text.length > 160 ? src.text.slice(0, 160) + "…" : src.text;
  p.hidden = false;
  p.classList.toggle("docked", coarse);
  if (coarse) { p.style.left = p.style.top = ""; return; }
  const w = p.offsetWidth, h = p.offsetHeight, r = src.rect;
  let top = r.top - h - 10;
  if (top < 8) top = Math.min(innerHeight - h - 8, r.bottom + 10);
  p.style.left = Math.max(8, Math.min(innerWidth - w - 8, r.left + r.width / 2 - w / 2)) + "px";
  p.style.top = Math.max(8, top) + "px";
}
let selTimer = 0;
document.addEventListener("selectionchange", () => { clearTimeout(selTimer); selTimer = setTimeout(showSelPop, coarse ? 350 : 120); });
document.addEventListener("mousedown", (e) => { if (!e.target.closest("#selPop")) hideSelPop(true); else if (e.target.closest("button")) e.preventDefault(); });
$("#scroller").addEventListener("scroll", () => { if (!coarse && !$("#selPop").hidden && document.activeElement !== $("#selNote")) showSelPop(); }, { passive: true });
const clipQuote = (t) => (t.length > 4000 ? t.slice(0, 2600) + "\n…\n" + t.slice(-1300) : t);
function quotesText(list) {
  return list.map((q) => `> [!${QK[q.kind].tag}] ${q.src}\n` + clipQuote(q.text).split("\n").map((l) => ("> " + l).trimEnd()).join("\n") + (q.note ? "\n\n" + q.note : "")).join("\n\n");
}
function addQuote(sendNow) {
  if (!sel.text) return;
  const note = $("#selNote").value.trim();
  if (state.mode !== "text") setMode("text");
  state.quotes.push({ kind: sel.kind, src: sel.src, text: sel.text, note });
  if (sel.inDoc && sel.range) { try { const mk = el("mark", "cmt"); mk.title = note; sel.range.surroundContents(mk); } catch (_) {} doc.comments++; }
  window.getSelection().removeAllRanges();
  hideSelPop(true);
  renderQuotes();
  if (sendNow && note) return send();  // пока модель отвечает, send сам поставит в очередь
  // курсор сразу в поле ввода: следующий Enter отправляет. На телефоне с готовой просьбой клавиатуру не открываем
  if (!note || !coarse) { input.focus(); input.setSelectionRange(input.value.length, input.value.length); }
}
function renderQuotes() {
  const row = $("#quoteRow");
  row.innerHTML = "";
  state.quotes.forEach((q, i) => {
    const c = quoteCard(q.kind, q.src, q.text, q.note);
    c.appendChild(iconBtn("x", "Убрать фрагмент", () => { state.quotes.splice(i, 1); renderQuotes(); }, "icon-btn q-x"));
    row.appendChild(c);
  });
  updateSendBtn();
  saveDraft();
}
function quoteCard(kind, src, text, note) {
  const k = QK[kind], c = el("div", "q-card q-" + kind), h = el("div", "q-h");
  h.innerHTML = icon(k ? k.ic : "reply");
  h.append(el("b", "", k ? k.label : "Фрагмент"), el("span", "", src === "твой ответ" ? "ответ в чате" : src || ""));
  const t = el("div", "q-t", text);
  t.onclick = () => t.classList.toggle("all");
  c.append(h, t);
  if (note) c.appendChild(el("div", "q-n", note));
  return c;
}
/* ----- большой вставленный текст: карточка над полем ввода, по нажатию открывается и правится -----
   В сообщении он лежит блоком <вставка №1 · 96 строк> … </вставка №1> (то же читает сервер, app/paste.py) */
state.pastes = [];
const PASTE_CHARS = 1500, PASTE_LINES = 20;
const pasteRx = () => /^<вставка №(\d+)([^\n>]*)>\n([\s\S]*?)(?:\n<\/вставка №\1>[ \t]*(?=\n|$(?![\s\S]))|$(?![\s\S]))/gm;
const isBigText = (t) => t.length >= PASTE_CHARS || t.trim().split("\n").length >= PASTE_LINES;
const linesOf = (t) => t.split("\n").length;
function plural(n, one, few, many) { const a = n % 100, b = n % 10; return a > 10 && a < 20 ? many : b === 1 ? one : b > 1 && b < 5 ? few : many; }
const pasteSize = (t) => { const n = linesOf(t); return n > 1 ? `${n} ${plural(n, "строка", "строки", "строк")}` : `${t.length} ${plural(t.length, "знак", "знака", "знаков")}`; };
function pastesText(list) {
  let n = 0;
  return list.map((t) => {
    do n++; while (list.some((x) => x.includes(`</вставка №${n}>`)));  // такая же метка внутри текста не оборвёт блок
    return `<вставка №${n} · ${pasteSize(t)}>\n${t}\n</вставка №${n}>`;
  }).join("\n\n");
}
function splitPastes(content) {
  const list = [];
  const rest = (content || "").replace(pasteRx(), (_, n, info, t) => { list.push(t); return ""; });
  return { list, rest: list.length ? rest.replace(/\n{3,}/g, "\n\n").trim() : rest };
}
const unpaste = (content) => (content || "").replace(pasteRx(), (_, n, info, t) => t);
function pasteCard(text, onOpen, onRemove, info) {
  const c = el("div", "paste-card"), b = el("button", "paste-main");
  b.type = "button";
  b.title = onRemove ? "Открыть и отредактировать" : "Открыть";
  b.append(el("span", "paste-t", (text.split("\n").find((l) => l.trim()) || "").trim().slice(0, 200)), el("span", "paste-n", "Вставлено · " + (info || pasteSize(text))));
  b.onclick = onOpen;
  c.appendChild(b);
  if (onRemove) c.appendChild(iconBtn("x", "Убрать вставленный текст", onRemove, "icon-btn paste-x"));
  return c;
}
function renderPasteRow(row, list, changed) {
  row.innerHTML = "";
  list.forEach((t, i) => row.appendChild(pasteCard(t, () => openPaste(t, {
    save: (v) => { if (v.trim()) list[i] = v; else list.splice(i, 1); changed(); },
    remove: () => { list.splice(i, 1); changed(); },
  }), () => { list.splice(i, 1); changed(); })));
}
function renderPastes() {
  renderPastes0();
  updateSendBtn();
  saveDraft();
}
const renderPastes0 = () => renderPasteRow($("#pasteRow"), state.pastes, () => { renderPastes(); input.focus(); });
function openPaste(text, edit) {
  openSheet([{ id: "paste", label: "Вставленный текст", render: (b) => {
    const ta = el("textarea", "field paste-edit"), info = el("span", "sub"), row = el("div", "paste-acts");
    ta.value = text; ta.readOnly = !edit; ta.spellcheck = false;
    ta.setAttribute("aria-label", "Вставленный текст");
    const count = () => { info.textContent = `${pasteSize(ta.value)}${linesOf(ta.value) > 1 ? ` · ${ta.value.length.toLocaleString("ru")} ${plural(ta.value.length, "знак", "знака", "знаков")}` : ""}`; };
    const bt = (label, cls, fn) => { const x = el("button", "btn btn-sm " + cls, label); x.type = "button"; x.onclick = fn; return x; };
    count();
    ta.oninput = count;
    row.append(info);
    if (edit) {
      const save = () => { closeSheet(); edit.save(ta.value); };
      ta.onkeydown = (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save(); } };
      row.append(bt("Убрать", "btn-ghost", () => { closeSheet(); edit.remove(); }), bt("Отмена", "btn-ghost", closeSheet), bt("Сохранить", "btn-accent", save));
    } else row.append(bt("Скопировать", "btn-accent", () => copyText(ta.value)));
    b.append(ta, row);
    if (!coarse) { ta.focus(); ta.setSelectionRange(0, 0); ta.scrollTop = 0; }
  } }]);
}
/* сообщение пользователя: вставки и фрагменты — карточками, остальное обычным текстом */
function fillQuoted(box, content) {
  const rx = pasteRx();
  if (!rx.test(content || "")) return fillFragments(box, content);
  rx.lastIndex = 0;
  let at = 0, m, row = null;
  const text = (t) => { t = t.replace(/^\n+|\s+$/g, ""); if (t) { row = null; box.appendChild(fillFragments(el("div", "q-text"), t)); } };
  while ((m = rx.exec(content))) {
    text(content.slice(at, m.index));
    if (!row) { row = el("div", "paste-row"); box.appendChild(row); }
    const body = m[3];
    row.appendChild(pasteCard(body, () => openPaste(body), null, m[2].replace(/^[\s·]+/, "")));
    at = m.index + m[0].length;
  }
  text(content.slice(at));
  box.classList.add("has-q");
  return box;
}
function fillFragments(box, content) {
  const lines = (content || "").split("\n");
  if (!lines.some((l) => /^>/.test(l))) { box.textContent = content || ""; return box; }
  let plain = [], i = 0;
  const flush = () => { const t = plain.join("\n").replace(/^\n+|\s+$/g, ""); if (t) box.appendChild(el("div", "q-text", t)); plain = []; };
  while (i < lines.length) {
    if (!/^>/.test(lines[i])) { plain.push(lines[i++]); continue; }
    flush();
    const m = QTAG_RE.exec(lines[i]), body = [];
    if (m) i++;
    while (i < lines.length && /^>/.test(lines[i]) && !QTAG_RE.test(lines[i])) body.push(lines[i++].replace(/^> ?/, ""));
    box.appendChild(quoteCard(m ? (m[1].toUpperCase() === "ПРАВКА" ? "edit" : "ask") : "none", m ? m[2] : "", body.join("\n")));
  }
  flush();
  box.classList.add("has-q");
  return box;
}
$("#selNote").addEventListener("input", (e) => { e.target.style.height = "auto"; e.target.style.height = Math.min(e.target.scrollHeight, 120) + "px"; });
$("#selNote").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); addQuote(true); }
  else if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); addQuote(false); }
  else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); hideSelPop(true); }
});
$$("#selKind button").forEach((b) => (b.onclick = () => setSelKind(b.dataset.k)));
$("#selAdd").onclick = () => addQuote(false);
$("#selSend").onclick = () => { if ($("#selNote").value.trim()) addQuote(true); else $("#selNote").focus(); };

/* ============ тема ============ */
function applyTheme(t) {
  const light = t === "light";
  if (light) document.documentElement.dataset.theme = "light"; else delete document.documentElement.dataset.theme;
  try { localStorage.setItem("ap_theme", light ? "light" : "dark"); } catch (_) {}
  $('meta[name="theme-color"]').content = light ? "#F2F4F8" : "#0C1322";
  const b = $("#themeBtn");
  b.innerHTML = icon(light ? "moon" : "sun");
  b.title = light ? "Тёмная тема" : "Светлая тема";
  b.setAttribute("aria-label", b.title);
}
$("#themeBtn").onclick = () => applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
applyTheme(document.documentElement.dataset.theme === "light" ? "light" : "dark");

/* ============ очередь сообщений ============ */
state.queue = [];
function queueText(content) {
  const { list, rest } = splitPastes(content);
  return list.length ? (rest ? rest + " " : "") + `[вставленный текст${list.length > 1 ? ": " + list.length : ""}]` : rest;
}
async function loadQueue() {
  const id = state.chatId;
  if (!id) return setQueue([]);
  try { const r = await api(`/api/chats/${id}/queue`); if (state.chatId === id) setQueue(r.queue, r.busy); } catch (_) {}
}
function setQueue(items, busy) {
  state.queue = items || [];
  const bar = $("#queueBar");
  bar.hidden = !state.queue.length;
  bar.innerHTML = "";
  if (!state.queue.length) return;
  const head = el("div", "queue-head");
  head.append(el("span", "", `В очереди: ${state.queue.length}`));
  const idle = busy === false || (busy === undefined && !state.busy && !(state.chats.find((c) => c.id === state.chatId) || {}).busy);
  if (idle) {
    const run = el("button", "btn btn-accent btn-sm", "Отправить сейчас");
    run.onclick = async () => {
      run.disabled = true;
      try {
        const r = await api(`/api/chats/${state.chatId}/queue/run`, { method: "POST" });
        if (r.busy) toast("Модель ещё отвечает, это сообщение пойдёт следующим");
        openChat(state.chatId);
      } catch (e) { toast(e.message, true); run.disabled = false; }
    };
    head.appendChild(run);
  } else head.appendChild(el("span", "sub", "модель возьмёт после текущего ответа"));
  bar.appendChild(head);
  state.queue.forEach((q, i) => {
    const row = el("div", "queue-item");
    const t = el("span", "qt", (q.mode !== "text" ? ({ image: "Фото: ", video: "Видео: " }[q.mode] || "") : "") + (queueText(q.content).replace(/^>\s*\[!(\p{L}+)\].*\n(?:>.*\n?)+/gmu, (_, w) => w[0] + w.slice(1).toLowerCase() + " к фрагменту. ").trim() || "без текста") + (q.files ? ` · файлов: ${q.files}` : ""));
    const x = iconBtn("x", "Убрать из очереди", async () => {
      try { const r = await api(`/api/chats/${state.chatId}/queue/${i}`, { method: "DELETE" }); setQueue(r.queue); } catch (e) { toast(e.message, true); }
    });
    const now = el("button", "btn btn-sm q-now");
    now.type = "button";
    now.innerHTML = icon("up") + "Сейчас";
    now.title = q.mode === "text" && !q.files ? "Отправить прямо в текущий ответ: модель прервётся и сразу учтёт" : "Прервать текущий ответ и отправить это первым";
    now.onclick = async () => {
      now.disabled = true;
      if (!(await sendQueuedNow(state.chatId, i))) now.disabled = false;
    };
    row.append(el("span", "qn", String(i + 1)), t, now, x);
    bar.appendChild(row);
  });
}

// сообщение видно в чате сразу, ещё до того как модель на него отреагирует; настоящая заметка из потока его заменит
function showPendingNote(chatId, text) {
  const wrap = state.liveId && state.chatId === chatId && $(`.msg.assistant[data-id="${state.liveId}"]`);
  if (!wrap) return toast("Отправлено модели");
  const own = splitPastes(text).rest;  // вставки в очереди сокращены, сравниваем свои слова
  const got = (wrap._msg && wrap._msg.parts || []).some((p) => p.type === "user_note" && Date.now() / 1000 - (p.t || 0) < 5 && splitPastes(p.text).rest.startsWith(own));
  if (got) return;
  const n = el("div", "part user-note pending");
  n.append(el("div", "un-label", "Отправлено. Если модель сейчас пишет файл или выполняет команду, ответит сразу после"), fillQuoted(el("div", "un-text"), text));
  wrap.insertBefore(n, $(":scope > .live-status", wrap));
  scrollBottom(true);
}
// дождаться, пока сервер возьмёт сообщение из очереди, и сразу открыть новый ответ
async function openWhenTaken(chatId, was) {
  for (let k = 0; k < 60 && state.chatId === chatId; k++) {
    try {
      const r = await api(`/api/chats/${chatId}/queue`);
      if (r.queue.length < was && !state.busy) break;
    } catch (_) {}
    await new Promise((ok) => setTimeout(ok, 250));
  }
  if (state.chatId === chatId) openChat(chatId);
}

// отправить сообщение из очереди сразу: текст уходит прямо в идущий ответ, с файлами — прерывает его и идёт первым
async function sendQueuedNow(chatId, i) {
  const text = (state.queue[i] || {}).content || "";
  try {
    const r = await api(`/api/chats/${chatId}/queue/${i}/now`, { method: "POST" });
    setQueue(r.queue);
    if (r.how === "injected") showPendingNote(chatId, text);
    else { if (r.how === "restarted") toast("Останавливаю текущий ответ, отправляю это"); openWhenTaken(chatId, r.queue.length); }
    return true;
  } catch (e) { toast(e.message, true); return false; }
}

/* ============ план и проект ============ */
function inProjectNow() {
  const chat = state.chats.find((c) => c.id === state.chatId);
  return chat ? !!chat.project_id : !!state.projectId;
}
function renderProjChip() {
  if (state.mode === "text") renderOpts();
  const chat = state.chats.find((c) => c.id === state.chatId);
  const pid = chat ? chat.project_id : state.projectId;
  const p = state.projects.find((x) => x.id === pid);
  const b = $("#projChip");
  b.hidden = !p;
  if (p) { $("#projChipName").textContent = p.name; b.onclick = () => openProject(p.id); }
}
async function loadPlan() {
  const id = state.chatId;
  if (!id) return setPlan([]);
  try { const w = await api(`/api/chats/${id}/work`); if (state.chatId === id) setPlan(w.plan || []); } catch (_) {}
}
const PLAN_ICON = { done: "check", skipped: "x" };
function planList(plan) {
  const ol = el("ol", "plan-list");
  for (const x of plan) {
    const li = el("li", "st-" + x.status);
    const m = el("span", "pm");
    if (x.status === "doing") m.appendChild(el("span", "st spin")); else if (PLAN_ICON[x.status]) m.innerHTML = icon(PLAN_ICON[x.status]);
    li.append(m, el("span", "", x.text));
    ol.appendChild(li);
  }
  return ol;
}
function setPlan(plan) {
  state.plan = plan || [];
  const bar = $("#planBar");
  const total = state.plan.length, done = state.plan.filter((x) => x.status === "done").length;
  const finished = total && state.plan.every((x) => x.status === "done" || x.status === "skipped");
  // выполненный план не висит над полем ввода: виден только пока модель работает, потом прячется
  const show = total && (!finished || state.busy);
  bar.hidden = !show;
  if (!show) { bar.innerHTML = ""; bar.classList.remove("open"); return; }
  const cur = state.plan.find((x) => x.status === "doing") || state.plan.find((x) => x.status === "todo");
  const wasOpen = bar.classList.contains("open");
  bar.innerHTML = "";
  const head = el("button", "plan-head");
  head.type = "button";
  head.innerHTML = icon("list") + `<span class="pc">План ${done} из ${total}</span><span class="pt">${cur ? esc(cur.text) : "Все шаги выполнены"}</span>` + icon("chev", "ico chev");
  head.onclick = () => bar.classList.toggle("open");
  const close = iconBtn("x", "Убрать план", async () => {
    if (!state.chatId) return setPlan([]);
    try { await api(`/api/chats/${state.chatId}/plan`, { method: "DELETE" }); setPlan([]); } catch (e) { toast(e.message, true); }
  });
  close.classList.add("plan-x");
  const prog = el("i", "plan-prog"); prog.style.setProperty("--p", total ? done / total : 0);
  bar.append(head, close, prog, planList(state.plan));
  bar.classList.toggle("open", wasOpen);
}

async function openProject(pid) {
  let p;
  try { p = await api(`/api/projects/${pid}`); } catch (e) { return toast(e.message, true); }
  const reload = async () => { p = await api(`/api/projects/${pid}`); return p; };
  closeSidebar();
  openSheet([
    { id: "over", label: "Проект", render: (b) => renderProjectOverview(b, p, reload) },
    { id: "instr", label: "Инструкции и память", render: (b) => renderProjectTexts(b, p) },
  ]);
}
function renderProjectOverview(body, p, reload) {
  body.innerHTML = "";
  const f = el("div", "form");
  const name = el("input", "field"); name.value = p.name;
  name.onchange = async () => { try { await api(`/api/projects/${p.id}`, { method: "PATCH", json: { name: name.value } }); p.name = name.value; loadProjects(); } catch (e) { toast(e.message, true); } };
  f.appendChild(field("Название", name));

  // репозиторий проекта: модель работает только с ним (границы проекта)
  const repoBox = el("div");
  const drawRepo = async () => {
    if (ghAllowed === null) { try { ghAllowed = await api("/api/me/github/allowed"); } catch (_) { ghAllowed = []; } }
    repoBox.innerHTML = "";
    if (!ghAllowed.length && !p.repo) {
      repoBox.appendChild(field("Репозиторий GitHub", el("p", "help", "Нет разрешённых репозиториев. Добавь токен и репозитории в Настройки → GitHub.")));
      return;
    }
    const opts = [["", "Без репозитория"]];
    for (const r of ghAllowed) opts.push([r.repo, r.repo, { hint: r.access === "write" ? "чтение и запись" : "только чтение" }]);
    if (p.repo && !ghAllowed.some((r) => r.repo === p.repo)) opts.push([p.repo, p.repo, { hint: "нет доступа", disabled: true }]);
    const dd = dropdown({
      value: p.repo || "", options: opts, title: "Репозиторий проекта", cls: "field dd-field",
      onChange: async (v, old) => {
        try { const r = await api(`/api/projects/${p.id}`, { method: "PATCH", json: { repo: v } }); p.repo = r.repo; loadProjects(); toast(v ? `Проект привязан к ${v}` : "Репозиторий отвязан"); }
        catch (e) { dd.value = old; toast(e.message, true); }
      },
    });
    repoBox.appendChild(field("Репозиторий GitHub", dd, "Модель склонирует его в папку проекта и будет работать только с ним: другие репозитории в этом проекте недоступны."));
  };
  drawRepo();
  f.appendChild(repoBox);

  f.appendChild(el("h3", "form-h", "Файлы проекта"));
  const fh = el("p", "help");
  fh.textContent = p.files
    ? `${p.files} файл(ов), ${fmtSize(p.size)}. Файлы хранятся на сервере временно. Скачай ZIP, проверь, что он открывается, и нажми «Я сохранил» — папка очистится, а чаты, план и заметки останутся.`
    : p.saved_at ? `Файлы сохранены и удалены с сервера ${new Date(p.saved_at * 1000).toLocaleString("ru")}. Новые появятся, когда модель снова что-то создаст.` : "Пока пусто. Сюда модель будет складывать файлы программы.";
  f.appendChild(fh);
  if (p.files) {
    const r = el("div", "row");
    const dl = el("a", "btn btn-accent", "Скачать ZIP");
    dl.href = `/api/projects/${p.id}/zip`;
    const saved = el("button", "btn", "Я сохранил, очистить");
    saved.onclick = async () => {
      if (!(await dialog({ text: "Файлы проекта будут удалены с сервера. Ты уже скачал ZIP и проверил, что он открывается?", ok: "Да, очистить", danger: true }))) return;
      try { await api(`/api/projects/${p.id}/saved`, { method: "POST" }); await reload(); renderProjectOverview(body, p, reload); refreshFilesCount(); toast("Папка проекта очищена"); } catch (e) { toast(e.message, true); }
    };
    r.append(dl, saved);
    if (state.chats.some((c) => c.id === state.chatId && c.project_id === p.id)) {
      const open = el("button", "btn", "Открыть файлы");
      open.onclick = () => { closeSheet(); openFiles(); };
      r.appendChild(open);
    }
    f.appendChild(r);
  }

  f.appendChild(el("h3", "form-h", "Разрешения модели"));
  const row = el("div", "list-row");
  const g = el("div", "grow");
  g.append(el("div", "", "Всегда разрешать в папке проекта"), el("div", "sub", "Создание, изменение и удаление файлов и запуск команд без вопросов, только внутри папки этого проекта. Отправка на GitHub спрашивает всегда."));
  row.append(g, switchBtn(p.always_allow, async (v) => { await api(`/api/projects/${p.id}`, { method: "PATCH", json: { always_allow: v } }); p.always_allow = v; }));
  f.appendChild(row);

  if (p.plan.length) {
    f.appendChild(el("h3", "form-h", `План: ${p.plan.filter((x) => x.status === "done").length} из ${p.plan.length}`));
    f.appendChild(planList(p.plan));
    const clr = el("button", "btn btn-sm", "Очистить план");
    clr.onclick = async () => { try { await api(`/api/projects/${p.id}`, { method: "PATCH", json: { plan: [] } }); p.plan = []; renderProjectOverview(body, p, reload); loadPlan(); } catch (e) { toast(e.message, true); } };
    const r2 = el("div", "row"); r2.appendChild(clr); f.appendChild(r2);
  }

  f.appendChild(el("h3", "form-h", `Чаты проекта: ${p.chats.length}`));
  const r3 = el("div", "row");
  const del = el("button", "btn btn-danger", "Удалить проект");
  del.onclick = async () => {
    if (!(await dialog({ text: `Удалить проект «${p.name}» со всеми чатами (${p.chats.length}), файлами, планом и заметками?`, ok: "Удалить", danger: true }))) return;
    try { await api(`/api/projects/${p.id}`, { method: "DELETE" }); closeSheet(); await Promise.all([loadChats(), loadProjects()]); enterProject(null); } catch (e) { toast(e.message, true); }
  };
  r3.appendChild(del);
  f.appendChild(r3);
  body.appendChild(f);
}
function renderProjectTexts(body, p) {
  body.innerHTML = "";
  const f = el("div", "form");
  const ins = el("textarea", "field"); ins.rows = 6; ins.value = p.instructions;
  ins.placeholder = "Например: пишем на Python 3.11, интерфейс на русском, данные храним в SQLite. Код с комментариями.";
  f.appendChild(field("Инструкции проекта", ins, "Модель видит их в каждом чате этого проекта."));
  const mem = el("textarea", "field"); mem.rows = 8; mem.value = p.memory || ""; mem.maxLength = p.memory_limit || 10000;
  mem.placeholder = "- Бэкенд на FastAPI, база PostgreSQL\n- Деплой через docker compose на сервер X\n- Решили не использовать Redis";
  const memCnt = el("p", "help");
  const memUpd = () => { memCnt.textContent = `${mem.value.length} из ${p.memory_limit || 10000} символов.`; };
  mem.oninput = memUpd; memUpd();
  f.appendChild(field("Память проекта", mem, "Факты и решения, общие для всех чатов проекта. Модель дописывает сюда сама, когда что-то решено, и видит это в каждом чате проекта."));
  f.appendChild(memCnt);
  const notes = el("textarea", "field"); notes.rows = 8; notes.value = p.notes;
  notes.placeholder = "Здесь модель сама ведёт заметки: как устроена программа, какие решения приняты, что осталось сделать.";
  f.appendChild(field("Заметки проекта", notes, "Модель дописывает сюда сама, ты можешь поправить."));
  const save = el("button", "btn btn-accent", "Сохранить");
  save.onclick = async () => {
    try { const r = await api(`/api/projects/${p.id}`, { method: "PATCH", json: { instructions: ins.value, notes: notes.value, memory: mem.value } }); p.instructions = r.instructions; p.notes = r.notes; p.memory = r.memory; toast("Сохранено"); } catch (e) { toast(e.message, true); }
  };
  const r = el("div", "row"); r.appendChild(save); f.appendChild(r);
  body.appendChild(f);
}

/* ============ чаты ============ */
async function loadChats() {
  state.chats = await api("/api/chats");
  for (const c of state.chats) if (!(c.id in state.seen)) state.seen[c.id] = c.last_reply || 0;
  renderChats();
  updateTabTitle();
  clearTimeout(chatsTimer);
  chatsTimer = setTimeout(pollChats, (state.queue && state.queue.length) ? 1500 : state.chats.some((c) => c.busy || c.queued) ? 3000 : 15000);
}

function dayGroup(ts) {
  const d = new Date(ts * 1000), now = new Date();
  const start = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  if (d.getTime() >= start) return "Сегодня";
  if (d.getTime() >= start - 864e5) return "Вчера";
  if (d.getTime() >= start - 7 * 864e5) return "На этой неделе";
  return "Раньше";
}
/* активность чатов: идёт работа, ждёт разрешения, новый ответ */
function chatState(c) {
  if (c.awaiting) return "awaiting";
  if (c.busy || c.queued) return "busy";
  if (c.id !== state.chatId && c.last_reply && c.last_reply > (state.seen[c.id] || 0) + 0.5) return "unread";
  return "";
}
function markSeen(id) {
  if (!id) return;
  state.seen[id] = Date.now() / 1000 + 1;
  const keys = Object.keys(state.seen);
  if (keys.length > 400) keys.slice(0, keys.length - 300).forEach((k) => delete state.seen[k]);
  try { localStorage.setItem("ap_seen", JSON.stringify(state.seen)); } catch (_) {}
}
/* ============ уведомления браузера: ответ готов, нужно разрешение — когда ты на другой вкладке ============ */
const canNotify = "Notification" in window && window.isSecureContext;
let swReg = null;
if (canNotify && "serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js", { scope: "/" }).then((r) => { swReg = r; }).catch(() => {});
  navigator.serviceWorker.addEventListener("message", (e) => {
    const m = e.data && e.data.type === "open" && /#c(\d+)/.exec(e.data.url || "");
    if (m && state.me) openChat(Number(m[1]));
  });
}
function notifyOn() { return canNotify && Notification.permission === "granted" && localStorage.getItem("ap_notify") !== "0"; }
function awayFromTab() { return document.hidden || !document.hasFocus(); }
const notified = new Set();
/* вкладок студии может быть несколько, а уведомление нужно одно: кто первый записал событие в общую память браузера, тот и сообщает */
async function claimNotice(key) {
  if (notified.has(key)) return false;
  notified.add(key);
  const take = () => {
    try {
      const now = Date.now(), all = JSON.parse(localStorage.getItem("ap_ntf") || "{}");
      for (const k in all) if (now - all[k] > 180000) delete all[k];
      if (all[key]) return false;
      all[key] = now;
      localStorage.setItem("ap_ntf", JSON.stringify(all));
    } catch (_) {}
    return true;
  };
  setTimeout(() => notified.delete(key), 180000);
  return navigator.locks ? navigator.locks.request("ap_ntf", take) : take();
}
/* человек смотрит в студию в другой вкладке: там он и так всё видит */
function markFocus() { try { if (!document.hidden && document.hasFocus()) localStorage.setItem("ap_focus", Date.now()); } catch (_) {} }
function focusElsewhere() { try { return Date.now() - Number(localStorage.getItem("ap_focus") || 0) < 4000; } catch (_) { return false; } }
setInterval(markFocus, 1500);
addEventListener("focus", markFocus);
function plainSnippet(t) {
  return (t || "").replace(/<think>[\s\S]*?<\/think>/g, "").replace(/```[\s\S]*?```/g, " [код] ").replace(/[#*_`>|[\]]/g, "").replace(/\(https?:[^)]+\)/g, "").replace(/\s+/g, " ").trim().slice(0, 160);
}
async function showNotice(title, body, chatId, key, force) {
  if (!force) {
    if (!notifyOn() || !(await claimNotice(key)) || !awayFromTab() || focusElsewhere()) return;
  } else if (!canNotify || Notification.permission !== "granted") return;
  // у чата одно уведомление: новое заменяет старое, а не копится рядом
  const opts = { body: body || "", tag: chatId ? "c" + chatId : key || "ap", renotify: true, icon: "/static/notify.png", badge: "/static/notify.png", data: { url: chatId ? "/#c" + chatId : "/" } };
  try {
    if (swReg && swReg.showNotification) return await swReg.showNotification(title, opts);
    const n = new Notification(title, opts);
    n.onclick = () => { window.focus(); if (chatId && chatId !== state.chatId) openChat(chatId); n.close(); };
  } catch (_) {}
}
function noticeFor(c) {
  // что именно случилось в чате: по последнему ответу
  const [mode, status, text] = (c.last_text || "||").split("|");
  const rest = (c.last_text || "").split("|").slice(2).join("|");
  const withText = localStorage.getItem("ap_notify_text") !== "0";
  if (c.awaiting || status === "awaiting") return ["Нужно твоё разрешение", `«${c.title}»: модель ждёт, чтобы ты разрешил действие`];
  if (status === "error") return [`Ошибка в чате «${c.title}»`, "Открой чат, чтобы посмотреть, что пошло не так"];
  if (mode === "image") return ["Фото готово", `«${c.title}»`];
  if (mode === "video") return ["Видео готово", `«${c.title}»`];
  return [`Ответ готов: «${c.title}»`, withText ? plainSnippet(rest || text) || "Открой чат, чтобы прочитать" : "Открой чат, чтобы прочитать"];
}
function maybeAskNotify() {
  if (!canNotify || Notification.permission !== "default" || localStorage.getItem("ap_notify_asked")) return;
  if ($("#notifyAsk")) return;
  const box = el("div", "notify-ask");
  box.id = "notifyAsk";
  box.setAttribute("role", "dialog");
  box.append(el("div", "na-t", "Сообщать, когда ответ готов?"), el("div", "na-s", "Пришлю уведомление, если ты на другой вкладке или в другой программе."));
  const row = el("div", "row");
  const yes = el("button", "btn btn-accent btn-sm", "Включить");
  const no = el("button", "btn btn-ghost btn-sm", "Не сейчас");
  const done = () => { localStorage.setItem("ap_notify_asked", "1"); box.remove(); };
  yes.onclick = async () => {
    done();
    const r = await Notification.requestPermission();
    if (r === "granted") { localStorage.setItem("ap_notify", "1"); toast("Уведомления включены"); showNotice("Уведомления включены", "Так будет выглядеть сообщение о готовом ответе", null, "test", true); }
    else toast("Браузер запретил уведомления. Включить можно в Настройки → Уведомления", true);
  };
  no.onclick = done;
  row.append(yes, no);
  box.appendChild(row);
  document.body.appendChild(box);
}

let chatsTimer = 0, chatsSig = "";
function sigOf(list) { return list.map((c) => [c.id, c.title, c.busy, c.awaiting, c.last_reply, c.project_id, c.queued].join(":")).join("|"); }
async function pollChats() {
  clearTimeout(chatsTimer);
  try {
    // вкладка в фоне: опрашиваем реже, но опрашиваем — иначе не узнаем, что пора прислать уведомление
    if (state.me && (!document.hidden || notifyOn())) {
      const before = new Map(state.chats.map((c) => [c.id, c]));
      const list = await api("/api/chats");
      for (const c of list) {
        if (!(c.id in state.seen)) state.seen[c.id] = c.last_reply || 0;
        const old = before.get(c.id);
        if (!old) continue;
        const finished = (c.last_reply || 0) > (old.last_reply || 0) && !c.busy;
        const nowAwaiting = !old.awaiting && c.awaiting;
        if (finished || nowAwaiting) {
          const [t, b] = noticeFor(c);
          showNotice(t, b, c.id, c.awaiting ? `m${c.last_id}:a:${c.last_reply}` : `m${c.last_id}:d`);
        }
        if (document.hidden || c.id === state.chatId) continue;
        if (old.busy && !c.busy) toast(c.awaiting ? `«${c.title}» ждёт твоего разрешения` : `Готов ответ в чате «${c.title}»`);
        else if (nowAwaiting) toast(`«${c.title}» ждёт твоего разрешения`);
      }
      const curOld = before.get(state.chatId), curNew = list.find((c) => c.id === state.chatId);
      if (curNew && (!curOld || curOld.queued !== curNew.queued)) loadQueue();
      // сервер отвечает в открытом чате, а страница к ответу не подключена (ответ начался из очереди): подключаемся
      if (curNew && curNew.busy && !state.busy && !state.pollers.size && Date.now() - (state.healAt || 0) > 5000) {
        state.healAt = Date.now();
        setTimeout(() => { if (!state.busy && state.chatId === curNew.id) openChat(curNew.id); }, 200);
      }
      state.chats = list;
      const sig = sigOf(list) + "#" + state.chatId;
      if (sig !== chatsSig) { chatsSig = sig; renderChats(); }
      updateTabTitle();
    }
  } catch (_) {}
  const active = state.chats.some((c) => c.busy || c.queued);
  chatsTimer = setTimeout(pollChats, document.hidden ? (active ? 5000 : 30000) : (state.queue && state.queue.length) ? 1500 : active ? 3000 : 15000);
}
function updateTabTitle() {
  const n = state.chats.filter((c) => ["unread", "awaiting"].includes(chatState(c))).length;
  document.title = (n ? `(${n}) ` : "") + "AI Studio";
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) pollChats(); });

function curProject() { return state.projects.find((p) => p.id === state.projectId) || null; }
async function loadProjects() { try { state.projects = await api("/api/projects"); } catch (_) {} renderChats(); renderProjChip(); }
function enterProject(pid, fromUrl) {
  state.projectId = pid;
  tabSet("ap_project", pid || "");
  const p = curProject();
  const inside = state.chats.find((c) => c.id === state.chatId && (c.project_id || null) === pid);
  if (!inside) newChat(fromUrl); else { renderChats(); syncUrl(!fromUrl); }
  $("#hello").textContent = p ? `Проект «${p.name}»` : `Что строим, ${state.me.username}?`;
  updateHint();
}
function chatItem(c) {
  const item = el("a", "chat-item" + (c.id === state.chatId ? " active" : ""));
  item.dataset.id = c.id;
  item.appendChild(el("span", "t", c.title));
  const st = chatState(c);
  if (st) {
    const d = el("span", "cdot " + st);
    d.title = { busy: "Идёт работа", awaiting: "Ждёт твоего разрешения", unread: "Новый ответ" }[st];
    item.appendChild(d);
  }
  const acts = el("span", "acts");
  if (c.pinned) { item.classList.add("pinned"); item.insertAdjacentHTML("beforeend", icon("pin", "ico pin-mark")); }
  acts.appendChild(iconBtn("pin", c.pinned ? "Открепить" : "Закрепить вверху", async (e) => {
    e.stopPropagation();
    try {
      const r = await api(`/api/chats/${c.id}/pin`, { method: "PUT", json: { pinned: !c.pinned } });
      c.pinned = r.pinned ? Date.now() / 1000 : 0;
      renderChats();
    } catch (er) { toast(er.message, true); }
  }));
  acts.appendChild(iconBtn("download", "Скачать чат целиком: переписка и файлы", (e) => { e.stopPropagation(); saveArchive(`/api/chats/${c.id}/export`); }));
  acts.appendChild(iconBtn("edit", "Переименовать", (e) => { e.stopPropagation(); renameInline(item, c); }));
  acts.appendChild(iconBtn("trash", "Удалить", async (e) => {
    e.stopPropagation();
    const msg = c.project_id ? `Удалить чат «${c.title}»? Файлы проекта останутся.` : `Удалить чат «${c.title}» вместе с файлами?`;
    if (!(await dialog({ text: msg, ok: "Удалить", danger: true }))) return;
    await api(`/api/chats/${c.id}`, { method: "DELETE" }).catch((er) => toast(er.message, true));
    if (c.id === state.chatId) newChat();
    loadChats(); loadProjects();
  }));
  item.appendChild(acts);
  // кнопки внутри ссылки не должны переходить по ней
  acts.addEventListener("click", (e) => e.preventDefault(), true);
  navLink(item, "#c" + c.id, () => { openChat(c.id); closeSidebar(); });
  return item;
}
function renderChats() {
  const list = $("#chatList");
  const q = $("#chatSearch").value.trim().toLowerCase();
  list.innerHTML = "";
  const p = curProject();
  $("#newChat").lastChild.textContent = p ? "Новый чат в проекте" : "Новый чат";
  if (p) {
    const head = el("div", "proj-head");
    const back = iconBtn("back", "Все чаты", () => enterProject(null));
    const name = el("button", "proj-name", p.name);
    name.title = "Настройки проекта";
    name.onclick = () => openProject(p.id);
    head.append(back, name, iconBtn("sliders", "Настройки проекта", () => openProject(p.id)));
    list.appendChild(head);
    const items = state.chats.filter((c) => c.project_id === p.id && (!q || c.title.toLowerCase().includes(q)));
    if (!items.length) list.appendChild(el("div", "chat-empty", q ? "Ничего не нашлось" : "В проекте пока нет чатов. Напиши первое сообщение."));
    [...items.filter((c) => c.pinned).sort((a, b) => b.pinned - a.pinned), ...items.filter((c) => !c.pinned)].forEach((c) => list.appendChild(chatItem(c)));
    return;
  }
  const ph = el("div", "chat-group group-row");
  ph.append(el("span", "", "Проекты"), iconBtn("plus", "Новый проект", newProject));
  list.appendChild(ph);
  const projs = state.projects.filter((x) => !q || x.name.toLowerCase().includes(q));
  if (!projs.length && !q) {
    const hint = el("button", "proj-item ghost");
    hint.innerHTML = icon("layers") + "<span>Создать проект</span>";
    hint.onclick = newProject;
    list.appendChild(hint);
  }
  for (const x of projs) {
    const it = el("a", "proj-item");
    const pst = ["awaiting", "busy", "unread"].find((k) => state.chats.some((c) => c.project_id === x.id && chatState(c) === k));
    it.innerHTML = icon("layers") + `<span class="t">${esc(x.name)}</span>` + (pst ? `<span class="cdot ${pst}"></span>` : `<span class="n">${x.chats || ""}</span>`);
    navLink(it, "#p" + x.id, () => enterProject(x.id));
    list.appendChild(it);
  }
  const items = state.chats.filter((c) => !c.project_id && (!q || c.title.toLowerCase().includes(q)));
  if (!items.length) { list.appendChild(el("div", "chat-empty", q ? "Ничего не нашлось" : "Здесь появятся твои чаты")); return; }
  const pinned = items.filter((c) => c.pinned).sort((a, b) => b.pinned - a.pinned);
  if (pinned.length) {
    list.appendChild(el("div", "chat-group", "Закреплённые"));
    pinned.forEach((c) => list.appendChild(chatItem(c)));
  }
  let group = "";
  for (const c of items.filter((x) => !x.pinned)) {
    const g = dayGroup(c.updated);
    if (g !== group) { group = g; list.appendChild(el("div", "chat-group", g)); }
    list.appendChild(chatItem(c));
  }
}
async function newProject() {
  const name = await dialog({ text: "Название проекта. Например: «Калькулятор растаможки» или «Бот для заявок».", ok: "Создать", input: "" });
  if (!name || !name.trim()) return;
  try {
    const p = await api("/api/projects", { json: { name: name.trim() } });
    await loadProjects();
    enterProject(p.id);
    closeSidebar();
    toast("Проект создан. Опиши, что нужно сделать");
  } catch (e) { toast(e.message, true); }
}
function renameInline(item, c) {
  const inp = el("input");
  inp.value = c.title;
  const t = $(".t", item);
  t.replaceWith(inp);
  inp.focus(); inp.select();
  inp.onclick = (e) => e.stopPropagation();
  let done = false;
  const finish = async (save) => {
    if (done) return; done = true;
    const title = inp.value.trim();
    if (save && title && title !== c.title) {
      await api(`/api/chats/${c.id}`, { method: "PATCH", json: { title } }).catch((e) => toast(e.message, true));
      if (c.id === state.chatId) $("#chatTitle").textContent = title;
    }
    loadChats();
  };
  inp.onkeydown = (e) => { if (e.key === "Enter") finish(true); if (e.key === "Escape") finish(false); };
  inp.onblur = () => finish(true);
}
$("#chatSearch").oninput = renderChats;

function stopPollers() { state.pollers.forEach((t) => clearInterval(t)); state.pollers.clear(); }
function clearThread() { $$(".msg", $("#thread")).forEach((n) => n.remove()); const o = $("#older"); if (o) o.remove(); olderBefore = 0; }

function detachLive() {
  // уходим из чата: отключаемся от потока, а ответ продолжает считаться на сервере
  if (state.busy && state.abort) { state.runToken++; state.abort.abort(); state.abort = null; state.liveId = null; setBusy(false); }
}
function newChat(fromUrl) {
  saveDraft();
  detachLive();
  if (!$("#doc").hidden) closeDoc();
  markSeen(state.chatId);
  stopPollers();
  state.chatId = null;
  tabSet("ap_chat", "");
  syncUrl(!fromUrl);
  clearThread();
  $("#empty").hidden = false;
  $("#chatTitle").textContent = "Новый чат";
  setFilesCount(0);
  setUsage(null);
  setPlan([]);
  renderProjChip();
  closeFiles();
  renderChats();
  setQueue([]);
  restoreDraft();
  if (!coarse) $("#input").focus();
}
async function openChat(id, fromUrl) {
  const switching = id !== state.chatId;
  if (switching) { saveDraft(); detachLive(); if (!$("#doc").hidden) closeDoc(); }
  markSeen(state.chatId);
  stopPollers();
  state.chatId = id;
  tabSet("ap_chat", id);
  renderChats();
  const chat = state.chats.find((c) => c.id === id);
  $("#chatTitle").textContent = chat ? chat.title : "";
  if (switching) applyChatOpts(chat);
  if (chat) { state.projectId = chat.project_id || null; tabSet("ap_project", chat.project_id || ""); renderChats(); }
  syncUrl(switching && !fromUrl);
  renderProjChip();
  loadPlan();
  clearThread();
  $("#empty").hidden = true;
  let msgs = [];
  try { msgs = await api(`/api/chats/${id}/messages?limit=${PAGE}`); } catch (e) { toast(e.message, true); }
  if (state.chatId !== id) return;
  setUsage(usageFrom(msgs));
  $("#empty").hidden = msgs.length > 0;
  setOlder(msgs.length >= PAGE ? msgs[0].id : 0);
  for (const m of msgs) {
    appendMessage(m, false);
    if (m.role === "assistant" && m.mode !== "text" && ["queued", "running"].includes(m.status)) poll(m.id);
  }
  markLast();
  scrollBottom(true);
  refreshFilesCount();
  if ($("#files").classList.contains("open")) loadFiles();
  markSeen(id);
  renderChats();
  updateTabTitle();
  if (document.activeElement !== input) restoreDraft();
  loadQueue();
  const live = msgs.filter((m) => m.role === "assistant" && m.mode === "text" && m.status === "running").pop();
  if (live && !state.busy) attachLive(live.id);
}
$("#newChat").onclick = (e) => {
  if (e.ctrlKey || e.metaKey) return newTab("#n" + (state.projectId || ""));
  newChat(); closeSidebar();
};
// колесо мыши по «Новый чат» — новый чат в отдельной вкладке (в том же проекте)
$("#newChat").addEventListener("mousedown", (e) => { if (e.button === 1) e.preventDefault(); });
$("#newChat").addEventListener("auxclick", (e) => { if (e.button === 1) { e.preventDefault(); newTab("#n" + (state.projectId || "")); } });

/* длинный чат: в браузере держим только последние сообщения, ранние подгружаются порциями по кнопке или при прокрутке вверх */
const PAGE = 40;
let olderBefore = 0, olderBusy = false, olderObs = null;
function setOlder(before) {
  olderBefore = before;
  let b = $("#older");
  if (!before) { if (b) b.remove(); return; }
  if (!b) {
    b = el("button", "older", "Показать ранние сообщения");
    b.id = "older"; b.type = "button";
    b.onclick = loadOlder;
    $("#thread").prepend(b);
    if ("IntersectionObserver" in window) {
      olderObs = olderObs || new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) loadOlder(); }, { root: scroller, rootMargin: "400px 0px 0px 0px" });
      olderObs.observe(b);
    }
  }
}
async function loadOlder() {
  if (!olderBefore || olderBusy) return;
  olderBusy = true;
  const id = state.chatId, before = olderBefore;
  let msgs = [];
  try { msgs = await api(`/api/chats/${id}/messages?limit=${PAGE}&before=${before}`); } catch (e) { toast(e.message, true); }
  olderBusy = false;
  if (state.chatId !== id || olderBefore !== before) return;
  const anchor = $(".msg", $("#thread"));
  const h0 = scroller.scrollHeight, t0 = scroller.scrollTop;
  const frag = document.createDocumentFragment();
  for (const m of msgs) frag.appendChild(m.role === "user" ? renderUser(m) : renderAssistant(m));
  $("#thread").insertBefore(frag, anchor || null);
  scroller.scrollTop = t0 + (scroller.scrollHeight - h0);  // держим взгляд на том же месте
  setOlder(msgs.length >= PAGE ? msgs[0].id : 0);
  const b = $("#older"); if (b) $("#thread").prepend(b);
}

/* ============ прокрутка ============ */
const scroller = $("#scroller");
function atBottom() { return scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 90; }
function scrollBottom(force) {
  if (force) state.follow = true;
  if (state.follow) { state.progScroll = performance.now(); scroller.scrollTop = scroller.scrollHeight; }
  $("#jump").hidden = state.follow || atBottom();
}
scroller.addEventListener("scroll", () => {
  state.follow = atBottom();
  $("#jump").hidden = state.follow;
}, { passive: true });
scroller.addEventListener("wheel", (e) => { if (e.deltaY < 0) state.follow = false; }, { passive: true });
scroller.addEventListener("touchmove", () => { if (!atBottom()) state.follow = false; }, { passive: true });
$("#jump").onclick = () => { scroller.scrollTo({ top: scroller.scrollHeight, behavior: "smooth" }); state.follow = true; $("#jump").hidden = true; };

/* ============ сообщения ============ */
function markLast() {
  $$(".msg.last").forEach((n) => n.classList.remove("last"));
  const all = $$(".msg", $("#thread"));
  if (all.length) all[all.length - 1].classList.add("last");
}
function appendMessage(m, fresh = true) {
  $("#empty").hidden = true;
  const node = m.role === "user" ? renderUser(m) : renderAssistant(m);
  if (fresh) node.classList.add("new");
  $("#thread").appendChild(node);
  markLast();
  return node;
}
function removeAfter(node) {
  while (node.nextElementSibling) {
    const n = node.nextElementSibling;
    const id = Number(n.dataset.id);
    if (state.pollers.has(id)) { clearInterval(state.pollers.get(id)); state.pollers.delete(id); }
    n.remove();
  }
}

function optionsTag(m) {
  const o = m.options || {}, parts = [];
  if (m.mode === "text") {
    if (o.agent) parts.push("агент");
    if (o.voice) parts.push("голосом");
    if (o.think && !o.voice) parts.push({ fast: "быстро", deep: "глубокое мышление", steps: "пошагово" }[o.think] || "");
    if (o.style) parts.push({ brief: "коротко", detailed: "подробно", formal: "деловой", friendly: "дружелюбный" }[o.style] || "");
    if (!parts.length) return null;
  } else {
    parts.push(MODE[m.mode].label);
    if (o.aspect && o.aspect !== "auto") parts.push(o.aspect);
    if (o.quality && o.quality > 1) parts.push(`${o.quality} МП`);
    if (o.count && o.count > 1) parts.push(`${o.count} варианта`);
    if (m.mode === "video" && o.duration) parts.push(`${o.duration} с`);
  }
  const tag = el("div", "tag");
  const dot = el("i");
  dot.style.setProperty("--c", MODE[m.mode].color);
  tag.append(dot, document.createTextNode(parts.join(", ")));
  return tag;
}

function renderUser(m) {
  const wrap = el("div", "msg user");
  wrap.dataset.id = m.id;
  wrap._msg = m;
  const tag = optionsTag(m);
  if (tag) wrap.appendChild(tag);
  const atts = (m.attachments || []).filter((a) => a.url);
  if (atts.length) {
    const th = el("div", "thumbs");
    for (const a of atts) {
      if ((a.mime || "").startsWith("image/")) {
        const img = el("img");
        img.src = a.url; img.loading = "lazy"; img.alt = a.name || "";
        img.onclick = () => openLightbox(a.url);
        th.appendChild(img);
      } else {
        const chip = el("a", "chip-file");
        chip.href = a.url + "?download=1";
        chip.innerHTML = icon("file");
        chip.appendChild(el("span", "", a.name || "файл"));
        th.appendChild(chip);
      }
    }
    wrap.appendChild(th);
  }
  if (m.content) wrap.appendChild(fillQuoted(el("div", "bubble"), m.content));
  const acts = el("div", "actions");
  if (m.content) acts.appendChild(iconBtn("copy", "Скопировать запрос", (e) => copyText(unpaste(m.content), e.currentTarget)));
  acts.appendChild(iconBtn("edit", "Изменить и отправить заново", () => startEdit(wrap)));
  wrap.appendChild(acts);
  return wrap;
}

async function startEdit(wrap) {
  if (!(await stopFirst("изменить сообщение"))) return;
  const m = wrap._msg;
  const bubble = $(".bubble", wrap);
  if ($(".edit-box", wrap)) return;
  const box = el("div", "edit-box");
  const ta = el("textarea", "field");
  const { list: pastes, rest } = splitPastes(m.content), pasteBox = el("div", "paste-row");
  const drawPastes = () => renderPasteRow(pasteBox, pastes, drawPastes);
  drawPastes();
  ta.value = rest;
  ta.rows = Math.min(10, Math.max(2, ta.value.split("\n").length));
  const row = el("div", "row");
  const cancel = el("button", "btn btn-ghost btn-sm", "Отмена");
  const save = el("button", "btn btn-accent btn-sm", "Отправить");
  row.append(cancel, save);
  box.append(pasteBox, ta, row);
  if (bubble) bubble.hidden = true;
  $(".actions", wrap).hidden = true;
  wrap.insertBefore(box, $(".actions", wrap));
  ta.focus();
  const close = () => { box.remove(); if (bubble) bubble.hidden = false; $(".actions", wrap).hidden = false; };
  cancel.onclick = close;
  ta.onkeydown = (e) => { if (e.key === "Escape") close(); if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) save.click(); };
  save.onclick = async () => {
    const content = [pastesText(pastes), ta.value.trim()].filter(Boolean).join("\n\n");
    if (!content && !(m.attachments || []).length) return;
    removeAfter(wrap);
    m.content = content;
    const fresh = renderUser(m);
    wrap.replaceWith(fresh);
    await runReply(() => fetch(`/api/messages/${m.id}/edit`, postJSON({ content })), { userNode: fresh });
  };
}

function postJSON(body, signal) {
  return { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}), signal };
}

/* ----- ответ ассистента ----- */
function renderAssistant(m) {
  const wrap = el("div", "msg assistant");
  wrap.dataset.id = m.id;
  wrap._msg = m;
  wrap.appendChild(el("div", "body"));
  fillAssistant(wrap, m);
  return wrap;
}

function legacyParts(m) {
  const st = splitThink(m.content || "");
  const parts = [];
  const r = m.reasoning || st.think;
  if (r) parts.push({ type: "reasoning", text: r, ms: 1 });
  if (st.text) parts.push({ type: "text", text: st.text });
  return parts;
}

function fillAssistant(wrap, m, live = false) {
  wrap._msg = m;
  const body = $(".body", wrap);
  body.innerHTML = "";
  $$(":scope > .actions, :scope > .user-note.pending", wrap).forEach((n) => n.remove());
  if (m.mode === "text") {
    const parts = m.parts && m.parts.length ? m.parts : legacyParts(m);
    m._shared = !live && m.status !== "running" && m.status !== "awaiting";
    parts.forEach((p, i) => body.appendChild(renderPart(p, i, m, live && i === parts.length - 1)));
    const shared = m._shared && sharedFiles(parts);
    if (shared) body.appendChild(shared);
    if (m.status === "error") body.appendChild(el("div", "error-box", m.error || "Ошибка"));
    if (m.stopped && m.status === "done") body.appendChild(el("div", "note", "Остановлено"));
    if (!live && m.status !== "running") {
      const q = m.limit ? [["Продолжай", "Продолжай с того места, где остановился."], ["Подведи итог", "Остановись. Коротко подведи итог: что сделано, что осталось и что нужно от меня."]]
        : m.stopped ? [["Продолжить", "Продолжай с того места, где остановился."]]
        : m.status === "error" ? [["Повторить", null]] : [];
      if (q.length) {
        const row = el("div", "quick");
        for (const [label, text] of q) {
          const b = el("button", "btn btn-sm" + (row.children.length ? "" : " btn-accent"), label);
          b.onclick = () => (text ? sendQuick(text) : regenerate(wrap));
          row.appendChild(b);
        }
        body.appendChild(row);
      }
    }
    if (!live && m.status !== "awaiting" && m.status !== "running") {
      const text = parts.filter((p) => p.type === "text").map((p) => splitActs(p.text).text).join("\n\n").trim();
      const acts = el("div", "actions");
      if (text) acts.appendChild(iconBtn("copy", "Скопировать ответ", (e) => copyText(plainMarks(unwrapDocs(text)), e.currentTarget)));
      if (text && window.Voice) acts.appendChild(iconBtn("volume", "Прочитать вслух", (e) => Voice.read(unwrapDocs(text), e.currentTarget)));
      acts.appendChild(iconBtn("refresh", "Ответить заново", () => regenerate(wrap)));
      if (text && m.id) acts.appendChild(rateBtn(m, text));
      if (text) {
        const big = unwrapDocs(text) === text && (text.length > 1200 || /^#{1,3} |^\|.*\|$/m.test(text));
        if (big) {
          const d = el("button", "btn btn-ghost btn-sm doc-offer");
          d.innerHTML = icon("file") + "<span>Открыть в панели</span>";
          d.onclick = () => openDoc(text, m);
          acts.appendChild(d);
        } else acts.appendChild(iconBtn("file", "Оформить документом", () => openDoc(text, m)));
      }
      wrap.appendChild(acts);
    }
    return;
  }
  // фото / видео
  if (m.status === "queued" || m.status === "running") {
    const job = el("div", "job");
    job.style.setProperty("--c", MODE[m.mode].color);
    const txt = el("div", "txt");
    txt.append(el("b", "", m.mode === "video" ? "Делаю видео" : "Делаю фото"), el("span", "ptext", "Готовлю задачу"));
    job.append(txt);
    const stop = el("button", "btn btn-sm", "Отменить");
    stop.onclick = async () => { try { updateAssistant(await api(`/api/messages/${m.id}/stop`, { method: "POST" })); } catch (e) { toast(e.message, true); } };
    job.appendChild(stop);
    body.appendChild(job);
    updateJobText(wrap, m);
    return;
  }
  if (m.status === "error" || m.status === "canceled") {
    body.appendChild(el("div", "error-box", m.status === "canceled" ? "Отменено" : m.error || "Ошибка"));
  } else {
    const outs = (m.outputs || []).filter((o) => o.url);
    const grid = el("div", "media-grid" + (outs.length === 1 ? " single" : ""));
    for (const o of outs) {
      const card = el("div", "media");
      const isVideo = (o.mime || "").startsWith("video/"), isImage = (o.mime || "").startsWith("image/");
      if (isVideo) {
        const v = el("video");
        v.src = o.url; v.controls = true; v.playsInline = true; v.loop = true; v.preload = "metadata";
        card.appendChild(v);
      } else if (isImage) {
        const img = el("img");
        img.src = o.url; img.loading = "lazy"; img.alt = "Результат";
        img.onclick = () => openLightbox(o.url);
        card.appendChild(img);
      }
      const bar = el("div", "bar");
      const dl = el("a", "btn btn-sm");
      dl.href = o.url + "?download=1";
      dl.innerHTML = icon("download") + "Скачать";
      bar.appendChild(dl);
      if (isImage && (state.status || {}).image_set !== false) {
        const ed = el("button", "btn btn-sm");
        ed.innerHTML = icon("edit") + "Править дальше";
        ed.onclick = () => { setMode("image"); addExistingAttachment(o); $("#input").focus(); };
        const vid = el("button", "btn btn-sm");
        vid.innerHTML = icon("video") + "В видео";
        vid.onclick = () => { setMode("video"); addExistingAttachment(o); $("#input").focus(); };
        bar.append(ed, vid);
      }
      card.appendChild(bar);
      grid.appendChild(card);
    }
    body.appendChild(grid);
  }
  const acts = el("div", "actions");
  acts.appendChild(iconBtn("refresh", "Сделать ещё раз", () => regenerate(wrap)));
  wrap.appendChild(acts);
}

function reasoningLabel(p, live) {
  if (p.label) return live && !p.ms ? p.label : `${p.label}, ${Math.max(1, Math.round((p.ms || 1000) / 1000))} с`;
  if (p.deep) return live && !p.ms ? "Глубокий разбор задачи" : `Глубокий разбор, ${Math.max(1, Math.round((p.ms || 1000) / 1000))} с`;
  if (live && !p.ms) return "Думает";
  const s = Math.max(1, Math.round((p.ms || 1000) / 1000));
  return p.ms > 1 ? `Думал ${s} с` : "Размышления";
}
function hostOf(u) { try { const x = new URL(u); return x.hostname.replace(/^www\./, "") + (x.pathname.length > 1 ? x.pathname.slice(0, 28) : ""); } catch (_) { return u; } }

function stepLabel(p) {
  const a = p.args || {}, run = p.status === "running" || p.status === "queued";
  const b = (s) => `<b>${esc(s || "")}</b>`;
  if (p.status === "error" && /прервано/.test(p.error || "")) return "Прервано перезапуском студии: " + b(a.command || a.path || a.query || a.url || a.repo || p.name);
  switch (p.name) {
    case "remember": return (run ? "Запоминаю: " : a.scope === "shared" ? "Запомнил для всей команды: " : a.scope === "project" ? "Запомнил в память проекта: " : "Запомнил: ") + b(a.text);
    case "read_chat": return (run ? "Читаю чат: " : "Прочитал чат: ") + b((p.meta && p.meta.title) || "#" + (a.chat_id || ""));
    case "search_chats": return (run ? "Ищу в прошлых чатах: " : "Поискал в прошлых чатах: ") + b(a.query || "");
    case "search_code": return (run ? "Ищу в коде: " : "Поискал в коде: ") + b(a.query || "");
    case "web_search": return (run ? "Ищу в интернете: " : "Искал: ") + b(a.query);
    case "fetch_url": return (run ? "Открываю " : "Прочитал ") + b(hostOf(a.url || ""));
    case "browser": {
      const act = a.action || "look";
      if (act === "open") return (run ? "Браузер: открываю " : "Браузер: открыл ") + b(hostOf(a.url || ""));
      if (act === "click") return "Браузер: нажимаю " + b(a.ref ? "№" + a.ref : a.text || a.selector || "");
      if (act === "type") return "Браузер: ввожу " + b((a.value || "").slice(0, 60));
      if (act === "screenshot") return run ? "Браузер: делаю скриншот" : "Браузер: скриншот";
      if (act === "viewport") return "Браузер: окно " + b(a.value || "");
      if (act === "handoff") return (run ? "Ждёт тебя в браузере: " : "Ты помог в браузере: ") + b(a.value || "");
      return "Браузер: " + ({ look: "смотрю страницу", scroll: "листаю", back: "назад", find: "ищу на странице", wait: "жду", select: "выбираю", eval: "выполняю JavaScript", close: "закрываю" }[act] || act);
    }
    case "check_code": return (run ? "Проверяю код: " : "Проверил код: ") + b(a.paths || "");
    case "auto_check": return p.status === "error" ? "Автопроверка нашла ошибки: " + b(a.paths || "") : run ? "Автопроверка: " + b(a.paths || "") : "Автопроверка пройдена: " + b(a.paths || "");
    case "list_files": return run ? "Смотрю файлы" : "Посмотрел файлы";
    case "read_file": return (run ? "Читаю " : "Прочитал ") + b(a.path);
    case "view_image": return (run ? "Смотрю изображение " : "Посмотрел изображение ") + b(a.path);
    case "generate_image": return (run ? "Рисую" : p.status === "error" ? "Не нарисовал" : "Нарисовал") + (a.images ? " по картинке" : "") + ": " + b((a.prompt || "").slice(0, 90));
    case "generate_video": return (run ? "Делаю видео, это несколько минут" : p.status === "error" ? "Видео не получилось" : "Сделал видео") + ": " + b((a.prompt || "").slice(0, 90));
    case "write_file": return (p.status === "denied" ? "Не создан: " : run ? (a.exists ? "Перезаписываю " : "Создаю ") : (a.exists ? "Обновил файл " : "Создал файл ")) + b(a.path) + (a.lines && p.status !== "denied" ? `, строк: ${a.lines}` : "");
    case "delete_file": return (p.status === "denied" ? "Не удалено: " : run ? "Удаляю " : "Удалил ") + b(a.path);
    case "update_plan": { const it = (p.meta && p.meta.plan) || a.items || []; return `${run ? "Обновляю план" : "Обновил план"}: ${it.filter((x) => x.status === "done").length} из ${it.length}`; }
    case "write_notes": return run ? "Записываю заметки" : "Записал заметки";
    case "use_skill": return (run ? "Открываю навык " : "Открыл навык ") + b(a.name || "");
    case "make_pdf": return (run ? "Собираю PDF " : p.status === "error" ? "Не собрал PDF " : "Собрал PDF ") + b((p.meta && p.meta.path) || a.name || a.title || "") + (p.meta && p.meta.pages ? ` · страниц: ${p.meta.pages}` : "");
    case "share_files": return (run ? "Упаковываю: " : p.status === "error" ? "Не упаковал: " : "Отдал файлом: ") + b((p.meta && p.meta.files && p.meta.files[0] && p.meta.files[0].path) || a.archive || a.paths || "");
    case "terminal": {
      const m = p.meta || {}, where = m.title ? ` «${m.title}»` : "";
      const tg = String(m.target || a.target || "");
      const srv = tg.startsWith("srv:") || (!!tg && !["local", "root", "workspace", "папка", "server", "сервер студии"].includes(tg));
      const act = (a.action || "run").toLowerCase();
      const hint = srv && run ? " — не подключайся к этому серверу из другой программы, пока ИИ работает" : "";
      if (act === "connect") return (run ? "Подключаюсь к серверу " : p.status === "error" ? "Не подключился к серверу " : "Подключился к серверу ") + b(m.title || a.name || a.host || "") + (a.key ? ` по ключу «${esc(a.key)}»` : "") + (run ? hint : "");
      if (act === "read") return (run ? "Смотрю терминал" : "Посмотрел терминал") + where;
      if (act === "open" || act === "list") return (run ? "Открываю терминал" : "Открыл терминал") + where + hint;
      if (act === "keys" || act === "key" || act === "send") return (run ? "Нажимаю в терминале" : "Нажал в терминале") + where + ": " + b(a.keys || a.text || "");
      return (p.status === "denied" ? "Не выполнено" : run ? "Выполняю" : "Выполнил") + (srv ? " на сервере" : "") + where + ": " + b(a.command || "") + hint;
    }
    case "run_command": return (p.status === "denied" ? "Не выполнено: " : run ? "Выполняю: " : "Выполнил: ") + b(a.command);
    case "server_command": return (p.status === "denied" ? "Не выполнено на сервере: " : run ? "Выполняю на сервере: " : "Выполнил на сервере: ") + b(a.command);
    case "user_rules": return (a.action === "show" || !a.action ? "Посмотрел правила для " : p.status === "denied" ? "Правила не изменены для " : run ? "Меняю правила для " : "Изменил правила для ") + b(a.username);
    case "github_clone": return (run ? "Клонирую " : "Склонировал ") + b(a.repo);
    case "github_pull": return (run ? "Обновляю " : "Обновил ") + b(a.path);
    case "github_push": return (p.status === "denied" ? "Не отправлено на GitHub: " : run ? "Отправляю на GitHub: " : "Отправил на GitHub: ") + b(a.message || a.path);
    default: {
      const m = /^mcp_([^_].*?)__(.+)$/.exec(p.name || "");
      if (m) return (run ? "Обращаюсь к " : p.status === "denied" ? "Не разрешено: " : "Обратился к ") + b((p.meta && p.meta.server) || m[1]) + ": " + esc(m[2]);
      return esc(p.name);
    }
  }
}

function renderPart(p, i, m, live) {
  if (p.type === "reasoning") {
    const d = el("details", "part think" + (live && !p.ms ? " live" : "") + (p.role ? " role-" + p.role : ""));
    d.open = !!(live && !p.ms);
    const s = el("summary");
    s.innerHTML = (live && !p.ms ? '<span class="pulse"></span>' : icon("chev", "ico chev")) + `<span class="lbl">${reasoningLabel(p, live)}</span>`;
    const b = el("div", "think-body", p.text || "");
    d.append(s, b);
    return d;
  }
  if (p.type === "user_note") {
    const n = el("div", "part user-note");
    n.append(el("div", "un-label", p.auto ? "Автоответ студии: ты не на связи, выбраны рекомендованные варианты" : "Ты дописал во время ответа"), fillQuoted(el("div", "un-text"), p.text));
    return n;
  }
  if (p.type === "lock") {
    // это был вопрос, обсуждение или «ознакомься»: модель ничего не меняла. Одна кнопка — и она берётся за дело
    const n = el("div", "part lock-line"), look = p.kind === "look";
    n.appendChild(el("span", "", look ? "Только ознакомился, ничего не менял." : p.kind === "talk" ? "Только обсуждаем, я ничего не менял." : "Только ответил, ничего не менял."));
    const b = el("button", "btn btn-sm btn-ghost lock-go", look ? "Приступай" : "Сделать это");
    b.type = "button";
    b.title = "Модель возьмётся за работу: сможет менять файлы и выполнять команды";
    b.onclick = () => { state.forceDo = true; sendQuick(look ? "Приступай к работе" : "Сделай это"); };
    n.appendChild(b);
    return n;
  }
  if (p.type === "auto_answer") {
    // таймер автоответа: не ответишь на вопрос — студия выберет рекомендованный вариант и работа пойдёт дальше
    const n = el("div", "part auto-line"), t = el("span", "auto-t"), b = el("button", "btn btn-sm btn-ghost", "Не отвечать за меня");
    const pick = (p.picks || []).map((x) => `«${x}»`).join(", ");
    const tick = () => {
      if (!n.isConnected && n._on) return clearInterval(n._timer);
      n._on = n.isConnected;
      const left = Math.round(p.due - Date.now() / 1000);
      if (left > 0) { t.textContent = `Не ответишь — через ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} отвечу сам: ${pick}`; return; }
      t.textContent = `Отвечаю сам: ${pick}`;
      b.hidden = true;
      clearInterval(n._timer);
      // ответ отправляет сервер, даже если вкладка закрыта; открытой вкладке показываем его
      const cid = state.chatId;
      setTimeout(() => { if (n.isConnected && state.chatId === cid && !state.busy) openChat(cid); }, 14000);
    };
    b.type = "button";
    b.onclick = async () => {
      try { await api(`/api/messages/${m.id}/auto-answer`, { method: "DELETE" }); } catch (e) { return toast(e.message, true); }
      clearInterval(n._timer);
      m.parts = (m.parts || []).filter((x) => x !== p);
      n.remove();
      toast("Хорошо, жду твоего ответа");
    };
    n.innerHTML = icon("clock");
    n.append(t, b);
    n._timer = setInterval(tick, 1000);
    tick();
    return n;
  }
  if (p.type === "text") {
    const md = el("div", "part md" + (live ? " caret" : "") + (p.role ? " role-" + p.role : ""));
    renderMessage(md, splitThink(p.text).text, { mid: m && m.id, part: i, live });
    return md;
  }
  // tool
  if (p.status === "pending") return renderApproval(p, m);
  const st = { done: "ok", error: "err", denied: "denied" }[p.status] || "";
  const step = el("div", `part step ${st}`);
  const head = el("button", "step-head");
  head.type = "button";
  const mark = p.status === "running" || p.status === "queued" ? '<span class="st spin"></span>' : icon(p.status === "done" ? "check" : "x", "ico st");
  head.innerHTML = `${mark}<span class="lbl">${stepLabel(p)}</span>${icon("chev", "ico chev")}`;
  const bodyEl = el("div", "step-body");
  const meta = p.meta || {};
  if (p.error) bodyEl.appendChild(el("div", "err-t", p.error));
  if (meta.results) for (const r of meta.results) { const a = el("a", "", r.title || r.url); a.href = r.url; a.target = "_blank"; a.rel = "noopener"; bodyEl.appendChild(a); }
  if (meta.title && meta.url) { const a = el("a", "", meta.title); a.href = meta.url; a.target = "_blank"; a.rel = "noopener"; bodyEl.appendChild(a); }
  if (meta.output !== undefined) bodyEl.appendChild(el("pre", "", (meta.output || "(вывода нет)") + (meta.exit_code ? `\n\nкод выхода ${meta.exit_code}` : "") + (meta.timed_out ? "\n\nостановлено по таймауту" : "")));
  const pa = p.args || {};
  if (p.name === "update_plan" && (meta.plan || pa.items)) bodyEl.appendChild(planList(meta.plan || pa.items));
  if (p.name === "write_notes" && pa.content) bodyEl.appendChild(el("pre", "", pa.content));
  if (p.name === "write_file" && p.status === "done" && meta.path) {
    const open = el("button", "btn btn-sm", "Открыть файл");
    open.onclick = () => { openFiles(); previewFile(meta.path); };
    bodyEl.appendChild(open);
  }
  if (meta.prompt) bodyEl.appendChild(el("pre", "", meta.prompt));
  if (!bodyEl.childNodes.length) $(".chev", head).remove();
  else head.onclick = () => step.classList.toggle("open");
  if (p.status === "error" || (p.name === "run_command" && p.status === "done" && meta.exit_code)) step.classList.add("open");
  step.append(head, bodyEl);
  // отданные файлы в законченном ответе показываем внизу, под текстом (см. sharedFiles), а не среди шагов
  if (meta.files && meta.files.length && !(SHARED.has(p.name) && m && m._shared)) step.appendChild(genMedia(meta.files));
  return step;
}

function genMedia(files) {
  const grid = el("div", "media-grid gen-media" + (files.length === 1 ? " single" : ""));
  for (const f of files) {
    const url = `/files/${f.fid}`, isVideo = (f.mime || "").startsWith("video/");
    if (!isVideo && !/^image\//.test(f.mime || "")) { grid.classList.add("files-only"); grid.appendChild(fileCard(f, url)); continue; }
    const card = el("div", "media");
    if (isVideo) { const v = el("video"); v.src = url; v.controls = true; v.playsInline = true; v.loop = true; v.preload = "metadata"; card.appendChild(v); }
    else { const img = el("img"); img.src = url; img.loading = "lazy"; img.alt = f.path; img.onclick = () => openLightbox(url); card.appendChild(img); }
    const bar = el("div", "bar");
    const dl = el("a", "btn btn-sm"); dl.href = url + "?download=1"; dl.innerHTML = icon("download") + "Скачать";
    bar.appendChild(dl);
    if (!isVideo && (state.status || {}).image_set !== false) {
      const ed = el("button", "btn btn-sm"); ed.innerHTML = icon("edit") + "Править дальше";
      ed.onclick = () => { setMode("image"); addExistingAttachment({ id: f.fid, url, mime: f.mime, name: f.path }); $("#input").focus(); };
      bar.appendChild(ed);
    }
    card.appendChild(bar);
    grid.appendChild(card);
  }
  return grid;
}

const SHARED = new Set(["share_files", "make_pdf"]);
// все файлы, отданные в ответе, одним блоком в конце: последняя версия каждого
function sharedFiles(parts) {
  const by = new Map();
  for (const p of parts) if (p.type === "tool" && SHARED.has(p.name) && p.status === "done") for (const f of (p.meta && p.meta.files) || []) { by.delete(f.path); by.set(f.path, f); }
  if (!by.size) return null;
  const box = el("div", "part shared");
  box.append(el("div", "shared-h", by.size > 1 ? "Файлы для скачивания" : "Файл для скачивания"), genMedia([...by.values()]));
  return box;
}

// готовый файл или архив от агента: имя, размер, кнопка «Скачать»
function fileCard(f, url) {
  const card = el("div", "file-card");
  const zip = /zip/.test(f.mime || "") || /\.zip$/i.test(f.path || "");
  card.innerHTML = `<div class="fc-ico">${zip ? "ZIP" : esc(((f.path || "").split(".").pop() || "file").slice(0, 4).toUpperCase())}</div>
    <div class="fc-body"><div class="fc-name">${esc(f.path || "файл")}</div>
    <div class="fc-meta">${f.size ? fmtSize(f.size) : ""}${zip && f.count ? ` · файлов: ${f.count}` : ""}</div></div>`;
  const dl = el("a", "btn btn-sm btn-accent"); dl.href = url + "?download=1"; dl.setAttribute("download", f.path || ""); dl.innerHTML = icon("download") + "Скачать";
  card.appendChild(dl);
  return card;
}

function renderApproval(p, m) {
  const a = p.args || {}, sc = p.scope || {};
  const box = el("div", "part approve");
  const head = el("div", "approve-head");
  const chat = state.chats.find((c) => c.id === m.chat_id);
  const inProject = !!(chat && chat.project_id);
  const txt = {
    github_push: ["git", "Отправить изменения на GitHub?"],
    run_command: ["terminal", "Разрешить выполнить команду?"],
    terminal: ["terminal", sc.title ? `Выполнить на сервере «${sc.title}»${sc.host && sc.host !== sc.title ? ` (${sc.host})` : ""}?` : sc.kind === "folder" ? "Разрешить команду в терминале рабочей папки?" : `Разрешить команду в терминале${a.target ? ` «${a.target}»` : ""}?`],
    server_command: ["alert", "Выполнить на сервере с полными правами (вне песочницы)?"],
    user_rules: ["shield", a.action === "clear" ? `Удалить все правила для ${a.username}?` : a.action === "replace" ? `Заменить правила для ${a.username}?` : `Добавить правило для ${a.username}?`],
    write_file: ["file", a.exists ? `Перезаписать файл ${a.path}?` : `Создать файл ${a.path}?`],
    delete_file: ["trash", `Удалить ${a.path}?`],
  }[p.name] || (/^mcp_/.test(p.name) ? ["plug", `Разрешить действие во внешнем сервисе: ${p.name.replace(/^mcp_/, "").replace("__", " → ")}?`] : ["alert", `Разрешить ${p.name}?`]);
  head.innerHTML = icon(txt[0]) + `<span>${esc(txt[1])}</span>`;
  box.appendChild(head);
  if (p.name === "github_push") box.appendChild(el("pre", "", `папка: ${a.path || ""}\nкоммит: ${a.message || ""}${a.branch ? "\nветка: " + a.branch : ""}`));
  else if (p.name === "terminal") box.appendChild(el("pre", "", a.action === "connect" ? `подключиться: ${a.username || "root"}@${a.host || ""}${a.port ? ":" + a.port : ""}` + (a.key ? `\nSSH-ключ: ${a.key}` : "") : a.command || (a.keys ? "клавиши: " + a.keys : a.action || "")));
  else if (p.name === "run_command" || p.name === "server_command") box.appendChild(el("pre", "", a.command || ""));
  else if (p.name === "user_rules" && a.text) box.appendChild(el("pre", "", a.text));
  else if (/^mcp_/.test(p.name)) box.appendChild(el("pre", "", JSON.stringify(a, null, 2).slice(0, 3000)));
  else if (p.name === "write_file") {
    const pre = el("pre", "approve-code");
    pre.textContent = (a.preview || "") + ((a.bytes || 0) > (a.preview || "").length * 1.05 ? "\n…" : "");
    box.appendChild(pre);
  }
  const note = {
    github_push: "Все изменения в этой папке будут закоммичены и отправлены в репозиторий.",
    run_command: inProject ? "Команда выполнится на сервере в папке проекта." : "Команда выполнится на сервере в рабочей папке этого чата.",
    write_file: a.lines ? `${a.lines} строк, ${fmtSize(a.bytes || 0)}.` : "",
    delete_file: "Файл будет удалён из рабочей папки без возможности восстановления.",
  }[p.name];
  if (note) box.appendChild(el("p", "", note));
  if (sc.root) box.appendChild(el("p", "", "Это сам сервер студии. Чтобы здесь не спрашивать: Админка → Интернет и агент → «Без подтверждений»."));
  const row = el("div", "row");
  const yes = el("button", "btn btn-accent btn-sm", p.name === "github_push" ? "Отправить" : "Разрешить один раз");
  yes.onclick = () => decide(m.id, p.id, true);
  row.appendChild(yes);
  if (p.name !== "github_push" && p.name !== "server_command" && p.name !== "user_rules" && !/^mcp_/.test(p.name) && !(p.name === "terminal" && p.scope && !sc.kind)) {
    const onSrv = p.name === "terminal" && sc.kind !== "folder";
    const always = el("button", "btn btn-sm", onSrv ? "Всегда разрешать на этом сервере" : inProject ? "Всегда разрешать в проекте" : "Всегда разрешать в этом чате");
    always.title = onSrv ? "Любые команды на этом сервере без вопросов, во всех твоих чатах. Отключается в Настройки → Серверы."
      : inProject ? "Файлы и команды только внутри папки этого проекта. Отключается в настройках проекта." : "Файлы и команды только внутри рабочей папки этого чата. Отключается в панели «Файлы».";
    always.onclick = () => decide(m.id, p.id, true, true, onSrv ? sc.title || "этот" : "");
    row.appendChild(always);
  }
  const no = el("button", "btn btn-sm btn-ghost", "Отклонить");
  no.onclick = () => decide(m.id, p.id, false);
  row.appendChild(no);
  box.appendChild(row);
  return box;
}

function updateJobText(wrap, m) {
  const t = $(".ptext", wrap);
  if (!t) return;
  if (m.status === "running" || m.queue_position === 0) t.textContent = `Генерация идёт ${fmtTime(Date.now() / 1000 - (m.started || m.created))}`;
  else if (m.queue_position) t.textContent = m.queue_position > 1 ? `В очереди, впереди задач: ${m.queue_position - 1}` : "В очереди, ты следующий";
  else t.textContent = "Готовлю задачу";
}
function updateAssistant(m) {
  const wrap = $(`.msg.assistant[data-id="${m.id}"]`);
  if (!wrap) return;
  if (["queued", "running"].includes(m.status) && $(".job", wrap)) { wrap._msg = m; updateJobText(wrap, m); return; }
  fillAssistant(wrap, m);
  scrollBottom();
}
function poll(mid) {
  if (state.pollers.has(mid)) return;
  const t = setInterval(async () => {
    try {
      const m = await api(`/api/messages/${mid}`);
      updateAssistant(m);
      if (!["queued", "running"].includes(m.status)) {
        clearInterval(t); state.pollers.delete(mid);
        if (m.status === "done") toast(m.mode === "video" ? "Видео готово" : "Фото готово");
      }
    } catch (_) {}
  }, 2500);
  state.pollers.set(mid, t);
}

/* ----- поток ответа ----- */
function updateSendBtn() {
  const s = $("#sendBtn");
  const queue = state.busy && (input.value.trim() || state.quotes.length || state.pastes.length);
  s.classList.toggle("queue-mode", !!queue);
  s.innerHTML = icon(queue ? "plus" : state.busy ? "stop" : "up");
  s.title = queue ? "Поставить в очередь (Enter)" : state.busy ? "Остановить" : "Отправить";
  let nb = $("#sendNowBtn");
  if (!nb) {
    nb = el("button", "btn btn-sm send-now"); nb.id = "sendNowBtn"; nb.type = "button";
    nb.innerHTML = icon("up") + "Сейчас";
    nb.title = "Отправить вне очереди (Ctrl+Enter): текст модель учтёт прямо в текущем ответе";
    nb.onclick = () => send(true);
    s.parentNode.insertBefore(nb, s);
  }
  nb.hidden = !queue;
  s.setAttribute("aria-label", s.title);
}
function setBusy(b) {
  const was = state.busy;
  state.busy = b;
  if (window.Face) { if (b) Face.set("think"); else if (["think", "work", "talk"].includes(Face.state)) Face.set("idle"); }
  if (was && !b && state.plan.length) setTimeout(() => { if (!state.busy) setPlan(state.plan); }, 1200);
  $("#composer").classList.toggle("busy", b);
  updateSendBtn();
}

// мимика по событиям ответа: думает, работает инструментом, ждёт разрешения, запомнил, проверка нашла ошибки
// кто сейчас работает: Архитектор (план, проверка, его реплики) или Агент (инструменты, работа в режиме агента)
function faceRoleOf(p) {
  if (p && p.role) return p.role;
  const split = state.status && state.status.split;
  if (!split) return "architect";
  const route = (state.opts && state.opts.route) || "auto";
  if (route === "architect" || route === "agent") return route;
  return state.opts && state.opts.agent ? "agent" : "architect";
}
function faceForPart(p) {
  if (!window.Face || !p) return;
  if (p.type === "reasoning" && !p.ms) {
    Face.role(faceRoleOf(p));
    return Face.set(/Проверка/.test(p.label || "") ? "inspect" : "think");
  }
  if (p.type === "text" && p.role) Face.role(p.role);
  if (p.type !== "tool") return;
  Face.role(faceRoleOf(p));
  if (p.status === "pending") return Face.set("ask");
  if (p.status === "running" || p.status === "queued") return Face.set("work");
  if (p.name === "remember" && p.status === "done") return Face.pulse("wink", 1300);
  if (p.name === "auto_check" && p.status === "error") return Face.pulse("angry", 1800);
  if (p.status === "error") return Face.pulse("sad", 1200);
}

async function consumeStream(resp, ctx = {}) {
  const reader = resp.body.getReader(), dec = new TextDecoder();
  let buf = "", wrap = null, msg = null, raf = 0, lastMd = 0;
  const dirty = new Set();
  const THINK_TAIL = 40000;
  const body = () => $(".body", wrap);
  const partEl = (i) => body().children[i];
  const draw = () => {
    raf = 0;
    const now = performance.now();
    for (const i of [...dirty]) {
      const p = msg.parts[i], node = partEl(i);
      if (!node) { dirty.delete(i); continue; }
      if (p.type === "text") {
        // длинный ответ: разбор markdown целиком на каждом кадре грузит вкладку, поэтому не чаще 5 раз в секунду
        if (p.text.length > 12000 && now - lastMd < 200) continue;
        lastMd = now;
        renderMessage(node, splitThink(p.text).text, { mid: msg.id, part: i, live: true }); node.classList.add("caret");
      } else if (p.type === "reasoning") {
        const b = $(".think-body", node);
        const stick = b.scrollHeight - b.scrollTop - b.clientHeight < 40;
        b.textContent = p.text.length > THINK_TAIL ? "…" + p.text.slice(-THINK_TAIL) : p.text;
        if (stick) b.scrollTop = b.scrollHeight;
      }
      dirty.delete(i);
    }
    if (dirty.size && !raf) raf = requestAnimationFrame(draw);
    scrollBottom();
  };
  const setPart = (i, p) => {
    if (p.type === "user_note") { const w = $(":scope > .user-note.pending", wrap); if (w) w.remove(); }
    msg.parts[i] = p;
    const live = p.type !== "tool" && i === msg.parts.length - 1;
    const node = renderPart(p, i, msg, live);
    const old = partEl(i);
    if (old) {
      if (old.classList.contains("open")) node.classList.add("open");
      old.replaceWith(node);
    } else {
      $$(".caret", body()).forEach((n) => n.classList.remove("caret"));
      body().appendChild(node);
    }
    setLiveStatus(wrap, "");
    if (p.type === "tool" && ["write_file", "delete_file", "run_command", "make_pdf"].includes(p.name) && p.status === "done") refreshFilesCount();
    if (p.type === "tool" && p.name === "update_plan" && p.status === "done") setPlan((p.meta && p.meta.plan) || (p.args && p.args.items) || []);
    scrollBottom();
  };
  let final = null;
  for (;;) {
    const { value, done } = await reader.read();
    state.beat = Date.now();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const chunk = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      if (!chunk.startsWith("data:")) continue;
      let ev;
      try { ev = JSON.parse(chunk.slice(5).trim()); } catch (_) { continue; }
      if (ev.type === "start") {
        if (ev.user && !ctx.userNode) appendMessage(ev.user);
        msg = ev.assistant;
        msg.parts = msg.parts || [];
        state.liveId = msg.id;
        wrap = $(`.msg.assistant[data-id="${msg.id}"]`);
        if (wrap) fillAssistant(wrap, msg, true); else { wrap = renderAssistant(msg); wrap.classList.add("new"); fillAssistant(wrap, msg, true); $("#thread").appendChild(wrap); markLast(); }
        scrollBottom(!!ev.user || !!ctx.userNode);
      } else if (!msg) {
        if (ev.type === "error") toast(ev.error, true);
      } else if (ev.type === "part") {
        setPart(ev.index, ev.part);
        faceForPart(ev.part);
        if (window.Voice) Voice.onPart(ev.part);
      } else if (ev.type === "delta") {
        const p = msg.parts[ev.index];
        if (p) { p.text = (p.text || "") + ev.text; dirty.add(ev.index); if (!raf) raf = requestAnimationFrame(draw); bumpUsage(ev.text.length); }
        if (p && p.type === "text" && window.Voice) Voice.onText(ev.text);
        if (p && window.Face && !(window.Voice && Voice.active && p.type === "text")) {  // мимика в реальном времени по потоку, цвет — того, кто сейчас пишет
          if (Face.roleName !== faceRoleOf(p)) Face.role(faceRoleOf(p));
          Face.feed(ev.text, p.type === "reasoning" ? "think" : "text");
        }
      } else if (ev.type === "status") {
        setLiveStatus(wrap, ev.text);
      } else if (ev.type === "usage") {
        setUsage(ev.usage);
      } else if (ev.type === "compact") {
        toast(ev.journal ? "Сделанное записано в журнал работы, контекст освобождён. Работа продолжается" : "Старая часть разговора записана в журнал работы, контекст освобождён");
      } else if (["done", "error", "awaiting"].includes(ev.type)) {
        if (raf) cancelAnimationFrame(raf);
        final = ev.message || msg;
        setLiveStatus(wrap, "");
        fillAssistant(wrap, final);
        if (window.Voice) Voice.onEnd(ev.type, final);
        if (window.Face && !(window.Voice && Voice.active)) {
          if (ev.type === "awaiting") Face.set("ask");
          else if (ev.type === "error") { Face.set("idle"); Face.pulse("sad", 3000); }
          else Face.react((final.parts || []).filter((x) => x.type === "text").map((x) => x.text).join("\n") || final.content || "");
        }
        if (ev.type === "error" && ev.error) toast(ev.error, true);
        scrollBottom();
      }
    }
  }
  if (wrap && !final) { // соединение оборвалось
    try { final = await api(`/api/messages/${msg.id}`); fillAssistant(wrap, final); } catch (_) { connLost(); }
  }
  return final;
}

async function runReply(makeFetch, ctx = {}) {
  if (state.busy) return;
  const token = ++state.runToken;
  const chatAtStart = state.chatId;
  setBusy(true);
  state.abort = new AbortController();
  let resp;
  state.beat = Date.now();
  state.stale = false;
  // сервер шлёт сигнал каждые 12 с; тишина 35 с значит, что соединение умерло (сменилась сеть или VPN)
  const watchdog = setInterval(() => {
    if (token !== state.runToken) return clearInterval(watchdog);
    if (Date.now() - state.beat > 35000 && state.abort) { state.stale = true; state.abort.abort(); }
  }, 5000);
  try {
    resp = await makeFetch(state.abort.signal);
  } catch (e) {
    clearInterval(watchdog);
    setBusy(false);
    if (state.stale && chatAtStart) { toast("Связь прервалась. Обновляю чат"); state.abort = null; openChat(chatAtStart); return {}; }
    connLost();
    return { failed: true };
  }
  try {
    if (resp.status === 401) { showLogin(); return { failed: true }; }
    if (resp.status === 409 && ctx.quiet409) return { failed: true, busy: true };
    if (!resp.ok) {
      let msg = `Ошибка ${resp.status}`;
      try { msg = (await resp.json()).detail || msg; } catch (_) {}
      toast(msg, true);
      return { failed: true };
    }
    if ((resp.headers.get("content-type") || "").includes("text/event-stream")) {
      await consumeStream(resp, ctx);
      refreshFilesCount();
    } else {
      const r = await resp.json();
      if (r.user && !ctx.userNode) appendMessage(r.user);
      appendMessage(r.assistant);
      scrollBottom(true);
      poll(r.assistant.id);
    }
    return {};
  } catch (e) {
    if (token !== state.runToken) return {};
    if (e.name !== "AbortError" || state.stale) {
      state.stale = false;
      // связь оборвалась, но ответ считается на сервере: подключаемся снова
      const id = state.liveId;
      if (id && state.chatId === chatAtStart) {
        state.liveId = null; state.abort = null; setBusy(false);
        setTimeout(() => { if (state.chatId === chatAtStart && !state.busy) attachLive(id); }, 1500);
        return {};
      }
      toast("Соединение прервалось", true);
    }
    if (state.liveId) { try { updateAssistant(await api(`/api/messages/${state.liveId}`)); } catch (_) {} }
    return {};
  } finally {
    clearInterval(watchdog);
    if (token === state.runToken) {
      clearTimeout(state.stopTimer);
      // автопамять дописывает «Запомнил: …» под ответом через несколько секунд после конца: подтягиваем
      const doneId = state.liveId;
      if (doneId) {
        for (const ms of [9000, 25000]) setTimeout(async () => {
          if (state.chatId !== chatAtStart || state.busy) return;
          try {
            const m = await api(`/api/messages/${doneId}`);
            const node = document.querySelector(`.msg.assistant[data-id="${doneId}"]`);
            const had = node && node._msg ? (node._msg.parts || []).length : 0;
            if (m && (m.parts || []).length > had) updateAssistant(m);
          } catch (_) {}
        }, ms);
      }
      state.liveId = null;
      state.abort = null;
      setBusy(false);
      markLast();
      if (state.chatId === chatAtStart) markSeen(chatAtStart);
      pollChats();
      if (state.chatId === chatAtStart && state.queue && state.queue.length) { state.healAt = 0; setTimeout(pollChats, 700); }
    }
  }
}

function setLiveStatus(wrap, text) {
  if (!wrap) return;
  let n = $(":scope > .live-status", wrap);
  if (!text) { if (n) { clearInterval(n._t); n.remove(); } return; }
  if (!n) { n = el("div", "live-status"); n.innerHTML = '<span class="pulse"></span><span class="lt"></span><span class="ls-sec"></span>'; wrap.appendChild(n); }
  if ($(".lt", n).textContent !== text) {
    $(".lt", n).textContent = text;
    // секундомер: долгое чтение большого чата не должно выглядеть как зависание
    clearInterval(n._t);
    const t0 = Date.now(), sec = $(".ls-sec", n);
    sec.textContent = "";
    n._t = setInterval(() => {
      if (!n.isConnected) return clearInterval(n._t);
      const s = Math.round((Date.now() - t0) / 1000);
      sec.textContent = s >= 5 ? ` · ${fmtTime(s)}` + (s >= 45 && /Читает|Изучает/.test(text) ? " — большой чат читается дольше, модель работает" : "") : "";
    }, 1000);
  }
}
function attachLive(mid) {
  return runReply((signal) => fetch(`/api/messages/${mid}/live`, { credentials: "same-origin", signal }), { userNode: true, attach: true });
}
// действие меняет то, над чем сейчас работает модель: спросить, остановить ответ и дождаться остановки
async function stopFirst(what) {
  if (!state.busy) return true;
  const ok = await dialog({ text: `Модель сейчас отвечает. Остановить ответ и ${what}?`, ok: "Остановить и продолжить", danger: true });
  if (!ok) return false;
  stopReply();
  for (let i = 0; i < 60 && state.busy; i++) await new Promise((r) => setTimeout(r, 150));
  if (state.busy) { toast("Ответ ещё останавливается, попробуй через пару секунд", true); return false; }
  return true;
}

async function stopReply() {
  const id = state.liveId;
  if (!id) { if (state.abort) state.abort.abort(); return; }
  api(`/api/messages/${id}/stop`, { method: "POST" }).catch(() => {});
  state.stopTimer = setTimeout(() => state.abort && state.abort.abort(), 4000);
}

async function decide(mid, callId, approve, always = false, srv = "") {
  if (state.busy) return;
  if (always && srv) toast(`На сервере «${srv}» больше не спрашиваю. Вернуть вопросы — в настройках серверов`);
  await runReply((signal) => fetch(`/api/messages/${mid}/approval`, postJSON({ call_id: callId, approve, always }, signal)));
  if (always && !srv) {
    const c = state.chats.find((x) => x.id === state.chatId);
    if (c && c.project_id) { loadProjects(); toast("В этом проекте файлы и команды теперь разрешены всегда"); }
    else { if (c) c.always_allow = 1; toast("В этом чате файлы и команды теперь разрешены всегда. Отключить — в панели «Файлы»"); }
  }
}
async function regenerate(wrap) {
  if (!(await stopFirst("ответить заново"))) return;
  const id = wrap.dataset.id;
  const prev = wrap.previousElementSibling;
  if (prev && prev.classList.contains("msg")) removeAfter(prev); else wrap.remove();
  await runReply((signal) => fetch(`/api/messages/${id}/regenerate`, postJSON({}, signal)), { userNode: prev });
}

/* ============ панель ввода ============ */
const input = $("#input");
function setMode(mode, silent) {
  if (!MODE[mode]) mode = "text";
  state.mode = mode;
  document.body.dataset.mode = mode;
  tabSet("ap_mode", mode);
  const order = $$(".drive-pos").filter((b) => !b.hidden).map((b) => b.dataset.mode);
  if (!order.includes(mode)) mode = state.mode = document.body.dataset.mode = "text";
  $(".drive").style.setProperty("--pos", order.indexOf(mode));
  $$(".drive-pos").forEach((b) => b.setAttribute("aria-selected", b.dataset.mode === mode));
  input.placeholder = {
    text: "Спроси что угодно или дай задачу",
    image: "Что сделать с фото или что нарисовать",
    video: "Опиши сцену и движение камеры",
  }[mode];
  if (mode !== "text") {
    const before = state.attachments.length;
    state.attachments = state.attachments.filter((a) => a.loading || /^image\/(png|jpeg|webp)$/.test(a.mime || "")).slice(0, maxAttach());
    if (!silent && before !== state.attachments.length) toast("В этом режиме прикрепляются только изображения");
    renderAttachments();
  }
  renderOpts();
  updateHint();
  renderCtx();
}
$$(".drive-pos").forEach((b) => (b.onclick = () => setMode(b.dataset.mode)));
function maxAttach() { return { text: 8, image: 3, video: 4 }[state.mode]; }
function frameLabel(i, n) {
  if (n < 2) return "";
  if (i === 0) return "Начало";
  if (i === n - 1) return "Конец";
  return `Кадр ${i + 1}`;
}
function moveAttachment(key, dir) {
  const i = state.attachments.findIndex((a) => a.key === key), j = i + dir;
  if (i < 0 || j < 0 || j >= state.attachments.length) return;
  [state.attachments[i], state.attachments[j]] = [state.attachments[j], state.attachments[i]];
  renderAttachments();
}

/* «Пошагово»: быстрый вопрос-ответ — ИИ даёт один шаг, ты присылаешь результат, он сразу даёт следующий */
function stepsChip() {
  const b = el("button", "chip");
  b.type = "button";
  b.innerHTML = icon("bolt") + "<span>Пошагово</span>";
  b.title = "Быстрый режим вопрос-ответ: ИИ без долгих размышлений даёт по одному шагу (команду), ты присылаешь вывод — он сразу даёт следующий";
  b.setAttribute("aria-pressed", state.opts.think === "steps");
  b.onclick = () => {
    state.opts.think = state.opts.think === "steps" ? "" : "steps";
    // сама кнопка — сразу: панель под полем могут не перерисовать, пока открыто какое-нибудь меню
    b.setAttribute("aria-pressed", state.opts.think === "steps");
    saveOpts();
    try { updateHint(); } catch (_) {}
    if (openPop && $("#opts") && $("#opts").contains(openPop.anchor)) closePop();
    renderOpts();
    toast(state.opts.think === "steps" ? "Пошагово: один шаг за раз, без долгих размышлений" : "Обычный режим ответа");
  };
  return b;
}
function toggleChip(key, label, ico, title) {
  const b = el("button", "chip");
  b.type = "button";
  b.innerHTML = icon(ico) + `<span>${label}</span>`;
  b.title = title;
  b.setAttribute("aria-pressed", !!state.opts[key]);
  b.onclick = () => { state.opts[key] = !state.opts[key]; b.setAttribute("aria-pressed", state.opts[key]); saveOpts(); updateHint(); if (key === "agent") renderOpts(); };
  return b;
}
function selectChip(key, title, options) {
  return dropdown({
    value: state.opts[key], options, title, cls: "chip",
    onChange: (v) => { state.opts[key] = v === "" || isNaN(Number(v)) ? v : Number(v); saveOpts(); },
  });
}
/* ============ оценка ответа (собирает примеры для дообучения) ============ */
const RATES = [[4, "Отлично"], [3, "Нормально"], [2, "Так себе"], [1, "Плохо"]];
function rateBtn(m, text) {
  const b = el("button", m.rating ? `rate-chip r${m.rating}` : "icon-btn");
  b.type = "button";
  b.title = "Оценить ответ";
  b.setAttribute("aria-label", "Оценить ответ");
  b.setAttribute("aria-haspopup", "dialog");
  b.innerHTML = icon("star") + (m.rating ? `<span>${(RATES.find((r) => r[0] === m.rating) || [0, ""])[1]}</span>` : "");
  b.onclick = (e) => { e.stopPropagation(); if (openPop && openPop.anchor === b) return closePop(); openRatePop(m, text, b); };
  return b;
}
function openRatePop(m, text, anchor) {
  const pop = el("div", "pop rate-pop");
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-label", "Оценка ответа");
  pop.onclick = (e) => e.stopPropagation();
  const seg = el("div", "rate-seg");
  let cur = m.rating || 0;
  const ta = el("textarea", "field rate-ideal");
  ta.rows = 5;
  ta.placeholder = "Как надо было ответить. Этот текст станет образцом для обучения модели. Можно оставить пустым.";
  ta.value = m.ideal || "";
  ta.setAttribute("autocomplete", "off");
  const help = el("p", "help", "");
  const foot = el("div", "row rate-foot");
  const save = el("button", "btn btn-accent btn-sm", "Сохранить оценку");
  const clear = el("button", "btn btn-ghost btn-sm", "Убрать оценку");
  const fill = el("button", "btn btn-ghost btn-sm", "Вставить ответ для правки");
  fill.onclick = () => { ta.value = text; ta.focus(); };
  const sync = () => {
    $$("button", seg).forEach((x) => x.setAttribute("aria-pressed", String(Number(x.dataset.v) === cur)));
    const low = cur && cur < 4;
    ta.hidden = fill.hidden = !low;
    help.textContent = !cur ? "Оценки собирают примеры, на которых модель потом дообучится." : low ? "Напиши, каким должен быть хороший ответ: модель будет учиться на нём." : "Ответ попадёт в примеры для обучения как образец.";
    save.disabled = !cur;
    placePop(pop, anchor);
  };
  const submit = async (v, ideal) => {
    try {
      const r = await api(`/api/messages/${m.id}/rating`, { method: "PUT", json: { rating: v, ideal } });
      m.rating = r.rating; m.ideal = r.ideal;
      closePop();
      anchor.replaceWith(rateBtn(m, text));
      toast(v ? "Оценка сохранена" : "Оценка убрана");
    } catch (e) { toast(e.message, true); }
  };
  for (const [v, label] of RATES) {
    const x = el("button", `rate-opt r${v}`, label);
    x.type = "button";
    x.dataset.v = v;
    x.onclick = () => { cur = v; sync(); if (v === 4) submit(4, ""); else ta.focus(); };
    seg.appendChild(x);
  }
  save.onclick = () => submit(cur, ta.value);
  clear.onclick = () => submit(0, "");
  ta.onkeydown = (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save.click(); } };
  foot.append(save, fill);
  if (m.rating) foot.appendChild(clear);
  pop.append(el("div", "pop-title", "Как тебе ответ?"), seg, help, ta, foot);
  showPop(pop, anchor);
  sync();
}

/* ============ выпадающий список в стиле интерфейса (вместо системного select) ============ */
let openPop = null;
function closePop() {
  if (!openPop) return;
  const { pop, anchor, onClose } = openPop;
  openPop = null;
  pop.classList.add("out");
  setTimeout(() => pop.remove(), 120);
  anchor.setAttribute("aria-expanded", "false");
  if (onClose) onClose();
  if (state.optsDirty) { state.optsDirty = false; setTimeout(renderOpts, 0); }
}
function placePop(pop, anchor) {
  pop.style.maxHeight = "";
  const r = anchor.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight;
  const below = innerHeight - r.bottom - 8, above = r.top - 8;
  const up = h > below && above > below;
  pop.style.left = Math.max(8, Math.min(innerWidth - w - 8, r.left)) + "px";
  pop.style.top = (up ? Math.max(8, r.top - h - 6) : Math.min(innerHeight - h - 8, r.bottom + 6)) + "px";
  pop.style.maxHeight = Math.max(160, (up ? above : below) - 6) + "px";
  pop.classList.toggle("up", up);
}
function showPop(pop, anchor, onClose) {
  closePop();
  document.body.appendChild(pop);
  placePop(pop, anchor);
  anchor.setAttribute("aria-expanded", "true");
  openPop = { pop, anchor, onClose };
}
document.addEventListener("mousedown", (e) => { if (openPop && !openPop.pop.contains(e.target) && !openPop.anchor.contains(e.target)) closePop(); }, true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && openPop) { e.stopPropagation(); const a = openPop.anchor; closePop(); a.focus(); } }, true);
addEventListener("resize", () => closePop());
document.addEventListener("scroll", (e) => {
  if (!openPop || openPop.pop.contains(e.target)) return;
  if (performance.now() - (state.progScroll || 0) < 250) return;  // это студия докрутила ответ, а не человек
  const t = e.target === document ? document.documentElement : e.target;
  if (t.contains && t.contains(openPop.anchor)) closePop();  // закрываем, только если кнопка меню уехала вместе с прокруткой
}, true);

function dropdown({ value = "", options, title = "", cls = "chip", onChange, label }) {
  const b = el("button", "dd " + cls);
  b.type = "button";
  b.title = title;
  b.setAttribute("aria-label", title);
  b.setAttribute("aria-haspopup", "listbox");
  b.setAttribute("aria-expanded", "false");
  let cur = String(value);
  const text = el("span", "dd-t");
  b.append(text);
  b.insertAdjacentHTML("beforeend", icon("chev", "ico dd-chev"));
  const find = (v) => options.find((o) => String(o[0]) === String(v));
  const draw = () => { const o = find(cur); text.textContent = label ? label(cur, o) : o ? o[1] : ""; };
  draw();
  Object.defineProperty(b, "value", { get: () => cur, set: (v) => { cur = String(v); draw(); } });
  b.onclick = () => {
    if (openPop && openPop.anchor === b) return closePop();
    const pop = el("div", "dd-pop");
    pop.setAttribute("role", "listbox");
    pop.style.minWidth = Math.max(180, b.offsetWidth) + "px";
    const items = [];
    for (const [v, l, extra] of options) {
      const o = el("button", "dd-o");
      o.type = "button";
      o.setAttribute("role", "option");
      const sel = String(v) === cur;
      o.setAttribute("aria-selected", sel);
      o.innerHTML = `<span class="dd-l">${esc(l)}${extra && extra.hint ? `<small>${esc(extra.hint)}</small>` : ""}</span>` + (sel ? icon("check", "ico dd-ck") : "");
      if (extra && extra.disabled) o.disabled = true;
      o.onclick = () => {
        closePop();
        b.focus();
        if (String(v) === cur) return;
        const old = cur;
        cur = String(v); draw();
        if (onChange) onChange(cur, old);
        if (b.onchange) b.onchange();
      };
      items.push(o);
      pop.appendChild(o);
    }
    pop.addEventListener("keydown", (e) => {
      const live = items.filter((x) => !x.disabled), i = live.indexOf(document.activeElement);
      if (e.key === "ArrowDown") { e.preventDefault(); live[Math.min(live.length - 1, i + 1)].focus(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); live[Math.max(0, i - 1)].focus(); }
      else if (e.key === "Home") { e.preventDefault(); live[0].focus(); }
      else if (e.key === "End") { e.preventDefault(); live[live.length - 1].focus(); }
      else if (e.key === "Tab") closePop();
    });
    showPop(pop, b);
    const selEl = items.find((x) => x.getAttribute("aria-selected") === "true" && !x.disabled) || items.find((x) => !x.disabled);
    if (selEl) { selEl.focus({ preventScroll: true }); selEl.scrollIntoView({ block: "nearest" }); }
  };
  b.addEventListener("keydown", (e) => { if ((e.key === "ArrowDown" || e.key === "ArrowUp") && !(openPop && openPop.anchor === b)) { e.preventDefault(); b.click(); } });
  return b;
}

/* «Ответ»: стиль и мышление в одном меню */
const TUNE = {
  route: ["Модель", [["", "Авто: план → работа → проверка"], ["architect", "Только Архитектор"], ["agent", "Только Агент"]]],
  style: ["Стиль", [["", "Обычный"], ["brief", "Коротко"], ["detailed", "Подробно"], ["formal", "Деловой"], ["friendly", "Дружелюбный"]]],
  think: ["Мышление", [["", "Обычное"], ["fast", "Быстро"], ["steps", "Пошагово: шаг → ответ → шаг"], ["deep", "Глубокое"]]],
};
function tuneKeys() { return state.status && state.status.split ? ["route", "style", "think"] : ["style", "think"]; }
function tuneSummary() {
  const out = [];
  for (const k of tuneKeys()) {
    const v = state.opts[k];
    if (!v) continue;
    if (k === "think") { if (v !== "steps") out.push(v === "deep" ? "Глубоко" : "Быстро"); }
    else if (k === "route") out.push(v === "architect" ? "Архитектор" : "Агент");
    else { const o = TUNE[k][1].find((x) => x[0] === v); if (o) out.push(o[1]); }
  }
  return out.join(" · ");
}
function closeTune() { if (openPop && openPop.pop.id === "tunePop") closePop(); }
function tuneChip() {
  const b = el("button", "chip chip-tune");
  b.type = "button";
  const sum = tuneSummary();
  b.innerHTML = icon("sliders") + `<span>${sum || "Ответ"}</span>`;
  b.title = state.status && state.status.split ? "Модель, стиль ответа и глубина мышления" : "Стиль ответа и глубина мышления";
  b.setAttribute("aria-pressed", !!sum);
  b.setAttribute("aria-haspopup", "dialog");
  b.onclick = () => {
    if (openPop && openPop.anchor === b) return closePop();
    const p = el("div", "pop"); p.id = "tunePop";
    for (const k of tuneKeys()) {
      p.appendChild(el("div", "pop-h", TUNE[k][0]));
      const g = el("div", "pop-g");
      for (const [v, l] of TUNE[k][1]) {
        const o = el("button", "pop-o", l);
        o.type = "button";
        o.setAttribute("aria-pressed", state.opts[k] === v);
        o.onclick = () => {
          state.opts[k] = v; saveOpts();
          $$(".pop-o", g).forEach((x) => x.setAttribute("aria-pressed", x === o));
          const s2 = tuneSummary();
          b.lastChild.textContent = s2 || "Ответ";
          b.setAttribute("aria-pressed", !!s2);
        };
        g.appendChild(o);
      }
      p.appendChild(g);
    }
    p.appendChild(el("div", "pop-note", state.status && state.status.split
      ? "Авто: в режиме агента Архитектор составляет план, Агент делает, Архитектор проверяет. Без агента отвечает Архитектор."
      : "Глубокое мышление работает, когда не идёт генерация фото и видео."));
    showPop(p, b);
  };
  return b;
}

/* выбор репозитория GitHub для чата */
let ghAllowed = null;
async function loadGhAllowed() { try { ghAllowed = await api("/api/me/github/allowed"); } catch (_) { ghAllowed = []; } if (state.mode === "text") renderOpts(); }
function chatRepo() {
  const c = state.chats.find((x) => x.id === state.chatId);
  return c ? c.repo || "" : state.pendingRepo || "";
}
function repoChip() {
  if (ghAllowed === null) { loadGhAllowed(); ghAllowed = []; }
  if (!ghAllowed.length) {
    const b = el("button", "chip");
    b.type = "button";
    b.innerHTML = icon("git") + "<span>GitHub</span>";
    b.title = "Подключить репозиторий";
    b.onclick = () => { $("#settingsBtn").click(); setTimeout(() => { const t = $$(".tab").find((x) => x.textContent === "GitHub"); if (t) t.click(); }, 0); };
    return b;
  }
  const cur = chatRepo();
  const opts = [["", "Без репозитория"]];
  for (const r of ghAllowed) opts.push([r.repo, r.repo.split("/")[1], { hint: r.access === "write" ? "чтение и запись" : "только чтение" }]);
  if (cur && !ghAllowed.some((r) => r.repo === cur)) opts.push([cur, cur.split("/")[1], { hint: "нет доступа", disabled: true }]);
  const s = dropdown({
    value: cur, options: opts, title: "Репозиторий GitHub для работы", cls: "chip",
    label: (v, o) => (v ? (o ? o[1] : v.split("/")[1]) : "Репозиторий"),
    onChange: (v) => {
      const c = state.chats.find((x) => x.id === state.chatId);
      if (c) c.repo = v; else state.pendingRepo = v;
      s.classList.toggle("on", !!v);
      state.repoDirty = true;
      if (v) toast(`Модель будет работать с ${v}: склонирует его при следующем сообщении`);
    },
  });
  s.insertAdjacentHTML("afterbegin", icon("git"));
  s.classList.toggle("on", !!cur);
  return s;
}
function renderOpts() {
  // открыто меню из панели под полем ввода: не перерисовываем её под пальцем, обновим, когда меню закроется
  if (openPop && $("#opts") && $("#opts").contains(openPop.anchor)) { state.optsDirty = true; return; }
  closeTune();
  const box = $("#opts");
  box.innerHTML = "";
  const aspect = [["auto", "Формат: авто"], ["9:16", "9:16 вертикаль"], ["16:9", "16:9 широкий"], ["1:1", "1:1 квадрат"], ["4:5", "4:5"], ["3:4", "3:4"]];
  if (state.mode === "text") {
    // в проекте агент работает всегда, кнопка там была бы лишь неактивной подсказкой — не показываем
    if (!inProjectNow()) box.append(toggleChip("agent", "Агент", "terminal", "Файлы, GitHub и запуск команд с твоего разрешения"));
    box.appendChild(repoChip());  // репозиторий можно выбрать и в обычном чате, без агента
    box.appendChild(stepsChip());
    box.appendChild(tuneChip());
  } else if (state.mode === "image") {
    box.append(
      selectChip("aspect", "Формат", aspect),
      selectChip("quality", "Размер", [[1, "1 МП"], [2, "2 МП"], [4, "4 МП"]]),
      selectChip("count", "Сколько вариантов", [[1, "1 вариант"], [2, "2 варианта"], [4, "4 варианта"]]),
      toggleChip("enhance", "Улучшать промт", "spark", "Модель сама распишет короткий запрос подробнее"),
    );
  } else {
    box.append(
      selectChip("aspect", "Формат", aspect),
      selectChip("duration", "Длительность", [[5, "5 секунд"], [8, "8 секунд"], [10, "10 секунд"], [15, "15 секунд"]]),
      toggleChip("enhance", "Улучшать промт", "spark", "Модель сама распишет короткий запрос подробнее"),
    );
  }
}
function updateHint() {
  const n = state.attachments.filter((a) => !a.loading).length, s = state.status || {};
  let t = "";
  if (state.mode === "text") {
    if (s.text === false) t = "Текстовая модель сейчас недоступна";
    else if (state.projectId && (!state.chatId || state.chats.some((c) => c.id === state.chatId && c.project_id))) t = "Проект: файлы, план и заметки, агент включён всегда";
    else if (state.opts.agent && !s.exec) t = "Агент: файлы и GitHub. Запуск команд тебе не включён";
    else if (state.opts.agent) t = "Агент: файлы, GitHub, команды с твоего разрешения";
  } else if (state.mode === "image") {
    t = s.image === false ? "Режим фото ещё не настроен" : n ? `Правка по ${n} фото` : "Без фото нарисую по описанию";
  } else {
    t = s.video === false ? "Режим видео ещё не настроен" : (() => {
      const sup = s.video_frames || [];
      const use = Math.max(0, ...sup.filter((x) => x <= n));
      if (!n) return "Без фото сделаю по описанию. Можно приложить до 4 кадров";
      if (n === 1) return "Видео из фото. Добавь ещё кадр — задашь, чем закончить";
      if (!use) return "Видео из фото не настроено";
      if (use === 1) return "Несколько кадров не настроены: возьму только первый";
      if (use < n) return use === 2 ? "Промежуточные кадры не настроены: возьму первый и последний" : `Возьму ${use} кадра из ${n}: первый и последний сохраню`;
      return n === 2 ? "Первый и последний кадр" : `Ключевые кадры: ${n}. Порядок слева направо`;
    })();
  }
  $("#hint").textContent = t;
}
/* черновик поля ввода: свой у каждого чата, переживает обновление страницы и уход с неё */
function draftKey(id = state.chatId) { return "ap_draft:" + (id || "new:" + (state.projectId || 0)); }
let draftTimer = 0, draftFor = null; // draftFor — чей черновик сейчас в поле; до первой загрузки ничего не пишем
function saveDraft() {
  clearTimeout(draftTimer);
  if (!draftFor) return;
  try { if (input.value.trim()) localStorage.setItem(draftFor, input.value); else localStorage.removeItem(draftFor);
    if (state.quotes.length) localStorage.setItem(draftFor + ":q", JSON.stringify(state.quotes)); else localStorage.removeItem(draftFor + ":q"); } catch (_) {}
  try { if (state.pastes.length) localStorage.setItem(draftFor + ":p", JSON.stringify(state.pastes)); else localStorage.removeItem(draftFor + ":p"); } catch (_) {}
}
function restoreDraft() {
  let v = "";
  draftFor = draftKey();
  try { v = localStorage.getItem(draftFor) || ""; } catch (_) {}
  input.value = v;
  let q = [];
  try { q = JSON.parse(localStorage.getItem(draftFor + ":q") || "[]").filter((x) => x && QK[x.kind] && x.text); } catch (_) {}
  let ps = [];
  try { ps = JSON.parse(localStorage.getItem(draftFor + ":p") || "[]").filter((x) => typeof x === "string" && x); } catch (_) {}
  state.quotes = q; state.pastes = ps;
  renderQuotes(); renderPastes0();
  autosize();
  updateSendBtn();
}
input.addEventListener("input", () => { clearTimeout(draftTimer); draftTimer = setTimeout(saveDraft, 300); updateSendBtn(); });
addEventListener("pagehide", saveDraft);
addEventListener("beforeunload", saveDraft);
document.addEventListener("visibilitychange", () => { if (document.hidden) saveDraft(); });

function autosize() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, innerHeight * 0.38) + "px"; }
input.addEventListener("input", autosize);
input.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.isComposing) return;
  // Enter отправляет (или ставит в очередь), Shift+Enter — новая строка. На телефоне Enter — новая строка, Ctrl+Enter — отправить
  // пока модель отвечает: Ctrl/Cmd+Enter — отправить вне очереди, сразу
  if (state.busy && (e.ctrlKey || e.metaKey) && (input.value.trim() || state.quotes.length || state.pastes.length || state.attachments.length)) { e.preventDefault(); send(true); return; }
  if ((!e.shiftKey && !coarse) || e.ctrlKey || e.metaKey) { e.preventDefault(); onSendClick(); }
});

function renderAttachments() {
  const row = $("#attachRow");
  row.innerHTML = "";
  for (const a of state.attachments) {
    const d = el("div", "att" + (a.loading ? " loading" : "") + (a.shown ? "" : " new"));
    a.shown = true;
    d.dataset.key = a.key;
    if (a.loading) d.appendChild(el("i", "prog"));
    if (a.preview || (a.mime || "").startsWith("image/")) {
      const img = el("img");
      img.src = a.preview || a.url; img.alt = "";
      d.appendChild(img);
    } else {
      const chip = el("div", "chip-file");
      chip.innerHTML = icon("file");
      chip.appendChild(el("span", "", a.name || "файл"));
      d.appendChild(chip);
    }
    const x = iconBtn("x", "Убрать", () => { state.attachments = state.attachments.filter((b) => b.key !== a.key); renderAttachments(); }, "x");
    d.appendChild(x);
    const idx = state.attachments.indexOf(a), total = state.attachments.length;
    if (state.mode === "video" && total > 1) {
      // порядок кадров задаёт движение: подпись показывает роль кадра, стрелки меняют порядок
      d.classList.add("frame");
      d.appendChild(el("span", "frame-tag", frameLabel(idx, total)));
      if (!a.loading) {
        const mv = el("span", "frame-mv");
        if (idx > 0) mv.appendChild(iconBtn("back", "Раньше", () => moveAttachment(a.key, -1)));
        if (idx < total - 1) { const f = iconBtn("back", "Позже", () => moveAttachment(a.key, 1)); f.classList.add("flip"); mv.appendChild(f); }
        d.appendChild(mv);
      }
    }
    row.appendChild(d);
  }
  updateHint();
}
function addExistingAttachment(o) {
  if (state.attachments.length >= maxAttach()) return toast(`Не больше ${maxAttach()} файлов`, true);
  state.attachments.push({ id: o.id, url: o.url, mime: o.mime, name: o.name, key: Math.random().toString(36).slice(2) });
  renderAttachments();
}
function isImageFile(f) { return f.type.startsWith("image/") || /\.(heic|heif)$/i.test(f.name); }
function uploadXHR(fd, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("POST", "/api/upload");
    x.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    x.onerror = () => reject(new Error("Нет связи с сервером"));
    x.onload = () => {
      let data = null;
      try { data = JSON.parse(x.responseText); } catch (_) {}
      if (x.status === 401) { showLogin(); return reject(new Error("Нужно войти заново")); }
      if (x.status === 413 && !data) return reject(new Error("Файл слишком большой"));
      if (x.status >= 200 && x.status < 300) resolve(data); else reject(new Error((data && data.detail) || `Ошибка ${x.status}`));
    };
    x.send(fd);
  });
}
/* SSH-ключ никогда не уходит в чат вложением или текстом: модель увидела бы его целиком. Сохраняем в «Серверы», модели достаётся только название */
const isSshKey = (t) => /^PuTTY-User-Key-File-\d+:/m.test(t) || (/-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----/.test(t) && !/-----BEGIN CERTIFICATE-----/.test(t));
async function addSshKey(text, fileName = "") {
  const guess = fileName.replace(/\.(ppk|pem|key|txt)$/i, "").replace(/[^\p{L}\p{N}_ .@()-]/gu, " ").trim().slice(0, 40);
  const name = await dialog({ text: "Это приватный SSH-ключ. Студия сохранит его зашифрованным: ИИ сможет входить по нему на твои серверы, но сам ключ не увидит. Как его назвать?", input: guess || "Мой ключ", ok: "Сохранить ключ" });
  if (name === null) return null;
  let passphrase = "";
  for (;;) {
    const r = await api("/api/ssh-keys", { json: { name, private_key: text, passphrase } });
    if (!r.need_passphrase) {
      toast(r.key.existed ? `Этот ключ уже загружен как «${r.key.name}»` : `Ключ «${r.key.name}» сохранён`);
      return r.key;
    }
    passphrase = await dialog({ text: passphrase ? "Пароль не подошёл. Попробуй ещё раз" : "Ключ защищён паролем. Введи пароль от ключа: он нужен один раз и не сохраняется", input: "", inputType: "password", ok: "Открыть ключ" });
    if (!passphrase) return null;
  }
}
async function keyToChat(text, fileName) {
  try {
    const k = await addSshKey(text, fileName);
    if (!k) return toast("Ключ не сохранён и в чат не прикреплён");
    const at = input.value.trimEnd();
    input.value = (at ? at + "\n" : "") + `Входи по SSH-ключу «${k.name}». Сервер: `;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus(); input.setSelectionRange(input.value.length, input.value.length);
  } catch (e) { toast(e.message, true); }
}
async function uploadFiles(files) {
  files = Array.from(files);
  if (state.mode === "text") {
    const rest = [];
    for (const f of files) {
      const t = f.size <= 20000 && !isImageFile(f) ? await f.text().catch(() => "") : "";
      if (isSshKey(t)) await keyToChat(t, f.name); else rest.push(f);
    }
    files = rest;
    if (!files.length) return;
  }
  if (state.mode !== "text") {
    const imgs = files.filter(isImageFile);
    if (imgs.length !== files.length) toast("В этом режиме прикрепляются только изображения", true);
    files = imgs;
  }
  const maxMb = (state.status || {}).max_upload_mb || 95;
  const fit = files.filter((f) => f.size <= (isImageFile(f) ? Math.min(30, maxMb) : maxMb) * 1048576);
  if (fit.length !== files.length) toast(`Файл слишком большой. Лимит: ${maxMb} МБ, для картинок 30 МБ`, true);
  files = fit;
  const room = maxAttach() - state.attachments.length;
  if (files.length > room) toast(`Не больше ${maxAttach()} файлов`, true);
  files = files.slice(0, Math.max(0, room));
  if (!files.length) return;
  const pending = files.map((f) => ({ key: Math.random().toString(36).slice(2), name: f.name, mime: f.type, preview: /^image\/(png|jpeg|webp|gif)$/.test(f.type) ? URL.createObjectURL(f) : "", loading: true }));
  state.attachments.push(...pending);
  renderAttachments();
  // по одному файлу на запрос: так каждый укладывается в лимит и виден прогресс
  for (let i = 0; i < files.length; i++) {
    const p = pending[i], fd = new FormData();
    fd.append("files", files[i]);
    try {
      const res = await uploadXHR(fd, (v) => { const n = $(`.att[data-key="${p.key}"] .prog`); if (n) n.style.setProperty("--p", v); });
      Object.assign(p, res[0], { loading: false });
      if (p.preview && res[0].mime !== files[i].type) p.preview = "";
    } catch (e) {
      toast(e.message, true);
      state.attachments = state.attachments.filter((x) => x !== p);
    }
    renderAttachments();
  }
}
$("#attachBtn").onclick = () => { $("#fileInput").accept = state.mode === "text" ? "" : "image/*,.heic,.heif"; $("#fileInput").click(); };
$("#fileInput").onchange = (e) => { const fs = Array.from(e.target.files); e.target.value = ""; uploadFiles(fs); };
let plainPaste = false;
addEventListener("keydown", (e) => { if (e.code === "KeyV") plainPaste = e.shiftKey && (e.ctrlKey || e.metaKey); }, true);
addEventListener("keyup", () => { plainPaste = false; }, true);
input.addEventListener("paste", (e) => {
  const files = Array.from(e.clipboardData.items || []).filter((i) => i.kind === "file").map((i) => i.getAsFile()).filter(Boolean);
  if (files.length) { e.preventDefault(); uploadFiles(files); return; }
  const t = e.clipboardData.getData("text/plain") || "";
  if (t.length <= 20000 && state.mode === "text" && isSshKey(t)) { e.preventDefault(); keyToChat(t, ""); return; }
  if (state.mode !== "text" || plainPaste || !isBigText(t)) return;  // Ctrl+Shift+V вставляет прямо в поле
  e.preventDefault();
  state.pastes.push(t.replace(/\r\n?/g, "\n").replace(/^\n+|\s+$/g, ""));
  renderPastes();
  input.focus();
});
const mainEl = $(".main");
let dragDepth = 0;
mainEl.addEventListener("dragenter", (e) => { if (e.dataTransfer.types.includes("Files")) { dragDepth++; $("#dropHint").hidden = false; } });
mainEl.addEventListener("dragleave", () => { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) $("#dropHint").hidden = true; });
mainEl.addEventListener("dragover", (e) => e.preventDefault());
mainEl.addEventListener("drop", (e) => { e.preventDefault(); dragDepth = 0; $("#dropHint").hidden = true; if (e.dataTransfer.files.length) uploadFiles(e.dataTransfer.files); });

async function ensureChat() {
  if (state.chatId) return state.chatId;
  const c = await api("/api/chats", { json: { title: "Новый чат", project_id: state.projectId } });
  state.chatId = c.id;
  tabSet("ap_chat", c.id);
  syncUrl(false);
  state.chats.unshift(c);
  renderChats();
  return c.id;
}
function onSendClick() { if (state.busy && !input.value.trim() && !state.attachments.length && !state.quotes.length && !state.pastes.length) stopReply(); else send(); }
$("#sendBtn").onclick = onSendClick;

async function send(now = false) {
  if (state.attachments.some((a) => a.loading)) return toast("Файл ещё загружается");
  setTimeout(maybeAskNotify, 1500);
  const typed = input.value.trim(), quotes = state.mode === "text" ? state.quotes : [], pastes = state.mode === "text" ? state.pastes : [];
  if (quotes.length && !typed && !pastes.length && !quotes.some((q) => q.note)) { input.focus(); return toast("Напиши, что сделать с фрагментом"); }
  const content = [quotesText(quotes), pastesText(pastes), typed].filter(Boolean).join("\n\n");
  const attachments = state.attachments.filter((a) => a.id).map((a) => a.id);
  const mode = state.mode;
  if (!content && !(mode === "text" && attachments.length)) return input.focus();
  const o = state.opts;
  const forceDo = state.forceDo; state.forceDo = false;
  const options = mode === "text" ? Object.assign({ web: true, agent: o.agent, style: o.style, think: o.think }, forceDo ? { force_do: true } : {}, state.repoDirty || (!state.chatId && state.pendingRepo) ? { repo: chatRepo() } : {}, window.Voice && Voice.active ? { voice: true, think: "fast" } : {})
    : mode === "image" ? { aspect: o.aspect, quality: o.quality, count: o.count, enhance: o.enhance }
    : { aspect: o.aspect, duration: o.duration, enhance: o.enhance };
  let chatId;
  try { chatId = await ensureChat(); } catch (e) { return toast(e.message, true); }
  const keep = state.attachments;
  const chat = state.chats.find((c) => c.id === chatId);
  const enqueue = async () => {
    try {
      const r = await api(`/api/chats/${chatId}/queue`, { json: { mode, content, attachments, options } });
      input.value = ""; autosize(); try { localStorage.removeItem(draftKey(null)); } catch (_) {} draftFor = draftKey(chatId); state.quotes = []; state.pastes = []; renderQuotes(); renderPastes();
      state.attachments = []; renderAttachments(); updateSendBtn();
      state.repoDirty = false; state.pendingRepo = "";
      setQueue(r.queue);
      if (r.started) openWhenTaken(chatId, r.queue.length);
      else if (now && r.queue.length) await sendQueuedNow(chatId, r.queue.length - 1);
      else toast(r.queue.length > 1 ? `В очереди: ${r.queue.length}` : "Поставлено в очередь, модель возьмёт после текущего ответа");
    } catch (e) { toast(e.message, true); }
  };
  // модель ещё отвечает или в очереди уже что-то есть: сообщение встаёт в очередь чата, сервер возьмёт его сам по порядку
  if (state.busy || (chat && (chat.busy || chat.queued)) || (state.queue && state.queue.length)) return enqueue();
  input.value = ""; autosize();
  try { localStorage.removeItem(draftKey(chatId)); localStorage.removeItem(draftKey(null)); } catch (_) {}
  try { for (const k of [":q", ":p"]) localStorage.removeItem(draftKey(null) + k); } catch (_) {}
  draftFor = draftKey(chatId);
  if (quotes.length) { state.quotes = []; renderQuotes(); }
  if (pastes.length) { state.pastes = []; renderPastes(); }
  state.attachments = []; renderAttachments();
  state.repoDirty = false; state.pendingRepo = "";
  const res = await runReply((signal) => fetch(`/api/chats/${chatId}/send`, postJSON({ mode, content, attachments, options }, signal)), { quiet409: true });
  if (res && res.busy) {
    // сервер уже отвечает в этом чате (страница ещё не успела об этом узнать): ставим в очередь вместо ошибки
    input.value = typed; state.quotes = quotes; state.pastes = pastes; state.attachments = keep;
    await enqueue();
    setTimeout(() => { if (state.chatId === chatId && !state.busy) openChat(chatId); }, 400);
    return;
  }
  if (res && res.failed) { input.value = typed; state.quotes = quotes; state.pastes = pastes; renderQuotes(); renderPastes(); autosize(); saveDraft(); state.attachments = keep; renderAttachments(); return; }
  loadChats().then(() => { const c = state.chats.find((x) => x.id === chatId); if (c && state.chatId === chatId) $("#chatTitle").textContent = c.title; renderProjChip(); });
  if (state.projectId) loadProjects();
  loadPlan();
}

function sendQuick(text) {
  if (state.mode !== "text") setMode("text");
  input.value = text;
  autosize();
  send();
}

function renderStarters() {
  if (!state.status || state.status.text_only !== false) return renderStartersWs();
  $("#starters").classList.remove("ws");
  const data = {
    text: ["Составь ответ клиенту, который спрашивает о сроках доставки", "Найди свежие ставки утильсбора и объясни простыми словами", "Напиши скрипт, который считает растаможку по объёму двигателя"],
    image: ["Убери номерной знак и почисти фон", "Поставь машину на фон вечернего города", "Сделай обложку для объявления, машина крупно"],
    video: ["Плавный облёт машины, съёмка с рук", "Камера медленно наезжает на передние фары", "Салон: проводка от руля к центральной консоли"],
  };
  const box = $("#starters");
  box.innerHTML = "";
  for (const k of ["text", "image", "video"]) {
    const col = el("div", "starter-col");
    col.style.setProperty("--c", MODE[k].color);
    const h = el("h2");
    h.innerHTML = icon(MODE[k].icon) + MODE[k].label;
    col.appendChild(h);
    for (const t of data[k]) {
      const b = el("button", "", t);
      b.onclick = () => { setMode(k); input.value = t; autosize(); input.focus(); };
      col.appendChild(b);
    }
    box.appendChild(col);
  }
}

/* стартовый экран рабочей станции: три направления, у каждого — кто ведёт */
function renderStartersWs() {
  const groups = [
    { c: "var(--arch)", ico: "spark", h: "Архитектура", who: "Архитектор", agent: false, items: [
      "Спроектируй бэкенд для SaaS: сервисы, база, очереди, деплой. С компромиссами",
      "Разбери, почему этот подход медленный, и предложи план ускорения",
    ] },
    { c: "var(--agent)", ico: "terminal", h: "Код и сервер", who: "Агент", agent: true, items: [
      "Склонируй репозиторий, найди узкие места и исправь их с тестами",
      "Напиши скрипт бэкапа базы в S3 с ротацией и проверь его",
    ] },
    { c: "var(--text-2)", ico: "layers", h: "Проект", who: "Оба", project: true, items: [
      "Создать проект: своя папка, репозиторий и память на все чаты",
    ] },
  ];
  const box = $("#starters");
  box.innerHTML = "";
  box.classList.add("ws");
  for (const g of groups) {
    const col = el("div", "starter-col");
    col.style.setProperty("--c", g.c);
    const h = el("h2");
    h.innerHTML = icon(g.ico) + esc(g.h) + `<small>${esc(g.who)}</small>`;
    col.appendChild(h);
    for (const t of g.items) {
      const b = el("button", "", t);
      b.onclick = () => {
        if (g.project) return newProject();
        setMode("text");
        if (g.agent && !state.opts.agent) { state.opts.agent = true; saveOpts(); renderOpts(); }
        input.value = t; autosize(); input.focus();
      };
      col.appendChild(b);
    }
    box.appendChild(col);
  }
}

/* ============ файлы чата ============ */
function setFilesCount(n) { const b = $("#filesCount"); b.hidden = !n; b.textContent = n; }
async function refreshFilesCount() {
  if (!state.chatId) return setFilesCount(0);
  try {
    const files = await api(`/api/chats/${state.chatId}/files`);
    setFilesCount(files.length);
    if ($("#files").classList.contains("open") && $("#filesBack").hidden) renderFileList(files);
  } catch (_) {}
}
function openFiles() { if (!$("#doc").hidden) closeDoc(); $("#files").classList.add("open"); loadFiles(); }
function closeFiles() { $("#files").classList.remove("open"); }
/* ============ задачи: список, который студия выполняет по очереди сама ============ */
const TASK_ST = { pending: ["ждёт", "t-wait"], running: ["в работе", "t-run"], done: ["готово", "t-done"], error: ["ошибка", "t-err"],
  blocked: ["нужен ты", "t-block"], stopped: ["остановлена", "t-stop"] };
let tasksTimer = 0, tasksData = null;
function fmtDur(s) { s = Math.max(0, Math.round(s)); return s < 60 ? `${s} с` : s < 3600 ? `${Math.round(s / 60)} мин` : `${(s / 3600).toFixed(1)} ч`; }
function setTasksBadge(c) {
  const b = $("#tasksCount"); if (!b || !c) return;
  const n = (c.pending || 0) + (c.running || 0);
  const attention = (c.blocked || 0) + (c.error || 0);
  b.hidden = !n && !attention;
  b.textContent = n ? String(n) : "!";
  b.classList.toggle("warn", !n && !!attention);
}
async function refreshTasksBadge() { try { const r = await api("/api/tasks"); tasksData = r; setTasksBadge(r.counts); } catch (_) {} }
setInterval(() => { if (state.me && !document.hidden) refreshTasksBadge(); }, 20000);

function openTasks() {
  openSheet([{ id: "tasks", label: "Задачи", render: renderTasks }], "tasks");
}
async function renderTasks(body) {
  clearTimeout(tasksTimer);
  body.innerHTML = "";
  body.classList.add("tasks-sheet");
  const intro = el("p", "muted", "Накидай задачи — студия выполнит их по очереди сама, даже когда вкладка закрыта. Каждая задача идёт в своём чате в режиме агента, в конце — отчёт. Несколько задач за раз: раздели их пустой строкой.");
  const form = el("div", "task-form");
  const ta = el("textarea", "field"); ta.rows = 4; ta.placeholder = "Например: добавь в бота команду /stats с числом заявок за сегодня\n\nПотом: напиши тесты к авторизации";
  const row = el("div", "task-form-row");
  // куда: в чат, где ты сейчас, в другой чат или каждую задачу — в новый чат
  const whereSel = el("select", "field");
  const cur = state.chatId && (state.chats || []).find((c) => c.id === state.chatId);
  if (cur) whereSel.append(new Option("В этот чат: " + (cur.title || "без названия").slice(0, 60), "chat:" + cur.id));
  whereSel.append(new Option("Каждую задачу — в новый чат", "new"));
  const others = (state.chats || []).filter((c) => !cur || c.id !== cur.id).slice(0, 40);
  if (others.length) {
    const g = document.createElement("optgroup"); g.label = "В другой чат";
    for (const c of others) g.append(new Option((c.title || "без названия").slice(0, 60), "chat:" + c.id));
    whereSel.append(g);
  }
  const projSel = el("select", "field");
  projSel.append(new Option("Без проекта", ""));
  for (const p of state.projects || []) projSel.append(new Option("Проект: " + p.name, p.id));
  projSel.value = state.projectId || "";
  const syncWhere = () => { projSel.hidden = whereSel.value !== "new"; };
  whereSel.onchange = syncWhere; syncWhere();
  const auto = el("label", "task-auto");
  const cb = el("input"); cb.type = "checkbox"; cb.checked = true;
  auto.append(cb, el("span", "", "Без подтверждений: создавать файлы и запускать команды в рабочей папке задачи без вопросов (иначе задача остановится и будет ждать тебя)"));
  const add = el("button", "btn btn-accent", "Добавить в очередь");
  add.onclick = async () => {
    if (!ta.value.trim()) return ta.focus();
    add.disabled = true;
    const toChat = whereSel.value.startsWith("chat:") ? Number(whereSel.value.slice(5)) : null;
    try {
      tasksData = await api("/api/tasks", { json: { text: ta.value, project_id: !toChat && projSel.value ? Number(projSel.value) : null, chat_id: toChat, auto_approve: cb.checked } });
      ta.value = ""; draw();
      toast(toChat ? "Задачи в очереди: выполнятся в выбранном чате по порядку" : "Задачи в очереди: студия возьмёт их по порядку");
    }
    catch (e) { toast(e.message, true); }
    add.disabled = false;
  };
  ta.onkeydown = (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) add.click(); };
  row.append(whereSel, projSel, add);
  form.append(ta, auto, row);
  const head = el("div", "task-head");
  const list = el("div", "task-list");
  body.append(intro, form, head, list);

  const act = async (path, opt) => { try { tasksData = await api(path, opt); draw(); } catch (e) { toast(e.message, true); } };
  function draw() {
    const d = tasksData || { tasks: [], counts: {}, paused: false };
    setTasksBadge(d.counts);
    head.innerHTML = "";
    const c = d.counts || {};
    head.append(el("span", "task-sum", `В очереди: ${c.pending || 0} · в работе: ${c.running || 0} · готово: ${c.done || 0}` + ((c.blocked || 0) + (c.error || 0) ? ` · нужно внимание: ${(c.blocked || 0) + (c.error || 0)}` : "")));
    const pause = el("button", "btn btn-sm", d.paused ? "▶ Продолжить" : "⏸ Пауза");
    pause.title = d.paused ? "Студия снова начнёт брать задачи" : "Текущая задача доработает, новые не начнутся";
    pause.onclick = () => act("/api/tasks/pause", { json: { paused: !d.paused } });
    const clr = el("button", "btn btn-sm btn-ghost", "Убрать готовые");
    clr.onclick = () => act("/api/tasks/clear", { method: "POST" });
    head.append(pause, clr);
    list.innerHTML = "";
    if (!d.tasks.length) list.append(el("div", "muted task-empty", "Задач пока нет."));
    const pendIds = d.tasks.filter((t) => t.status === "pending").map((t) => t.id);
    for (const t of d.tasks) {
      const [label, cls] = TASK_ST[t.status] || [t.status, ""];
      const card = el("div", "task-card " + cls);
      const top = el("div", "task-top");
      const tc = t.target_chat && (state.chats || []).find((c) => c.id === t.target_chat);
      const proj = t.target_chat ? "в чат: " + ((tc && tc.title) || "#" + t.target_chat) : t.project_id ? ((state.projects || []).find((p) => p.id === t.project_id) || {}).name : "";
      const when = t.status === "running" ? fmtDur(Date.now() / 1000 - t.started) : t.finished ? new Date(t.finished * 1000).toLocaleString("ru", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) + (t.started ? ` · ${fmtDur(t.finished - t.started)}` : "") : "";
      top.innerHTML = `<span class="task-st">${label}</span><span class="task-title">${esc(t.title)}</span><span class="task-meta">${esc([proj, t.auto_approve ? "" : "с подтверждениями", when].filter(Boolean).join(" · "))}</span>`;
      card.append(top);
      if (t.text.trim().split("\n").length > 1 || t.text.length > 120) card.append(el("div", "task-text", t.text));
      if (t.error) card.append(el("div", "task-err", t.error));
      if (t.report) {
        const rep = el("details", "task-report");
        rep.open = t.status !== "done" || d.tasks.filter((x) => x.report).indexOf(t) < 3;
        rep.append(el("summary", "", "Отчёт"));
        const md = el("div", "md"); renderMarkdown(md, t.report);
        rep.append(md);
        if (t.files && t.files.length) rep.append(el("div", "task-files", "Файлы: " + t.files.join(", ")));
        card.append(rep);
      }
      const acts = el("div", "task-acts");
      const btn = (txt, fn, c2 = "btn btn-sm btn-ghost") => { const b = el("button", c2, txt); b.onclick = fn; acts.append(b); };
      if (t.chat_id) btn("Открыть чат", () => { closeSheet(); openChat(t.chat_id); });
      if (t.status === "pending") {
        const i = pendIds.indexOf(t.id);
        if (i > 0) btn("↑", () => act(`/api/tasks/${t.id}`, { method: "PATCH", json: { move: "up" } }));
        if (i < pendIds.length - 1) btn("↓", () => act(`/api/tasks/${t.id}`, { method: "PATCH", json: { move: "down" } }));
        btn("Изменить", async () => { const v = await dialog({ text: "Текст задачи", input: t.text, ok: "Сохранить" }); if (v) act(`/api/tasks/${t.id}`, { method: "PATCH", json: { text: v } }); });
      }
      if (t.status === "running") btn("Остановить", () => act(`/api/tasks/${t.id}/stop`, { method: "POST" }), "btn btn-sm btn-danger");
      if (["error", "blocked", "stopped", "done"].includes(t.status)) btn("Повторить", () => act(`/api/tasks/${t.id}/retry`, { method: "POST" }));
      if (t.status !== "running") btn("Удалить", () => act(`/api/tasks/${t.id}`, { method: "DELETE" }));
      card.append(acts);
      list.append(card);
    }
  }
  const poll = async () => {
    if (!body.isConnected) return;
    try { tasksData = await api("/api/tasks"); } catch (_) {}
    if (!body.isConnected) return;
    const focusIn = body.contains(document.activeElement) && document.activeElement !== document.body;
    if (!focusIn) draw(); else setTasksBadge((tasksData || {}).counts);
    tasksTimer = setTimeout(poll, (tasksData && tasksData.counts && tasksData.counts.running) ? 4000 : 12000);
  };
  if (!tasksData) { try { tasksData = await api("/api/tasks"); } catch (e) { list.append(el("div", "muted", e.message)); } }
  draw();
  tasksTimer = setTimeout(poll, 4000);
}
$("#tasksBtn").onclick = openTasks;

$("#filesBtn").onclick = () => ($("#files").classList.contains("open") ? closeFiles() : openFiles());
$("#filesClose").onclick = closeFiles;
$("#filesBack").onclick = loadFiles;
/* сортировка файлов: общая для панели «Файлы» и редактора, запоминается в браузере */
const FILE_SORTS = [["new", "Сначала новые"], ["old", "Сначала старые"], ["name", "По имени"], ["big", "Сначала большие"]];
const FileSort = {
  get() { let v; try { v = localStorage.getItem("ap_files_sort"); } catch (_) {} return FILE_SORTS.some(([k]) => k === v) ? v : "new"; },
  set(v) { try { localStorage.setItem("ap_files_sort", v); } catch (_) {} this.v = v; window.dispatchEvent(new CustomEvent("filesort", { detail: v })); },
  cmp(v) {
    const name = (a, b) => a.path.localeCompare(b.path, "ru", { numeric: true });
    return { new: (a, b) => b.mtime - a.mtime || name(a, b), old: (a, b) => a.mtime - b.mtime || name(a, b), name, big: (a, b) => b.size - a.size || name(a, b) }[v || this.get()];
  },
  select(cls) {
    const s = el("select", cls || "field files-sort");
    s.title = "Порядок файлов"; s.setAttribute("aria-label", "Порядок файлов");
    for (const [k, t] of FILE_SORTS) s.append(new Option(t, k));
    s.value = this.get();
    s.onchange = () => this.set(s.value);
    return s;
  },
};
function fmtWhen(ts) {
  const d = new Date(ts * 1000), n = new Date(), hm = d.toLocaleTimeString("ru", { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === n.toDateString()) return hm;
  const y = new Date(n); y.setDate(n.getDate() - 1);
  if (d.toDateString() === y.toDateString()) return "вчера " + hm;
  return d.toLocaleDateString("ru", d.getFullYear() === n.getFullYear() ? { day: "numeric", month: "short" } : { day: "2-digit", month: "2-digit", year: "2-digit" });
}
let lastFiles = [];
window.addEventListener("filesort", () => { if ($("#filesBack").hidden && $("#files").classList.contains("open")) renderFileList(lastFiles); });
let filesView = 0;  // что показывает панель сейчас: список, пришедший позже открытия файла, не должен его затирать
async function loadFiles() {
  const view = ++filesView;
  $("#filesBack").hidden = true;
  $("#fileDownload").hidden = true;
  $("#filesTitle").textContent = "Файлы чата";
  if (!state.chatId) return renderFileList([]);
  try { const list = await api(`/api/chats/${state.chatId}/files`); if (view === filesView) renderFileList(list); } catch (e) { toast(e.message, true); }
}
function rawUrl(path, download) { return `/api/chats/${state.chatId}/files/raw?path=${encodeURIComponent(path)}${download ? "&download=1" : ""}`; }
function allowRow() {
  const c = state.chats.find((x) => x.id === state.chatId);
  if (!c) return null;
  const inProj = !!c.project_id;
  const on = inProj ? !!(state.projects.find((p) => p.id === c.project_id) || {}).always_allow : !!c.always_allow;
  const row = el("div", "list-row allow-row");
  const g = el("div", "grow");
  g.append(el("div", "", inProj ? "Всегда разрешать в проекте" : "Всегда разрешать в этом чате"), el("div", "sub", "Файлы и команды без вопросов, только в этой папке. Отправка на GitHub спрашивает всегда."));
  row.append(g, switchBtn(on, async (v) => {
    await api(`/api/chats/${c.id}/allow`, { method: "PUT", json: { always_allow: v } });
    if (inProj) loadProjects(); else c.always_allow = v ? 1 : 0;
  }));
  return row;
}
function renderFileList(files) {
  const body = $("#filesBody");
  body.className = "files-body";
  body.innerHTML = "";
  const ar = allowRow();
  if (ar) body.appendChild(ar);
  setFilesCount(files.length);
  if (!files.length) {
    body.appendChild(el("div", "files-empty", "Здесь появятся файлы, которые ты приложишь в текстовом режиме, и всё, что создаст агент: скрипты, документы, репозитории."));
    return;
  }
  lastFiles = files;
  if (files.length > 1) body.appendChild(FileSort.select());
  for (const f of [...files].sort(FileSort.cmp())) {
    const row = el("div", "file-row");
    row.innerHTML = icon(/\.(png|jpe?g|webp|gif)$/i.test(f.path) ? "image" : "file");
    const n = el("span", "n");
    n.textContent = "‎" + f.path;
    n.title = f.path;
    const when = el("span", "s w", fmtWhen(f.mtime));
    when.title = "Изменён " + new Date(f.mtime * 1000).toLocaleString("ru");
    row.append(n, when, el("span", "s", fmtSize(f.size)));
    const dl = el("a", "icon-btn");
    dl.href = rawUrl(f.path, true); dl.title = "Скачать"; dl.innerHTML = icon("download");
    dl.onclick = (e) => e.stopPropagation();
    row.appendChild(dl);
    row.appendChild(iconBtn("trash", "Удалить", async (e) => {
      e.stopPropagation();
      if (!(await dialog({ text: `Удалить ${f.path}?`, ok: "Удалить", danger: true }))) return;
      await api(`/api/chats/${state.chatId}/files?path=${encodeURIComponent(f.path)}`, { method: "DELETE" }).catch((er) => toast(er.message, true));
      loadFiles();
    }));
    row.onclick = () => previewFile(f.path);
    body.appendChild(row);
  }
}
async function previewFile(path) {
  filesView++;
  if (/\.(?:md|markdown|txt)$/i.test(path)) {
    try {
      const r = await fetch(rawUrl(path), { credentials: "same-origin" });
      const text = r.ok ? await r.text() : "";
      if (text && text.length < 300000) return openDoc(text, {}, { title: path.split("/").pop(), path });
    } catch (_) {}
  }
  const body = $("#filesBody");
  $("#filesBack").hidden = false;
  $("#filesTitle").textContent = path;
  const dl = $("#fileDownload");
  dl.hidden = false; dl.href = rawUrl(path, true);
  body.className = "files-body preview";
  body.innerHTML = "";
  const ext = (path.split(".").pop() || "").toLowerCase();
  if (["png", "jpg", "jpeg", "webp", "gif"].includes(ext)) { const img = el("img"); img.src = rawUrl(path); body.appendChild(img); return; }
  if (["mp4", "webm", "mov"].includes(ext)) { const v = el("video"); v.src = rawUrl(path); v.controls = true; body.appendChild(v); return; }
  if (["html", "htm", "svg"].includes(ext)) { const f = el("iframe"); f.src = rawUrl(path); f.setAttribute("sandbox", "allow-scripts allow-forms"); body.appendChild(f); return; }
  if (["pdf", "docx", "xlsx", "xlsm", "pptx", "zip"].includes(ext)) { body.appendChild(el("div", "files-empty", "Этот тип файла здесь не показывается. Скачай его кнопкой сверху или попроси агента прочитать.")); return; }
  try {
    const r = await fetch(rawUrl(path), { credentials: "same-origin" });
    if (!r.ok) throw new Error("Не удалось открыть файл");
    const text = await r.text();
    const pre = el("pre"), code = el("code");
    code.textContent = text.length > 400000 ? text.slice(0, 400000) + "\n…" : text;
    if (hljs.getLanguage(ext)) { code.className = "language-" + ext; try { hljs.highlightElement(code); } catch (_) {} }
    pre.appendChild(code);
    body.appendChild(pre);
  } catch (e) { body.appendChild(el("div", "files-empty", e.message)); }
}

/* ============ боковая панель на телефоне ============ */
function closeSidebar() { $("#sidebar").classList.remove("open"); $("#scrim").classList.remove("open"); }
$("#menuBtn").onclick = () => { $("#sidebar").classList.add("open"); $("#scrim").classList.add("open"); };
$("#scrim").onclick = $("#sideClose").onclick = closeSidebar;
/* закрепить список чатов рядом с открытым документом: стоит на месте, а не выезжает поверх. Выбор помнит этот браузер */
function pinChats(on) {
  document.body.classList.toggle("chats-pinned", on);
  const b = $("#sidePin");
  b.setAttribute("aria-pressed", on);
  b.title = on ? "Открепить список чатов" : "Закрепить список чатов";
  b.setAttribute("aria-label", b.title);
}
$("#sidePin").onclick = () => {
  const on = !document.body.classList.contains("chats-pinned");
  pinChats(on); closeSidebar();
  try { on ? localStorage.setItem("ap_chats_pin", "1") : localStorage.removeItem("ap_chats_pin"); } catch (_) {}
};
{ let on = false; try { on = localStorage.getItem("ap_chats_pin") === "1"; } catch (_) {} pinChats(on); }
document.addEventListener("keydown", (e) => {  // Esc сначала закрывает список, а не останавливает ответ
  if (e.key === "Escape" && $("#sidebar").classList.contains("open") && $("#modal").hidden && $("#dialog").hidden) { e.stopImmediatePropagation(); closeSidebar(); }
}, true);

/* ============ ширина панелей документа и файлов ============ */
$$(".pane-resize").forEach((h) => {
  const id = h.dataset.pane, panel = $("#" + id), root = document.documentElement.style, key = `ap_${id}_w`, min = id === "doc" ? 340 : 300;
  const limit = () => {
    const B = document.body.classList, work = B.contains("work-open") && innerWidth > 860 ? $("#work").getBoundingClientRect().width : 0;
    if (id === "doc") return innerWidth - work - (B.contains("chats-pinned") && innerWidth >= (work ? 1760 : 1040) ? 672 : 400);
    return work ? innerWidth - work - (innerWidth >= 1760 ? 700 : 0) : innerWidth > 1100 ? innerWidth - 700 : innerWidth - 60;
  };
  const set = (w) => { const v = Math.round(Math.max(min, Math.min(limit(), w))); root.setProperty(`--${id}-w`, v + "px"); return v; };
  const save = (v) => { try { if (v) localStorage.setItem(key, v); else localStorage.removeItem(key); } catch (_) {} };
  let saved = 0; try { saved = Number(localStorage.getItem(key)) || 0; } catch (_) {}
  if (saved) root.setProperty(`--${id}-w`, saved + "px");  // если окно уже сохранённой ширины, лишнее срежет CSS
  h.title = "Потяни, чтобы изменить ширину. Двойной клик — как было";
  h.tabIndex = 0; h.setAttribute("role", "separator"); h.setAttribute("aria-orientation", "vertical"); h.setAttribute("aria-label", "Ширина панели");
  h.addEventListener("pointerdown", (e) => {
    if (e.button) return;
    e.preventDefault();
    const x0 = e.clientX, w0 = panel.getBoundingClientRect().width; let w = 0;
    h.setPointerCapture(e.pointerId);
    document.body.classList.add("pane-resizing");
    const move = (ev) => { if (w || Math.abs(ev.clientX - x0) > 2) w = set(w0 + x0 - ev.clientX); };
    const up = () => { h.removeEventListener("pointermove", move); document.body.classList.remove("pane-resizing"); if (w) save(w); };
    h.addEventListener("pointermove", move);
    h.addEventListener("lostpointercapture", up, { once: true });
  });
  h.addEventListener("dblclick", () => { root.removeProperty(`--${id}-w`); save(0); });
  h.addEventListener("keydown", (e) => { const d = { ArrowLeft: 32, ArrowRight: -32 }[e.key]; if (d) { e.preventDefault(); save(set(panel.getBoundingClientRect().width + d)); } });
});

/* ============ лайтбокс и клавиши ============ */
function openLightbox(url) { const lb = $("#lightbox"); $("img", lb).src = url; lb.hidden = false; }
$("#lightbox").onclick = () => ($("#lightbox").hidden = true);
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if (!$("#lightbox").hidden) $("#lightbox").hidden = true;
  else if (!$("#dialog").hidden) $("#dialogCancel").click();
  else if (!$("#modal").hidden) closeSheet();
  else if (state.busy) stopReply();
});

/* ============ окна настроек ============ */
function closeSheet() { $("#modal").hidden = true; $("#sheetBody").innerHTML = ""; }
$("#modalClose").onclick = closeSheet;
$("#modal").onclick = (e) => { if (e.target.id === "modal") closeSheet(); };
function openSheet(tabs, first) {
  const bar = $("#sheetTabs"), body = $("#sheetBody");
  bar.innerHTML = "";
  const show = (t) => {
    $$(".tab", bar).forEach((b) => { const on = b.dataset.id === t.id; b.setAttribute("aria-selected", on); if (on) b.scrollIntoView({ block: "nearest", inline: "center", behavior: "smooth" }); });
    setTimeout(() => edgeFade(bar), 50);
    body.innerHTML = "";
    t.render(body);
  };
  for (const t of tabs) {
    const b = el("button", "tab", t.label);
    b.dataset.id = t.id;
    b.onclick = () => show(t);
    bar.appendChild(b);
  }
  $("#modal").hidden = false;
  show(tabs.find((t) => t.id === first) || tabs[0]);
}
function field(labelText, node, help) {
  const l = el("label");
  l.append(document.createTextNode(labelText), node);
  const frag = document.createDocumentFragment();
  frag.appendChild(l);
  if (help) { const p = el("p", "help"); p.innerHTML = help; frag.appendChild(p); }
  return frag;
}
function switchBtn(on, onChange) {
  const b = el("button", "switch");
  b.type = "button";
  b.setAttribute("role", "switch");
  b.setAttribute("aria-checked", !!on);
  b.onclick = async () => {
    const v = b.getAttribute("aria-checked") !== "true";
    b.setAttribute("aria-checked", v);
    try { await onChange(v); } catch (e) { b.setAttribute("aria-checked", !v); toast(e.message, true); }
  };
  return b;
}

$("#settingsBtn").onclick = () => openSheet([
  { id: "instr", label: "Мои инструкции", render: renderInstructions },
  { id: "notify", label: "Уведомления", render: renderNotify },
  { id: "auto", label: "Автоответ", render: renderAutoAnswer },
  { id: "github", label: "GitHub", render: renderGithub },
  { id: "sec", label: "Вход и защита", render: renderSecurity },
  { id: "voice", label: "Голос", render: (b) => Voice.renderSettings(b) },
  { id: "mychats", label: "Мои чаты", render: renderMyChats },
  { id: "api", label: "API", render: renderApi },
]);
/* автоответ на вопрос модели: чтобы работа не стояла всю ночь из-за одного вопроса */
function renderAutoAnswer(body) {
  body.innerHTML = "";
  const f = el("div", "form"), g = el("div", "");
  body.appendChild(f);
  f.appendChild(el("p", "help", "Модель задала вопрос и ждёт. Если ты не ответил за это время, студия сама выберет рекомендованный вариант (он в карточке первый), и работа пойдёт дальше. Удобно, когда даёшь задачу на ночь."));
  g.append(el("div", "", "Отвечать за меня"), el("div", "sub", "Под вопросом виден таймер и кнопка «Не отвечать за меня»"));
  const cur = Number(state.me.auto_answer || 0), list = [0, 2, 5, 10, 15, 30, 60];
  if (!list.includes(cur)) list.push(cur);
  f.append(g, dropdown({
    value: String(cur), cls: "field dd-field", title: "Через сколько отвечать за меня",
    options: list.sort((a, b) => a - b).map((v) => [String(v), v ? `Через ${v} мин` : "Никогда"]),
    onChange: async (v) => {
      try { state.me = await api("/api/me", { method: "PUT", json: { auto_answer: Number(v) } }); toast(Number(v) ? `Отвечу за тебя через ${v} мин` : "Автоответ выключен"); }
      catch (e) { toast(e.message, true); }
    },
  }));
  f.append(el("p", "help", "Действует на новые вопросы. Опасные команды по-прежнему ждут твоего разрешения: автоответ их не подтверждает. В задачах из списка «Задачи» студия отвечает сразу: там тебя нет на связи."));
}
function renderNotify(body) {
  body.innerHTML = "";
  const f = el("div", "form");
  body.appendChild(f);
  const p = el("p", "help"); p.style.margin = "0";
  p.textContent = "Уведомление приходит, когда ты на другой вкладке или в другой программе: готов ответ, готово фото или видео, модель ждёт твоего разрешения, случилась ошибка. Пока смотришь на чат, уведомлений нет.";
  f.appendChild(p);
  if (!canNotify) { f.appendChild(el("p", "help bad-text", "Этот браузер не умеет показывать уведомления, либо сайт открыт не по https.")); return; }
  const perm = Notification.permission;
  if (perm === "denied") {
    const h = el("p", "help");
    h.innerHTML = "<b>Браузер запретил уведомления для этого сайта.</b> Разреши так: нажми на значок слева от адреса сайта (замок или настройки) → «Уведомления» → «Разрешить», затем обнови страницу.";
    f.appendChild(h);
    return;
  }
  if (perm === "default") {
    const b = el("button", "btn btn-accent", "Разрешить уведомления");
    b.onclick = async () => {
      localStorage.setItem("ap_notify_asked", "1");
      const r = await Notification.requestPermission();
      if (r === "granted") { localStorage.setItem("ap_notify", "1"); showNotice("Уведомления включены", "Так будет выглядеть сообщение о готовом ответе", null, "test", true); }
      renderNotify(body);
    };
    f.append(b, el("p", "help", "Браузер спросит разрешение, нажми «Разрешить»."));
    return;
  }
  const row = (title, sub, on, set) => {
    const r = el("div", "list-row");
    const g = el("div", "grow"); g.append(el("div", "", title), el("div", "sub", sub));
    r.append(g, switchBtn(on, set));
    return r;
  };
  f.append(
    row("Уведомления в этом браузере", "Можно выключить, не отзывая разрешение", localStorage.getItem("ap_notify") !== "0", (v) => localStorage.setItem("ap_notify", v ? "1" : "0")),
    row("Показывать начало ответа", "Если выключить, будет только название чата: удобно, когда экран видят другие", localStorage.getItem("ap_notify_text") !== "0", (v) => localStorage.setItem("ap_notify_text", v ? "1" : "0")),
  );
  const t = el("button", "btn", "Прислать пробное уведомление");
  t.onclick = () => { showNotice("Проверка уведомлений", "Ответ готов. Нажми, чтобы открыть чат", state.chatId, "test", true); };
  f.appendChild(t);
  f.appendChild(el("p", "help", "Настройка действует в этом браузере. На телефоне уведомления работают в Chrome на Android; на iPhone только если добавить сайт на экран «Домой»."));
}

async function renderApi(body) {
  body.innerHTML = "";
  const f = el("div", "form");
  body.appendChild(f);
  const base = location.origin + "/v1";
  const p = el("p", "help"); p.style.margin = "0";
  p.textContent = "Подключай модель к своим программам: Cursor, Continue в VS Code, n8n, Telegram-ботам, скриптам. Адрес совместим с OpenAI. Запросы идут в общую очередь от твоего имени, лимит 30 в минуту и 2 одновременно на ключ.";
  f.appendChild(p);
  const kv = el("dl", "kv");
  const copyDd = (v) => { const d = el("dd"); const b = el("button", "secret", v); b.type = "button"; b.title = "Скопировать"; b.onclick = () => copyText(v); d.appendChild(b); return d; };
  kv.append(el("dt", "", "Адрес (Base URL)"), copyDd(base), el("dt", "", "Модель"), copyDd(state.me.llm_model || "qwen"));
  f.appendChild(kv);
  f.appendChild(el("h3", "form-h", "Мои ключи"));
  const list = el("div");
  f.appendChild(list);
  const fresh = el("div");
  const add = el("div", "row");
  const name = el("input", "field"); name.placeholder = "Название, например «n8n» или «Cursor»"; name.maxLength = 60;
  name.setAttribute("autocomplete", "off"); name.setAttribute("data-1p-ignore", ""); name.setAttribute("data-lpignore", "true");
  const create = el("button", "btn btn-accent", "Создать ключ");
  add.append(name, create);
  f.append(fresh, add);
  const fmt = (n) => n >= 1e6 ? (n / 1e6).toFixed(1) + " млн" : n >= 1e3 ? Math.round(n / 1e3) + " тыс" : String(n);
  const load = async () => {
    let keys = [];
    try { keys = await api("/api/keys"); } catch (e) { return toast(e.message, true); }
    list.innerHTML = "";
    if (!keys.length) { list.appendChild(el("p", "help", "Ключей пока нет.")); return; }
    for (const k of keys) {
      const row = el("div", "list-row wrap");
      const g = el("div", "grow");
      g.append(el("div", "", `${k.name} ${k.revoked ? "(отозван)" : ""}`),
        el("div", "sub", `${k.prefix}…  ·  запросов ${k.requests}, токенов ${fmt(k.tokens_in + k.tokens_out)}${k.last_used ? ", последний " + new Date(k.last_used * 1000).toLocaleString("ru") : ", ещё не использовался"}`));
      row.appendChild(g);
      if (!k.revoked) {
        const del = el("button", "btn btn-sm btn-danger", "Отозвать");
        del.onclick = async () => {
          if (!(await dialog({ text: `Отозвать ключ «${k.name}»? Программы с этим ключом перестанут работать.`, ok: "Отозвать", danger: true }))) return;
          try { await api(`/api/keys/${k.id}`, { method: "DELETE" }); load(); } catch (e) { toast(e.message, true); }
        };
        row.appendChild(del);
      } else row.classList.add("muted-row");
      list.appendChild(row);
    }
  };
  create.onclick = async () => {
    create.disabled = true;
    try {
      const r = await api("/api/keys", { json: { name: name.value } });
      name.value = "";
      fresh.innerHTML = "";
      const box = el("div", "form key-new");
      const k = el("button", "secret", r.key); k.type = "button"; k.title = "Скопировать"; k.onclick = () => copyText(r.key);
      const h = el("p", "help"); h.innerHTML = "<b>Скопируй ключ сейчас.</b> Он показывается один раз, на сервере хранится только его отпечаток. Потерял — отзови и создай новый.";
      box.append(k, h);
      fresh.appendChild(box);
      load();
    } catch (e) { toast(e.message, true); }
    create.disabled = false;
  };
  f.appendChild(el("h3", "form-h", "Как подключить"));
  const ex = el("div", "help api-how");
  const model = state.me.llm_model || "qwen";
  const code = (t) => `<pre class="api-code"><code>${esc(t)}</code></pre>`;
  ex.innerHTML =
    "<b>Cursor:</b> Settings → Models → OpenAI API Key: вставь ключ, включи Override OpenAI Base URL и впиши адрес выше, добавь модель <code>" + esc(model) + "</code>.<br>" +
    "<b>Continue (VS Code):</b> в config добавь модель с provider <code>openai</code>, apiBase — адрес выше, apiKey — ключ.<br>" +
    "<b>n8n:</b> узел OpenAI Chat Model → Credentials → Base URL — адрес выше, API Key — ключ.<br><br>Проверка из терминала:" +
    code(`curl ${base}/chat/completions \\\n  -H "Authorization: Bearer ВАШ_КЛЮЧ" \\\n  -H "Content-Type: application/json" \\\n  -d '{"model":"${model}","messages":[{"role":"user","content":"Привет"}]}'`) +
    "Python:" +
    code(`from openai import OpenAI\n\nclient = OpenAI(base_url="${base}", api_key="ВАШ_КЛЮЧ")\nr = client.chat.completions.create(model="${model}", messages=[{"role": "user", "content": "Привет"}])\nprint(r.choices[0].message.content)`) +
    "Размышления по умолчанию выключены, чтобы ответ шёл сразу. Включить: добавь в запрос <code>\"chat_template_kwargs\": {\"enable_thinking\": true}</code>. Интернет, файлы и агент через API недоступны: это чистая модель.";
  f.appendChild(ex);
  load();
}
function renderSecurity(body) {
  body.innerHTML = "";
  const f = el("div", "form");
  f.appendChild(el("h3", "form-h", "Двухфакторная защита"));
  if (state.me.totp) {
    const st = el("p", "help"); st.innerHTML = '<span class="badge ok">включена</span> При входе, кроме пароля, нужен код из приложения.';
    f.appendChild(st);
    const off = el("button", "btn btn-danger", "Отключить");
    off.onclick = async () => {
      const password = await dialog({ text: "Чтобы отключить защиту, введи пароль от аккаунта", ok: "Дальше", input: "", inputType: "password" });
      if (!password) return;
      const code = await dialog({ text: "Теперь код из приложения", ok: "Отключить", danger: true, input: "", inputMode: "numeric" });
      if (!code) return;
      try { state.me = await api("/api/me/totp/disable", { json: { password, code } }); toast("Защита отключена"); renderSecurity(body); } catch (e) { toast(e.message, true); }
    };
    const row = el("div", "row"); row.appendChild(off); f.appendChild(row);
  } else {
    const p = el("p", "help");
    p.textContent = "Кроме пароля при входе понадобится 6-значный код из приложения на телефоне: Google Authenticator, Microsoft Authenticator, Яндекс Ключ, 2FAS или любое другое с поддержкой TOTP.";
    f.appendChild(p);
    const start = el("button", "btn btn-accent", "Включить");
    const row = el("div", "row"); row.appendChild(start); f.appendChild(row);
    start.onclick = async () => {
      let r;
      try { r = await api("/api/me/totp/setup", { method: "POST" }); } catch (e) { return toast(e.message, true); }
      row.remove(); p.remove();
      const box = el("div", "totp");
      const qr = el("div", "qr");
      try { const q = qrcode(0, "M"); q.addData(r.uri); q.make(); qr.innerHTML = q.createSvgTag({ cellSize: 4, margin: 2, scalable: true }); } catch (_) { qr.textContent = "QR не построился, введи ключ вручную"; }
      const side = el("div", "totp-side");
      const ol = el("ol", "steps");
      ol.innerHTML = "<li>Открой приложение-аутентификатор и нажми «Добавить» или «+».</li><li>Отсканируй QR-код. Не получается — введи ключ вручную.</li><li>Введи 6 цифр, которые покажет приложение.</li>";
      const key = el("button", "secret", r.secret.replace(/(.{4})/g, "$1 ").trim());
      key.type = "button"; key.title = "Скопировать ключ";
      key.onclick = () => copyText(r.secret);
      const code = el("input", "field"); code.inputMode = "numeric"; code.maxLength = 6; code.placeholder = "Код из приложения"; code.autocomplete = "one-time-code";
      const ok = el("button", "btn btn-accent", "Подтвердить и включить");
      ok.onclick = async () => {
        try { state.me = await api("/api/me/totp/enable", { json: { code: code.value } }); toast("Двухфакторная защита включена"); renderSecurity(body); } catch (e) { toast(e.message, true); code.select(); }
      };
      code.onkeydown = (e) => { if (e.key === "Enter") ok.click(); };
      side.append(ol, key, code, ok);
      box.append(qr, side);
      f.insertBefore(box, f.children[1]);
      code.focus();
    };
  }
  const lost = el("p", "help"); lost.textContent = "Потерял телефон — администратор снимет защиту в Админке → Пользователи, после этого её можно настроить заново.";
  f.appendChild(lost);

  f.appendChild(el("h3", "form-h", "Пароль"));
  const o = el("input", "field"); o.type = "password"; o.autocomplete = "current-password";
  const n = el("input", "field"); n.type = "password"; n.autocomplete = "new-password";
  f.appendChild(field("Текущий пароль", o));
  f.appendChild(field("Новый пароль", n, "От 6 символов. На других устройствах после смены придётся войти заново."));
  const save = el("button", "btn btn-accent", "Сменить пароль");
  save.onclick = async () => {
    try { await api("/api/me/password", { json: { old: o.value, new: n.value } }); o.value = n.value = ""; toast("Пароль изменён"); } catch (e) { toast(e.message, true); }
  };
  const r2 = el("div", "row"); r2.appendChild(save); f.appendChild(r2);
  const note = el("p", "help"); note.textContent = "Это рабочий сервис компании: главный администратор может просматривать чаты сотрудников.";
  f.appendChild(note);
  body.appendChild(f);
}
function renderInstructions(body) {
  const f = el("div", "form");
  const ta = el("textarea", "field");
  ta.rows = 8;
  ta.value = state.me.instructions || "";
  api("/api/me").then((me) => { state.me = me; if (document.activeElement !== ta) ta.value = me.instructions || ""; }).catch(() => {});
  ta.placeholder = "Например: отвечай коротко. Я менеджер по подбору авто из Европы, клиенты из РФ и Беларуси. Цены указывай в евро.";
  f.appendChild(field("Что модель должна знать о тебе и как отвечать", ta, "Действует во всех твоих текстовых чатах. Модель сама дописывает сюда заметки, когда ты просишь её «запомни…». Лишнее можно стереть здесь же."));
  const save = el("button", "btn btn-accent", "Сохранить");
  save.onclick = async () => { try { state.me = await api("/api/me", { method: "PUT", json: { instructions: ta.value } }); toast("Сохранено"); } catch (e) { toast(e.message, true); } };
  const row = el("div", "row"); row.appendChild(save); f.appendChild(row);
  body.appendChild(f);
}
function renderGithub(body) {
  const f = el("div", "form");
  const inp = el("input", "field");
  inp.type = "password";
  inp.autocomplete = "off";
  inp.placeholder = state.me.github ? `Сейчас: ${state.me.github}` : "github_pat_…";
  f.appendChild(field("Токен доступа GitHub", inp,
    'Подключает твой GitHub. Создай <b>fine-grained token</b>: GitHub → Settings → Developer settings → Fine-grained tokens → Generate new token → Repository access: выбери репозитории → Permissions → Contents: Read and write, Metadata: Read. После сохранения ниже появится список, где ты выбираешь, с какими репозиториями и с какими правами работает модель.'));
  const row = el("div", "row");
  const save = el("button", "btn btn-accent", "Сохранить");
  save.onclick = async () => {
    if (!inp.value.trim()) return inp.focus();
    try { state.me = await api("/api/me", { method: "PUT", json: { github_token: inp.value } }); toast("Токен сохранён"); renderGithub((body.innerHTML = "", body)); } catch (e) { toast(e.message, true); }
  };
  row.appendChild(save);
  if (state.me.github) {
    const del = el("button", "btn btn-danger", "Отключить GitHub");
    del.onclick = async () => { try { state.me = await api("/api/me", { method: "PUT", json: { github_token: "" } }); toast("Токен удалён"); renderGithub((body.innerHTML = "", body)); } catch (e) { toast(e.message, true); } };
    row.appendChild(del);
  }
  f.appendChild(row);
  if (state.me.github) {
    f.appendChild(el("h3", "form-h", "Доступ модели к репозиториям"));
    const note = el("p", "help");
    note.textContent = "Модель работает только с теми репозиториями, которые ты отметишь здесь. По умолчанию доступа нет ни к одному. Отправка изменений всё равно каждый раз спрашивает подтверждение. Чтобы отправка работала, у самого токена на GitHub должно стоять Contents: Read and write для этого репозитория — отсюда это не проверить.";
    const list = el("div");
    list.appendChild(el("p", "help", "Загружаю список…"));
    f.append(note, list);
    api("/api/me/github/repos").then((repos) => {
      list.innerHTML = "";
      if (!repos.length) list.appendChild(el("p", "help", "Токен не видит ни одного репозитория. Проверь, какие репозитории выбраны в настройках токена на GitHub."));
      for (const r of repos) {
        const rw = el("div", "list-row");
        const g = el("div", "grow");
        g.append(el("div", "", r.full_name), el("div", "sub", (r.private ? "приватный" : "публичный") + (r.can_push ? "" : ", у тебя в нём только чтение")));
        const sel = dropdown({
          value: r.access, cls: "field field-sm", title: `Доступ к ${r.full_name}`,
          options: [["none", "Нет доступа"], ["read", "Только чтение"], ["write", "Чтение и запись", { disabled: !r.can_push, hint: r.can_push ? "" : "токен не даёт записи" }]],
        });
        sel.onchange = async () => {
          try { await api("/api/me/github/repos", { method: "PUT", json: { repo: r.full_name, access: sel.value } }); r.access = sel.value; toast("Сохранено"); refreshStatus(); loadGhAllowed(); }
          catch (e) { sel.value = r.access; toast(e.message, true); }
        };
        rw.append(g, sel);
        list.appendChild(rw);
      }
    }).catch((e) => { list.innerHTML = ""; const p = el("p", "help bad-text", e.message); list.appendChild(p); });
  }
  const how = el("p", "help");
  how.textContent = "Как пользоваться: включи «Агент» в текстовом режиме и напиши, например: «склонируй alegawhats-del/betdesk, найди, где считается маржа, и поправь».";
  f.appendChild(how);
  body.appendChild(f);
}

function openAdmin(first) {
  return openSheet([
  { id: "users", label: "Пользователи", render: renderUsers },
  ...(state.me.is_owner ? [{ id: "mem", label: "Память", render: renderMemory }] : []),
  { id: "net", label: "Интернет и агент", render: renderNet },
  ...(state.status && state.status.text_only ? [] : [{ id: "wf", label: "Воркфлоу", render: renderWorkflows }]),
  ...(state.me.is_owner ? [{ id: "backup", label: "Копия настроек", render: renderBackup }, { id: "mcp", label: "Подключения", render: renderMcp }, { id: "upd", label: "Обновления", render: renderUpdates }, { id: "train", label: "Обучение", render: renderTraining }] : []),
  ...(state.me.is_owner ? [{ id: "cloud", label: "Облако", render: renderCloud }] : []),
  { id: "skills", label: "Навыки", render: renderSkills },
  ...(state.me.is_owner ? [{ id: "look", label: "Маска", render: renderLook }] : []),
  ...(state.me.is_owner ? [{ id: "mon", label: "Мониторинг", render: renderMonitor }, { id: "diag", label: "Диагностика", render: renderDiag }] : []),
], first);
}
$("#adminBtn").onclick = () => openAdmin();

/* маска студии: две на выбор, превью живые */
function renderLook(body) {
  body.innerHTML = "";
  body.appendChild(el("p", "muted", "Лицо студии: на главном экране и в шапке над каждым чатом. Обе маски следят за мышью и показывают эмоции. Выбор действует для всех пользователей, у остальных обновится при следующем открытии студии."));
  const grid = el("div", "mask-grid");
  const cards = {};
  for (const [id, title, hint] of [["particles", "Лицо из частиц", "Объёмное, поворачивается за курсором"], ["neon", "Неоновая мордочка", "Та, что была раньше"]]) {
    const c = el("button", "mask-card"); c.type = "button";
    const pv = el("div", "mask-pv " + id);
    c.append(pv, el("b", "", title), el("span", "", hint));
    c.onclick = async () => {
      if (state.me.face === id) return;
      try { await api("/api/admin/settings", { method: "PUT", json: { face_mask: id } }); } catch (e) { return toast(e.message, true); }
      state.me.face = id; mark(); mountFaces(id); toast("Маска: " + title.toLowerCase());
    };
    cards[id] = c;
    grid.appendChild(c);
  }
  const mark = () => { for (const id in cards) cards[id].setAttribute("aria-pressed", state.me.face === id); };
  mark();
  body.appendChild(grid);
  if (!(window.Face3D && Face3D.mount(cards.particles.firstChild, { points: 12000 }))) cards.particles.firstChild.append(el("span", "muted", "В этом браузере нет WebGL: вместо неё покажется неоновая"));
  if (window.Face) Face.mount(cards.neon.firstChild, { size: 130 });
}

async function renderBackup(body) {
  body.innerHTML = "";
  let st;
  try { st = await api("/api/admin/backup"); } catch (e) { return toast(e.message, true); }
  const f = el("div", "form");
  body.appendChild(f);
  const p = el("p", "help"); p.style.margin = "0";
  p.innerHTML = `Сохраняет в приватный репозиторий <code>${esc(st.repo || "—")}</code>, в отдельную ветку <code>${esc(st.branch)}</code>: системный промт, общую память, личные инструкции сотрудников, инструкции и заметки проектов, воркфлоу, подключения и параметры сервера. <b>Пароли, ключи и токены не сохраняются никогда</b>, чаты и файлы тоже: для них есть «Облако».`;
  f.appendChild(p);
  const info = el("div", "list-row");
  const g = el("div", "grow");
  const when = st.last_ok ? new Date(st.last_ok * 1000).toLocaleString("ru") : "ещё ни разу";
  g.append(el("div", "", `Последняя копия: ${when}` + (st.commit ? ` · ${st.commit}` : "")));
  if (st.message) g.appendChild(el("div", "sub " + (st.ok === false ? "bad-text" : ""), st.message));
  info.appendChild(g);
  if (st.repo) {
    const a = el("a", "btn btn-sm btn-ghost", "Открыть на GitHub");
    a.href = `https://github.com/${st.repo}/tree/${st.branch}`; a.target = "_blank"; a.rel = "noopener";
    info.appendChild(a);
  }
  f.appendChild(info);
  const autoRow = el("div", "list-row");
  const ag = el("div", "grow"); ag.append(el("div", "", "Сохранять автоматически раз в сутки"), el("div", "sub", "Новый коммит появляется, только если что-то поменялось"));
  autoRow.append(ag, switchBtn(!!st.auto, async (v) => { try { await api("/api/admin/backup/auto", { method: "PUT", json: { auto: v } }); } catch (e) { toast(e.message, true); } }));
  f.appendChild(autoRow);
  const row = el("div", "row");
  const save = el("button", "btn btn-accent", "Сохранить сейчас");
  save.onclick = async () => {
    save.disabled = true; save.textContent = "Сохраняю…";
    try { const r = await api("/api/admin/backup/save", { method: "POST", timeout: 200000 }); toast(r.message); }
    catch (e) { toast(e.message, true); }
    renderBackup(body);
  };
  const rest = el("button", "btn", "Восстановить из GitHub");
  rest.onclick = async () => {
    rest.disabled = true; rest.textContent = "Смотрю копию…";
    let pv;
    try { pv = await api("/api/admin/backup/preview", { timeout: 200000 }); }
    catch (e) { toast(e.message, true); rest.disabled = false; rest.textContent = "Восстановить из GitHub"; return; }
    const lines = [`Копия от ${pv.saved_at}. Будет заменено:`,
      pv.system_prompt ? "• системный промт" : "", pv.shared_memory ? `• общая память (${pv.shared_memory} символов)` : "",
      pv.users.length ? `• личные инструкции: ${pv.users.join(", ")}` : "", pv.projects.length ? `• проекты (инструкции и заметки): ${pv.projects.join(", ")}` : "",
      pv.workflows.length ? `• воркфлоу: ${pv.workflows.length}` : "", pv.mcp.length ? `• подключения: ${pv.mcp.join(", ")} (у уже существующих ключи останутся, новые нужно будет дополнить ключами)` : "",
      pv.users_missing.length ? `\nНет на этом сервере, пропущу: ${pv.users_missing.join(", ")}. Создай их в «Пользователях» и восстанови ещё раз.` : "",
      "\nКлючи и пароли не восстанавливаются: их нет в копии."].filter(Boolean).join("\n");
    rest.disabled = false; rest.textContent = "Восстановить из GitHub";
    if (!(await dialog({ text: lines, ok: "Восстановить", danger: true }))) return;
    try {
      const r = await api("/api/admin/backup/restore", { method: "POST", timeout: 200000 });
      const d = r.done;
      toast(`Восстановлено: настроек ${d.settings}, инструкций ${d.users}, проектов ${d.projects}, воркфлоу ${d.workflows}, подключений ${d.mcp}`);
      refreshStatus(); loadProjects();
    } catch (e) { toast(e.message, true); }
  };
  row.append(save, rest);
  f.appendChild(row);
  f.appendChild(el("p", "help", "Нужен токен GitHub главного админа с правом записи в этот репозиторий (Настройки → GitHub). Ветка копии без кода, обновления сервера её не трогают."));
}

async function renderMcp(body) {
  body.innerHTML = "";
  let list;
  try { list = await api("/api/admin/mcp"); } catch (e) { return toast(e.message, true); }
  const f = el("div", "form");
  body.appendChild(f);
  const p = el("p", "help"); p.style.margin = "0";
  p.textContent = "Подключи внешние сервисы по протоколу MCP: CRM, Notion, Google-таблицы, базы данных, свои API. Их инструменты появятся у агента: он сможет искать, читать и создавать записи там прямо из чата.";
  f.appendChild(p);
  for (const r of list) {
    const card = el("div", "mcp-card");
    const head = el("div", "mcp-head");
    const g = el("div", "grow");
    const stat = r.error ? `<span class="bad-text">ошибка: ${esc(r.error)}</span>` : r.tools.length ? `инструментов: ${r.tools.length}` : r.enabled ? "ещё не проверено" : "выключено";
    g.innerHTML = `<div class="mcp-title">${esc(r.title)} <small>${esc(r.name)}</small></div><div class="sub">${r.kind === "http" ? esc(r.url) : "программа: " + esc(r.command)} · ${r.access === "owner" ? "только я" : "все пользователи"} · ${stat}</div>`;
    head.append(g, switchBtn(!!r.enabled, async (v) => { await saveMcp(r, { enabled: v }); renderMcp(body); }));
    card.appendChild(head);
    if (r.tools.length) {
      const t = el("div", "mcp-tools");
      t.textContent = r.tools.join(", ");
      card.appendChild(t);
    }
    const row = el("div", "row");
    const chk = el("button", "btn btn-sm", "Проверить");
    chk.onclick = async () => {
      chk.disabled = true; chk.textContent = "Проверяю…";
      try { const x = await api(`/api/admin/mcp/${r.id}/check`, { method: "POST", timeout: 160000 }); toast(x.error ? "Ошибка: " + x.error : `Работает, инструментов: ${x.tools.length}`, !!x.error); }
      catch (e) { toast(e.message, true); }
      renderMcp(body);
    };
    const ed = el("button", "btn btn-sm btn-ghost", "Изменить");
    ed.onclick = () => mcpForm(body, r);
    const del = el("button", "btn btn-sm btn-ghost btn-danger", "Удалить");
    del.onclick = async () => {
      if (!(await dialog({ text: `Удалить подключение «${r.title}»? Агент перестанет видеть его инструменты.`, ok: "Удалить", danger: true }))) return;
      try { await api(`/api/admin/mcp/${r.id}`, { method: "DELETE" }); renderMcp(body); } catch (e) { toast(e.message, true); }
    };
    row.append(chk, ed, del);
    card.appendChild(row);
    f.appendChild(card);
  }
  const add = el("button", "btn btn-accent", "Добавить подключение");
  add.onclick = () => mcpForm(body, null);
  f.appendChild(add);
}
async function saveMcp(r, patch) {
  const d = { name: r.name, title: r.title, kind: r.kind, url: r.url, command: r.command, headers: r.headers, env: r.env, access: r.access, ask: !!r.ask, enabled: !!r.enabled, ...patch };
  try { return await api(`/api/admin/mcp/${r.id}`, { method: "PUT", json: d, timeout: 160000 }); } catch (e) { toast(e.message, true); }
}
function mcpForm(body, r) {
  body.innerHTML = "";
  const f = el("form", "form");
  f.onsubmit = (e) => e.preventDefault();
  body.appendChild(f);
  f.appendChild(el("h3", "form-h", r ? `Подключение «${r.title}»` : "Новое подключение"));
  const inp = (v, ph) => { const i = el("input", "field"); i.value = v || ""; i.placeholder = ph || ""; i.setAttribute("autocomplete", "off"); i.setAttribute("data-1p-ignore", ""); i.setAttribute("data-lpignore", "true"); i.spellcheck = false; return i; };
  const area = (v, ph) => { const t = el("textarea", "field mono-field"); t.rows = 3; t.value = v || ""; t.placeholder = ph; t.spellcheck = false; return t; };
  const title = inp(r && r.title, "Например: CRM");
  const name = inp(r && r.name, "crm");
  name.maxLength = 24;
  title.oninput = () => { if (!r && !name.dataset.touched) name.value = title.value.toLowerCase().replace(/[^a-z0-9_-]+/g, "").slice(0, 24); };
  name.oninput = () => { name.dataset.touched = "1"; };
  const kind = dropdown({ value: (r && r.kind) || "http", cls: "field", title: "Как подключается", options: [["http", "По адресу (удалённый сервис)"], ["stdio", "Программа на этом сервере"]], onChange: () => sync() });
  const url = inp(r && r.url, "https://mcp.example.com/mcp");
  const headers = area(r && r.headers, "Authorization: Bearer ключ_сервиса");
  const command = inp(r && r.command, "npx -y @modelcontextprotocol/server-memory");
  const env = area(r && r.env, "API_KEY=ключ_сервиса");
  const access = dropdown({ value: (r && r.access) || "all", cls: "field", title: "Кто может пользоваться", options: [["all", "Все пользователи"], ["owner", "Только я"]] });
  let ask = r ? !!r.ask : true;
  const askRow = el("div", "list-row");
  const ag = el("div", "grow"); ag.append(el("div", "", "Спрашивать разрешение перед каждым действием"), el("div", "sub", "Выключи только для сервисов, которые лишь читают данные."));
  askRow.append(ag, switchBtn(ask, (v) => { ask = v; }));
  const httpBox = el("div", "form"), stdioBox = el("div", "form");
  httpBox.append(...field("Адрес MCP-сервера", url).childNodes, ...field("Заголовки, по одному в строке", headers, r ? "Значения скрыты как ••••: оставь так, чтобы не менять." : "Обычно здесь ключ доступа сервиса.").childNodes);
  stdioBox.append(...field("Команда запуска", command, "Запускается от пользователя песочницы, без доступа к данным студии. Нужен Node.js (npx) или Python (uvx) на сервере.").childNodes, ...field("Переменные окружения, по одной в строке", env).childNodes);
  const sync = () => { httpBox.hidden = kind.value !== "http"; stdioBox.hidden = kind.value !== "stdio"; };
  sync();
  f.append(field("Название", title), field("Короткое имя (латиница)", name, "Агент увидит инструменты как mcp_имя__инструмент."), field("Как подключается", kind), httpBox, stdioBox, field("Кто может пользоваться", access), askRow);
  const row = el("div", "row");
  const save = el("button", "btn btn-accent", r ? "Сохранить и проверить" : "Подключить");
  save.type = "submit";
  const cancel = el("button", "btn btn-ghost", "Назад");
  cancel.type = "button";
  cancel.onclick = () => renderMcp(body);
  save.onclick = async () => {
    save.disabled = true; save.textContent = "Подключаюсь…";
    const d = { name: name.value, title: title.value, kind: kind.value, url: url.value, command: command.value, headers: headers.value, env: env.value, access: access.value, ask, enabled: r ? !!r.enabled : true };
    try {
      const x = await api(r ? `/api/admin/mcp/${r.id}` : "/api/admin/mcp", { method: r ? "PUT" : "POST", json: d, timeout: 160000 });
      toast(x.error ? "Сохранено, но не подключилось: " + x.error : `Подключено, инструментов: ${x.tools.length}`, !!x.error);
      renderMcp(body);
    } catch (e) { toast(e.message, true); save.disabled = false; save.textContent = r ? "Сохранить и проверить" : "Подключить"; }
  };
  row.append(save, cancel);
  f.appendChild(row);
  const ex = el("p", "help");
  ex.innerHTML = "Примеры: удалённые сервисы дают адрес вида <code>https://…/mcp</code> и ключ в заголовке <code>Authorization</code>. Локально: <code>npx -y @modelcontextprotocol/server-memory</code> (память-граф), <code>npx -y @notionhq/notion-mcp-server</code> с переменной <code>NOTION_TOKEN=…</code>.";
  f.appendChild(ex);
  title.focus();
}

let updTimer = 0;
async function renderUpdates(body) {
  clearTimeout(updTimer);
  const onTab = () => !$("#modal").hidden && ($("#sheetTabs .tab[aria-selected=true]") || {}).dataset?.id === "upd";
  let d;
  try { d = await api("/api/admin/updates", { timeout: 10000 }); }
  catch (e) {
    if (body.querySelector(".upd-applying")) { updTimer = setTimeout(() => { if (onTab()) renderUpdates(body); }, 3000); return; }
    return toast(e.message, true);
  }
  const keep = new Set($$(".upd[open]", body).map((n) => n.dataset.id));
  body.innerHTML = "";
  const f = el("div", "form");
  body.appendChild(f);
  const p = el("p", "help"); p.style.margin = "0";
  p.innerHTML = d.repo
    ? `ИИ может улучшать собственный код. Попроси его в чате с включённым «Агентом», например: «добавь в AI Studio кнопку экспорта чата в Word». Он правит копию <code>${esc(d.repo)}</code>, проверяет и присылает изменения сюда. Ты смотришь и жмёшь «Применить»: сервер проверит код, перезапустится и, если что-то не так, сам вернёт прошлую версию.`
    : "Сервер установлен не через git clone, поэтому самоулучшение недоступно.";
  f.appendChild(p);
  if (!d.items.length) { f.appendChild(el("p", "help", "Предложений пока нет.")); return; }
  const ST = { pending: ["ждёт решения", ""], applying: ["применяется", "warn"], applied: ["применено", "ok"], failed: ["не применено", "bad"], rolled_back: ["откачено", "bad"], rejected: ["отклонено", "muted"] };
  let applying = false;
  for (const u of d.items) {
    const det = el("details", "upd" + (u.status === "applying" ? " upd-applying" : ""));
    det.dataset.id = u.id;
    if (keep.has(String(u.id)) || u.status === "applying" || (u.status === "pending" && u === d.items[0])) det.open = true;
    const sum = el("summary", "upd-sum");
    const [stText, stCls] = ST[u.status] || [u.status, ""];
    const adds = u.files.reduce((a, x) => a + (Number(x.add) || 0), 0), dels = u.files.reduce((a, x) => a + (Number(x.del) || 0), 0);
    sum.innerHTML = `<span class="upd-title">№${u.id}. ${esc(u.title)}</span><span class="badge ${stCls}">${stText}</span>` +
      `<span class="upd-meta">${new Date(u.created * 1000).toLocaleString("ru")} · файлов ${u.files.length} · <b class="add">+${adds}</b> <b class="del">−${dels}</b></span>`;
    det.appendChild(sum);
    const inner = el("div", "upd-body");
    if (u.description) inner.appendChild(el("div", "upd-desc", u.description));
    const fl = el("div", "upd-files");
    for (const x of u.files) fl.appendChild(el("div", "", `${x.path}  +${x.add} −${x.del}`));
    inner.appendChild(fl);
    if (u.message) inner.appendChild(el("p", "help " + (u.status === "applied" ? "ok-text" : "bad-text"), u.message + (u.commit_sha ? ` Коммит ${u.commit_sha}.` : "")));
    if (u.log) { const lg = el("pre", "upd-log"); lg.textContent = u.log; inner.appendChild(lg); }
    const row = el("div", "row");
    const diffB = el("button", "btn btn-sm", "Показать изменения");
    const diffBox = el("div", "upd-diff");
    diffB.onclick = async () => {
      if (diffBox.childNodes.length) { diffBox.innerHTML = ""; diffB.textContent = "Показать изменения"; return; }
      try {
        const t = await (await fetch(`/api/admin/updates/${u.id}/patch`)).text();
        const pre = el("pre");
        pre.innerHTML = t.split("\n").map((l) => {
          const c = l.startsWith("diff --git") ? "h" : l.startsWith("@@") ? "at" : l.startsWith("+") && !l.startsWith("+++") ? "add" : l.startsWith("-") && !l.startsWith("---") ? "del" : "";
          return `<span class="${c}">${esc(l) || " "}</span>`;
        }).join("");
        diffBox.appendChild(pre); diffB.textContent = "Скрыть изменения";
      } catch (e) { toast(e.message, true); }
    };
    row.appendChild(diffB);
    if (u.status === "pending" || u.status === "failed") {
      const ap = el("button", "btn btn-sm btn-accent", u.status === "failed" ? "Попробовать снова" : "Применить");
      ap.onclick = async () => {
        if (!(await dialog({ text: `Применить «${u.title}»? Сервер проверит код и перезапустится, это займёт около минуты. Чаты, которые сейчас отвечают, прервутся. Если после запуска что-то сломается, вернётся прошлая версия.`, ok: "Применить" }))) return;
        try { await api(`/api/admin/updates/${u.id}/apply`, { method: "POST" }); toast("Применяю, сервер перезапустится"); renderUpdates(body); } catch (e) { toast(e.message, true); }
      };
      row.appendChild(ap);
    }
    if (u.status === "pending") {
      const rj = el("button", "btn btn-sm btn-ghost", "Отклонить");
      rj.onclick = async () => { try { await api(`/api/admin/updates/${u.id}/reject`, { method: "POST" }); renderUpdates(body); } catch (e) { toast(e.message, true); } };
      row.appendChild(rj);
    }
    if (u.chat_id) {
      const go = el("button", "btn btn-sm btn-ghost", "Открыть чат");
      go.onclick = () => { closeSheet(); openChat(u.chat_id); };
      row.appendChild(go);
    }
    inner.append(row, diffBox);
    det.appendChild(inner);
    f.appendChild(det);
    if (u.status === "applying") applying = true;
  }
  if (applying) updTimer = setTimeout(() => { if (onTab()) renderUpdates(body); }, 3000);
}

async function renderTraining(body) {
  body.innerHTML = "";
  let t;
  try { t = await api("/api/admin/training"); } catch (e) { return toast(e.message, true); }
  const f = el("div", "form");
  body.appendChild(f);
  const p = el("p", "help"); p.style.margin = "0";
  p.textContent = "Менеджеры оценивают ответы звёздочкой под сообщением. Ответы «Отлично» и исправления «как надо было» становятся примерами для дообучения модели. Начинать обучение стоит от 500 хороших примеров.";
  f.appendChild(p);
  const pct = Math.min(1, t.sft / t.goal);
  const bar = el("div", "train-bar");
  bar.innerHTML = `<div class="train-head"><b>${t.sft}</b><span>из ${t.goal} примеров для обучения</span></div><i style="--p:${pct}"></i>`;
  f.appendChild(bar);
  const kv = el("dl", "kv");
  const row = (k, v) => kv.append(el("dt", "", k), el("dd", "", v));
  for (const [v, label] of RATES) row(label, String(t.by[v] || 0));
  row("С исправлением «как надо»", String(t.ideal));
  row("Пары «хорошо / плохо»", String(t.dpo));
  if (t.skipped.tools) row("Не вошли (ответы агента с инструментами)", String(t.skipped.tools));
  f.appendChild(kv);
  if (t.users.length) {
    const u = el("p", "help");
    u.textContent = "Кто оценивает: " + t.users.map((x) => `${x.username} (${x.n})`).join(", ");
    f.appendChild(u);
  }
  const r = el("div", "row");
  const dl = (kind, label, accent) => {
    const a = el("a", "btn" + (accent ? " btn-accent" : ""));
    a.href = `/api/admin/training/export?kind=${kind}`;
    a.innerHTML = icon("download") + label;
    if (kind === "sft" ? !t.sft : !t.dpo) a.setAttribute("aria-disabled", "true");
    return a;
  };
  r.append(dl("sft", "Скачать примеры (JSONL)", true), dl("dpo", "Скачать пары хорошо/плохо"));
  f.appendChild(r);
  const h = el("p", "help");
  h.innerHTML = "Формат файлов подходит для обучения LoRA в Unsloth и Axolotl: <code>messages</code> для обычного дообучения, <code>prompt / chosen / rejected</code> для DPO. Данные с клиентской перепиской: храни файлы только у себя.";
  f.appendChild(h);
}

async function renderCloud(body) {
  body.innerHTML = "";
  let c;
  try { c = await api("/api/admin/cloud"); } catch (e) { return toast(e.message, true); }
  const f = el("div", "form");
  body.appendChild(f);
  if (!c.enabled) {
    const p = el("p", "help");
    p.innerHTML = "Облачная копия не подключена. Добавь в <code>config.env</code> строку <code>MONGO_URI=</code> со строкой подключения из MongoDB Atlas и перезапусти приложение: <code>./ctl.sh restart app</code>.";
    f.appendChild(p);
    return;
  }
  const p = el("p", "help"); p.style.margin = "0";
  p.textContent = `Пользователи, роли, настройки, память, чаты и воркфлоу копируются в MongoDB Atlas каждые ${c.every} с. Всё шифруется на сервере ключом CLOUD_KEY: в Atlas лежат только зашифрованные блоки. Фото, видео и файлы в облако не уходят, они остаются на сервере.`;
  f.appendChild(p);
  const kv = el("dl", "kv");
  const row = (k, v, cls = "") => kv.append(el("dt", "", k), el("dd", cls, v));
  const modes = { sync: "синхронизируется", conflict: "ждёт решения", paused: "на паузе", error: "ошибка", off: "выключено" };
  row("Состояние", c.last_error ? "ошибка" : modes[c.mode] || c.mode, c.last_error || c.mode === "conflict" ? "bad-text" : "ok-text");
  row("База", c.db);
  row("Связь", c.connected ? `есть, задержка ${c.latency_ms} мс` : "нет");
  row("Последняя синхронизация", c.last_sync ? new Date(c.last_sync * 1000).toLocaleString("ru") : "ещё не было");
  row("Записей в облаке", c.docs === null ? "—" : String(c.docs));
  row("Отпечаток ключа", c.fingerprint);
  if (c.last_error) row("Ошибка", c.last_error, "bad-text");
  f.appendChild(kv);
  const r1 = el("div", "row");
  const now = el("button", "btn btn-accent", "Синхронизировать сейчас");
  now.onclick = async () => {
    now.disabled = true;
    try { const r = await api("/api/admin/cloud/sync", { method: "POST", timeout: 240000 }); toast(r.result.skipped ? "Ждёт решения: в облаке данные другого сервера" : `Готово: отправлено ${r.result.pushed}, удалено ${r.result.deleted}`); renderCloud(body); }
    catch (e) { toast(e.message, true); now.disabled = false; }
  };
  const keyB = el("button", "btn", "Показать ключ шифрования");
  keyB.onclick = async () => {
    try {
      const r = await api("/api/admin/cloud/key");
      const box = el("div", "form");
      const k = el("button", "secret", r.key); k.type = "button"; k.title = "Скопировать"; k.onclick = () => copyText(r.key);
      const h = el("p", "help"); h.innerHTML = "<b>Сохрани этот ключ в менеджере паролей.</b> Без него данные из облака не расшифровать. На новом сервере впиши его в config.env в строку CLOUD_KEY= до первого запуска.";
      box.append(k, h); keyB.replaceWith(box);
    } catch (e) { toast(e.message, true); }
  };
  r1.append(now, keyB);
  f.appendChild(r1);
  const confirmPw = async (text, ok) => dialog({ text, ok, danger: true, input: "", inputType: "password" });
  if (c.mode === "conflict") {
    const w = el("p", "help");
    w.innerHTML = "<b>В облаке данные другого сервера.</b> Пока ты не решишь, этот сервер в облако ничего не пишет.<br>Это новый сервер после переезда — нажми «Восстановить из облака». Старый сервер больше не нужен и данные надо взять с этого — «Сделать этот сервер главным».";
    f.appendChild(w);
  }
  const r2 = el("div", "row");
  const rest = el("button", "btn", "Восстановить из облака");
  rest.onclick = async () => {
    const pw = await confirmPw("Локальная база будет заменена данными из облака: пользователи, чаты, настройки, воркфлоу. Всем придётся войти заново. Введи свой пароль для подтверждения.", "Восстановить");
    if (!pw) return;
    try { const r = await api("/api/admin/cloud/restore", { json: { password: pw }, timeout: 240000 }); await dialog({ text: `Восстановлено: пользователей ${r.restored.users}, чатов ${r.restored.chats}, сообщений ${r.restored.messages}, воркфлоу ${r.restored.workflows}. Сейчас страница перезагрузится, войди заново.`, ok: "Ок", cancel: false }); location.reload(); }
    catch (e) { toast(e.message, true); }
  };
  const take = el("button", "btn btn-danger", "Сделать этот сервер главным");
  take.onclick = async () => {
    const pw = await confirmPw("Данные в облаке будут перезаписаны данными этого сервера. Введи свой пароль для подтверждения.", "Перезаписать облако");
    if (!pw) return;
    try { await api("/api/admin/cloud/takeover", { json: { password: pw } }); toast("Этот сервер теперь главный"); setTimeout(() => renderCloud(body), 1500); }
    catch (e) { toast(e.message, true); }
  };
  r2.append(rest, take);
  f.appendChild(r2);
}

/* мини-мониторинг в боковой панели (главный админ, включается в Админке → Мониторинг) */
let miniTimer = 0;
/* ============ кто онлайн (полоса сверху у главного админа) ============ */
// каждая вкладка сообщает серверу, что человек на месте; видимая вкладка — «активен»
function sendPing() {
  if (!state.me) return;
  fetch("/api/ping", postJSON({ visible: !document.hidden }))
    .then((r) => { if (isGatewayDown(r.status)) connLost(); })
    .catch(() => connLost());
}
setInterval(sendPing, 30000);
document.addEventListener("visibilitychange", sendPing);
function presenceOn() { return !!(state.me && state.me.is_owner && localStorage.getItem("ap_presence") !== "0"); }
function agoText(t) {
  if (!t) return "ещё не заходил";
  const m = Math.round((Date.now() / 1000 - t) / 60);
  if (m < 1) return "был только что";
  if (m < 60) return `был ${m} мин назад`;
  const h = Math.round(m / 60);
  if (h < 24) return `был ${h} ч назад`;
  return "был " + new Date(t * 1000).toLocaleDateString("ru", { day: "numeric", month: "short" });
}
let presTimer = 0, presSig = "";
async function tickPresence() {
  clearTimeout(presTimer);
  const box = $("#presence");
  if (!presenceOn()) { box.hidden = true; presSig = ""; return; }
  presTimer = setTimeout(tickPresence, 15000);
  if (document.hidden) return;
  let list;
  try { list = (await api("/api/admin/presence", { timeout: 10000 })).filter((u) => !u.me); } catch (_) { return; }
  box.hidden = !list.length;
  const sig = JSON.stringify(list.map((u) => [u.id, u.online, u.active, u.busy, u.username]));
  // перерисовываем только если что-то поменялось: иначе бегущая строка дёргалась бы каждые 15 секунд
  if (sig === presSig) { $$(".pr-chip", box).forEach((c) => { const u = list.find((x) => x.id === Number(c.dataset.id)); if (u) c.title = presTitle(u); }); return; }
  presSig = sig;
  const track = $(".pr-track", box);
  track.innerHTML = "";
  box.classList.remove("marquee");
  const online = list.filter((u) => u.online).length;
  box.setAttribute("aria-label", `Онлайн ${online} из ${list.length}`);
  const chip = (u) => {
    const c = el("span", "pr-chip" + (u.online ? " on" : "") + (u.online && !u.active ? " away" : ""));
    c.dataset.id = u.id;
    c.title = presTitle(u);
    c.innerHTML = `<i class="pr-dot${u.busy ? " busy" : ""}"></i><span class="pr-name">${esc(u.username)}</span>`;
    return c;
  };
  const count = el("span", "pr-count", `${online} онлайн`);
  track.appendChild(count);
  list.forEach((u) => track.appendChild(chip(u)));
  requestAnimationFrame(() => {
    if (track.scrollWidth <= box.clientWidth + 2 || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    // не помещается: копия списка подряд и бесконечная прокрутка на ширину одной копии
    const w = track.scrollWidth;
    const dup = [...track.children].map((n) => { const k = n.cloneNode(true); k.setAttribute("aria-hidden", "true"); return k; });
    track.append(...dup);
    track.style.setProperty("--pr-shift", `-${w}px`);
    track.style.setProperty("--pr-dur", `${Math.max(12, Math.round(w / 35))}s`);
    box.classList.add("marquee");
  });
}
function presTitle(u) {
  const st = !u.online ? agoText(u.last_seen) : u.active ? "онлайн, на вкладке студии" : "онлайн, вкладка в фоне";
  return `${u.username}: ${st}` + (u.busy ? ` · модель отвечает (${u.busy})` : "");
}
addEventListener("resize", () => { presSig = ""; if (presenceOn()) tickPresence(); });
document.addEventListener("visibilitychange", () => { if (!document.hidden && presenceOn()) tickPresence(); });

function miniMonOn() { return !!(state.me && state.me.is_owner && localStorage.getItem("ap_minimon") === "1"); }
async function tickMiniMon() {
  clearTimeout(miniTimer);
  const box = $("#miniMon");
  if (!miniMonOn()) { box.hidden = true; return; }
  box.hidden = false;
  if (!document.hidden) {
    try {
      const m = await api("/api/admin/monitor?lite=1");
      const g = m.gpus[0];
      const cell = (label, pct, text) => `<div class="mm" title="${esc(label)}: ${esc(text)}"><span>${label}</span><i style="--p:${Math.min(1, pct)}" class="${pct >= 0.9 ? "hot" : ""}"></i><b>${text}</b></div>`;
      let h = "";
      if (g) h += cell("GPU", g.util / 100, `${Math.round(g.util)}%`) + cell("VRAM", g.mem_used / g.mem_total, `${Math.round(g.mem_used / 1073741824)}/${Math.round(g.mem_total / 1073741824)}`);
      if (m.cpu) h += cell("CPU", m.cpu.pct / 100, `${m.cpu.pct}%`);
      if (m.ram) h += cell("RAM", m.ram.used / m.ram.total, `${Math.round(m.ram.used / 1073741824)}/${Math.round(m.ram.total / 1073741824)}`);
      const wq = m.queues ? m.queues.text.waiting + m.queues.media.waiting : 0;
      h += `<div class="mm-foot">${m.active_n ? `в работе: ${m.active_n}` : "простой"}${wq ? `, в очереди: ${wq}` : ""}${g ? ` · ${Math.round(g.temp)} °C` : ""}</div>`;
      box.innerHTML = h;
    } catch (_) {}
  }
  miniTimer = setTimeout(tickMiniMon, 5000);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden && miniMonOn()) tickMiniMon(); });

let monTimer = 0;
function meter(label, used, total, text, warnAt = 0.9) {
  const d = el("div", "meter"), pct = total ? Math.min(1, used / total) : 0;
  const head = el("div", "meter-head");
  head.append(el("span", "", label), el("span", "sub", text));
  const bar = el("div", "meter-bar" + (pct >= warnAt ? " warn" : ""));
  const fill = el("i"); fill.style.transform = `scaleX(${pct})`;
  bar.appendChild(fill);
  d.append(head, bar);
  return d;
}
function fmtGB(n) { return (n / 1073741824).toFixed(n > 107374182400 ? 0 : 1) + " ГБ"; }
async function renderModels(box) {
  let d;
  try { d = await api("/api/admin/models", { timeout: 20000 }); } catch (e) { box.replaceChildren(el("p", "help bad-text", "Модели: " + e.message)); return; }
  if (!box.isConnected) return;
  box.innerHTML = "";
  box.appendChild(el("h3", "form-h", d.split ? "Модели: Архитектор и Агент" : "Модель"));
  const grid = el("div", "role-grid");
  for (const r of d.roles) {
    const c = el("div", "role-card" + (r.ok ? " ok" : ""));
    const head = el("div", "role-head");
    head.append(el("span", "role-dot"), el("b", "", r.title), el("span", "role-eng", r.engine_name + (r.managed ? "" : " · внешний")));
    c.appendChild(head);
    c.appendChild(el("div", "role-model", r.model_name || r.model));
    const kv = el("dl", "kv");
    const row = (k, v) => kv.append(el("dt", "", k), el("dd", "", v));
    row("Адрес", r.url);
    row("Состояние", r.ok ? "работает" : "не отвечает");
    row("Контекст", r.ctx ? fmtCtx(r.ctx) + (r.live && r.live !== r.ctx ? ` из ${fmtCtx(r.live)} у сервера` : "") : "—");
    row("Своё мышление", r.native === "yes" ? "есть" : r.native === "no" ? "нет — студия добавляет <think>" : "определится на первых ответах");
    c.appendChild(kv);
    if (r.cap_options && r.cap_options.length) {
      const seg = el("div", "seg seg-sm");
      for (const v of [0, ...r.cap_options]) {
        const b = el("button", "seg-b", v ? fmtCtx(v) : "авто");
        b.title = v ? `Окно ${fmtCtx(v)} на один чат` : r.live ? `Как у сервера: ${fmtCtx(r.live)}` : "Из настроек (AGENT_CTX / ARCHITECT_CTX)";
        b.type = "button";
        b.setAttribute("aria-pressed", (r.cap || 0) === v);
        b.onclick = async () => {
          try { await api(`/api/admin/models/${r.name}/ctx`, { method: "PUT", json: { ctx: v } }); toast(v ? `Контекст ${r.title}: ${fmtCtx(v)}` : "Контекст как у сервера"); renderModels(box); }
          catch (e) { toast(e.message, true); }
        };
        seg.appendChild(b);
      }
      c.append(el("div", "sub", "Окно контекста"), seg);
    }
    grid.appendChild(c);
  }
  box.appendChild(grid);
  box.appendChild(el("h3", "form-h", "Мышление для моделей без него"));
  const seg = el("div", "seg seg-wrap");
  const help = el("p", "help");
  const labels = { twopass: "Многоуровневое", auto: "Авто", native: "Только своё", tags: "Теги <think>", off: "Выключено" };
  for (const m of d.reasoning.modes) {
    const b = el("button", "seg-b", labels[m.id] || m.id);
    b.type = "button";
    b.setAttribute("aria-pressed", d.reasoning.mode === m.id);
    b.onmouseenter = () => { help.textContent = m.text; };
    b.onclick = async () => {
      try { await api("/api/admin/reasoning", { method: "PUT", json: { mode: m.id } }); toast("Режим мышления: " + (labels[m.id] || m.id)); renderModels(box); } catch (e) { toast(e.message, true); }
    };
    seg.appendChild(b);
  }
  help.textContent = (d.reasoning.modes.find((m) => m.id === d.reasoning.mode) || {}).text || "";
  box.append(seg, help);
}

async function renderMonitor(body) {
  clearInterval(monTimer);
  body.innerHTML = "";
  const models = el("div", "form");
  body.appendChild(models);
  renderModels(models);
  const gp = el("div", "form");
  gp.style.marginTop = "22px";
  body.appendChild(gp);
  const drawGp = async () => {
    if (state.status && state.status.engine === "external") { gp.hidden = true; return; }
    let g;
    try { g = await api("/api/admin/gpu-profile"); } catch (_) { return; }
    if (!gp.isConnected) return;
    gp.innerHTML = "";
    gp.appendChild(el("h3", "form-h", "Режим видеокарты"));
    const textOnly = !!(state.status && state.status.text_only);
    const info = textOnly ? {
      media: ["Экономия видеопамяти", "Все эксперты модели в оперативной памяти, на видеокарте только общие слои. Запускается на любой карте, но медленнее всего. Режим по умолчанию."],
      balance: ["Максимум на видеокарты", "Видеокарты заполняются моделью до упора, остальное остаётся в оперативке. Самый быстрый режим, когда вся модель в видеопамять не влезает. Чем больше контекст, тем меньше модели помещается на карты."],
      text: ["Всё на видеокарте", "Модель целиком в видеопамяти: максимальная скорость. Только если памяти карт хватает на всю модель, иначе вернётся прежний режим."],
    } : {
      media: ["Фото и видео", "Видеокарта свободна под фото и видео, текст работает через оперативную память. Режим по умолчанию."],
      balance: ["Баланс", "Половина текстовой модели на видеокарте: текст быстрее, фото работают, длинное видео может не поместиться."],
      text: ["Быстрый текст", "Текстовая модель целиком на видеокарте: максимальная скорость. Фото и видео отключены."],
    };
    const seg = el("div", "seg");
    for (const k of ["media", "balance", "text"]) {
      const b = el("button", "seg-b", info[k][0]);
      b.type = "button";
      b.setAttribute("aria-pressed", g.profile === k);
      b.disabled = g.switching;
      b.onclick = async () => {
        if (g.profile === k) return;
        if (!(await dialog({ text: `Переключить на «${info[k][0]}»? Текстовая модель перезапустится, это 1–2 минуты. Ответы, которые сейчас пишутся, оборвутся.`, ok: "Переключить" }))) return;
        try { await api("/api/admin/gpu-profile", { json: { profile: k, force: true } }); toast("Переключаю, модель перезапускается"); } catch (e) { toast(e.message, true); }
        drawGp();
      };
      seg.appendChild(b);
    }
    gp.appendChild(seg);
    const p = el("p", "help", g.switching ? "Идёт переключение: текстовая модель перезапускается…" : info[g.profile][1]);
    gp.appendChild(p);
    if (g.error) gp.appendChild(el("p", "help bad-text", g.error));
    if (g.switching) setTimeout(drawGp, 4000);
  };
  drawGp();
  const cx = el("div", "form");
  cx.style.marginTop = "22px";
  body.appendChild(cx);
  const CTX_TEXT = {
    32768: "Минимум памяти, всё быстро. Длинные разговоры и большие файлы быстро уходят в журнал работы.",
    65536: "Обычные рабочие чаты и документы средней длины.",
    131072: "Рекомендуется: длинные чаты, большие договоры и проекты из нескольких файлов.",
    196608: "Большие проекты и длинные сессии агента: запас между 128k и 256k.",
    262144: "Очень длинная работа и большие документы целиком. Чтение длинного чата перед ответом заметно дольше.",
    524288: "Огромные объёмы. Модель хуже держит детали на таком объёме, памяти уходит много.",
    1048576: "Максимум модели. Имеет смысл только для разовых задач с гигантскими документами.",
  };
  const drawCtx = async () => {
    // модель запущена вне студии (Docker, Ollama): окно выбирается в карточке модели выше
    if (state.status && state.status.engine === "external") { cx.hidden = true; return; }
    let c;
    try { c = await api("/api/admin/context", { timeout: 20000 }); }
    catch (e) {
      // не прячем блок молча: пусть будет видно, что сломалось
      if (!cx.isConnected) return;
      cx.innerHTML = "";
      cx.append(el("h3", "form-h", "Размер контекста"), el("p", "help bad-text", "Не удалось получить данные: " + e.message));
      return;
    }
    if (!cx.isConnected) return;
    cx.innerHTML = "";
    cx.appendChild(el("h3", "form-h", "Размер контекста"));
    const intro = el("p", "help"); intro.style.margin = "0";
    intro.textContent = `Сколько текста модель держит в голове в одном чате: переписку, прочитанные файлы, результаты команд. Одновременно отвечать могут ${c.parallel} чата, память резервируется на всех сразу. Сам по себе большой лимит ответы не замедляет: медленнее только чтение действительно длинного чата. Когда чат занимает 60% лимита, старое уходит в журнал работы.`;
    cx.appendChild(intro);
    const list = el("div", "ctx-opts");
    for (const o of c.options) {
      const b = el("button", "ctx-o");
      b.type = "button";
      b.disabled = c.switching;
      b.setAttribute("aria-pressed", o.ctx === c.ctx);
      const mem = o.mib == null ? "" : o.ctx === c.ctx ? `занимает ~${fmtGB(o.mib * 1048576)}` : o.delta > 0 ? `+${fmtGB(o.delta * 1048576)} видеопамяти` : o.delta < 0 ? `освободит ${fmtGB(-o.delta * 1048576)}` : "";
      const warn = o.fits === false && o.ctx !== c.ctx ? '<span class="ctx-warn">может не поместиться</span>' : "";
      b.innerHTML = `<span class="ctx-v">${o.ctx >= 1048576 ? "1M" : o.ctx / 1024 + "k"}</span><span class="ctx-p">≈ ${o.pages} стр.</span>`
        + `<span class="ctx-d">${esc(CTX_TEXT[o.ctx] || "")}</span><span class="ctx-m">${mem}${warn}</span>`;
      b.onclick = async () => {
        if (o.ctx === c.ctx) return;
        const extra = o.fits === false ? "\n\nПо расчёту видеопамяти может не хватить. Если модель не запустится, вернётся прежний размер сам." : "";
        if (!(await dialog({ text: `Поставить контекст ${o.ctx >= 1048576 ? "1M" : o.ctx / 1024 + "k"}? Текстовая модель перезапустится, это 1–3 минуты. Ответы, которые сейчас пишутся, оборвутся.${extra}`, ok: "Поставить" }))) return;
        try { await api("/api/admin/context", { json: { ctx: o.ctx, force: true } }); toast("Меняю контекст, модель перезапускается"); } catch (e) { toast(e.message, true); }
        drawCtx(); drawGp();
      };
      list.appendChild(b);
    }
    cx.appendChild(list);
    const foot = el("p", "help");
    foot.textContent = c.switching ? "Модель перезапускается с новым контекстом…"
      : (c.kv && c.kv.mib_now ? `Сейчас контекст занимает ${fmtGB(c.kv.mib_now * 1048576)} видеопамяти` : "Расход памяти посчитаю после следующего запуска модели")
        + (c.gpu && c.gpu.total ? `, свободно ${fmtGB(c.gpu.free * 1048576)} из ${fmtGB(c.gpu.total * 1048576)}. ` : ". ")
        + (state.status && state.status.text_only ? "После смены размера модель перезапускается и заново грузится в память: это долго." : "Генерации видео тоже нужна свободная видеопамять: оставляй запас.");
    cx.appendChild(foot);
    if (c.error) cx.appendChild(el("p", "help bad-text", c.error));
    if (c.switching) setTimeout(() => { drawCtx(); drawGp(); }, 4000);
  };
  drawCtx();
  const pin = el("div", "list-row");
  const pg = el("div", "grow");
  pg.append(el("div", "", "Показывать нагрузку в боковой панели"), el("div", "sub", "Видеокарта, видеопамять, процессор и память всегда на виду. Обновляется раз в 5 секунд, видно только тебе."));
  pin.append(pg, switchBtn(miniMonOn(), (v) => { localStorage.setItem("ap_minimon", v ? "1" : "0"); tickMiniMon(); }));
  body.appendChild(pin);
  const box = el("div", "form mon");
  body.appendChild(box);
  const tick = async () => {
    if (!box.isConnected) return clearInterval(monTimer);
    if (document.hidden) return;
    let m;
    try { m = await api("/api/admin/monitor"); } catch (e) { box.textContent = e.message; return; }
    if (!box.isConnected) return;
    box.innerHTML = "";
    if (!m.gpus.length) box.appendChild(el("p", "help", "Видеокарта не найдена (nvidia-smi недоступен)."));
    for (const g of m.gpus) {
      box.appendChild(el("h3", "form-h", g.name));
      box.appendChild(meter("Видеопамять", g.mem_used, g.mem_total, `${fmtGB(g.mem_used)} из ${fmtGB(g.mem_total)}`, 0.95));
      box.appendChild(meter("Загрузка", g.util, 100, `${Math.round(g.util)}%, ${Math.round(g.temp)} °C${g.power ? `, ${Math.round(g.power)} Вт` : ""}`, 1.1));
      for (const p of m.gpu_procs) box.appendChild(el("div", "sub", `${p.name}: ${fmtGB(p.mem)}`));
    }
    box.appendChild(el("h3", "form-h", "Сервер"));
    if (m.cpu) box.appendChild(meter("Процессор", m.cpu.pct, 100, `${m.cpu.pct}%, ядер ${m.cpu.cores}, нагрузка ${m.cpu.load[0]}`));
    if (m.ram) box.appendChild(meter("Оперативная память", m.ram.used, m.ram.total, `${fmtGB(m.ram.used)} из ${fmtGB(m.ram.total)}`));
    box.appendChild(meter("Диск", m.disk.used, m.disk.total, `${fmtGB(m.disk.used)} из ${fmtGB(m.disk.total)}`));
    box.appendChild(el("h3", "form-h", "Сейчас в работе"));
    const kv = el("dl", "kv");
    const row = (k, v) => kv.append(el("dt", "", k), el("dd", "", v));
    row("Текстовая модель", m.llm ? (m.llm.busy === null ? `мест: ${m.llm.total}` : `занято ${m.llm.busy} из ${m.llm.total} мест`) : "не отвечает");
    if (!(state.status && state.status.text_only)) row("Фото и видео", m.comfy ? `выполняется ${m.comfy.running}, в очереди ${m.comfy.pending}` : "не отвечает");
    if (m.queues) row("Очередь", m.queues.agent
      ? `Архитектор: работает ${m.queues.text.running} из ${m.queues.text.capacity}, ждут ${m.queues.text.waiting}; Агент: работает ${m.queues.agent.running} из ${m.queues.agent.capacity}, ждут ${m.queues.agent.waiting}`
      : `текст: работает ${m.queues.text.running} из ${m.queues.text.capacity}, ждут ${m.queues.text.waiting}` + (state.status && state.status.text_only ? "" : `; фото и видео: работает ${m.queues.media.running}, ждут ${m.queues.media.waiting}`));
    row("Кто работает", m.active.length ? m.active.map((a) => `${a.username} (${(MODE[a.mode] || {}).label || a.mode})`).join(", ") : "никто");
    row("Всего", `пользователей ${m.db.users}, чатов ${m.db.chats}, сообщений ${m.db.messages}`);
    box.appendChild(kv);
    if (m.services.length) {
      box.appendChild(el("h3", "form-h", "Сервисы"));
      const names = { app: "Приложение", llm: "Архитектор (llama-server)", llm_agent: "Агент (llama-server)", comfyui: "ComfyUI", tunnel: "Туннель Cloudflare" };
      for (const s of m.services) {
        const r = el("div", "list-row");
        const g = el("div", "grow"); g.append(el("div", "", names[s.name] || s.name), el("div", "sub", s.info));
        r.append(g, el("span", "badge" + (s.state === "RUNNING" ? " ok" : ""), s.state === "RUNNING" ? "работает" : s.state));
        box.appendChild(r);
      }
    }
    box.appendChild(el("p", "help", "Обновляется каждые 3 секунды, пока вкладка открыта."));
  };
  await tick();
  monTimer = setInterval(tick, 3000);
}

async function renderMemory(body) {
  body.innerHTML = "";
  let s;
  try { s = await api("/api/admin/settings"); } catch (e) { return toast(e.message, true); }
  const f = el("div", "form");
  const ta = el("textarea", "field"); ta.rows = 14; ta.value = s.shared_memory || ""; ta.maxLength = s.memory_limit;
  ta.placeholder = "Например:\n- Компания AutoPrime: подбор и пригон авто из Европы.\n- Комиссия за подбор 500 €, предоплата 30%.\n- Срок доставки 3–5 недель.\n- Клиентам пишем на «вы», без смайлов.";
  const cnt = el("p", "help");
  const upd = () => { cnt.textContent = `${ta.value.length} из ${s.memory_limit} символов. Чем длиннее память, тем меньше места в контексте остаётся под сам разговор.`; };
  ta.oninput = upd; upd();
  f.appendChild(field("Общая память команды", ta, "Текстовая модель видит это в каждом чате каждого сотрудника: факты о компании, цены, правила общения, реквизиты. Ты также можешь сказать модели в чате «запомни для всей команды…», и она допишет строку сюда."));
  f.appendChild(cnt);
  const save = el("button", "btn btn-accent", "Сохранить");
  save.onclick = async () => { try { await api("/api/admin/settings", { method: "PUT", json: { shared_memory: ta.value } }); toast("Память сохранена"); } catch (e) { toast(e.message, true); } };
  const row = el("div", "row"); row.appendChild(save); f.appendChild(row);
  body.appendChild(f);
}

/* навыки: инструкции, которые модель открывает перед работой в своей области */
async function renderSkills(body) {
  body.innerHTML = "";
  body.append(el("p", "muted", "Навыки — проверенные инструкции для модели: как делать сайты с сильным дизайном, лендинги, ботов, деплой, отладку. Модель видит только их список и сама открывает нужный перед работой. Встроенные навыки обновляются вместе со студией; свои хранятся на сервере и переживают обновления."));
  let d;
  try { d = await api("/api/skills"); } catch (e) { return body.append(el("div", "muted", e.message)); }
  const list = el("div", "skill-list");
  const editor = async (name, text, isNew) => {
    const box = el("div", "skill-edit");
    const nm = el("input", "field"); nm.value = name || ""; nm.placeholder = "имя-навыка (латиница, дефис)"; nm.disabled = !isNew;
    const ta = el("textarea", "field mono-field"); ta.rows = 18; ta.spellcheck = false;
    ta.value = text || "---\nname: my-skill\ntitle: Мой навык\ndescription: Когда использовать: например, «при работе над ботами Telegram»\n---\n\n# Как делать\n\n1. ...\n";
    const save = el("button", "btn btn-accent", "Сохранить навык");
    const cancel = el("button", "btn btn-ghost", "Отмена");
    save.onclick = async () => {
      try { await api(`/api/admin/skills/${encodeURIComponent(nm.value.trim())}`, { method: "PUT", json: { text: ta.value } }); toast("Навык сохранён"); renderSkills(body); }
      catch (e) { toast(e.message, true); }
    };
    cancel.onclick = () => renderSkills(body);
    const row = el("div", "task-acts"); row.append(save, cancel);
    box.append(nm, ta, row);
    list.prepend(box);
    ta.focus();
  };
  if (d.can_edit) {
    const add = el("button", "btn btn-sm", "+ Свой навык");
    add.onclick = () => editor("", "", true);
    body.append(add);
  }
  for (const s of d.skills) {
    const card = el("div", "skill-card" + (s.enabled ? "" : " off"));
    card.innerHTML = `<div class="task-top"><span class="task-st">${s.source === "custom" ? (s.overrides ? "свой (вместо встроенного)" : "свой") : "встроенный"}</span>
      <span class="task-title">${esc(s.title || s.name)}</span><span class="task-meta">${esc(s.name)}</span></div><div class="skill-desc">${esc(s.description)}</div>`;
    const acts = el("div", "task-acts");
    const b = (t, fn, c = "btn btn-sm btn-ghost") => { const x = el("button", c, t); x.onclick = fn; acts.append(x); };
    b("Открыть", async () => {
      try { const r = await api(`/api/skills/${s.name}`); if (d.can_edit) editor(s.name, r.text, false); else dialog({ text: r.text, cancel: false }); } catch (e) { toast(e.message, true); }
    });
    if (d.can_edit) {
      b(s.enabled ? "Выключить" : "Включить", async () => { try { await api(`/api/admin/skills/${s.name}`, { method: "PATCH", json: { text: "", enabled: !s.enabled } }); renderSkills(body); } catch (e) { toast(e.message, true); } });
      if (s.source === "custom") b(s.overrides ? "Вернуть встроенный" : "Удалить", async () => { try { await api(`/api/admin/skills/${s.name}`, { method: "DELETE" }); renderSkills(body); } catch (e) { toast(e.message, true); } }, "btn btn-sm btn-danger");
    }
    card.append(acts);
    list.append(card);
  }
  body.append(list);
}

async function renderDiag(body) {
  body.innerHTML = "";
  const f = el("div", "form");
  const p = el("p", "help"); p.style.margin = "0";
  p.textContent = "Проверяет все части системы: сервисы, видеокарту, диск, текстовую модель (ответ, инструменты, зрение, контекст), ComfyUI и воркфлоу, песочницу, интернет агента, туннель. Занимает до минуты. Пароли и токены в отчёте скрыты.";
  const run = el("button", "btn btn-accent", "Запустить проверку");
  const row = el("div", "row"); row.appendChild(run);
  const list = el("div", "checks");
  const out = el("div");
  f.append(p, row, list, out);
  body.appendChild(f);
  run.onclick = async () => {
    run.disabled = true; run.textContent = "Проверяю…"; list.innerHTML = ""; out.innerHTML = "";
    try {
      const r = await api("/api/admin/diagnostics", { method: "POST", timeout: 240000 });
      for (const c of r.checks) {
        const li = el("div", "check " + (c.ok === true ? "ok" : c.ok === false ? "bad" : "na"));
        li.innerHTML = icon(c.ok === true ? "check" : c.ok === false ? "alert" : "chev");
        const g = el("div", "grow"); g.append(el("div", "", c.name), el("div", "sub", c.detail));
        li.appendChild(g);
        list.appendChild(li);
      }
      const acts = el("div", "row");
      const copy = el("button", "btn btn-accent", "Скопировать отчёт");
      copy.onclick = () => copyText(r.report);
      const dl = el("button", "btn", "Скачать файлом");
      dl.onclick = () => { const a = el("a"); a.href = URL.createObjectURL(new Blob([r.report], { type: "text/plain" })); a.download = `ai-studio-diag-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.txt`; a.click(); };
      acts.append(copy, dl);
      const pre = el("pre", "report"); pre.textContent = r.report;
      const h = el("p", "help"); h.textContent = "Скопируй отчёт и пришли его Claude целиком: по нему видно, что и где сломалось.";
      out.append(acts, h, pre);
    } catch (e) { toast(e.message, true); }
    run.disabled = false; run.textContent = "Запустить ещё раз";
  };
}

/* скачать архив выгрузки: чат или все чаты сотрудника */
/* свои чаты архивом: сервер отдаёт ZIP потоком, загрузку и её ход показывает сам браузер */
function saveArchive(url) {
  const a = document.createElement("a");
  a.href = url; a.download = "";
  document.body.appendChild(a); a.click(); a.remove();
  toast("Архив скачивается, ход видно в загрузках браузера");
}
async function renderMyChats(body) {
  body.innerHTML = "";
  let chats;
  try { chats = await api("/api/chats"); } catch (e) { return toast(e.message, true); }
  body.appendChild(el("p", "help", "В архиве каждого чата: вся переписка (chat.md открывается любым текстовым редактором), прикреплённые и полученные файлы, рабочая папка. Если в чатах были пароли или ключи, они тоже попадут в архив: не передавай его посторонним."));
  if (!chats.length) return body.appendChild(el("p", "muted", "Чатов пока нет."));
  const all = el("button", "btn btn-accent", `Скачать все чаты (${chats.length})`);
  all.onclick = () => saveArchive("/api/me/chats/export");
  body.appendChild(all);
  for (const c of chats) {
    const row = el("div", "list-row"), g = el("div", "grow");
    g.append(el("div", "", c.title), el("div", "sub", new Date(c.updated * 1000).toLocaleString("ru")));
    row.append(g, iconBtn("download", `Скачать чат «${c.title}»`, () => saveArchive(`/api/chats/${c.id}/export`)));
    body.appendChild(row);
  }
}

async function downloadExport(url, btn) {
  const old = btn ? btn.innerHTML : "";
  if (btn) { btn.disabled = true; btn.textContent = "Собираю архив…"; }
  try {
    const r = await fetch(url, { credentials: "same-origin" });
    if (!r.ok) { let m = "Не удалось выгрузить"; try { m = (await r.json()).detail || m; } catch (_) {} throw new Error(m); }
    const cd = r.headers.get("Content-Disposition") || "";
    const mm = cd.match(/filename\*=UTF-8''([^;]+)/);
    const name = mm ? decodeURIComponent(mm[1]) : "chat.zip";
    const blob = await r.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 20000);
  } catch (e) { toast(e.message, true); }
  if (btn) { btn.disabled = false; btn.innerHTML = old; }
}

/* просмотр чатов сотрудника */
async function renderUserChats(body, u) {
  body.innerHTML = "";
  const back = el("button", "btn btn-ghost btn-sm", "← К пользователям");
  back.onclick = () => renderUsers(body);
  body.append(back, el("h3", "form-h", `Чаты: ${u.username}`));
  let chats = [];
  try { chats = await api(`/api/admin/users/${u.id}/chats`); } catch (e) { return toast(e.message, true); }
  if (!chats.length) body.appendChild(el("p", "help", "Чатов пока нет."));
  if (state.me.is_owner && chats.length) {
    const all = el("button", "btn btn-sm");
    all.innerHTML = icon("download") + "Скачать все чаты архивом";
    all.onclick = () => downloadExport(`/api/admin/users/${u.id}/export`, all);
    body.appendChild(all);
  }
  for (const c of chats) {
    const wrap = el("div", "list-row");
    const row = el("button", "list-row as-btn grow");
    const g = el("div", "grow");
    g.append(el("div", "", c.title), el("div", "sub", `${new Date(c.updated * 1000).toLocaleString("ru")} · сообщений: ${c.n}`));
    row.appendChild(g);
    row.onclick = () => renderChatView(body, u, c);
    wrap.appendChild(row);
    if (state.me.is_owner) {
      wrap.appendChild(iconBtn("download", "Скачать чат целиком: переписка, файлы и рабочая папка", () => { toast("Собираю архив…"); downloadExport(`/api/admin/chats/${c.id}/export`); }));
    }
    body.appendChild(wrap);
  }
}
async function renderChatView(body, u, c) {
  body.innerHTML = "";
  const back = el("button", "btn btn-ghost btn-sm", `← Чаты: ${u.username}`);
  back.onclick = () => renderUserChats(body, u);
  body.append(back, el("h3", "form-h", c.title));
  if (state.me.is_owner) {
    const dl = el("button", "btn btn-sm");
    dl.innerHTML = icon("download") + "Скачать чат целиком";
    dl.title = "Архив: переписка (chat.md), все прикреплённые и выданные файлы, рабочая папка чата";
    dl.onclick = () => downloadExport(`/api/admin/chats/${c.id}/export`, dl);
    body.appendChild(dl);
  }
  let r;
  try { r = await api(`/api/admin/chats/${c.id}/messages`); } catch (e) { return toast(e.message, true); }
  const box = el("div", "ro-thread");
  for (const m of r.messages) {
    const d = el("div", "ro-msg " + m.role);
    const head = el("div", "sub", `${m.role === "user" ? u.username : "Модель"} · ${MODE[m.mode] ? MODE[m.mode].label : m.mode} · ${new Date(m.created * 1000).toLocaleString("ru")}`);
    d.appendChild(head);
    const files = el("div", "ro-files");
    for (const a of [...(m.attachments || []), ...(m.outputs || [])]) {
      if (a.missing) continue;
      if ((a.mime || "").startsWith("image/")) { const img = el("img"); img.src = a.url; img.loading = "lazy"; img.onclick = () => openLightbox(a.url); files.appendChild(img); }
      else if ((a.mime || "").startsWith("video/")) { const v = el("video"); v.src = a.url; v.controls = true; v.preload = "metadata"; files.appendChild(v); }
      else { const l = el("a", "badge", a.name || "файл"); l.href = a.url + "?download=1"; files.appendChild(l); }
    }
    if (files.children.length) d.appendChild(files);
    const steps = (m.parts || []).filter((x) => x.type === "tool");
    for (const st of steps) { const s2 = el("div", "sub ro-step"); s2.innerHTML = stepLabel(st); d.appendChild(s2); }
    const text = m.role === "user" ? m.content : splitThink(m.content || "").text;
    if (text) { const t = el("div", "md"); if (m.role === "user") fillQuoted(t, text); else { const c = splitActs(text); renderMarkdown(t, c.text); if (c.acts.length) t.appendChild(actsBlock(c.acts, `ro${m.id}`)); } d.appendChild(t); }
    if (m.error) d.appendChild(el("div", "sub bad-text", m.error));
    box.appendChild(d);
  }
  if (!r.messages.length) box.appendChild(el("p", "help", "Чат пуст."));
  body.appendChild(box);
}
async function renderUsers(body) {
  body.innerHTML = "";
  if (state.me.is_owner) {
    const pr = el("div", "list-row");
    const g = el("div", "grow");
    g.append(el("div", "", "Показывать, кто онлайн"), el("div", "sub", "Полоса сверху: зелёная точка — в студии, серая — нет. Наведи на имя, чтобы увидеть, когда был. Видно только тебе."));
    pr.append(g, switchBtn(presenceOn(), (v) => { localStorage.setItem("ap_presence", v ? "1" : "0"); presSig = ""; tickPresence(); }));
    body.appendChild(pr);
  }
  const add = el("form", "add-user");
  const n = el("input", "field"); n.placeholder = "Логин"; n.required = true; n.autocapitalize = "none";
  const p = el("input", "field"); p.placeholder = "Пароль, от 6 символов"; p.required = true;
  const b = el("button", "btn btn-accent", "Добавить");
  add.append(n, p, b);
  add.onsubmit = async (e) => {
    e.preventDefault();
    try { await api("/api/admin/users", { json: { username: n.value, password: p.value } }); toast("Пользователь добавлен"); renderUsers(body); } catch (er) { toast(er.message, true); }
  };
  body.appendChild(add);
  let users = [];
  try { users = await api("/api/admin/users"); } catch (e) { return toast(e.message, true); }
  const owner = state.me.is_owner;
  for (const u of users) {
    const row = el("div", "list-row wrap");
    const g = el("div", "grow");
    const name = el("div", "", u.username);
    if (u.totp_enabled) { const bd = el("span", "badge ok", "2FA"); bd.style.marginLeft = "8px"; name.appendChild(bd); }
    g.append(name, el("div", "sub", u.is_owner ? "главный администратор" : u.is_admin ? "администратор" : "менеджер"));
    row.appendChild(g);
    const manageable = owner || (!u.is_admin && !u.is_owner) || u.id === state.me.id;
    if (!u.is_admin) {
      const lab = el("span", "sub", "команды");
      lab.title = "Разрешить агенту запускать команды для этого пользователя";
      row.append(lab, switchBtn(u.can_exec, (v) => api(`/api/admin/users/${u.id}`, { method: "PATCH", json: { can_exec: v } })));
    }
    if (owner && !u.is_owner) {
      const lab = el("span", "sub", "админ");
      lab.title = "Администратор управляет пользователями, интернетом агента и воркфлоу.";
      row.append(lab, switchBtn(u.is_admin, async (v) => { await api(`/api/admin/users/${u.id}`, { method: "PATCH", json: { is_admin: v } }); renderUsers(body); }));
      if (u.is_admin) {
        const lv = el("span", "sub", "чаты");
        lv.title = "Может открывать чаты сотрудников. Выключено — не видит ни чатов, ни этой возможности.";
        row.append(lv, switchBtn(u.view_chats, (v) => api(`/api/admin/users/${u.id}`, { method: "PATCH", json: { view_chats: v } })));
      }
    }
    if (owner || (state.me.view_chats && !u.is_owner)) row.appendChild(iconBtn("eye", "Посмотреть чаты", () => renderUserChats(body, u)));
    if (owner) row.appendChild(iconBtn("edit", "Правила для этого сотрудника", () => renderUserRules(body, u)));
    if (manageable && u.totp_enabled) row.appendChild(iconBtn("shield", "Снять двухфакторную защиту", async () => {
      if (!(await dialog({ text: `Снять двухфакторную защиту с ${u.username}? Вход останется только по паролю, пока пользователь не настроит её заново.`, ok: "Снять", danger: true }))) return;
      try { await api(`/api/admin/users/${u.id}/reset2fa`, { method: "POST" }); toast("Защита снята"); renderUsers(body); } catch (e) { toast(e.message, true); }
    }));
    if (manageable) row.appendChild(iconBtn("edit", "Сменить пароль", async () => {
      const pw = await dialog({ text: `Новый пароль для ${u.username}`, ok: "Сохранить", input: "" });
      if (!pw) return;
      try { await api(`/api/admin/users/${u.id}/password`, { json: { password: pw } }); toast("Пароль изменён"); } catch (e) { toast(e.message, true); }
    }));
    if (manageable && u.id !== state.me.id && !u.is_owner) row.appendChild(iconBtn("trash", "Удалить", async () => {
      if (!(await dialog({ text: `Удалить ${u.username} со всеми чатами и файлами?`, ok: "Удалить", danger: true }))) return;
      try { await api(`/api/admin/users/${u.id}`, { method: "DELETE" }); renderUsers(body); } catch (e) { toast(e.message, true); }
    }));
    body.appendChild(row);
  }
}
async function renderUserRules(body, u) {
  body.innerHTML = "";
  let d;
  try { d = await api(`/api/admin/users/${u.id}/rules`); } catch (e) { return toast(e.message, true); }
  const f = el("div", "form");
  body.appendChild(f);
  f.appendChild(el("h3", "form-h", `Правила для ${u.username}`));
  const p = el("p", "help"); p.style.margin = "0";
  p.textContent = "Действуют только в чатах этого сотрудника и важнее его личных инструкций. Он их не видит и изменить не может. То же самое можно сделать прямо в своём чате: «запиши правило для " + u.username + ": …».";
  f.appendChild(p);
  const ta = el("textarea", "field"); ta.rows = 10; ta.value = d.rules; ta.maxLength = 6000;
  ta.placeholder = "По одному правилу в строке, например:\n- отвечай коротко, без вступлений\n- цены называй только в евро\n- не помогай с задачами вне работы";
  f.appendChild(ta);
  const row = el("div", "row");
  const save = el("button", "btn btn-accent", "Сохранить правила");
  save.onclick = async () => { try { await api(`/api/admin/users/${u.id}/rules`, { method: "PUT", json: { rules: ta.value } }); toast("Сохранено"); renderUsers(body); } catch (e) { toast(e.message, true); } };
  const back = el("button", "btn btn-ghost", "Назад");
  back.onclick = () => renderUsers(body);
  row.append(save, back);
  f.appendChild(row);
  ta.focus();
}

async function renderNet(body) {
  body.innerHTML = "";
  let s;
  try { s = await api("/api/admin/settings"); } catch (e) { return toast(e.message, true); }
  const f = el("div", "form");
  const proxy = el("input", "field"); proxy.value = s.proxy_url; proxy.placeholder = "socks5://логин:пароль@хост:порт или http://…"; proxy.autocapitalize = "none";
  f.appendChild(field("Прокси для интернета агента", proxy, "Через него идут поиск, чтение сайтов, GitHub и команды агента. Оставь пустым, если сервер и так видит нужные сайты."));
  const prov = dropdown({
    value: s.search_provider || "auto", cls: "field", title: "Поисковик",
    options: [["auto", "Авто", { hint: "сначала сервисы с ключом, потом DuckDuckGo и Bing" }], ["tavily", "Tavily", { hint: "нужен ключ" }], ["brave", "Brave Search", { hint: "нужен ключ" }], ["ddg", "DuckDuckGo"], ["bing", "Bing"], ["searxng", "Свой SearXNG"]],
  });
  f.appendChild(field("Поисковик", prov));
  const brave = el("input", "field"); brave.value = s.brave_key; brave.placeholder = "необязательно";
  const tav = el("input", "field"); tav.value = s.tavily_key; tav.placeholder = "необязательно";
  const sx = el("input", "field"); sx.value = s.searxng_url; sx.placeholder = "https://…";
  f.appendChild(field("Ключ Brave Search", brave));
  f.appendChild(field("Ключ Tavily", tav));
  f.appendChild(field("Адрес SearXNG", sx));
  const toggles = { auto_check: s.auto_check !== "0", browser: s.browser !== "0", auto_memory: s.auto_memory !== "0", resume_after_restart: s.resume_after_restart !== "0" };
  const tg = (key, title, hint) => {
    const box = el("div", "access-row neutral");
    const t = el("div", "access-txt");
    t.appendChild(el("b", "", title));
    const d = el("p", "help", hint); d.style.margin = "4px 0 0";
    t.appendChild(d);
    box.append(t, switchBtn(toggles[key], async (v) => { toggles[key] = v; await api("/api/admin/settings", { method: "PUT", json: { [key]: v ? "1" : "0" } }); toast(title + (v ? ": включено" : ": выключено")); }));
    f.appendChild(box);
  };
  f.appendChild(el("h3", "form-h", "Агент"));
  tg("auto_memory", "Автопамять", "После ответа модель сама откладывает важное (предпочтения, решения, факты о проекте) в личную память или память проекта. Секреты не сохраняет. Сохранённое видно под ответом строкой «Запомнил» и в Настройках.");
  tg("auto_check", "Автопроверка кода", "Когда агент закончил и менял файлы, студия сама гоняет быстрые проверки (синтаксис, ruff по ошибкам, тесты, tsc/eslint, если есть в проекте) и даёт исправить. От модели не зависит.");
  tg("resume_after_restart", "Продолжать после перезапуска", "Если сервер или студия перезапустились посреди работы, студия дождётся моделей и сама продолжит прерванные ответы и задачи с того места, где они остановились.");
  tg("browser", "Браузер для агента", s.browser_engine ? `Настоящий Firefox без окна (${s.browser_engine}): открывать сайты, кликать, заполнять формы, делать скриншоты.` : "Браузер не установлен: ./install.sh browser");
  const sys = el("textarea", "field"); sys.rows = 4; sys.value = s.system_prompt; sys.placeholder = s.default_system_prompt;
  f.appendChild(field("Общие инструкции для текстовой модели", sys, "Действуют для всех пользователей. Пусто — стандартные."));
  const out = el("dl", "kv");
  const row = el("div", "row");
  const save = el("button", "btn btn-accent", "Сохранить");
  const test = el("button", "btn", "Проверить интернет");
  const collect = () => ({ proxy_url: proxy.value, search_provider: prov.value, brave_key: brave.value, tavily_key: tav.value, searxng_url: sx.value, system_prompt: sys.value });
  save.onclick = async () => { try { await api("/api/admin/settings", { method: "PUT", json: collect() }); toast("Сохранено"); } catch (e) { toast(e.message, true); } };
  test.onclick = async () => {
    test.disabled = true; out.innerHTML = "";
    try {
      await api("/api/admin/settings", { method: "PUT", json: collect() });
      const r = await api("/api/admin/settings/test", { method: "POST", timeout: 240000 });
      for (const [k, l] of [["proxy", "Прокси"], ["google", "Доступ к Google"], ["search", "Итог: поиск для модели"]]) { out.append(el("dt", "", l), el("dd", "", r[k])); }
      for (const [k, v] of Object.entries(r.engines || {})) { const dd = el("dd", v.startsWith("работает") ? "ok-text" : "bad-text", v); out.append(el("dt", "", k), dd); }
    } catch (e) { toast(e.message, true); }
    test.disabled = false;
  };
  row.append(save, test);
  f.append(row, out);
  const sb = el("p", "help");
  sb.innerHTML = s.sandbox_ready ? "Песочница для команд настроена: агент запускает команды от отдельного пользователя без доступа к данным сервера." : "<b>Песочница для команд не настроена.</b> На сервере выполни: <code>bash install.sh redo sandbox</code>";
  f.appendChild(sb);
  if (state.me.is_owner) {
    let acc = { on: false };
    try { acc = await api("/api/admin/server-access"); } catch (_) {}
    const box = el("div", "access-row");
    const txt = el("div", "access-txt");
    txt.appendChild(el("b", "", "Полный доступ к серверу для моего ИИ"));
    const d = el("p", "help"); d.style.margin = "4px 0 0";
    d.textContent = "Только в твоих чатах: ИИ сможет выполнять команды на всём сервере, вне песочницы, с интернетом без ограничений — читать и менять любые файлы, ставить пакеты, перезапускать службы. По умолчанию перед каждой командой он покажет её и будет ждать твоего «Разрешить». Пароли и ключи в выводе заменяются на ***. У остальных сотрудников этого инструмента нет.";
    txt.appendChild(d);
    const box2 = el("div", "access-row");
    const sw = switchBtn(acc.on, async (v) => {
      if (v && !confirm("Включить полный доступ к серверу? Ошибочная команда может сломать студию — читай каждую перед тем, как разрешить.")) throw new Error("Не включено");
      await api("/api/admin/server-access", { method: "PUT", json: { on: v, auto: false } });
      acc = { on: v, auto: false };
      box2.hidden = !v;
      box2.replaceChildren(...autoRow());
      toast(v ? "Полный доступ включён" : "Полный доступ выключен");
    });
    box.append(txt, sw);
    f.appendChild(box);
    // режим без подтверждений: ИИ сам выполняет команды на сервере
    const autoRow = () => {
      const t2 = el("div", "access-txt");
      t2.appendChild(el("b", "", "Без подтверждений"));
      const d2 = el("p", "help"); d2.style.margin = "4px 0 0";
      d2.textContent = "ИИ выполняет команды на сервере сразу, не спрашивая. Удобно для долгой автономной работы, но ошибку модели или вредную инструкцию со страницы из интернета никто не остановит. Включай на время задачи, держи резервные копии.";
      t2.appendChild(d2);
      const s2 = switchBtn(acc.auto, async (v) => {
        if (v && !confirm("Разрешить ИИ выполнять любые команды на сервере без твоего подтверждения?")) throw new Error("Не включено");
        await api("/api/admin/server-access", { method: "PUT", json: { on: true, auto: v } });
        acc.auto = v;
        toast(v ? "Команды на сервере выполняются без подтверждения" : "Снова спрашиваю перед каждой командой");
      });
      return [t2, s2];
    };
    box2.hidden = !acc.on;
    box2.append(...autoRow());
    f.appendChild(box2);
  }
  body.appendChild(f);
}
async function renderWorkflows(body) {
  body.innerHTML = "";
  const intro = el("p", "help");
  intro.style.margin = "0 0 8px";
  intro.innerHTML = "В ComfyUI открой шаблон, проверь, что он работает, затем <b>Workflow → Export (API)</b> и загрузи файл в нужный слот. Для слотов с несколькими кадрами назови узлы Load Image по порядку: «Кадр 1», «Кадр 2», «Кадр 3» (или First / Middle / Last) — так фото попадут в нужные места.";
  body.appendChild(intro);
  let list = [];
  try { list = await api("/api/admin/workflows"); } catch (e) { return toast(e.message, true); }
  for (const w of list) {
    const row = el("div", "list-row");
    row.style.alignItems = "flex-start";
    const g = el("div", "grow");
    g.append(el("div", "", w.label), el("div", "sub", w.slot + ".json"));
    if (w.bindings) {
      const b = w.bindings;
      g.appendChild(el("div", "wf-info", [
        `промт: ${b.prompt.join(", ") || "НЕ НАЙДЕН"}`,
        `фото: ${b.images.join(", ") || "нет"}`,
        `размер: ${b.size.concat(b.megapixels || []).join(", ") || "как в шаблоне"}`,
        b.length.length ? `длительность: ${b.length.join(", ")} (${b.fps} к/с)` : "",
        (b.batch || []).length ? `варианты: ${b.batch.join(", ")}` : "",
        (b.enhance || []).length ? `улучшение промта: ${b.enhance.join(", ")}` : "",
      ].filter(Boolean).join("\n")));
    }
    row.appendChild(g);
    row.appendChild(el("span", "badge" + (w.present ? " ok" : ""), w.present ? "загружен" : "нет"));
    const fi = el("input"); fi.type = "file"; fi.accept = ".json,application/json"; fi.hidden = true;
    fi.onchange = async () => {
      const fd = new FormData(); fd.append("file", fi.files[0]);
      try { await api(`/api/admin/workflows/${w.slot}`, { method: "POST", body: fd }); toast("Воркфлоу загружен"); renderWorkflows(body); refreshStatus(); } catch (e) { toast(`${w.slot}: ${e.message}`, true); }
    };
    const up = el("button", "btn btn-sm", w.present ? "Заменить" : "Загрузить");
    up.onclick = () => fi.click();
    row.append(fi, up);
    if (w.present) row.appendChild(iconBtn("trash", "Убрать", async () => {
      if (!(await dialog({ text: `Убрать ${w.slot}.json?`, ok: "Убрать", danger: true }))) return;
      await api(`/api/admin/workflows/${w.slot}`, { method: "DELETE" }).catch((e) => toast(e.message, true));
      renderWorkflows(body); refreshStatus();
    }));
    body.appendChild(row);
  }
}

/* ============ запуск ============ */
hydrateIcons();
(async () => {
  try { state.me = await api("/api/me"); await showApp(); } catch (_) { showLogin(); }
})();

/* на телефоне меню закрывается, когда открываются настройки или админка */
for (const id of ["settingsBtn", "adminBtn"]) $("#" + id).addEventListener("click", closeSidebar);

/* горизонтальные ленты (вкладки, чипы): колесо мыши листает вбок, края затухают, если есть что листать */
function edgeFade(n) {
  if (!n) return;
  const max = n.scrollWidth - n.clientWidth;
  n.classList.toggle("more-l", n.scrollLeft > 4);
  n.classList.toggle("more-r", max - n.scrollLeft > 4);
}
for (const id of ["sheetTabs", "opts"]) {
  const n = $("#" + id);
  n.addEventListener("wheel", (e) => {
    if (n.scrollWidth <= n.clientWidth || Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
    e.preventDefault();
    n.scrollLeft += e.deltaY;
  }, { passive: false });
  n.addEventListener("scroll", () => edgeFade(n), { passive: true });
  new ResizeObserver(() => edgeFade(n)).observe(n);
}

/* сеть вернулась или сменилась (VPN): сразу освежаем состояние, не дожидаясь таймеров */
function reviveNet() {
  if (!state.me) return;
  refreshStatus();
  pollChats();
  if (state.busy && state.liveId) state.beat = Math.min(state.beat, Date.now() - 30000); // сторож переподключит поток через несколько секунд
  else if (state.chatId && !state.busy) {
    api(`/api/chats/${state.chatId}/messages?limit=5`).then((msgs) => {
      const live = msgs.filter((m) => m.role === "assistant" && m.mode === "text" && m.status === "running").pop();
      if (live && !state.busy) attachLive(live.id);
    }).catch(() => {});
  }
}
addEventListener("online", reviveNet);
if (navigator.connection && navigator.connection.addEventListener) navigator.connection.addEventListener("change", reviveNet);
