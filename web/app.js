// Job Radar — dependency-free single-page UI (shell, Today, Jobs, Pipeline, Add, Runs, Settings).
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
async function api(path, opts = {}) {
  let r;
  try { r = await fetch(path, { ...opts, headers: { "Content-Type": "application/json", "X-JR": "1", ...(opts.headers || {}) } }); }
  catch { throw new TypeError("Job Radar can't be reached. Check your internet connection and try again."); } // a TypeError always means the connection
  if (r.status === 401 && !path.startsWith("/api/login")) { sessionStorage.setItem("jr.back", location.hash); location.href = "/login"; throw new Error("Please sign in"); }
  if (!r.ok) {
    const t = await r.text();
    let msg = t || r.statusText;
    try { const j = JSON.parse(t); msg = typeof j.detail === "string" ? j.detail : Array.isArray(j.detail) ? j.detail.map((d) => `${String(d.loc?.at(-1) ?? "").replace(/_/g, " ")}: ${d.msg}`).join(". ") : JSON.stringify(j.detail); }
    catch (_) { if (r.status >= 500 || /^\s*</.test(t)) msg = "Something went wrong in Job Radar. Try again in a minute."; }
    throw new Error(msg);
  }
  const ct = r.headers.get("content-type") || "";
  return ct.includes("application/json") ? r.json() : r;
}
const fmtDate = (iso) => (iso ? new Date(iso).toLocaleString("en-CA", { timeZone: "America/Toronto", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");
function ago(iso) {
  if (!iso) return "";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 0) { const f = -s; return f < 3600 ? `in ${Math.round(f / 60)}m` : f < 86400 ? `in ${Math.round(f / 3600)}h` : `in ${Math.round(f / 86400)}d`; }
  return s < 60 ? "just now" : s < 3600 ? `${Math.round(s / 60)}m ago` : s < 86400 ? `${Math.round(s / 3600)}h ago` : s < 86400 * 30 ? `${Math.round(s / 86400)}d ago` : fmtDate(iso);
}
const TRACK = { A: "Quant", B: "SWE / Data", C: "IT", null: "—" };
const ELIG = { ok: "Eligible", unclear: "Check eligibility", no: "Not eligible" };
const VIEW = (() => { try { return JSON.parse(localStorage.getItem("jr.view") || "{}"); } catch { return {}; } })(); // the Jobs filters, remembered on this device
const viewNow = () => ({ tab: state.tab, kind: state.kind, onlyNew: state.onlyNew, showInelig: state.showInelig, hideApplied: !!state.hideApplied, posted: state.posted, sort: state.sort });
// The filters and the theme are also kept with the account, so the Mac and the website open the same way.
const shared = { known: "", theme: null };
const shareView = () => {
  const v = { ...viewNow(), theme: shared.theme }, text = JSON.stringify(v);
  if (text === shared.known) return;
  shared.known = text;
  post("/api/view", v).catch(() => { shared.known = ""; }); // sent again with the next change
};
const saveView = () => { localStorage.setItem("jr.view", JSON.stringify(viewNow())); shareView(); };
// What the account has wins. Until it has anything, the filters this browser remembers are sent.
async function loadView() {
  const asked = shared.known, v = (state.me = await api("/api/me")).view;
  if (shared.known !== asked) return false; // changed here meanwhile
  const before = JSON.stringify(viewNow());
  if (v) {
    for (const k of Object.keys(viewNow())) if (k in v) state[k] = v[k];
    shared.theme = v.theme || null;
    if (v.theme && v.theme !== document.documentElement.dataset.theme) setTheme(v.theme);
  }
  shared.known = JSON.stringify({ ...viewNow(), theme: shared.theme });
  localStorage.setItem("jr.view", JSON.stringify(viewNow()));
  if (!v && Object.keys(VIEW).length) { shared.known = ""; shareView(); }
  return JSON.stringify(viewNow()) !== before;
}
const state = { tab: "top", kind: "", onlyNew: true, showInelig: false, hideApplied: false, posted: "", sort: "best", ...VIEW, q: "", undo: [], pipeView: "list", pipeGroup: "All", pipeSort: "recent", pipeQ: "", settingsTab: "keys", kIdx: -1, status: null };

// ---------------- icons (24px stroke) ----------------
const ICONS = {
  home: '<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V21h14V9.5"/><path d="M10 21v-6h4v6"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  plus: '<rect x="3" y="3" width="18" height="18" rx="4"/><path d="M12 8v8M8 12h8"/>',
  columns: '<rect x="3" y="4" width="5" height="16" rx="1.5"/><rect x="10" y="4" width="5" height="11" rx="1.5"/><rect x="17" y="4" width="4" height="7" rx="1.5"/>',
  file: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h6"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  target: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>',
  chart: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
  activity: '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
  help: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.2a2.6 2.6 0 0 1 5 .9c0 1.8-2.5 2.2-2.5 3.9M12 17h.01"/>',
  sliders: '<path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  moon: '<path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"/>',
  logout: '<path d="M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3"/><path d="M10 17l-5-5 5-5M5 12h11"/>',
  menu: '<path d="M4 6h16M4 12h16M4 18h16"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  ext: '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
  check: '<path d="m5 12 5 5 9-10"/>',
  bell: '<path d="M6 16V11a6 6 0 1 1 12 0v5l2 2H4z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
  mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m4 7 8 6 8-6"/>',
  people: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.8a3.5 3.5 0 0 1 0 6.4M18 14.2a6.5 6.5 0 0 1 3.5 5.8"/>',
  key: '<circle cx="8" cy="15" r="4"/><path d="m11 12 9-9M17 6l3 3M15 8l2 2"/>',
};
const icon = (n, size = 17) => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[n] || ""}</svg>`;

// ---------------- buttons ----------------
// Buttons in generated HTML name their action (data-do) and its values (data-a, data-b, data-c). Nothing in the page is ever run
// as code, so the server can forbid inline scripts altogether (Content-Security-Policy in app/security.py).
const N = (v) => Number(v);
const DO = {
  mailDone: (d) => mailDone(d),
  mailReject: (d) => mailReject(d),
  pipeReject: (d) => pipeReject(d),
  mailLink: (d) => mailLink(d),
  netFind: () => netFind(),
  netMore: (d) => netMore(d.a),
  netView: (d) => { state.netView = d.a; return netDraw(); },
  netSelect: d => { state.netActive = N(d.a); netDraw(); document.getElementById("np" + d.a)?.scrollIntoView({ block: "nearest" }); },
  netCopy: (d) => netCopy(N(d.a), d.b),
  netStatus: (d) => netStatus(N(d.a), d.b),
  netHunter: (d, el) => netHunter(N(d.a), el),
  netAddress: () => netAddress(),
  netAdd: (d) => netAdd(null, d.a ? { company: d.a, website: d.b } : {}),
  netSite: () => netSearch(state.netCo.name, $("#ncSite").value),
  netClose: () => { state.netCo = null; state.netQ = ""; return netDraw(); },
  netChoose: (d, el) => netChoose(N(d.a), el),
  ideasFind: () => netRun("People at new companies", "/api/network/suggest", { mode: state.netView }),
  ideasSkip: (d, el) => ideasSkip(N(d.a), el),
  ideasWrite: () => ideasWrite(),
  netAskHunter: (d, el) => netAskHunter(N(d.a), el),
  finderMail: (d, el) => finderMail(N(d.a), el),
  finderWrite: (d, el) => finderWrite(N(d.a), el),
  finderMore: () => finderSearch(true),
  finderOpen: (d) => finderOpen(d.a),
  netMet: (d) => netAdd(state.net.events.find((e) => e.id === N(d.a))),
  evMark: (d) => evMark(d.a, d.b),
  evWhy: (d) => { state.evWhy = d.a; return netDraw(); },
  evRefresh: (d, el) => evRefresh(el),
  evFollow: () => evFollow(),
  evDrop: async (d) => { await api(`/api/network/feeds/${encodeURIComponent(d.a)}`, { method: "DELETE" }); toast("Stopped following", "ok"); return pageNetwork(); },
  netMeteor: (d) => netMeteor(d.a),
  netSend: (d) => netSend(N(d.a)),
  netFollow: (d) => netFollow(N(d.a)),
  netLetGo: (d) => netLetGo(N(d.a)),
  netReplies: (d, el) => netReplies(el),
  netEmail: (d) => netEmail(N(d.a), d.b === "remove"),
  netEdit: async (d) => { const p = netPerson(d.a); await p.saving; if (p.saveError) return toast(p.saveError, "err"); p.edit = !p.edit; return netDraw(); },
  runNow: () => runNow(),
  tour: () => tour(),
  facts: () => { studio.tab = "facts"; studio.cur = null; location.hash = "#studio"; },
  shortcuts: () => shortcuts(),
  openApp: (d) => openApp(N(d.a)),
  openJob: (d) => openJob(N(d.a)),
  tailorFor: (d) => tailorFor(N(d.a)),
  coverFor: (d) => coverFor(N(d.a)),
  packetFor: (d) => packetFor(N(d.a)),
  reviewDoc: (d) => reviewDoc(N(d.a)),
  remConfirm: (d) => remConfirm(N(d.a)),
  remAct: (d) => remAct(N(d.a), d.b),
  act: (d) => act(N(d.a), d.b),
  candAct: (d) => candAct(N(d.a), d.b),
  approveSource: (d) => approveSource(d.a),
  chooseModel: (d) => chooseModel(d.a),
  closeDrawer: () => closeDrawer(),
  calendar: () => { state.pipeView = "calendar"; location.hash = "#pipeline"; },
  go: (d) => { if (d.b) state.settingsTab = d.b; const same = location.hash === d.a; location.hash = d.a; if (same) return route(); },
  prep: (d) => { state.prepJob = N(d.a); closeDrawer(); location.hash = "#prep"; },
  backToApp: (d) => { location.hash = "#pipeline"; setTimeout(() => openApp(N(d.a)), 50); },
  calNoted: async (d) => { await patch(`/api/interviews/${N(d.a)}`, { at: "", calendar_reminder_dismissed: true }); return openApp(N(d.b)); },
  delInterview: async (d) => { if (!(await sure("Delete this interview?", "Its reminders go too.", "Delete"))) return; await api(`/api/interviews/${N(d.a)}`, { method: "DELETE" }); return openApp(N(d.b)); },
  assessDone: (d, el) => patch(`/api/assessments/${N(d.a)}`, { done: el.checked }),
  vote: async (d) => { await post("/api/bakeoff/vote", { run_id: N(d.a), job_id: N(d.b), choice: d.c }); return bakeoffPanel($("#bake")); },
  retry: () => route(),
  delDoc: async (d) => { if (!(await sure(`Delete ${d.b}?`, "This removes the file. It can't be undone.", "Delete"))) return; await api(`/api/documents/${N(d.a)}`, { method: "DELETE" }); return pageDocuments(); },
};
const doIt = async (el) => { try { await DO[el.dataset.do]?.(el.dataset, el); } catch (err) { toast(err.message, "err"); } };
document.addEventListener("click", (e) => {
  const el = e.target.closest?.("[data-do]");
  if (!el || el.matches("input")) return;
  if (el.tagName === "A") e.preventDefault();
  doIt(el);
});
document.addEventListener("change", (e) => { if (e.target.matches?.("input[data-do]")) doIt(e.target); });
$("#skip")?.addEventListener("click", (e) => { e.preventDefault(); $("#main").focus(); });

// ---------------- feedback ----------------
// A toast can carry one button (Undo). It waits while the pointer or the keyboard is on it.
function toast(msg, kind = "", action = null) {
  const t = document.createElement("div");
  t.className = `toast ${kind}`; t.textContent = msg; if (kind === "err") t.setAttribute("role", "alert");
  let timer;
  const go = () => { clearTimeout(timer); timer = setTimeout(() => t.remove(), kind === "err" || action ? 7000 : 4000); };
  if (action) {
    const b = document.createElement("button");
    b.textContent = action.label || "Undo"; b.onclick = () => { t.remove(); (action.run || action)(); };
    t.append(b);
  }
  t.onmouseenter = t.onfocusin = () => clearTimeout(timer); t.onmouseleave = t.onfocusout = go;
  $("#toasts").appendChild(t); go();
  return t;
}
// ---------------- background tasks ----------------
// Long actions (tailoring, model comparisons, searches) run as tasks. The page never waits on them: it remembers
// them in this browser, polls the server, and shows them in the tray. Reloading or switching pages is safe.
const BG = { tasks: JSON.parse(localStorage.getItem("jr.tasks") || "[]"), handlers: {}, timer: null };
const bgSave = () => localStorage.setItem("jr.tasks", JSON.stringify(BG.tasks.slice(-30)));
const newId = () => (crypto.randomUUID ? crypto.randomUUID() : Date.now().toString(36) + Math.random().toString(36).slice(2, 12));
function bgStart(kind, label, path, body, extra = {}) {
  const t = { id: newId(), kind, label, status: "running", started: Date.now(), ...extra };
  BG.tasks.push(t); bgSave(); bgRender(); bgPoll();
  api(path, { method: "POST", body: JSON.stringify({ ...body, task_id: t.id }) })
    .then((res) => bgDone(t.id, "done", res))
    .catch((e) => { if (!(e instanceof TypeError)) bgDone(t.id, "error", null, e.message); }); // TypeError = connection dropped; keep polling
  return t;
}
function bgDone(id, status, result, error) {
  const t = BG.tasks.find((x) => x.id === id);
  if (!t || t.status !== "running") return;
  Object.assign(t, { status, error: error || null, finished: Date.now(), seen: !!t.quiet });
  if (result && t.kind === "tailor") {
    t.doc = result.tex_doc_id;
    const ch = result.checks || {};
    t.res = { pdf: result.pdf_doc_id, cost: result.run?.cost, secs: result.run?.seconds, fixes: (result.fixes || []).length,
      pages: ch.compiled ? ch.pages : 0, fill: ch.fill_pct, matched: (result.matched || []).length, missing: (result.missing || []).length };
  }
  if (result && t.kind === "search") t.summary = `${result.result?.new ?? 0} new jobs, ${result.result?.top_picks ?? 0} top picks`;
  bgSave(); bgRender();
  if (status === "error") toast(`${t.label}: ${error}`, "err");
  else if (!t.quiet) toast(t.kind === "search" ? `Search finished: ${t.summary || "done"}` : `Ready: ${t.label}`, "ok");
  (BG.handlers[t.kind] || (() => {}))(t, result);
}
async function bgPoll() {
  clearTimeout(BG.timer);
  const live = BG.tasks.filter((t) => t.status === "running");
  if (!live.length) return;
  await Promise.all(live.map(async (t) => {
    try {
      const r = await api(`/api/tasks/${t.id}`);
      if (r.status === "done") bgDone(t.id, "done", t.kind === "search" ? { result: r.result } : r.result);
      else if (r.status === "error") bgDone(t.id, "error", null, r.error);
    } catch (e) {
      if (/not found/i.test(e.message) && Date.now() - t.started > 90000) bgDone(t.id, "error", null, "It never started. Try again.");
    }
  }));
  bgRender();
  BG.timer = setTimeout(bgPoll, 3000);
}
function bgRender() {
  const el = $("#bgTray"); if (!el) return;
  const show = BG.tasks.filter((t) => t.status === "running" || !t.seen);
  el.hidden = !show.length;
  el.innerHTML = show.map((t) => {
    const secs = Math.round(((t.finished || Date.now()) - t.started) / 1000);
    const st = t.status === "running" ? `<span class="spin"></span> ${secs}s` : t.status === "done" ? `✔ ${secs}s` : "✖ failed";
    const act = t.status === "done" && t.doc ? `<button class="sm" data-bgopen="${t.id}">Open</button>` : "";
    const x = t.status !== "running" ? `<button class="sm ghost" data-bgx="${t.id}" aria-label="Dismiss">${icon("x", 14)}</button>` : "";
    return `<div class="bgitem ${t.status}"><div class="grow"><div class="small"><b>${esc(t.label)}</b></div><div class="tiny muted">${st}${t.error ? " · " + esc(t.error) : ""}</div></div>${act}${x}</div>`;
  }).join("");
  $$("[data-bgx]", el).forEach((b) => (b.onclick = () => { BG.tasks.find((x) => x.id === b.dataset.bgx).seen = true; bgSave(); bgRender(); }));
  $$("[data-bgopen]", el).forEach((b) => (b.onclick = async () => {
    const t = BG.tasks.find((x) => x.id === b.dataset.bgopen); t.seen = true; bgSave(); bgRender();
    studio.cur = await api(`/api/tailor/${t.doc}`); studio.tab = "tailor"; studio.cmp = null;
    if (location.hash !== "#studio") location.hash = "#studio"; else pageStudio();
  }));
}
setInterval(() => { if (BG.tasks.some((t) => t.status === "running")) bgRender(); }, 1000);

window.alert = (m) => toast(String(m), /error|fail|not |can't|cannot|invalid|missing|wrong/i.test(String(m)) ? "err" : "");
// A click handler that fails says so, instead of looking as if nothing happened.
addEventListener("unhandledrejection", (e) => { if (e.reason?.message) { e.preventDefault(); toast(e.reason.message, "err"); } });
// Tab stays inside, Escape closes it (see the key handler below), and focus goes back to where it was.
function modal(html, closed) {
  const m = document.createElement("div"), from = document.activeElement, gone = m.remove.bind(m);
  m.className = "modal"; m.innerHTML = `<div class="box" role="dialog" aria-modal="true" tabindex="-1">${html}</div>`;
  const box = m.firstChild, h = $("h2", box);
  if (h) { h.id ||= `mh-${newId()}`; box.setAttribute("aria-labelledby", h.id); }
  m.remove = () => { if (!m.isConnected) return; gone(); if (from?.isConnected) from.focus({ preventScroll: true }); closed?.(); };
  m.addEventListener("click", (e) => e.target === m && m.remove());
  m.addEventListener("keydown", (e) => {
    if (e.key !== "Tab") return;
    const all = $$("a[href], button, input, select, textarea", box).filter((x) => !x.disabled && x.offsetParent), last = all.at(-1), at = document.activeElement;
    if (e.shiftKey ? at === all[0] || at === box : at === last) { e.preventDefault(); (e.shiftKey ? last : all[0])?.focus(); }
  });
  document.body.appendChild(m); box.focus();
  return m;
}
// Asks one question. Every button says what it does; closing the box any other way means "none of these".
function choose(title, text, options) {
  return new Promise((res) => {
    let got = null;
    const m = modal(`<h2>${esc(title)}</h2>${text ? `<p class="small">${esc(text)}</p>` : ""}<div class="actionbar" style="justify-content:flex-end"><button data-v="">Cancel</button>
      ${options.map(([v, label, cls = ""]) => `<button class="${cls}" data-v="${v}">${esc(label)}</button>`).join("")}</div>`, () => res(got));
    $$("[data-v]", m).forEach((b) => (b.onclick = () => { got = b.dataset.v || null; m.remove(); }));
    $("[data-v]", m).focus();
  });
}
const sure = async (title, text, yes, cls = "danger") => !!(await choose(title, text, [["yes", yes, cls]]));
function pickOutcome(outcomes) {
  return new Promise((res) => {
    const m = modal(`<h2>Close this application</h2><p class="small muted">Pick what happened. Closing only happens when you confirm here.</p>
      <select id="poSel" aria-label="What happened" style="width:100%">${outcomes.map((o) => `<option>${esc(o)}</option>`).join("")}</select>
      <div class="actionbar" style="justify-content:flex-end"><button id="poNo">Cancel</button><button class="primary" id="poYes">Close it</button></div>`, () => res(got));
    let got = null;
    $("#poNo", m).onclick = () => m.remove();
    $("#poYes", m).onclick = () => { got = $("#poSel", m).value; m.remove(); };
  });
}
// While a page loads: grey blocks where its title, tabs, filters and rows or cards will be.
const bar = (w, h = 12, more = "") => `<div class="skel" style="width:${w};height:${h}px;${more}"></div>`;
const SKEL = { jobs: "tabs filters jobs", pipeline: "filters strip rows", emails: "tabs rows", network: "tabs rows", documents: "card rows", runs: "cards", today: "grid jobs", insights: "grid cards", studio: "tabs cards", settings: "tabs cards", add: "cards" };
function skeleton(p) {
  const row = (i, job) => `<div class="skrow${job ? " job" : ""}">${job ? bar("40px", 40, "border-radius:50%") : ""}<div>${bar(["62%", "48%", "70%"][i % 3], 15)}${bar("38%")}${bar("26%")}</div></div>`, times = (n, f) => Array.from({ length: n }, (_, i) => f(i)).join("");
  const part = { tabs: () => bar("min(100%, 520px)", 37), filters: () => bar("min(100%, 760px)", 38), strip: () => bar("100%", 66), grid: () => `<div class="grid">${times(4, () => bar("100%", 86))}</div>`,
    rows: () => `<div class="jlist">${times(6, row)}</div>`, jobs: () => `<div class="jlist">${times(6, (i) => row(i, true))}</div>`, card: () => bar("100%", 92), cards: () => times(3, () => bar("100%", 150)) };
  return `<div class="skpage" role="status"><span class="sr-only">Loading</span>${bar("190px", 28)}${bar("min(80%, 340px)", 14)}${(SKEL[p] || "cards").split(" ").map((x) => part[x]()).join("")}</div>`;
}
const empty = (title, text, actions = "") => `<div class="empty"><b>${title}</b>${text}${actions ? `<div class="actionbar">${actions}</div>` : ""}</div>`;
const HELP = { today: "today", jobs: "jobs", add: "add", pipeline: "pipeline", emails: "emails", network: "network", studio: "resumes", bank: "facts", documents: "documents", prep: "prep", insights: "insights", runs: "search", settings: "setup" };
const helpLink = () => (HELP[state.lastPage] ? ` <a class="qlink" href="/guide#${HELP[state.lastPage]}" target="_blank" title="How this page works" aria-label="How this page works, opens the guide">?</a>` : "");
const pageHead = (title, sub = "", right = "") => `<div class="page-head"><div><h1>${title}${helpLink()}</h1>${sub ? `<p>${sub}</p>` : ""}</div><div class="actionbar" style="margin:0">${right}</div></div>`;

// ---------------- job rendering ----------------
function scoreRing(v, sm = false) {
  if (v == null) return `<div class="score ${sm ? "sm" : ""}"><span>—</span></div>`;
  const r = Math.round(v), cls = r >= 75 ? "hi" : r >= 55 ? "mid" : "lo";
  return `<div class="score ${cls} ${sm ? "sm" : ""}" style="--v:${r}" title="Relevance ${r}/100"><span>${r}</span></div>`;
}
// Only what stands out gets a badge: every row saying "Eligible" tells you nothing.
// An empty link would open Job Radar itself again, so a job that came without one gets a web search for it instead.
const postingUrl = (j) => j.apply_url || `https://www.google.com/search?q=${encodeURIComponent(`${j.company} ${j.title} job`)}`;
function badges(j, full = false) {
  let b = full || j.eligibility !== "ok" ? `<span class="badge b-${esc(j.eligibility)}">${ELIG[j.eligibility] || "Not checked"}</span>` : "";
  if (j.stage) b += `<span class="badge b-ok">${esc(j.stage)}</span>`;
  if (full && j.priority === "High") b += `<span class="badge b-High">High priority</span>`;
  for (const f of j.flags || []) b += `<span class="badge ${f.includes("scam") || f === "Suspicious" ? "b-no" : ""}">${esc(f)}</span>`;
  if (j.resume_id) b += `<span class="badge b-ok">Resume ready</span>`;
  if (j.reopened) b += `<span class="badge">Reopened</span>`;
  if (j.watchlist) b += `<span class="badge b-violet">Watchlist</span>`;
  if (j.deadline) b += `<span class="badge b-unclear">Closes ${esc(j.deadline)}</span>`;
  return b;
}
const SOURCES = { directory: "Employer directory", careers: "Employer career site", jobbank: "Job Bank", himalayas: "Himalayas", jobicy: "Jobicy", remoteok: "Remote OK", adzuna: "Adzuna", theirstack: "TheirStack", "theirstack:linkedin": "LinkedIn, through TheirStack", manual: "Added by you" };
function sourceName(k) {
  if (SOURCES[k]) return SOURCES[k];
  if (/^theirstack:/.test(k)) return `TheirStack, ${k.slice(11)}`;
  const [kind, a = "", b = ""] = String(k || "").split(":"), words = (x) => x.replace(/^20\d\d-/, "").replace(/[-_]/g, " ");
  if (kind === "board") return `${b[0]?.toUpperCase() || ""}${b.slice(1)} careers page`;
  if (kind === "jobright") return `Jobright, ${words(a)}`;
  if (kind === "github" || kind === "list") { const [owner, repo = ""] = a.split("/"); return repo === "" ? words(owner) : `${words(repo)} by ${owner}${b ? ` (${words(b)})` : ""}`; }
  return words(k);
}
const TYPES = { internship: "Internship", fulltime: "Full-time", parttime: "Part-time", contract: "Contract" };
const initials = (n) => esc((n || "?").split(/\s+/).map((w) => w[0]).join("").slice(0, 2).toUpperCase());
// How long a posting has been up decides what to read first, so the "Newest" order groups by it.
const AGES = [[6, "Last 6 hours"], [24, "Last 24 hours"], [72, "Last 3 days"], [168, "This week"], [Infinity, "Older"]];
// Many sites give a date and no time, which arrives as midnight UTC. Use that timestamp consistently with the posted filter.
const dateOnly = (iso) => /T00:00:00(\.0+)?(Z|\+00:00)$/.test(iso || "");
const hoursUp = (j) => { const t = j.posted_at || j.first_seen_at, h = (Date.now() - new Date(t)) / 36e5; return dateOnly(t) ? Math.max(6.01, h) : h; }; // its hour isn't known, so never "Last 6 hours"
const dayOf = (iso) => new Date(iso).toLocaleDateString("en-CA", { timeZone: "UTC", month: "short", day: "numeric" });
const upText = (iso) => (dateOnly(iso) ? dayOf(iso) : ago(iso)), upFull = (iso) => (dateOnly(iso) ? dayOf(iso) : fmtDate(iso));
const ageAt = (j) => { const h = hoursUp(j); return AGES.findIndex(([n]) => h <= n); };
function jobRow(j, i) {
  const where = (j.locations || []).slice(0, 2).join(" or ") + ((j.locations || []).length > 2 ? ` and ${j.locations.length - 2} more` : ""), b = badges(j);
  return `<div class="jrow" data-id="${j.id}" data-i="${i}">
      ${scoreRing(j.relevance)}
      <div class="jmain">
        <button class="linkish t" aria-label="${esc(`${j.title}, ${j.company}`)}">${esc(j.title)}</button>
        <div class="m"><b>${esc(j.company)}</b><span>${esc(where || "Location not stated")}</span></div>
        <div class="m2"><span>${esc(TYPES[j.employment_type] || "Type not stated")}${j.term ? `, ${esc(j.term)}` : ""}</span>${b}</div>
      </div>
      <div class="side-r">
        <time class="when${j.posted_at && hoursUp(j) <= 24 ? " fresh" : ""}" title="${j.posted_at ? "Posted" : "First seen"} ${esc(upFull(j.posted_at || j.first_seen_at))}">${upText(j.posted_at || j.first_seen_at)}</time>
        <div class="acts">
          ${j.dismissed ? `<button class="sm" data-act="restore">Put back</button>` : `${j.stage ? "" : `<button class="sm primary" data-act="save" title="Save (S)" aria-label="Save ${esc(j.title)}">Save</button>`}
          <button class="sm" data-act="dismiss" title="Dismiss (D)" aria-label="Dismiss ${esc(j.title)}">Dismiss</button>`}
          <a class="btn sm" href="${esc(postingUrl(j))}" target="_blank" rel="noopener" title="${j.apply_url ? "Open posting" : "No link was given: search the web for it"} (O)" aria-label="${j.apply_url ? "Open the posting for" : "Search the web for"} ${esc(j.title)}" data-act="open">${icon("ext", 14)}</a>
        </div>
      </div>
    </div>`;
}
function jobList(jobs, emptyHtml, grouped = false) {
  if (!jobs.length) return emptyHtml || empty("No jobs here yet", "New matches appear after each search run.", `<button class="primary" data-do="runNow">Run search now</button>`);
  let last = "";
  if (grouped) jobs = [...jobs].sort((a, b) => ageAt(a) - ageAt(b)); // keeps the order inside each group
  return `<div class="jlist" id="jlist">${jobs.map((j, i) => {
    const g = grouped ? AGES[ageAt(j)][1] : "", head = g && g !== last ? `<h2 class="jgroup">${g}</h2>` : "";
    last = g;
    return head + jobRow(j, i);
  }).join("")}</div>`;
}
function focusRow(i, scroll = true) {
  const rows = $$("#main .jrow");
  state.kIdx = Math.max(0, Math.min(rows.length - 1, i));
  rows.forEach((r, n) => { r.classList.toggle("kfocus", n === state.kIdx); });
  if (scroll) rows[state.kIdx]?.scrollIntoView({ block: "nearest" });
  return rows[state.kIdx];
}
// On a wide screen the Jobs page reads like an inbox: the list stays on the left and the chosen job opens beside it.
const wide = matchMedia("(min-width: 1180px)");
const docked = () => state.lastPage === "jobs" && wide.matches;
function pick(row, scroll = true) {
  if (!row) return;
  focusRow($$("#main .jrow").indexOf(row), scroll);
  openJob(+row.dataset.id).catch((e) => toast(e.message, "err"));
}
function bindJobRows(root, reload) {
  $$(".jrow", root).forEach((r) => {
    r.addEventListener("click", (e) => {
      const a = e.target.closest("[data-act]");
      if (a) {
        if (a.dataset.act === "open") return;
        e.preventDefault(); e.stopPropagation();
        quickAct(+r.dataset.id, a.dataset.act, r, reload);
        return;
      }
      pick(r, false);
    });
  });
}
async function undoDismiss() {
  const u = state.undo.pop();
  if (!u) return toast("Nothing to undo");
  if (!(await u.saved)) return; // the dismissal itself failed, so the job is already back
  await post(`/api/jobs/${u.id}/restore`, {});
  toast(`Put back: ${u.title}`, "ok"); refreshCounts(); route(true);
}
function dismissed(id, title, saved) {
  const u = { id, title, saved };
  state.undo.push(u);
  return toast(`Dismissed: ${title}`, "", { label: "Undo", run: () => { state.undo = [...state.undo.filter((x) => x.id !== id), u]; undoDismiss().catch((e) => toast(e.message, "err")); } });
}
// Save, Dismiss and Put back show at once. If the server says no, the row goes back as it was and a message says so.
async function quickAct(id, what, row, reload) {
  const sent = api(`/api/jobs/${id}/${what}`, { method: "POST" }), saved = sent.then(() => true, () => false);
  const list = row.parentElement, title = $(".t", row)?.textContent || "job";
  let undo, note;
  if (what === "dismiss" || what === "restore") {
    const i = $$("#main .jrow").indexOf(row), before = row.previousElementSibling, n = $(".tabs .on .count"), was = n?.textContent;
    const group = before?.matches(".jgroup") && !row.nextElementSibling?.matches(".jrow") ? before : null, mark = document.createComment("");
    const had = row.contains(document.activeElement);
    (group || row).before(mark);
    row.remove(); group?.remove();
    if (n && +was) n.textContent = +was - 1;
    note = what === "dismiss" ? dismissed(id, title, saved) : toast(`Put back: ${title}`, "ok");
    const left = $$("#main .jrow");
    if (left.length && docked() && what === "dismiss") pick(left[Math.min(i, left.length - 1)]);
    else if (left.length) focusRow(Math.min(i, left.length - 1), false);
    if (had && left.length) $(".t", left[Math.min(i, left.length - 1)]).focus({ preventScroll: true }); // the keyboard goes on from the next job
    undo = () => { state.undo = state.undo.filter((x) => x.id !== id); if (group) mark.before(group); mark.before(row); if (n && +was) n.textContent = +n.textContent + 1; };
  } else {
    const b = $('[data-act="save"]', row), next = b?.nextSibling, acts = b?.parentElement;
    b?.remove();
    $(".m2", row)?.insertAdjacentHTML("beforeend", `<span class="badge b-ok">Saved</span>`);
    const badge = $(".m2", row)?.lastElementChild;
    undo = () => { badge?.remove(); if (b) acts.insertBefore(b, next); };
  }
  try {
    await sent;
    if (what === "save") { toast("Saved to your pipeline", "ok"); if (docked() && row.classList.contains("kfocus")) openJob(id); }
    else if (list.isConnected && !$$("#main .jrow").length) reload?.();
    refreshCounts();
  } catch (e) {
    note?.remove();
    if (list.isConnected) undo(); else if (what === "dismiss") state.undo = state.undo.filter((x) => x.id !== id);
    toast(`${{ save: "Couldn't save", dismiss: "Couldn't dismiss", restore: "Couldn't put back" }[what]} “${title}”: ${e instanceof TypeError ? "no connection" : e.message}`, "err");
  }
}

// ---------------- Today ----------------
function remindersBlock(list) {
  if (!list.length) return `<div class="empty" style="padding:24px"><b>All clear</b>No reminders in the next two days.</div>`;
  return `<div class="card" style="padding:0">${list.map((r) => `<div class="rem ${r.overdue ? "overdue" : ""}"><div class="ic">${icon("bell", 15)}</div><div class="grow">
    <div>${esc(r.message).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")}</div><div class="tiny muted">${r.overdue ? "Due" : "Due " + ago(r.due_at)} · ${fmtDate(r.due_at)}</div>
    <div class="acts">${r.application_id ? `<button class="sm" data-do="openApp" data-a="${r.application_id}">Open</button>` : ""}
      ${r.kind === "network" ? `<a class="btn sm" href="#network">Open Network</a>` : ""}
      ${r.needs_confirm ? `<button class="sm danger" data-do="remConfirm" data-a="${r.id}">Close it…</button>` : ""}
      <button class="sm" data-do="remAct" data-a="${r.id}" data-b="snooze">Snooze 1 day</button><button class="sm" data-do="remAct" data-a="${r.id}" data-b="done">${icon("check", 13)} Done</button></div></div></div>`).join("")}</div>`;
}
async function remAct(id, a) { await api(`/api/reminders/${id}/${a}`, { method: "POST" }); toast(a === "done" ? "Marked done" : a === "snooze" ? "Snoozed for a day" : "Closed"); route(true); }
async function remConfirm(id) {
  const m = modal(`<h2>Close this application?</h2><p class="small">It moves to <b>Closed</b>. This only happens because you confirm it.</p>
    <div class="actionbar" style="justify-content:flex-end"><button id="rcNo">Keep it open</button><button class="primary" id="rcYes">Yes, close it</button></div>`);
  $("#rcNo", m).onclick = () => m.remove();
  $("#rcYes", m).onclick = async () => { m.remove(); remAct(id, "confirm"); };
}
function setupSteps(st, keys, bank, prefs) {
  const steps = state.me && !state.me.owner ? [
    { done: !!prefs?.filters, txt: "Say what jobs you want", go: "#settings", tab: "setup" },
    state.me.share?.on && !state.me.share.active && !keys.anthropic_api_key
      ? { done: false, txt: state.me.share.late ? "Pay your open bill, or add your own API key" : "Read the prices for using this site's API keys, or add your own", go: "#settings", tab: "bill" }
      : { done: keys.anthropic_api_key, txt: "Add your Anthropic API key, which turns on the AI", go: "#settings", tab: "setup" },
    { done: !!bank?.bank?.contact?.name, txt: "Fill in your details: name, school and skills", go: "#studio", tab: "" },
    { done: (bank?.approved_variants || 0) > 0, txt: "Add what you've done, so resumes have something to say", go: "#studio" },
    { done: !!st.last_run, txt: "Run your first search", run: true },
  ] : [
    { done: keys.anthropic_api_key, txt: "Add your Anthropic API key (AI explanations, tailoring, prep)", go: "#settings", tab: "keys" },
    { done: st.discord_ready, txt: "Connect the Discord bot (alerts with Save / Dismiss buttons)", go: "#settings", tab: "discord" },
    { done: (bank?.approved_variants || 0) > 0, txt: "Check Your facts in Resume Studio (the AI only uses ticked facts)", go: "#studio" },
  ];
  if (steps.every((s) => s.done)) return "";
  return `<div class="card"><div class="section-title" style="margin-top:0"><h2>Finish setting up</h2><span class="tiny muted">${steps.filter((s) => s.done).length}/${steps.length} done</span></div>
    <div class="steps">${steps.map((s) => `<div class="step ${s.done ? "done" : ""}"><span class="ic">${s.done ? "✓" : ""}</span><span class="txt grow">${s.txt}</span>
      ${s.done ? "" : s.run ? `<button class="sm" data-do="runNow">Run it</button>` : s.go === "#studio" ? `<button class="sm" data-do="facts">Open</button>` : `<button class="sm" data-do="go" data-a="${s.go}" data-b="${s.tab || ""}">Open</button>`}</div>`).join("")}</div>
    <p class="small muted" style="margin:10px 0 0">Not sure how? <a href="/guide#setup" target="_blank">The guide shows each step with pictures</a>, or <a href="#today" data-do="tour">take the one-minute tour</a>.</p></div>`;
}
async function pageToday() {
  state.me ||= await api("/api/me");
  const [st, top, rem, bank, dc, prefs] = await Promise.all([api("/api/status"), api("/api/jobs?tab=top"), api("/api/reminders?days=2"),
    api("/api/bank").catch(() => null), api("/api/discord/status").catch(() => ({})), api("/api/prefs").catch(() => null)]);
  state.status = st;
  const b = st.budget, lr = st.last_run, pc = st.pipeline_counts;
  const active = ["Saved", "Preparing", "Ready to apply", "Applied", "Assessment", "Interviewing", "Offer"].reduce((n, k) => n + (pc[k] || 0), 0);
  st.discord_ready = dc.bot_token && dc.owner_set && Object.values(dc.channel_ids || {}).some(Boolean);
  const hour = +new Date().toLocaleString("en-CA", { timeZone: "America/Toronto", hour: "numeric", hour12: false });
  const greet = hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  const bar = (pct) => `<div class="bar ${pct >= 100 ? "bad" : pct >= 80 ? "warn" : "ok"}" style="margin-top:6px"><div style="width:${Math.min(100, pct)}%"></div></div>`;
  const maxStage = Math.max(1, ...Object.entries(pc).filter(([k]) => k !== "Closed").map(([, n]) => n));
  $("#main").innerHTML = `
    ${state.me.share?.owes ? `<div class="banner"><span class="grow">You have a bill to pay for using this site's API keys.</span><button class="sm" data-do="go" data-a="#settings" data-b="bill">See it</button></div>` : ""}${pageHead(greet, lr ? `Last search ${ago(lr.started_at)} · ${lr.stats?.new ?? 0} new jobs · ${lr.stats?.top_picks ?? 0} top picks` : "No searches yet — run your first one.",
      `<button data-do="go" data-a="#jobs">Browse all jobs</button>`)}
    ${st.missed_slots.length ? `<div class="banner">${icon("bell")}<span class="grow">The ${st.missed_slots.join(", ")} search didn't run in this copy of Job Radar, which only searches while it is open on your Mac. Your website searches by itself.</span><button class="primary" data-do="runNow">Run it now</button></div>` : ""}
    ${setupSteps(st, st.secrets, bank, prefs)}
    <div class="grid">
      <a class="card stat" href="#jobs"><div class="label">Top picks</div><div class="n">${top.jobs.length}</div><div class="sub">from the latest search</div></a>
      <a class="card stat" href="#pipeline"><div class="label">Active applications</div><div class="n">${active}</div><div class="sub">${pc["Applied"] || 0} applied, ${pc["Interviewing"] || 0} interviewing</div></a>
      <div class="card stat"><div class="label">Reminders due</div><div class="n">${rem.length}</div><div class="sub">${rem.filter((r) => r.overdue).length} overdue</div></div>
      <div class="card stat"><div class="label">Budget this month</div><div class="n">$${b.month_total.toFixed(2)}</div>${bar(b.pct_total)}<div class="sub">of $${b.caps.total_monthly} · today $${b.today.toFixed(2)}</div></div>
    </div>
    <div class="cols-2">
      <div><div class="section-title"><h2>Top picks</h2><button class="ghost sm keys-btn" data-do="shortcuts">Keyboard shortcuts <span class="kbd">?</span></button></div>
        ${jobList(top.jobs, empty("No top picks yet", "Top picks are the best eligible matches from the latest search.", `<button class="primary" data-do="runNow">Run search now</button>`))}</div>
      <div><div class="section-title"><h2>Due soon</h2><a href="#pipeline" class="small" data-do="calendar">Calendar</a></div>${remindersBlock(rem)}
        <h2>Pipeline</h2><div class="card">${Object.entries(pc).filter(([k]) => k !== "Closed").map(([k, n]) => `<div class="bars" style="grid-template-columns:110px 1fr 28px;margin:5px 0"><span class="small">${esc(k)}</span>
          <div class="bar"><div style="width:${(n / maxStage) * 100}%"></div></div><span class="small right">${n}</span></div>`).join("")}</div>
        <p class="tiny muted">Searches run at ${st.schedule.main_runs.join(" and ")} Toronto time${st.mode === "local" ? " while this Mac is awake" : ", also while your computer is off"}. Top picks never include ineligible or suspicious postings.</p></div>
    </div>`;
  bindJobRows($("#main"), pageToday);
}

// ---------------- Jobs ----------------
const TABS = [["top", "Top picks"], ["apply", "To apply"], ["A", "Quant"], ["B", "SWE / Data"], ["C", "IT"], ["linkedin", "LinkedIn"], ["sheet", "Shared sheets"], ["INTL", "International"], ["all", "Everything"], ["dismissed", "Dismissed"]];
// An empty list says why it is empty and offers the way out.
function noJobs(res) {
  const all = `<button data-set="tab:all">Show everything (${res.counts?.all ?? 0})</button>`;
  if (state.tab === "dismissed") return empty("Nothing dismissed", "Jobs you dismiss wait here, so you can put one back.");
  if (state.q || state.kind || state.posted) return empty("No job matches these filters", `${state.q ? `Nothing here mentions “${esc(state.q)}”. ` : ""}Remove a filter, or look in every tab.`, `<button class="primary" data-set="clear">Clear the filters</button>${all}`);
  if (res.hidden_applied) return empty("You've applied to every job here", `${res.hidden_applied} already applied ${res.hidden_applied === 1 ? "job is" : "jobs are"} hidden.`, `<button class="primary" data-set="hideApplied:">Show applied jobs</button>${res.counts?.all ? all : ""}`);
  if (state.onlyNew && !["top", "all"].includes(state.tab)) return empty("Nothing new here since the last search", "Older jobs in this tab are hidden while “New only” is on.", `<button class="primary" data-set="onlyNew:">Show older jobs too</button>${all}`);
  if (state.tab === "top") return empty("No top picks from the latest search", "Top picks are the best matches you're eligible for, posted in the last 24 hours. Searches run twice a day.", `<button class="primary" data-do="runNow">Run search now</button>${all}`);
  return empty("No jobs in this tab yet", "They appear here as searches find them.", all);
}
// The posted filter is a number of days from the list ("3"), or your own range: "36h" or "5d".
const POSTED = [["1", "Last 24 hours"], ["2", "Last 2 days"], ["3", "Last 3 days"], ["7", "Last 7 days"], ["14", "Last 14 days"], ["30", "Last 30 days"]];
const postedOwn = (v) => /^([1-9]\d{0,3})([hd])$/.exec(v || "");
const postedParam = (v) => { const own = postedOwn(v); return own ? { posted_hours: own[1] * (own[2] === "h" ? 1 : 24) } : { posted_days: POSTED.some(([d]) => d === v) ? v : 0 }; };
async function pageJobs() {
  saveView();
  const ask = (state.asked = Symbol("jobs"));
  const view = [state.tab, state.kind, state.q, state.onlyNew, state.showInelig, state.hideApplied, state.posted, state.sort].join("|");
  if (state.jobsView !== view) Object.assign(state, { jobsView: view, jobsShown: 100 }); // a different list starts again from the top
  const params = new URLSearchParams({ limit: Math.min(500, state.jobsShown), tab: state.tab, kind: state.kind, q: state.q, only_new: state.onlyNew, show_ineligible: state.showInelig, hide_applied: !!state.hideApplied, ...postedParam(state.posted), sort: state.sort });
  const res = await api("/api/jobs?" + params);
  if (state.asked !== ask || state.lastPage !== "jobs") return; // a later choice, or another page, has taken over
  const focused = document.activeElement?.id, typing = ["fQ", "fOwnN"].includes(focused) ? focused : "", own = postedOwn(state.posted), keep = $(".jrow.kfocus")?.dataset.id, total = res.counts?.[state.tab] ?? res.jobs.length;
  $("#main").innerHTML = `
    ${pageHead("Jobs", `${total} ${total === 1 ? "job" : "jobs"}${res.hidden_ineligible ? `, ${res.hidden_ineligible} you're not eligible for hidden` : ""}${res.hidden_applied ? `, ${res.hidden_applied} already applied hidden` : ""}`, `<button class="ghost sm keys-btn" data-do="shortcuts">Keyboard shortcuts <span class="kbd">?</span></button>`)}
    <div id="writerStatus" class="small muted" role="status"></div>
    <div class="tabs" role="tablist" aria-label="Kind of job">${TABS.filter(([k]) => k !== "sheet" || res.counts?.sheet || state.tab === k).map(([k, l]) => `<button role="tab" aria-selected="${state.tab === k}" class="${state.tab === k ? "on" : ""}" data-tab="${k}">${l}<span class="count">${res.counts?.[k] ?? ""}</span></button>`).join("")}</div>
    <div class="filters">
      <input id="fQ" type="search" placeholder="Title, company or description" aria-label="Filter jobs" value="${esc(state.q)}">
      <select id="fSort" aria-label="Order"><option value="best">Best match first</option><option value="newest" ${state.sort === "newest" ? "selected" : ""}>Newest first</option></select>
      <select id="fKind" aria-label="Job type"><option value="">All types</option>${Object.entries(TYPES).map(([k, l]) => `<option value="${k}" ${state.kind === k ? "selected" : ""}>${l}</option>`).join("")}</select>
      <select id="fPosted" aria-label="Posted within"><option value="">Posted any time</option>${POSTED.map(([v, l]) => `<option value="${v}" ${state.posted === v ? "selected" : ""}>${l}</option>`).join("")}<option value="own" ${own ? "selected" : ""}>Choose hours or days…</option></select>
      ${own ? `<span class="own">Last <input id="fOwnN" type="text" inputmode="numeric" maxlength="4" aria-label="How many hours or days" value="${own[1]}"><select id="fOwnUnit" aria-label="Hours or days"><option value="h">hours</option><option value="d" ${own[2] === "d" ? "selected" : ""}>days</option></select></span>` : ""}
      <label class="check"><input type="checkbox" id="fNew" ${state.onlyNew ? "checked" : ""}> New only</label>
      <label class="check"><input type="checkbox" id="fInel" ${state.showInelig ? "checked" : ""}> Show ineligible</label>
      <label class="check"><input type="checkbox" id="fApplied" ${state.hideApplied ? "checked" : ""}> Hide applied</label>
      ${state.q || state.kind || state.posted ? `<button class="ghost sm" data-set="clear">Clear filters</button>` : ""}
    </div>
    ${jobList(res.jobs, noJobs(res), state.sort === "newest")}<div class="more" id="more"></div>`;
  const set = (patch) => { Object.assign(state, patch); return pageJobs().catch((e) => toast(e.message, "err")); };
  $$("[data-tab]").forEach((b) => b.addEventListener("click", () => { state.kIdx = -1; closeDrawer(); set({ tab: b.dataset.tab }); }));
  $("#fKind").onchange = (e) => set({ kind: e.target.value });
  $("#fSort").onchange = (e) => set({ sort: e.target.value });
  $("#fPosted").onchange = async (e) => {
    const v = e.target.value;
    await set({ posted: v === "own" ? "12h" : v, ...(v ? { onlyNew: false } : {}) });
    if (v === "own") $("#fOwnN")?.select();
  };
  if (own) {
    let hold; const box = $("#fOwnN"), unit = $("#fOwnUnit");
    const apply = () => {
      clearTimeout(hold);
      const v = box.value.trim() + unit.value, ok = !!postedOwn(v);
      box.setAttribute("aria-invalid", !ok); box.title = ok ? "" : "Use a whole number, 1 or more";
      if (ok && v !== state.posted && box.isConnected) set({ posted: v });
    };
    box.oninput = () => { clearTimeout(hold); hold = setTimeout(apply, 500); };
    box.onchange = unit.onchange = apply;
  }
  $("#fNew").onchange = (e) => set({ onlyNew: e.target.checked });
  $("#fApplied").onchange = (e) => set({ hideApplied: e.target.checked });
  $("#fInel").onchange = (e) => set({ showInelig: e.target.checked });
  let wait; const q = $("#fQ");
  q.oninput = () => { clearTimeout(wait); wait = setTimeout(() => { $("#gsearch").value = q.value.trim(); set({ q: q.value.trim() }); }, 300); };
  if (typing && $("#" + typing)) { const box = $("#" + typing); box.focus(); box.setSelectionRange(box.value.length, box.value.length); }
  $$("[data-set]").forEach((b) => (b.onclick = () => {
    const [k, v = ""] = b.dataset.set.split(":");
    if (k === "clear") { $("#gsearch").value = ""; return set({ q: "", kind: "", posted: "" }); }
    return set({ [k]: ["onlyNew", "hideApplied"].includes(k) ? !!v : v });
  }));
  bindJobRows($("#main"), pageJobs);
  const writerStatus = $("#writerStatus");
  api("/api/advance").then(r => {
    if (writerStatus?.isConnected && r.on) writerStatus.textContent = `${r.waiting} résumés waiting · ${r.today.failed} failed today. Keep Job Radar open on this Mac for plan-based writing.`;
  }).catch(() => {});
  const more = (on) => { $("#more").innerHTML = on ? `<button>Show more jobs</button>` : ""; if (on) $("#more button").onclick = nextJobs; };
  const nextJobs = async (e) => {
    const b = e.target; b.disabled = true; b.textContent = "Loading…";
    try {
      params.set("after", res.jobs.at(-1).id); params.set("limit", 100);
      const r = await api("/api/jobs?" + params), box = document.createElement("div");
      if (!b.isConnected) return; // the list was changed meanwhile
      box.innerHTML = jobList(r.jobs, " ", state.sort === "newest");
      const seen = new Set($$("#jlist .jgroup").map((h) => h.textContent)), first = $(".jrow", box);
      $$(".jgroup", box).forEach((h) => seen.has(h.textContent) && h.remove());
      bindJobRows(box, pageJobs);
      $("#jlist").append(...($(".jlist", box)?.childNodes || []));
      res.jobs.push(...r.jobs); state.jobsShown = res.jobs.length;
      more(r.more); first?.focus({ preventScroll: true });
    } catch (err) { b.disabled = false; b.textContent = "Show more jobs"; toast(err.message, "err"); }
  };
  more(res.more);
  const same = keep && $(`.jrow[data-id="${CSS.escape(keep)}"]`);
  if (same) focusRow($$("#main .jrow").indexOf(same), false);
  else if (docked() && res.jobs.length && !typing && !$("#drawer").classList.contains("open") && !location.hash.includes("/")) pick($("#main .jrow"), false);
}

// ---------------- Pipeline ----------------
// Stages keep their stored names; these are the words and groups the page shows.
const STAGE_NAME = { Assessment: "Online assessment" };
const stageName = (s) => STAGE_NAME[s] || s;
const PIPE_GROUPS = [["Offer", ["Offer"]], ["Interviewing", ["Interviewing"]], ["Online assessment", ["Assessment"]], ["Applied", ["Applied"]],
  ["To apply", ["Ready to apply", "Preparing", "Saved"]], ["Closed", ["Closed"]]];
const PIPE_STRIP = ["To apply", "Applied", "Online assessment", "Interviewing", "Offer", "Closed"];
const MAIL_NEWS = { interview: "Interview invitation", assessment: "Online test invitation", offer: "Offer", rejection: "Rejection" };
const pipeGroup = (a) => (a.archived ? "Archived" : PIPE_GROUPS.find(([, st]) => st.includes(a.stage))[0]);
const daysTo = (iso) => Math.round((new Date(new Date(iso).toLocaleDateString("sv-SE", { timeZone: "America/Toronto" })) - new Date(new Date().toLocaleDateString("sv-SE", { timeZone: "America/Toronto" }))) / 864e5);
const shortDay = (iso) => new Date(iso).toLocaleDateString("en-CA", { timeZone: "America/Toronto", month: "short", day: "numeric" });
const plain = (t) => (t || "").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, " ").trim();

function pipeFound(group = state.pipeGroup) {
  const words = plain(state.pipeQ).split(" ").filter(Boolean);
  const sorts = { recent: (a, b) => (b.updated_at || "").localeCompare(a.updated_at || ""), applied: (a, b) => (b.applied_at || "").localeCompare(a.applied_at || ""), company: (a, b) => a.job.company.localeCompare(b.job.company) };
  return state.pipe.applications.filter((a) => {
    const hay = plain(`${a.job.title} ${a.job.company} ${(a.job.locations || []).join(" ")} ${a.notes || ""}`);
    return words.every((w) => hay.includes(w)) && (group === "All" ? !a.archived : pipeGroup(a) === group);
  }).sort(sorts[state.pipeSort]);
}
const stageMenu = (a) => `<select class="stage-menu" data-stage-of="${a.id}" aria-label="Stage of ${esc(a.job.title)}, ${esc(a.job.company)}">${state.pipe.stages.map((s) => `<option value="${esc(s)}" ${s === a.stage ? "selected" : ""}>${esc(stageName(s))}</option>`).join("")}</select>`;
function pipeFlags(a) {
  const next = a.next && a.stage !== "Closed" ? a.next : null, d = next ? daysTo(next.at) : null;
  const when = next ? (next.kind === "due" ? (d < 0 ? `Was due ${shortDay(next.at)}` : d === 0 ? "Due today" : `Due ${shortDay(next.at)}`) : d === 0 ? "Interview today" : `Interview ${shortDay(next.at)}`) : "";
  return (next ? `<span class="badge ${d <= 2 ? "b-no" : "b-unclear"}">${when}</span>` : "") + (a.outcome ? `<span class="badge">${esc(a.outcome)}</span>` : "") +
    (a.mail && MAIL_NEWS[a.mail.category] ? `<span class="mail-news">${icon("mail", 13)} ${MAIL_NEWS[a.mail.category]} by email, ${shortDay(a.mail.at)}</span>` : "");
}
const rejectBtn = (a) => (a.mail && a.mail.category === "rejection" && !a.mail.done && a.stage !== "Closed" ? `<button class="sm primary" data-do="pipeReject" data-a="${a.id}">Close as rejected</button>` : "");
function pipeRow(a) {
  const place = (a.job.locations || [])[0], flags = pipeFlags(a);
  const when = a.applied_at ? `Applied ${shortDay(a.applied_at)}` : a.job.deadline ? `Deadline ${esc(a.job.deadline)}` : `Updated ${ago(a.updated_at)}`;
  return `<div class="prow"><div class="jmain"><button class="linkish t" data-do="openApp" data-a="${a.id}">${esc(a.job.title)}</button>
      <div class="small">${esc(a.job.company)}${place ? `<span class="muted">, ${esc(place)}</span>` : ""}</div>${flags ? `<div class="flags">${flags}</div>` : ""}</div>
    <div class="small muted nowrap when">${when}</div><div class="move">${rejectBtn(a)}${stageMenu(a)}</div></div>`;
}
function pipeCard(a) {
  return `<div class="kc" draggable="true" data-app="${a.id}"><button class="linkish t" data-do="openApp" data-a="${a.id}">${esc(a.job.title)}</button><div class="muted">${esc(a.job.company)}</div>
    ${pipeFlags(a) ? `<div class="flags">${pipeFlags(a)}</div>` : ""}${rejectBtn(a)}${stageMenu(a)}</div>`;
}

async function moveApp(id, stage) {
  const a = state.pipe.applications.find((x) => x.id === id);
  if (!a || a.stage === stage) return;
  const was = { stage: a.stage, outcome: a.outcome || "" }, body = { stage };
  if (stage === "Closed") { const o = await pickOutcome(state.pipe.outcomes); if (!o) return pipeDraw(); body.outcome = o; }
  else if (a.outcome) body.outcome = "";
  const save = async (b) => { await api(`/api/applications/${id}`, { method: "PATCH", body: JSON.stringify(b) }); refreshCounts(); if (location.hash === "#pipeline") await pageLoadPipe(); };
  try {
    await save(body);
    toast(`${a.job.company}: moved to ${stageName(stage)}`, "ok", { label: "Undo", run: () => save(was).catch((e) => toast(e.message, "err")) });
  } catch (e) { toast(e.message, "err"); pipeDraw(); }
}
async function pageLoadPipe() { state.pipe = await api("/api/applications?include_archived=true"); if ($("#pv")) pipeDraw(); }

function pipeDraw() {
  const pv = $("#pv"), strip = $("#pstrip"), all = state.pipe.applications;
  if (!pv || !strip) return;
  const list = state.pipeView === "list", names = ["All", ...PIPE_STRIP, ...(all.some((a) => a.archived) ? ["Archived"] : [])];
  if (!names.includes(state.pipeGroup)) state.pipeGroup = "All";
  strip.hidden = !list;
  strip.innerHTML = names.map((g) => { const n = pipeFound(g).length; return `<button data-g="${g}" class="${state.pipeGroup === g ? "on" : ""} ${n ? "" : "none"}" aria-pressed="${state.pipeGroup === g}"><b>${n}</b><span>${g}</span></button>`; }).join("");
  $$("[data-g]", strip).forEach((b) => (b.onclick = () => { state.pipeGroup = b.dataset.g; pipeDraw(); $(`[data-g="${state.pipeGroup}"]`)?.focus(); }));
  if (state.pipeView === "calendar") return;
  if (!all.length) { pv.innerHTML = empty("Nothing saved yet", "Open a job and press Save. It shows up here, and you move it along as you hear back.", `<button class="primary" data-do="go" data-a="#jobs">Browse jobs</button>`); return; }
  const found = pipeFound(list ? state.pipeGroup : "All");
  if (!found.length && (list || state.pipeQ)) {
    const elsewhere = state.pipeQ && list && state.pipeGroup !== "All" ? pipeFound("All").length : 0;
    pv.innerHTML = state.pipeQ
      ? empty(`Nothing matches “${esc(state.pipeQ)}”${state.pipeGroup === "All" || !list ? "" : ` in ${state.pipeGroup}`}`, elsewhere ? `${elsewhere} found in other stages.` : "Only jobs you saved or applied to are here.",
        elsewhere ? `<button class="primary" id="pAll">Show ${elsewhere === 1 ? "it" : "them"}</button>` : `<button class="primary" id="pJobs">Search all jobs</button><button data-do="go" data-a="#add">Add a job</button>`)
      : empty(`No jobs in ${state.pipeGroup}`, "Change a job's stage from its menu to move it here.");
    if ($("#pAll")) $("#pAll").onclick = () => { state.pipeGroup = "All"; pipeDraw(); };
    if ($("#pJobs")) $("#pJobs").onclick = () => searchJobs(state.pipeQ);
    return;
  }
  if (list) {
    const groups = state.pipeGroup === "All" ? PIPE_GROUPS.map(([g]) => [g, found.filter((a) => pipeGroup(a) === g)]).filter(([, l]) => l.length) : [[state.pipeGroup, found]];
    pv.innerHTML = groups.map(([g, l]) => `<section class="pgroup"><h2>${g}<span>${l.length}</span></h2><div class="jlist">${l.map(pipeRow).join("")}</div></section>`).join("");
  } else {
    const cols = PIPE_STRIP.map((g) => [g, found.filter((a) => pipeGroup(a) === g)]);
    pv.innerHTML = `<div class="kanban" style="grid-template-columns:${cols.map(([, l]) => (l.length ? "minmax(172px,1fr)" : "minmax(104px,.35fr)")).join(" ")}">${cols.map(([g, l]) => `<section class="col" data-col="${g}"><h3>${g}<span>${l.length}</span></h3><div class="cards">${l.map(pipeCard).join("")}</div></section>`).join("")}</div>
      <p class="small muted">Drag a card to another column, or use its menu.</p>`;
    let dragId = null;
    $$(".kc", pv).forEach((c) => {
      c.addEventListener("dragstart", (e) => { dragId = +c.dataset.app; c.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; });
      c.addEventListener("dragend", () => c.classList.remove("dragging"));
    });
    $$(".col", pv).forEach((col) => {
      col.addEventListener("dragover", (e) => { e.preventDefault(); col.classList.add("over"); });
      col.addEventListener("dragleave", (e) => col.contains(e.relatedTarget) || col.classList.remove("over"));
      col.addEventListener("drop", (e) => {
        e.preventDefault(); col.classList.remove("over");
        const a = all.find((x) => x.id === dragId);
        if (a && pipeGroup(a) !== col.dataset.col) moveApp(a.id, PIPE_GROUPS.find(([g]) => g === col.dataset.col)[1].at(-1));
      });
    });
  }
  $$("[data-stage-of]", pv).forEach((el) => (el.onchange = () => moveApp(+el.dataset.stageOf, el.value)));
}
async function pagePipeline() {
  const views = [["list", "List"], ["board", "Board"], ["calendar", "Calendar"]];
  state.pipe = await api("/api/applications?include_archived=true");
  const cal = state.pipeView === "calendar";
  $("#main").innerHTML = pageHead("Pipeline", state.pipe.gmail ? "Interview, test and offer emails move a job forward by themselves." : `Connect Gmail and interview, test and offer emails move jobs forward by themselves. <a href="#settings" data-do="go" data-a="#settings" data-b="keys">Connect Gmail</a>`, `<button data-do="go" data-a="#add">${icon("plus", 15)} Add a job</button>`) +
    `<div class="pbar">${cal ? "" : `<label class="psearch">${icon("search", 17)}<input type="search" id="pq" placeholder="Find a job or company" aria-label="Find a job or company in your pipeline" autocomplete="off" value="${esc(state.pipeQ)}"></label>
      <select id="psort" aria-label="Sort by">${[["recent", "Latest update"], ["applied", "Date applied"], ["company", "Company"]].map(([v, l]) => `<option value="${v}" ${state.pipeSort === v ? "selected" : ""}>${l}</option>`).join("")}</select>`}
      <div class="tabs">${views.map(([v, l]) => `<button data-v="${v}" aria-pressed="${state.pipeView === v}" class="${state.pipeView === v ? "on" : ""}">${l}</button>`).join("")}</div></div><div id="pstrip" class="pstrip" role="group" aria-label="Stage"></div><div id="pv"></div>`;
  $$("[data-v]").forEach((b) => b.addEventListener("click", () => { state.pipeView = b.dataset.v; pagePipeline(); }));
  if (!cal) {
    $("#pq").oninput = (e) => { state.pipeQ = e.target.value; pipeDraw(); };
    $("#psort").onchange = (e) => { state.pipeSort = e.target.value; pipeDraw(); };
  }
  pipeDraw();
  if (cal) return calendarView($("#pv"));
}

// ---------------- Emails ----------------
const MAIL_KIND = { action: ["To do", "b-unclear"], interview: ["Interview", "b-violet"], assessment: ["Test", "b-violet"], offer: ["Offer", "b-ok"], rejection: ["Rejection", "b-no"], confirmation: ["Application received", ""] };
const MAIL_VIEWS = [["todo", "To do"], ["interview", "Interviews and tests"], ["rejection", "Rejections"], ["confirmation", "Received"], ["all", "All"]];
const mailIn = (v, e) => (v === "all" ? true : v === "todo" ? !e.done : v === "interview" ? ["interview", "assessment", "offer"].includes(e.category) : v === "confirmation" ? e.confirms : e.category === v);
function mailRow(e) {
  const [label, cls] = MAIL_KIND[e.category] || [e.category, ""];
  const due = e.due ? `<span class="badge ${e.days_left < 0 ? "" : e.days_left <= 2 ? "b-no" : "b-unclear"}">${e.days_left < 0 ? "Was due" : "Due"} ${esc(fmtDay(e.due))}</span>` : "";
  const main = e.category === "rejection" && !e.done && e.application_id ? `<button class="sm primary" data-do="mailReject" data-a="${e.id}">Close as rejected</button>` : "";
  return `<div class="mrow"><div class="jmain">
    <div class="m2"><span class="badge ${cls}">${label}</span>${due}${e.stage ? `<span class="small muted">${esc(stageName(e.stage))}${e.outcome ? `, ${esc(e.outcome.toLowerCase())}` : ""}</span>` : ""}</div>
    <div class="t">${esc(e.title || e.subject)}</div><div class="small">${esc(e.company || e.sender_name || e.sender)}</div>
    <div class="small muted why">${esc(e.why || "")}</div>
    ${e.job_id ? "" : `<div class="small muted">Not linked to a job yet, so it isn't in your Pipeline.</div>`}
    <div class="acts">${main}<a class="btn sm" href="${esc(e.link)}" target="_blank" rel="noopener">Open in Gmail</a>
      ${e.application_id ? `<button class="sm" data-do="openApp" data-a="${e.application_id}">Open application</button>` : ""}
      <button class="sm ghost" data-do="mailLink" data-a="${e.id}">${e.job_id ? "Wrong job?" : "Link to a job"}</button>
      ${e.done ? "" : `<button class="sm" data-do="mailDone" data-a="${e.id}">${icon("check", 13)} ${e.category === "rejection" ? "Leave open" : "Done"}</button>`}</div>
  </div><div class="when small muted nowrap">${fmtDate(e.at)}</div></div>`;
}
const fmtDay = (d) => new Date(`${d}T12:00:00`).toLocaleDateString("en-CA", { month: "short", day: "numeric" });
async function pageEmails(have) {
  const res = have || (await api("/api/emails"));
  state.mailRes = res; state.mail = res.emails;
  const n = (v) => res.emails.filter((e) => mailIn(v, e)).length;
  state.mailView ||= n("todo") ? "todo" : "all";
  const list = res.emails.filter((e) => mailIn(state.mailView, e));
  const sub = !res.connected ? "Gmail isn't connected yet, so new emails don't arrive by themselves." : `Read every morning between ${esc(res.window)} (Toronto).${res.last_ok ? ` Last read ${ago(res.last_ok)}.` : ""}`;
  const none = { todo: ["Nothing to do", "Interview invitations, tests and requests show up here until you mark them done."], interview: ["No interviews or tests yet", "Invitations move the job forward in your Pipeline."],
    rejection: ["No rejections", "When one arrives you decide here whether to close the application."], confirmation: ["No confirmations yet", "When an employer confirms your application, the job is marked Applied."], all: ["No job emails yet", "Connect Gmail and press Read emails now."] }[state.mailView];
  $("#main").innerHTML = pageHead("Emails", sub, res.connected ? `<button id="mailSync">Read emails now</button>` : `<button class="primary" data-do="go" data-a="#settings" data-b="keys">Connect Gmail</button>`) +
    (res.error ? `<div class="banner bad">${icon("mail")}<span class="grow">${esc(res.error)}</span><button data-do="go" data-a="#settings" data-b="keys">Open API keys</button></div>` : "") +
    `<div class="tabs">${MAIL_VIEWS.map(([v, l]) => `<button data-v="${v}" aria-pressed="${state.mailView === v}" class="${state.mailView === v ? "on" : ""}">${l}<span class="count">${n(v)}</span></button>`).join("")}</div>
     ${list.length ? `<div class="jlist">${list.map(mailRow).join("")}</div>` : empty(...none)}`;
  $$(".tabs [data-v]").forEach((b) => (b.onclick = () => { state.mailView = b.dataset.v; pageEmails(res); }));
  const sync = $("#mailSync");
  if (sync) sync.onclick = async () => {
    sync.disabled = true; sync.textContent = "Reading…";
    try { const r = await post("/api/emails/sync"); toast(r.new ? `${r.new} new job email${r.new > 1 ? "s" : ""}` : "No new job emails", "ok"); refreshCounts(); }
    catch (e) { toast(e.message, "err"); }
    pageEmails();
  };
}
const mailDone = async (d) => { // shows at once; put back if the server says no
  const e = state.mail.find((x) => x.id === N(d.a)), res = state.mailRes, show = (done) => { e.done = done; if (state.lastPage === "emails" && state.mailRes === res) pageEmails(res); };
  show(true);
  try { await post(`/api/emails/${e.id}/done`); toast("Done", "ok"); refreshCounts(); }
  catch (err) { show(false); toast(`Couldn't mark it done: ${err instanceof TypeError ? "no connection" : err.message}`, "err"); }
};
const mailReject = (d) => { const e = state.mail.find((x) => x.id === N(d.a)); return askReject(e.id, e.title, e.company, pageEmails); };
const pipeReject = (d) => { const a = state.pipe.applications.find((x) => x.id === N(d.a)); return askReject(a.mail.id, a.job.title, a.job.company, pageLoadPipe); };
function askReject(id, title, company, after) {
  const m = modal(`<h2>Close this application as rejected?</h2><p class="small"><b>${esc(title)}</b>, ${esc(company)}. It moves to Closed in your Pipeline.</p>
    <div class="actionbar" style="justify-content:flex-end"><button id="mrNo">Cancel</button><button class="primary" id="mrYes">Close as rejected</button></div>`);
  $("#mrNo", m).onclick = () => m.remove();
  $("#mrYes", m).onclick = async () => { m.remove(); try { await post(`/api/emails/${id}/reject`); toast("Closed as rejected", "ok"); refreshCounts(); await after(); } catch (err) { toast(err.message, "err"); } };
}
const mailLink = (d) => {
  const e = state.mail.find((x) => x.id === N(d.a));
  const m = modal(`<h2>Which job is this email about?</h2><p class="small muted">${esc(e.subject)}</p>
    <label class="field"><span>Job</span><select id="mlJob" style="width:100%">${e.likely.map((j) => `<option value="${j.id}" ${j.id === e.job_id ? "selected" : ""}>${esc(j.title)}, ${esc(j.company)}</option>`).join("")}<option value="">Another job (type it below)</option></select></label>
    <div id="mlNew"><label class="field"><span>Company</span><input id="mlCo" value="${esc(e.company || "")}"></label><label class="field"><span>Job title</span><input id="mlTitle" value="${esc(e.title || "")}"></label></div>
    <p class="small muted">The job goes into your Pipeline, and this email is added to its history.</p>
    <div class="actionbar" style="justify-content:flex-end"><button id="mlNo">Cancel</button><button class="primary" id="mlYes">Link job</button></div>`);
  const sel = $("#mlJob", m), show = () => { $("#mlNew", m).hidden = !!sel.value; };
  sel.onchange = show; show();
  $("#mlNo", m).onclick = () => m.remove();
  $("#mlYes", m).onclick = async () => {
    try { await post(`/api/emails/${e.id}/link`, sel.value ? { job_id: +sel.value } : { company: $("#mlCo", m).value, title: $("#mlTitle", m).value }); m.remove(); toast("Linked", "ok"); refreshCounts(); pageEmails(); }
    catch (err) { toast(err.message, "err"); }
  };
};

// ---------------- Network ----------------
const netPerson = (id) => state.net.people.find((p) => p.id === N(id));
const eligibleRecipient = (p) => !p.wrote && !p.refuses && !/\b(?:c\.?\s*e\.?\s*o|chief executive|pdg)\b/i.test(p.role || "");
async function pageNetwork() {
  const request = state.networkRequest = Symbol();
  const response = await api("/api/network");
  if (request !== state.networkRequest) return;
  if (location.hash !== "#network") return;
  state.net = response;
  state.netView ||= "near";
  netDraw();
}
function netDraw() {
  const d = state.net, v = state.netView, inbox = ["near", "remote"].includes(v);
  const typing = document.activeElement?.id === "ncName";
  const busy = BG.tasks.some(t => t.kind === "network" && t.status === "running");
  const all = d.people.filter(p => p.status === "new" && eligibleRecipient(p))
    .sort((a,b) => Number(!!b.email) - Number(!!a.email) || Number(a.kind === "inbox") - Number(b.kind === "inbox"));
  const seen = new Set();
  const selected = all.find(p => p.id === state.netActive);
  const list = all.filter(p => (!selected || selected.company !== p.company || selected === p) && !seen.has(p.company) && seen.add(p.company));
  const ready = list.filter(p => p.email), missing = list.filter(p => !p.email);
  const active = list.find(p => p.id === state.netActive) || list[0];
  const sent = d.people.filter(p => p.status !== "new").sort((a,b) => netDue(b) - netDue(a));
  const tab = (key, label) => `<button data-do="netView" data-a="${key}" aria-pressed="${key === v || (key === "near" && inbox)}" class="${key === v || (key === "near" && inbox) ? "on" : ""}">${label}</button>`;
  const item = p => `<button class="recipient" data-do="netSelect" data-a="${p.id}" aria-pressed="${active?.id === p.id}"><b>${esc(p.name || p.company)}</b><span>${esc([p.role, p.company].filter(Boolean).join(" · "))}</span></button>`;
  const tools = `<details class="net-tools"><summary>More options</summary><div class="actionbar"><button data-do="netAdd">Add contact</button><button data-do="netAddress">Email signature</button><button data-do="netFind" ${busy ? "disabled" : ""}>Refresh companies</button><button data-do="netMore" data-a="${inbox ? v : "near"}" ${busy || !d.left_today ? "disabled" : ""}>Find more contacts</button></div></details>`;
  $("#main").innerHTML = `<div class="outreach">
    ${pageHead("Network", "Review your email before sending.", tools)}
    <div class="tabs">${tab("near","Drafts")}${tab("contacted","Contacted")}${tab("events","Events")}${tab("results","Results")}</div>
    ${busy ? '<p role="status">Looking for contacts…</p>' : ""}
    ${inbox ? `<div class="discover">${netSearchBox()}${finderBox()}</div>
      ${active ? `<label class="mobile-picker">Drafts<select id="mobileRecipient">${list.map(p => `<option value="${p.id}" ${active.id === p.id ? "selected" : ""}>${esc(p.name || p.company)} · ${esc(p.email ? p.company : "Needs email")}</option>`).join("")}</select></label><div class="mail-grid"><aside class="recipients" aria-label="Recipients">
        <h2>Ready to email <span>${ready.length}</span></h2>${ready.map(item).join("")}
        ${missing.length ? `<details ${!active.email ? "open" : ""}><summary>Needs an email · ${missing.length}</summary>${missing.map(item).join("")}</details>` : ""}
        </aside>${netRow(active)}</div>` : empty("No drafts yet","Search for a company above or add a contact in More options.")}` :
      v === "events" ? evList(d) : v === "results" ? netResults(d.results) :
      `<div class="actionbar">${d.gmail ? '<button data-do="netReplies">Check for replies</button>' : ""}${d.replies_at ? ago(d.replies_at) : ""}</div>${d.replies_error ? `<p role="alert">${esc(d.replies_error)}</p>` : ""}${sent.length ? sent.map(netSentRow).join("") : empty("Nobody contacted yet","Sent messages will appear here.")}`}
  </div>`;
  netSearchWire(typing); finderWire();
  if ($("#mobileRecipient")) $("#mobileRecipient").onchange = e => { state.netActive = N(e.target.value); netDraw(); $("#mobileRecipient").focus(); };
  $$("#main .ndraft [data-f]").forEach(el => {
    el.oninput = () => { netPerson(el.dataset.id).message[el.dataset.f] = el.value; };
    el.onchange = () => netSave(el);
  });
}
// ---- one company you name: who is there, best reader first ----
function netSearchBox() {
  const c = state.netCo, busy = state.netBusy;
  return `<form class="nsearch" id="ncForm"><label for="ncName">Find the right person at a company</label>
      <div><input id="ncName" list="ncNames" maxlength="160" autocomplete="off" placeholder="Company name" value="${esc(state.netQ || "")}"><datalist id="ncNames"></datalist><button class="primary" ${busy ? "disabled" : ""}>${busy ? "Looking…" : "Find people"}</button></div></form>
    ${state.net.firecrawl ? `<p class="small muted ncost">Reads their website first. If it names fewer than three useful people, their staff is searched too: about 4 Firecrawl credits, usually 18 at most.</p>` : ""}
    ${busy ? `<div class="banner">Looking for people at ${esc(busy)}. This can take a minute.</div>` : c ? netCompany(c) : ""}`;
}
const NET_STATE = {
  nosite: "Job Radar couldn't find this company's website. Paste it below, or look for someone on LinkedIn.",
  gone: "Their website didn't answer. Check the address below, or look for someone on LinkedIn.",
  closed: "Their website doesn't allow automatic reading, so Job Radar left it alone. Look for someone on LinkedIn instead.",
};
function netCompany(c) {
  c = { ...c, people: (c.refuses || c.wrote ? [] : c.people).filter(eligibleRecipient).sort((a,b) => Number(!!b.email) - Number(!!a.email)) };
  const site = c.website ? c.website.replace(/^https?:\/\/(www\.)?|\/$/g, "") : "", named = c.people.filter((p) => p.kind !== "inbox");
  const row = (p) => `<div class="nopt"><div><div class="t">${esc(p.name || "Company inbox")} <span class="badge ${["poster", "lead", "engineer", "recruiter"].includes(p.reader) ? "b-ok" : p.reader === "top" ? "b-no" : ""}">${esc(p.label)}</span></div>
      <div class="small">${p.role && p.kind !== "inbox" ? `${esc(p.role)}. ` : ""}<span class="muted">${esc(p.why)}</span>${p.linkedin ? ` <a href="${esc(p.linkedin)}" target="_blank" rel="noopener">LinkedIn profile</a>` : ""}</div>
      <div class="small">${p.email ? esc(p.email) : `<span class="muted">${p.none ? "No email found" : "No published email"}</span>`}${/^https?:/.test(p.source_url || "") ? ` <a href="${esc(p.source_url)}" target="_blank" rel="noopener">${p.email ? "where it's published" : "where they're named"}</a>` : ""}${p.email && p.via ? ` <span class="muted">${FOUND_NOTE}</span>` : ""}</div></div>
    ${["sent", "replied", "bounced"].includes(p.status) ? `<span class="small muted">Already contacted</span>` : p.status === "no" ? `<span class="small muted">Said no</span>` : p.listed ? `<span class="small muted">On your list</span>` : `<button class="${p.reader === "top" || c.wrote ? "" : "primary"}" data-do="netChoose" data-a="${p.id}">Write to them</button>`}</div>`;
  return `<section class="card ncard" aria-label="People at ${esc(c.name)}"><div class="nchead"><div><h2>${esc(c.name)}</h2><p class="small muted">${site ? `<a href="${esc(c.website)}" target="_blank" rel="noopener">${esc(site)}</a>` : "No website yet"}${c.town ? `, ${esc(c.town)}` : ""}${c.guessed ? ". Found by name, so check it's the right company." : ""}</p><p class="small">${netLi(c.linkedin, c.linkedin_page)}</p></div>
      <button class="ghost" data-do="netClose">Close</button></div>
    ${c.about ? `<p class="small">${esc(c.about)}</p>` : ""}
    ${c.refuses ? `<div class="banner">Their site says no unsolicited messages, so no emails are shown. Choose another company.</div>` : ""}
    ${c.wrote ? `<div class="banner">You already wrote to ${esc(c.wrote.name)} here${c.wrote.on ? ` on ${netDay(c.wrote.on)}` : ""}. Wait for an answer before you write to someone else.</div>` : ""}
    ${NET_STATE[c.state] ? `<p class="why">${NET_STATE[c.state]}</p>` : ""}
    ${c.staff_note ? `<p class="why">${esc(c.staff_note)}</p>` : ""}
    ${c.people.length ? `${canLook() && !c.refuses ? `<p class="small muted">Write to them looks for a missing email first, for up to 25 credits.</p>` : ""}<label class="small ncmode">What to ask for <select id="ncMode"><option value="near" ${c.ask !== "remote" ? "selected" : ""}>A short meeting near them</option><option value="remote" ${c.ask === "remote" ? "selected" : ""}>An answer to one question</option></select></label><div class="nopts">${c.people.map(row).join("")}</div>` : ""}
    ${!NET_STATE[c.state] && !named.some((p) => p.reader !== "top") ? `<p class="why">${named.length ? "Only people at the top were found." : "Nobody to write to was found."} Look for a manager or engineer on LinkedIn instead.</p>` : ""}
    ${state.net.hunter && !c.refuses ? `<p><button data-do="netAskHunter" data-a="${c.id}">Ask Hunter for published emails</button> <span class="small muted">Uses 1 credit if it finds any.</span></p>` : c.refuses ? "" : `<p class="small">Most websites don't name their managers. A free Hunter key (50 lookups a month) lists people whose work email is published. <button class="sm" data-do="go" data-a="#settings" data-b="keys">Add a Hunter key</button></p>`}
    ${c.refuses ? "" : `<p><button data-do="finderOpen" data-a="${esc(c.website ? site.split("/")[0] : c.name)}">Search their staff with Firecrawl</button></p>`}
    <p><button class="${c.people.length ? "" : "primary"}" data-do="netAdd" data-a="${esc(c.name)}" data-b="${esc(c.website || "")}">Add the person I found</button></p>
    <details ${c.state === "nosite" || c.state === "gone" ? "open" : ""}><summary class="small">${site ? "Wrong website?" : "Add their website"}</summary><div class="nfind"><input id="ncSite" aria-label="Website of ${esc(c.name)}" placeholder="company.com" value="${esc(site)}"><button data-do="netSite">Read this one</button></div></details></section>`;
}
function netSearchWire(typing) {
  const f = $("#ncForm"); if (!f) return;
  const q = $("#ncName");
  f.onsubmit = (e) => { e.preventDefault(); netSearch(q.value); };
  q.oninput = () => {
    state.netQ = q.value; clearTimeout(q.timer);
    if (q.value.trim().length > 1) q.timer = setTimeout(async () => {
      const r = await api(`/api/network/companies?q=${encodeURIComponent(q.value.trim())}`).catch(() => null);
      if (r && q.isConnected) $("#ncNames").innerHTML = r.names.map((n) => `<option value="${esc(n)}"></option>`).join("");
    }, 300);
  };
  if ($("#ncMode")) $("#ncMode").onchange = (e) => (state.netCo.ask = e.target.value);
  if (typing) { q.focus(); q.setSelectionRange(q.value.length, q.value.length); }
}
const netHere = () => location.hash === "#network" && state.net;
async function netSearch(name, website = "") {
  name = name.trim();
  if (!name) { toast("Type a company's name first.", "err"); return $("#ncName")?.focus(); }
  if (state.netBusy) return;
  Object.assign(state, { netBusy: name, netQ: name }); if (!["near", "remote"].includes(state.netView)) state.netView = "near";
  netDraw(); $("#ncForm").scrollIntoView({ block: "nearest" });
  try { const c = await post("/api/network/search", { company: name, website, mode: state.netView }); state.netCo = { ...c, ask: c.mode }; }
  catch (e) { toast(e.message, "err"); }
  state.netBusy = "";
  if (netHere()) netDraw();
}
async function netChoose(id, el) {
  const p = state.netCo.people.find((x) => x.id === id), mode = $("#ncMode").value;
  el.disabled = true;
  try {
    const issue = await writeTo([p], mode, (t) => (el.textContent = t));
    if (issue) toast(issue, "err");
    Object.assign(p, { listed: true, status: "new" }); state.netView = mode;
    state.netActive = id; state.netCo = null; toast(p.email ? "Draft ready" : "Draft saved. Find a work email to send it.", "ok");
    if (netHere()) { await pageNetwork(); $(`#np${id}`)?.scrollIntoView({ block: "start" }); }
  } catch (e) { toast(e.message, "err"); el.disabled = false; el.textContent = "Write to them"; }
}
// ---- suggested companies: people in the positions likely to answer, you tick who to write to ----
const canLook = () => state.net.firecrawl;
const needsMail = (p) => canLook() && !p.email && !p.none && (p.name || "").includes(" ");
// Finds the missing emails, then has all the letters written in one go. Nothing is sent.
async function writeTo(people, mode, say) {
  const look = state.netCo?.refuses && people.some((p) => state.netCo.people.includes(p)) ? [] : people.filter(needsMail);
  let done = 0, why = "";
  if (look.length) say(`Finding ${look.length > 1 ? "emails" : "their email"}…`);
  await Promise.all(look.map(async (p) => {
    try { const r = await post(`/api/network/${p.id}/find-email`, {}); Object.assign(p, { email: r.email, none: !r.found, via: r.found ? "firecrawl" : "" }); }
    catch (e) { why = e.message; }
    if (look.length > 1) say(`Finding emails, ${++done} of ${look.length}…`);
  }));
  say(people.length > 1 ? "Writing the letters…" : "Writing…");
  await post("/api/network/choose", { ids: people.map((p) => p.id), mode });
  return why;
}
async function ideasLoad() {
  const r = await api("/api/network/suggested").catch(() => null);
  if (!r) return;
  state.ideas = r.companies;
  if (netHere()) netDraw();
}
const ideasHere = () => (state.ideas || []).filter((c) => c.mode === state.netView);
const ideasPicked = () => ideasHere().flatMap((c) => c.people.filter((p) => p.on));
function ideasBox(busy) {
  const list = ideasHere(), wait = busy || state.ideasBusy ? "disabled" : "";
  const row = (p) => `<label class="ipick"><input type="checkbox" data-pick="${p.id}" ${p.on ? "checked" : ""} ${wait}><span><b>${esc(p.name)}</b> <span class="badge ${p.reader === "senior" ? "" : "b-ok"}">${esc(p.label)}</span><br><span class="small">${esc([p.role, p.place].filter(Boolean).join(", "))}. <span class="muted">${esc(p.why)}${p.email ? " Email known." : p.none ? " No email found." : ""}</span></span></span></label>`;
  const card = (c) => `<fieldset class="icard"><legend>${esc(c.name)}</legend><p class="small muted">${[c.town ? esc(c.town) : "", c.website ? `<a href="${esc(c.website)}" target="_blank" rel="noopener">Website</a>` : "", netLi(c.linkedin, c.linkedin_page)].filter(Boolean).join(", ")}</p>
      ${c.hiring ? `<p class="small">Hiring: ${esc(c.hiring.slice(0, 120))}</p>` : c.about ? `<p class="small">${esc(c.about.slice(0, 160))}</p>` : ""}
      ${c.people.length ? c.people.map(row).join("") : `<p class="small">Nobody in a useful position was found. Look on LinkedIn:</p><div class="nlinks">${c.titles.slice(0, 3).map((t) => `<a class="btn sm" href="${esc(t.url)}" target="_blank" rel="noopener">${esc(t.title)} ${icon("ext", 13)}</a>`).join("")}</div>`}
      <p><button class="sm" data-do="ideasSkip" data-a="${c.id}" ${wait}>Not this company</button></p></fieldset>`;
  return `<section class="card ncard" id="ideas" aria-label="People at new companies"><h2>People at new companies</h2>
    <p class="small">Finds up to five companies and the people there most likely to answer: team leads, managers, senior developers and recruiters. Tick who you want to write to, one per company.</p>
    ${list.map(card).join("")}
    ${list.some((c) => c.people.length) ? `<div class="ibar"><button class="primary" id="ideasGo" data-do="ideasWrite"></button><span class="small muted" id="ideasCost" role="status"></span></div>` : ""}
    <p><button class="${list.length ? "" : "primary"}" data-do="ideasFind" ${wait}>${list.length ? "Suggest more companies" : "Suggest companies and people"}</button> <span class="small muted">${canLook() ? "About 20 Firecrawl credits, usually 90 at most." : "Free. Reads their websites only."}</span></p>
    ${canLook() ? "" : `<p class="small">Most websites don't name their managers. With your own Firecrawl key their staff is searched too. <button class="sm" data-do="go" data-a="#settings" data-b="keys">Add a Firecrawl key</button></p>`}</section>`;
}
function ideasBar() {
  const b = $("#ideasGo"); if (!b) return;
  const on = ideasPicked(), look = on.filter(needsMail).length;
  b.disabled = !on.length || on.length > 5 || !!state.ideasBusy;
  b.textContent = state.ideasBusy || (on.length ? `Write to ${on.length} ${on.length > 1 ? "people" : "person"}` : "Write to them");
  $("#ideasCost").textContent = state.ideasBusy ? "" : on.length > 5 ? "Choose five at most." : !on.length ? "Tick someone first." : `${look ? `Finds ${look} missing ${look > 1 ? "emails" : "email"} first, up to ${look * 25} credits. ` : ""}You read each letter before you send it.`;
}
function ideasWire() {
  $$("#ideas [data-pick]").forEach((el) => (el.onchange = () => {
    const c = ideasHere().find((x) => x.people.some((p) => p.id === N(el.dataset.pick)));
    for (const p of c.people) { p.on = p.id === N(el.dataset.pick) && el.checked; $(`#ideas [data-pick="${p.id}"]`).checked = p.on; } // one per company
    ideasBar();
  }));
  ideasBar();
}
async function ideasSkip(id, el) {
  el.disabled = true;
  try { await post(`/api/network/leads/${id}/skip`, {}); state.ideas = state.ideas.filter((c) => c.id !== id); if (netHere()) netDraw(); }
  catch (e) { toast(e.message, "err"); el.disabled = false; }
}
async function ideasWrite() {
  const on = ideasPicked(), mode = state.netView; if (!on.length || state.ideasBusy) return;
  const say = (t) => { state.ideasBusy = t; ideasBar(); };
  say("Starting…"); netDraw();
  try {
    const why = await writeTo(on, mode, say), mails = on.filter((p) => p.email).length;
    state.ideas = state.ideas.filter((c) => !c.people.some((p) => on.includes(p)));
    toast(`${on.length} ${on.length > 1 ? "drafts" : "draft"} ready below, ${mails} with an email${why ? `. ${why}` : ""}`, why ? "" : "ok");
    state.ideasBusy = "";
    if (netHere()) { await pageNetwork(); $(`#np${(on.find((p) => p.email) || on[0]).id}`)?.scrollIntoView({ block: "start" }); }
  } catch (e) { state.ideasBusy = ""; toast(e.message, "err"); if (netHere()) netDraw(); }
}
async function netAskHunter(id, el) {
  el.disabled = true; el.textContent = "Asking…";
  try { const r = await post(`/api/network/companies/${id}/hunter`, {}); state.netCo = { ...state.netCo, ...r }; toast(r.new ? `${r.new} more ${r.new > 1 ? "people" : "person"}` : "Hunter knows nobody new here", r.new ? "ok" : ""); }
  catch (e) { toast(e.message, "err"); }
  if (netHere()) netDraw();
}
// ---- people by company, position and city, through your own Firecrawl key ----
const FOUND_NOTE = "Found by Firecrawl, not on a public page";
const LEVELS = [["", "Any"], ["manager", "Manager"], ["senior", "Senior"], ["head", "Head"], ["director", "Director"], ["vp", "VP"], ["entry", "Entry level"]];
const finder = () => (state.finder ||= { q: { company: "", position: "Engineering manager", city: "", seniority: "", limit: 10 }, rows: [], cursor: "", saved: null, open: false, busy: "" });
function finderRow(p) {
  if (!eligibleRecipient(p)) return "";
  const f = finder(), gone = ["sent", "replied", "bounced"].includes(p.status), wait = f.busy ? "disabled" : "";
  return `<div class="nopt"><div><div class="t">${esc(p.name)} <span class="badge ${["lead", "engineer", "recruiter"].includes(p.reader) ? "b-ok" : p.reader === "top" ? "b-no" : ""}">${esc(p.label)}</span></div>
      <div class="small">${esc([p.role, p.company, p.place].filter(Boolean).join(", "))}${p.linkedin ? ` <a href="${esc(p.linkedin)}" target="_blank" rel="noopener">LinkedIn profile</a>` : ""}</div>
      <div class="small">${p.email ? `${esc(p.email)} <span class="muted">${p.via ? (p.verified ? "Verified" : "Not verified") : ""}</span>` : `<span class="muted">${p.refuses ? "Their site says no unsolicited messages" : p.none ? "No email found" : ""}</span>`}</div>
      ${p.wrote && !gone ? `<div class="small muted">You already wrote to ${esc(p.wrote.name)} here. One recipient per company.</div>` : ""}</div>
    <div class="nacts">${gone ? `<span class="small muted">Already contacted</span>` : p.status === "no" ? `<span class="small muted">Said no</span>` : `${p.email || p.refuses ? "" : `<button data-do="finderMail" data-a="${p.id}" ${wait}>${p.none ? "Try again" : "Find email"}</button>`}${p.listed ? `<span class="small muted">On your list</span>` : `<button class="${p.wrote || p.reader === "top" ? "" : "primary"}" data-do="finderWrite" data-a="${p.id}" ${wait}>Write to them</button>`}`}</div></div>`;
}
function finderBox() {
  const f = finder(), q = f.q, opt = (list, now) => list.map(([v, l]) => `<option value="${v}" ${String(now) === String(v) ? "selected" : ""}>${l}</option>`).join("");
  const old = (f.saved || []).filter((p) => !f.rows.some((r) => r.id === p.id));
  return `<details class="card nfinder" id="finder" ${f.open ? "open" : ""}><summary>Search people by company, position or city</summary>
    ${!state.net.firecrawl ? `<p class="small">This uses your own Firecrawl key and credits. You see the people first, then choose whose email to find.</p><p><button class="primary" data-do="go" data-a="#settings" data-b="keys">Add a Firecrawl key</button></p>`
      : `<form id="ffForm"><label>Company or website (optional)<input id="ffCo" maxlength="160" autocomplete="off" value="${esc(q.company)}"></label>
      <label>Position<input id="ffPos" maxlength="120" list="ffTitles" autocomplete="off" value="${esc(q.position)}"></label><datalist id="ffTitles">${["Engineering manager", "Software team lead", "Data team lead", "Senior software developer", "Campus recruiter"].map((t) => `<option value="${t}"></option>`).join("")}</datalist>
      <label>City or country (optional)<input id="ffCity" maxlength="80" autocomplete="off" placeholder="Toronto" value="${esc(q.city)}"></label>
      <label>Level<select id="ffSen">${opt(LEVELS, q.seniority)}</select></label><label>How many<select id="ffN">${opt([[5, 5], [10, 10], [25, 25]], q.limit)}</select></label>
      <button class="primary" ${f.busy ? "disabled" : ""}>${f.busy === "search" ? "Searching…" : "Find people"}</button></form>
      <p class="small muted">A search costs about 1 credit per person and stops at ${q.limit * 2 + 10}. An email costs up to 25, and usually nothing when none is found.${f.used ? ` Used since you opened this page: ${f.used}.` : ""}</p>
      ${f.note ? `<p class="why" role="status">${esc(f.note)}</p>` : ""}
      ${f.rows.length ? `<div class="nopts">${f.rows.map(finderRow).join("")}</div>` : ""}${f.cursor ? `<p><button data-do="finderMore" ${f.busy ? "disabled" : ""}>Load more</button></p>` : ""}
      ${old.length ? `<h3>Found earlier</h3><div class="nopts">${old.map(finderRow).join("")}</div>` : ""}`}</details>`;
}
function finderWire() {
  const el = $("#finder"), f = finder(); if (!el) return;
  el.ontoggle = () => { f.open = el.open; if (el.open) finderSaved(); };
  const form = $("#ffForm"); if (!form) return;
  const read = () => Object.assign(f.q, { company: $("#ffCo").value.trim(), position: $("#ffPos").value.trim(), city: $("#ffCity").value.trim(), seniority: $("#ffSen").value, limit: N($("#ffN").value) });
  form.oninput = read;
  $("#ffN").onchange = () => { read(); netDraw(); $("#ffN")?.focus(); };
  form.onsubmit = (e) => { e.preventDefault(); read(); finderSearch(false); };
}
async function finderSaved() {
  const f = finder(); if (f.saved || !state.net.firecrawl) return;
  f.saved = [];
  const r = await api("/api/network/finder").catch(() => null);
  f.saved = r ? r.people : null;
  if (r?.people.length && netHere()) netDraw();
}
function finderOpen(company) {
  const f = finder(); f.open = true; f.q.company = company;
  netDraw(); finderSaved(); $("#finder").scrollIntoView({ block: "start" }); $("#ffPos")?.focus({ preventScroll: true });
}
async function finderSearch(more) {
  const f = finder(); if (f.busy) return;
  if (!more && !f.q.company && !f.q.position) { toast("Type a company or a position first.", "err"); return $("#ffCo").focus(); }
  if (!more) f.asked = { ...f.q, mode: state.netView === "remote" ? "remote" : "near" };
  Object.assign(f, { busy: "search", note: "" }); netDraw();
  try {
    const r = await post("/api/network/finder", { ...f.asked, cursor: more ? f.cursor : "" });
    f.rows = more ? [...f.rows, ...r.people.filter((p) => !f.rows.some((x) => x.id === p.id))] : r.people;
    f.cursor = r.cursor; f.used = (f.used || 0) + r.credits;
    f.note = r.people.length ? "" : more ? "No more people found." : "Nobody found. Try a shorter position, or fewer boxes.";
  } catch (e) { f.note = e.message; }
  f.busy = "";
  if (netHere()) netDraw();
}
async function finderMail(id, el) {
  const f = finder(); if (f.busy) return;
  f.busy = "mail"; el.disabled = true; el.textContent = "Looking…";
  try {
    const r = await post(`/api/network/${id}/find-email`, {}); f.used = (f.used || 0) + r.credits;
    for (const p of [...f.rows, ...(f.saved || [])]) if (p.id === id) Object.assign(p, { email: r.email, verified: r.verified, via: r.found ? "firecrawl" : "", none: !r.found });
    const c = state.netCo?.people.find((p) => p.id === id); if (c && r.email) Object.assign(c, { email: r.email, via: "firecrawl" });
    toast(r.found ? `Email found${r.verified ? " and verified" : ", not verified"}` : r.elsewhere ? "Only an address at another company was found, so it wasn't saved" : "No work email found", r.found ? "ok" : "");
  } catch (e) { toast(e.message, "err"); }
  f.busy = "";
  if (netHere()) await pageNetwork();
}
async function finderWrite(id, el) {
  const f = finder(); if (f.busy) return;
  const mode = state.netView === "remote" ? "remote" : "near";
  f.busy = "write"; el.disabled = true; el.textContent = "Writing…";
  try {
    const person = [...f.rows, ...(f.saved || [])].find(p => p.id === id);
    if (!person || !eligibleRecipient(person)) throw new Error("Choose an eligible contact first.");
    const issue = await writeTo([person], mode, text => (el.textContent = text));
    if (issue) toast(issue, "err");
    for (const p of [...f.rows, ...(f.saved || [])]) if (p.id === id) Object.assign(p, { listed: true, status: "new" });
    state.netActive = id; f.open = false; toast("Draft ready", "ok"); f.busy = "";
    if (netHere()) { await pageNetwork(); $(`#np${id}`)?.scrollIntoView({ block: "start" }); }
  } catch (e) { f.busy = ""; toast(e.message, "err"); if (netHere()) netDraw(); }
}
const netLi = (url, exact) => `<a href="${esc(url)}" target="_blank" rel="noopener">${exact ? "Company's LinkedIn page" : "Search for the company on LinkedIn"} ${icon("ext", 13)}</a>`;
function netWho(p) {
  const site = p.website ? `<a href="${esc(p.website)}" target="_blank" rel="noopener">${esc(p.company)}</a>` : esc(p.company);
  const name = p.name || (p.kind === "inbox" ? "Company inbox" : p.kind === "search" ? "Find the right person" : p.role || "Unknown name");
  return `<div class="t">${esc(name)}</div><div class="small">${p.role && p.role !== name ? `${esc(p.role)}, ` : ""}${site}${p.town && p.town !== "Remote" ? `, ${esc(p.town)}` : ""}</div><div class="small">${netLi(p.company_linkedin, p.company_page)}</div>`;
}
function netRow(p) {
  const m = p.message;
  const source = p.via ? (p.verified ? "Verified by Firecrawl" : "Unverified · check before sending") : p.by_hand ? "Added manually" : p.source_url ? "Published work email" : "Work email · verify before sending";
  const lookup = `<div class="address-search"><p>No work email yet.</p>
    ${state.net.firecrawl ? `<button class="primary" data-do="finderMail" data-a="${p.id}">Find work email</button> <small>Up to 25 credits</small>` : ""}
    ${state.net.hunter ? `<button data-do="netHunter" data-a="${p.id}">Check Hunter</button>` : ""}
    <div class="nfind"><input type="email" id="ne${p.id}" aria-label="Work email" placeholder="Work email"><button data-do="netEmail" data-a="${p.id}">Save</button></div></div>`;
  const body = p.edit ? `<label>Subject<input maxlength="200" data-f="subject" data-id="${p.id}" value="${esc(m.subject)}"></label>
    <label>Message<textarea maxlength="4000" data-f="email" data-id="${p.id}">${esc(m.email)}</textarea></label>` :
    `<h3>${esc(m.subject)}</h3><div class="mail-body">${esc(m.email)}</div>`;
  return `<article id="np${p.id}" class="mail-editor"><header><h2>${esc(p.name || p.company)}</h2>
    <div class="muted">${esc([p.role, p.company].filter(Boolean).join(" · "))}</div>
    ${p.email ? `<p>${esc(p.email)}</p><small>${esc(source)} ${p.source_url && /^https?:\/\//i.test(p.source_url) ? `<a href="${esc(p.source_url)}" target="_blank" rel="noopener">View source</a>` : ""} <button class="sm ghost" data-do="netEmail" data-b="remove" data-a="${p.id}">Remove</button></small>` : lookup}</header>
    <div class="ndraft">${m.plain ? '<p class="why">Waiting for a custom draft. You can also edit this one and replace the bracketed text.</p>' : ""}${body}
    <div class="actionbar">${p.email ? state.net.gmail ? `<button class="primary" data-do="netSend" data-a="${p.id}">Review &amp; send</button>` : '<button class="primary" data-do="go" data-a="#settings" data-b="keys">Connect Gmail</button>' : ""}
    <button data-do="netEdit" data-a="${p.id}">${p.edit ? "Save draft" : "Edit"}</button>
    <button class="ghost" data-do="netStatus" data-a="${p.id}" data-b="skipped">Skip</button>
    <button class="ghost" data-do="netCopy" data-a="${p.id}" data-b="email">Copy email</button>
    ${p.email ? `<button class="ghost" data-do="netStatus" data-a="${p.id}" data-b="sent">Sent elsewhere</button>` : ""}</div></div></article>`;
}
const netDue = (p) => p.status === "sent" && p.due && new Date(p.due) <= Date.now();
function netSentRow(p) {
  const [label, cls] = netDue(p) ? ["Follow-up due", "b-unclear"] : { sent: ["Waiting for a reply", ""], replied: ["Replied", "b-ok"], no: ["Don't contact", "b-no"], bounced: ["Didn't arrive", "b-no"] }[p.status];
  const tip = p.status === "replied" ? [p.maybe_no ? "This may be a no. Read it, then press They said no if it is." : p.message.next, p.mode === "near" && !p.maybe_no ? "Before any paid work, check that your study or work permit allows it." : ""].filter(Boolean).join(" ")
    : p.status === "bounced" ? "That address doesn't exist. Find a current work address before trying again."
    : p.status !== "sent" ? "" : netDue(p) ? (p.follow_ups ? "Still no reply. One last short note is fine, then leave it." : `No reply since ${netDay(p.last_sent)}. One short follow-up is fine.`)
    : p.due ? `${p.follow_ups ? "Last follow-up" : "Follow-up"} due ${netDay(p.due)} if they don't reply.` : "No more follow-ups. If they answer, it shows here.";
  const b = (what, text, cls = "") => `<button class="sm ${cls}" data-do="netStatus" data-a="${p.id}" data-b="${what}">${text}</button>`;
  return `<div class="mrow"><div><div class="m2"><span class="badge ${cls}">${label}</span><span class="small muted">${p.channel === "linkedin" ? "LinkedIn" : p.channel === "gmail" ? "Sent from Gmail" : "Email"}${p.contacted_at ? `, ${ago(p.contacted_at)}` : ""}${p.follow_ups && p.last_sent !== p.contacted_at ? `, followed up ${ago(p.last_sent)}` : ""}</span></div>${netWho(p)}
    ${tip ? `<p class="small why">${esc(tip)}</p>` : ""}
    <div class="acts">${netDue(p) && p.email && p.channel !== "linkedin" ? `<button class="sm primary" data-do="netFollow" data-a="${p.id}">Write follow-up</button><button class="sm" data-do="netLetGo" data-a="${p.id}">Let it go</button>` : ""}
      ${p.reply ? `<a class="btn sm" href="${esc(p.reply)}" target="_blank" rel="noopener">Open reply ${icon("ext", 13)}</a>` : ""}
      ${p.status === "sent" ? b("replied", "They replied") : ""}${p.status === "bounced" ? b("new", "Try another way") : ""}
      ${["sent", "replied"].includes(p.status) ? b("no", "They said no") + (p.channel === "gmail" ? "" : b("new", "Not sent yet", "ghost")) : ""}</div></div></div>`;
}
const netDay = (iso) => new Date(iso).toLocaleDateString("en-CA", { month: "short", day: "numeric" });
// Send from Gmail: the page shows who it goes to and how it looks, and only the button in this box sends it.
async function netSend(id) {
  const p = netPerson(id), d = state.net;
  await p.saving;
  if (p.saveError) return toast(p.saveError, "err");
  if (!eligibleRecipient(p) || !p.email) return;
  const { subject, email } = p.message, recipient = p.email;
  const m = modal(`<h2>Send this letter?</h2><p class="small">To <b>${esc(p.name ? `${p.name}, ` : "")}${esc(p.email)}</b><br>From ${esc(d.gmail)}<br>Subject: ${esc(p.message.subject)}</p>
    <div class="mail-body">${esc(email)}</div>
    ${p.by_hand ? `<p class="small why">Confirm this is their work address and you have permission to contact them.</p>` : ""}
    ${d.address ? "" : `<p class="small why">Your letters have no mailing address yet. Canada's anti-spam law asks for one in business email. <button class="sm ghost" id="nsAddr">Add it</button></p>`}
    <p class="small muted">Sent from your Gmail, so it's in your Sent folder. ${d.sends_left} of ${d.limit} new people left today.</p>
    <div class="actionbar" style="justify-content:flex-end"><button id="nsNo">Cancel</button><button id="nsTest">Send me a test</button><button class="primary" id="nsYes" ${d.sends_left ? "" : "disabled"}>Send</button></div>`);
  $("#nsNo", m).onclick = () => m.remove();
  if ($("#nsAddr", m)) $("#nsAddr", m).onclick = () => { m.remove(); netAddress(); };
  const go = async (what, b, label) => {
    $$("button", m).forEach((x) => (x.disabled = true)); b.textContent = "Sending…";
    try {
      await p.saving;
      const r = await post(`/api/network/${id}/send`, { what, subject, email, recipient });
      if (what === "test") toast(`Test sent to ${d.gmail}`, "ok");
      else { m.remove(); netSentToast(r); return pageNetwork(); }
    } catch (e) { toast(e.message, "err"); }
    $$("button", m).forEach((x) => (x.disabled = false)); $("#nsYes", m).disabled = !d.sends_left; b.textContent = label;
  };
  $("#nsYes", m).onclick = (e) => go("first", e.target, "Send");
  $("#nsTest", m).onclick = (e) => go("test", e.target, "Send me a test");
}
const netSentToast = (r) => (r.sure ? toast("Sent. Job Radar will watch for a reply", "ok") : toast("Gmail didn't confirm. Look in your Sent folder before you send it again", "err"));
async function netFollow(id) {
  const p = netPerson(id), byMail = p.channel !== "linkedin" && p.email, canSend = byMail && state.net.gmail;
  if (!byMail) return;
  const recipient = p.email;
  let f;
  try { f = await api(`/api/network/${id}/follow-up`); } catch (e) { return toast(e.message, "err"); }
  const m = modal(`<h2>${p.follow_ups ? "Last follow-up" : "Follow up"} with ${esc(p.name || p.company)}</h2>
    <p class="small muted">${canSend ? `To ${esc(p.email)}, from your Gmail, in the same conversation. Job Radar looks for a reply first and won't send if there is one.` : "Copy it, send it yourself, then press I sent it."}</p>
    <div id="nfBox">${byMail ? f.letter : ""}</div>
    <textarea id="nfText" class="${byMail ? "" : "short"}" aria-label="Follow-up" ${byMail ? "hidden" : ""}>${esc(byMail ? f.email : f.note)}</textarea>
    <div class="actionbar" style="justify-content:flex-end"><button id="nfNo">Cancel</button>${byMail ? `<button id="nfEdit">Edit wording</button>` : ""}
      ${canSend ? `<button class="primary" id="nfSend">Send</button>` : `<button id="nfCopy">Copy</button><button class="primary" id="nfDone">I sent it</button>`}</div>`);
  m.firstElementChild.classList.add("wide");
  const text = $("#nfText", m), shown = async () => {
    if (text.value !== f.email) Object.assign(f, await post(`/api/network/${id}/letter`, { subject: f.subject, email: text.value }), { email: text.value });
  };
  const run = (sel, fn) => { const b = $(sel, m); if (b) b.onclick = async () => { b.disabled = true; try { await fn(b); } catch (e) { toast(e.message, "err"); } b.disabled = false; }; };
  $("#nfNo", m).onclick = () => m.remove();
  run("#nfEdit", async (b) => {
    if (!text.hidden) { await shown(); $("#nfBox", m).innerHTML = f.letter; }
    text.hidden = !text.hidden; $("#nfBox", m).hidden = !text.hidden; b.textContent = text.hidden ? "Edit wording" : "Show letter";
  });
  run("#nfSend", async () => { const r = await post(`/api/network/${id}/send`, { what: "follow-up", subject: f.subject, email: text.value, recipient }).catch((e) => { pageNetwork(); throw e; }); m.remove(); netSentToast(r); pageNetwork(); });
  run("#nfCopy", async () => {
    if (byMail) { await shown(); await netClip(Promise.resolve(f)); } else await navigator.clipboard.writeText(text.value);
    toast("Copied", "ok");
  });
  run("#nfDone", async () => { await post(`/api/network/${id}/follow-up`, { action: "sent" }); m.remove(); toast("Follow-up noted", "ok"); pageNetwork(); });
}
async function netLetGo(id) { await post(`/api/network/${id}/follow-up`, { action: "stop" }); toast("No more follow-ups for this person", "ok"); return pageNetwork(); }
async function netReplies(el) {
  el.disabled = true; el.textContent = "Looking…";
  try { const r = await post("/api/network/replies", {}); toast(r.replied ? `${r.replied} new repl${r.replied > 1 ? "ies" : "y"}` : r.bounced ? `${r.bounced} letter${r.bounced > 1 ? "s" : ""} didn't arrive` : "No new replies", r.replied ? "ok" : ""); }
  catch (e) { toast(e.message, "err"); }
  return pageNetwork();
}
// The letter keeps its look when it's pasted into Gmail or Outlook; plain-text boxes get the words.
const netClip = (letter) => navigator.clipboard.write([new ClipboardItem({ "text/html": letter.then((l) => new Blob([l.letter], { type: "text/html" })), "text/plain": letter.then((l) => new Blob([l.plain], { type: "text/plain" })) })]);
// ---- events and results
const evTime = (iso) => new Date(iso).toLocaleTimeString("en-CA", { hour: "numeric", minute: "2-digit", timeZone: "America/Toronto" });
const evPart = (iso, o) => new Date(iso).toLocaleDateString("en-CA", { ...o, timeZone: "America/Toronto" });
function evCalendar(e) {
  const t = (iso) => new Date(iso).toISOString().replace(/[-:]|\.\d+/g, "");
  return `https://calendar.google.com/calendar/render?${new URLSearchParams({ action: "TEMPLATE", text: e.title, dates: `${t(e.starts)}/${t(e.ends)}`, location: e.place || "", details: e.url || "" })}`;
}
function evRow(e) {
  const b = (st, text, cls = "") => `<button class="sm ${cls}" data-do="evMark" data-a="${e.id}" data-b="${st}">${text}</button>`;
  return `<div class="evrow"><div class="evday"><span>${evPart(e.starts, { weekday: "short" })}</span><b>${evPart(e.starts, { day: "numeric" })}</b><span>${evPart(e.starts, { month: "short" })}</span></div>
    <div><div class="t">${e.url ? `<a href="${esc(e.url)}" target="_blank" rel="noopener">${esc(e.title)}</a>` : esc(e.title)}</div>
    <div class="small">${evTime(e.starts)}, ${esc(e.place || "place is on the event page")}</div>
    <div class="small muted">${e.host ? `Hosted by ${esc(e.host)}` : ""}${e.link ? ` <span class="badge b-acc">${esc(e.link)}</span>` : ""}${e.gone && !e.past ? ` <span class="badge b-no">No longer listed, check the page</span>` : ""}</div>
    <div class="acts">${e.past ? `<button class="sm primary" data-do="netMet" data-a="${e.id}">Add someone you met</button>${b("hidden", "Done")}`
      : e.going ? `<a class="btn sm" href="${esc(evCalendar(e))}" target="_blank" rel="noopener">Add to Google Calendar ${icon("ext", 13)}</a>${b("new", "Not going")}`
      : `${b("going", "I'm going")}${b("hidden", "Not for me", "ghost")}`}</div></div></div>`;
}
function evList(d) {
  const part = (title, list) => (list.length ? `<h2>${title}</h2><div class="jlist evlist">${list.map(evRow).join("")}</div>` : "");
  const next = d.events.filter((e) => !e.going && !e.past), why = state.evWhy || "";
  const chips = [["", "All"], ["Tech", "Tech"], ["Careers", "Careers"]].map(([k, l]) => `<button class="sm ${why === k ? "primary" : ""}" aria-pressed="${why === k}" data-do="evWhy" data-a="${k}">${l}</button>`).join("");
  return part("Who did you meet?", d.events.filter((e) => e.going && e.past).reverse()) + part("You're going", d.events.filter((e) => e.going && !e.past)) +
    (next.length ? `<div class="evhead"><h2>Coming up</h2><div class="evchips">${chips}</div></div>
      ${next.some((e) => !why || e.why === why) ? `<div class="jlist evlist">${next.filter((e) => !why || e.why === why).map(evRow).join("")}</div>` : `<p class="small muted">None of these right now.</p>`}`
      : d.at ? empty("Nothing coming up", "New events are added every morning. You can also follow a group you like.")
      : `<div class="empty"><b>Find events near you</b>Job Radar reads the public calendars of Toronto tech groups and the library's career workshops.<div class="actionbar"><button class="primary" data-do="evRefresh">Find events</button></div></div>`) +
    `<p class="small muted netfoot">${d.at ? `Read ${ago(d.at)}. ` : ""}<button class="sm ghost" data-do="evRefresh">Refresh events</button><button class="sm ghost" data-do="evFollow">Follow a group</button>
      ${d.own.map((f) => `<br>Following ${esc(f.name)} <button class="sm ghost" data-do="evDrop" data-a="${esc(f.id)}">Stop</button>`).join("")}
      ${d.down.length ? `<br>Didn't answer last time: ${d.down.map(esc).join(", ")}.` : ""}<br>From the calendars of ${d.groups.map(esc).join(", ")}. Contains information licensed under the Open Government Licence – Toronto.</p>`;
}
function netResults(r) {
  if (!r.written) return empty("No messages yet", "Once you've written to people, this shows which messages get replies.");
  const pct = (a, n) => Math.round((a / n) * 100), splits = r.splits.filter((x) => x.parts.length > 1);
  return `<div class="card"><p class="resline"><b>${r.replied}</b> of <b>${r.written}</b> people replied${r.no ? `, ${r.no} of them with a no` : ""}.</p>
      <p class="small muted">${[r.days !== null ? `Half of the replies came within ${r.days < 1 ? "a day" : `${r.days} day${r.days > 1 ? "s" : ""}`}.` : "", r.after_follow_up ? `${r.after_follow_up} came after a follow-up.` : "", r.bounced ? `${r.bounced} letter${r.bounced > 1 ? "s" : ""} didn't arrive.` : ""].filter(Boolean).join(" ")}</p></div>
    ${r.settled && !splits.length ? `<p class="small muted netfoot">Nothing to compare yet: your messages so far were all of the same kind.</p>` : r.settled ? `<h2>What gets replies</h2><div class="jlist">${splits.map((x) => `<section class="ressplit"><h3>${esc(x.split)}</h3>
      ${x.parts.map((p) => `<div class="bars"><span>${esc(p.name)}</span><div class="bar"><div style="width:${pct(p.replies, p.of)}%"></div></div><span class="right">${p.replies} of ${p.of}</span></div>`).join("")}
      <p class="small muted">${esc(x.verdict)}</p></section>`).join("")}</div>
      <p class="small muted netfoot">Based on ${r.settled} people who have had ${r.wait} days to answer. Newer messages count once they're a week old.</p>`
      : `<p class="small muted netfoot">Comparisons start once your first messages are ${r.wait} days old.</p>`}`;
}
async function evRefresh(el) {
  el.disabled = true; el.textContent = "Reading calendars…";
  try { const r = await post("/api/network/events", {}); toast(r.new ? `${r.new} new event${r.new > 1 ? "s" : ""}` : "No new events", r.new ? "ok" : ""); } catch (e) { toast(e.message, "err"); }
  return pageNetwork();
}
async function evMark(id, status) {
  const was = state.net.events.find((e) => e.id === N(id))?.going ? "going" : "new";
  await post(`/api/network/events/${id}`, { status });
  toast({ going: "You'll get a reminder the day before", hidden: "Removed", new: "Moved back to Coming up" }[status], "ok", status === "hidden" ? async () => { await post(`/api/network/events/${id}`, { status: was }); pageNetwork(); } : undefined);
  return pageNetwork();
}
function evFollow() {
  const m = modal(`<h2>Follow a group</h2><p class="small">Paste the link of a group's page on Luma. Its events are added here every morning.</p>
    <label class="field"><span>Luma link</span><input id="efUrl" placeholder="luma.com/group-name"></label>
    <div class="actionbar" style="justify-content:flex-end"><button id="efNo">Cancel</button><button class="primary" id="efYes">Follow</button></div>`);
  $("#efUrl", m).focus();
  $("#efNo", m).onclick = () => m.remove();
  $("#efYes", m).onclick = async (ev) => {
    ev.target.disabled = true;
    try { const f = await post("/api/network/feeds", { url: $("#efUrl", m).value }); m.remove(); toast(`Following ${f.name}`, "ok"); await post("/api/network/events", {}); pageNetwork(); }
    catch (e) { toast(e.message, "err"); ev.target.disabled = false; }
  };
}
function netAdd(met, from = {}) {
  const m = modal(`<h2>${met ? "Add someone you met" : "Add someone you found"}</h2><p class="small">${met ? `You met them at <b>${esc(met.title)}</b>. Job Radar starts a short note, and you add what you talked about. If they gave you their email, use that one.` : "A team lead, manager, engineer or recruiter answers more often than a CEO. Job Radar writes the letter for their position."}</p>
    <label class="field"><span>Name</span><input id="laName" maxlength="120" autocomplete="off"></label><label class="field"><span>Position</span><input id="laRole" maxlength="120" list="laRoles" autocomplete="off" placeholder="Engineering manager"><datalist id="laRoles">${["Engineering manager", "Software team lead", "Data team lead", "Senior software developer", "Data engineer", "Campus recruiter", "Technical recruiter"].map((t) => `<option value="${t}"></option>`).join("")}</datalist></label>
    <label class="field"><span>Company</span><input id="laCo" maxlength="160" autocomplete="off" value="${esc(from.company || "")}"></label>
    ${met ? "" : `<label class="field"><span>Company website (optional)</span><input id="laSite" maxlength="300" placeholder="company.com" value="${esc((from.website || "").replace(/^https?:\/\/|\/$/g, ""))}"></label>`}
    <label class="field"><span>LinkedIn link (optional)</span><input id="laUrl" placeholder="linkedin.com/in/their-name"></label>
    <label class="field"><span>Email (optional)</span><input id="laMail" type="email" autocomplete="off"></label>
    <p class="small muted">No email? Job Radar checks the company's website${state.net.hunter ? " and Hunter" : ""} for a published one. You can also look it up yourself: <button class="sm ghost" data-do="netMeteor" data-a="#laUrl">Look up on Mailmeteor ${icon("ext", 13)}</button><br>Without an email you get a LinkedIn note.</p>
    <label class="field"><span>What to ask for</span><select id="laMode"><option value="near">A short meeting near them</option><option value="remote">An answer to one question</option></select></label>
    <div class="actionbar" style="justify-content:flex-end"><button id="laNo">Cancel</button><button class="primary" id="laYes">Write to them</button></div>`);
  const val = (id) => $(id, m)?.value.trim() || "";
  $("#laMode", m).value = state.netView === "remote" ? "remote" : "near";
  $("#laName", m).focus();
  $("#laNo", m).onclick = () => m.remove();
  $("#laYes", m).onclick = async () => {
    if (!val("#laUrl") || !state.net.hunter) for (const [id, what] of [["#laName", "their name"], ["#laCo", "their company"]]) if (!val(id)) { toast(`Fill in ${what}.`, "err"); return $(id, m).focus(); }
    if (!met && val("#laName") && !val("#laRole")) { toast("Fill in their position, so the letter fits them.", "err"); return $("#laRole", m).focus(); }
    const b = $("#laYes", m); b.disabled = true; b.textContent = "Looking and writing…";
    try {
      const r = await post("/api/network/linkedin", { linkedin: val("#laUrl"), name: val("#laName"), role: val("#laRole"), company: val("#laCo"), website: val("#laSite"), mode: $("#laMode", m).value, email: val("#laMail"), event: met ? met.id : null });
      m.remove(); state.netActive = r.id; state.netView = r.mode; toast(r.found ? "The letter is ready" : "Draft saved. Find a work email to send it.", r.found ? "ok" : "");
      if (netHere()) { await pageNetwork(); $(`#np${r.id}`)?.scrollIntoView({ block: "start" }); }
    } catch (e) { toast(e.message, "err"); b.disabled = false; b.textContent = "Write to them"; }
  };
}
function netRun(label, path, body) {
  bgStart("network", label, path, body);
  netDraw();
}
const netFind = () => netRun("Companies to write to", "/api/network/companies", {});
const netMore = (mode) => netRun("New people", "/api/network/people", { mode });
BG.handlers.network = (t, result) => {
  if (result?.companies === 0) toast("No new company to suggest. Press Refresh companies first.");
  else if (result?.note) toast(result.note, "err");
  if (result && "companies" in result) { state.ideas = null; if (location.hash === "#network") { t.seen = true; bgSave(); bgRender(); } } // the names are on the page
  if (result?.added === 0) toast("No new person found in this batch. Try again for the next companies.");
  if (location.hash === "#network") pageNetwork();
};
async function netSave(el) {
  const p = netPerson(el.dataset.id);
  p.message[el.dataset.f] = el.value;
  const { subject, email, note } = p.message;
  p.saving = Promise.resolve(p.saving).then(() => api(`/api/network/${p.id}/draft`, { method: "PUT", body: JSON.stringify({ subject, email, note: note || "" }) }))
    .then(r => { Object.assign(p, { letter: r.letter, plain: r.plain, saveError: "" }); p.message.plain = false; }, e => { p.saveError = e.message; toast(e.message, "err"); });
  return p.saving;
}
async function netCopy(id, what) {
  const p = netPerson(id), text = what === "address" ? p.email : $(`#main [data-f="${what}"][data-id="${id}"]`)?.value ?? p.message[what];
  try {
    await (what === "email" ? netClip(Promise.resolve(p.saving).then(() => { if (p.saveError) throw Error(p.saveError); return p; })) : navigator.clipboard.writeText(text));
  } catch { return toast("Couldn't copy. Select the text and copy it yourself.", "err"); }
  toast({ address: "Address copied", subject: "Subject copied", email: "Letter copied. Paste it into a new email", note: "Note copied" }[what], "ok");
}
async function netStatus(id, status) {
  const p = netPerson(id), before = p.status, channel = p.show === "note" || !p.email || p.refuses ? "linkedin" : "email";
  if (status === "no" && !(await sure(`Take ${p.name || p.company} off your list for good?`, "They won't be suggested again.", "Take them off"))) return;
  await post(`/api/network/${id}/status`, status === "sent" ? { status, channel } : { status });
  const undo = status === "no" ? null : { label: "Undo", run: async () => { await post(`/api/network/${id}/status`, before === "sent" ? { status: before, channel } : { status: before }); pageNetwork(); } };
  toast({ sent: "Moved to Contacted", skipped: "Skipped", replied: "Marked as replied", no: "They won't be suggested again", new: "Moved back" }[status], "ok", undo);
  return pageNetwork();
}
// Mailmeteor's finder is free for lookups by hand and blocks automated ones, so this only copies the link and opens the page.
async function netMeteor(sel) {
  const link = $(sel).value.trim();
  if (!/linkedin\.com\/in\/./i.test(link)) { toast("Paste their LinkedIn link first. It looks like linkedin.com/in/their-name.", "err"); return $(sel).focus(); }
  const copied = navigator.clipboard.writeText(/^https?:/i.test(link) ? link : `https://${link}`).then(() => true, () => false);
  window.open("https://mailmeteor.com/tools/linkedin-email-finder", "_blank", "noopener");
  toast((await copied) ? "Link copied. Paste it into Mailmeteor, then bring the email back here" : "Copy the LinkedIn link into Mailmeteor, then bring the email back here", "ok");
}
async function netEmail(id, remove) {
  const email = remove ? "" : $(`#ne${id}`).value.trim();
  if (!remove && !email) { toast("Paste the email you found first.", "err"); return; }
  try { await api(`/api/network/${id}/email`, { method: "PUT", body: JSON.stringify({ email, linkedin: remove ? "" : $(`#nl${id}`)?.value.trim() || "" }) }); toast(remove ? "Email removed" : "Email saved. The letter is ready", "ok"); pageNetwork(); }
  catch (e) { toast(e.message, "err"); }
}
async function netHunter(id, el) {
  el.disabled = true; el.textContent = "Looking…";
  const linkedin = $(`#nl${id}`)?.value.trim() || "";
  try { const r = await post(`/api/network/${id}/hunter`, { linkedin }); toast(r.found ? "Found a published address" : "Hunter has no published address for this person", r.found ? "ok" : ""); }
  catch (e) { toast(e.message, "err"); el.disabled = false; el.textContent = "Get email"; return; }
  return pageNetwork();
}
function netAddress() {
  const m = modal(`<h2>How your emails end</h2><p class="small">Every email closes with your name, your contact details and a line that lets people say no. Canada's anti-spam law also asks for a mailing address in business email. A PO box works.</p>
    <label class="field"><span>Mailing address</span><input id="naAddr" value="${esc(state.net.address)}" placeholder="Street, city, postal code"></label>
    <div class="actionbar" style="justify-content:flex-end"><button id="naNo">Cancel</button><button class="primary" id="naYes">Save address</button></div>`);
  $("#naNo", m).onclick = () => m.remove();
  $("#naYes", m).onclick = async () => { try { await post("/api/network/address", { address: $("#naAddr", m).value }); m.remove(); toast("Address saved", "ok"); pageNetwork(); } catch (e) { toast(e.message, "err"); } };
}

// ---------------- Add / import ----------------
async function pageAdd() {
  $("#main").innerHTML = `${pageHead("Add or import", "Found a job somewhere else? Add it here and it gets scored like any other.")}
  <div class="card"><h2>Add one job</h2>
    <div class="form-grid">
      <label class="field"><span>Company *</span><input id="qaCompany"></label><label class="field"><span>Job title *</span><input id="qaTitle"></label>
      <label class="field"><span>Posting URL</span><input id="qaUrl" type="url" placeholder="https://"></label><label class="field"><span>Location</span><input id="qaLoc" placeholder="Toronto, ON"></label>
      <label class="field"><span>Type</span><select id="qaType"><option value="fulltime">Full-time</option><option value="internship">Internship / co-op</option><option value="parttime">Part-time</option><option value="contract">Contract</option></select></label>
      <label class="field"><span>Deadline</span><input id="qaDeadline" type="date"></label></div>
    <label class="field" style="margin-top:12px"><span>Job description (paste it — the app doesn't fetch pages)</span><textarea id="qaDesc"></textarea></label>
    <div class="actionbar"><button class="primary" id="qaGo">Add, score and save to pipeline</button><span id="qaOut" class="small"></span></div></div>
  <div class="card"><h2>Import a CSV</h2><p class="small muted">For example a friend's job sheet. The first import is a baseline: rows become “seen” and only rows posted in the last 24 hours show as new. Personal columns (status, fit, notes) are never imported.</p>
    <div class="filters"><input type="file" id="csvFile" accept=".csv,text/csv" aria-label="CSV file to import"><input id="csvName" value="friend-sheet" title="Source name" aria-label="Source name"></div>
    <div id="csvMap" class="small"></div>
    <div class="actionbar"><button class="primary" id="csvGo" disabled>Import</button><span id="csvOut" class="small"></span></div></div>`;
  $("#qaGo").onclick = async () => {
    const body = { company: $("#qaCompany").value.trim(), title: $("#qaTitle").value.trim(), url: $("#qaUrl").value.trim() || null, location: $("#qaLoc").value.trim() || null,
      employment_type: $("#qaType").value, deadline: $("#qaDeadline").value.trim() || null, description: $("#qaDesc").value };
    if (!body.company || !body.title) return toast("Company and job title are required", "err");
    try {
      const r = await api("/api/quick-add", { method: "POST", body: JSON.stringify(body) });
      $("#qaOut").innerHTML = `Added · relevance ${Math.round(r.relevance)} · ${ELIG[r.eligibility]} · <a href="#" id="qaOpen">Open it</a>`;
      $("#qaOpen").onclick = (e) => { e.preventDefault(); openJob(r.job_id); };
      refreshCounts();
    } catch (e) { toast(e.message, "err"); }
  };
  let csvText = "";
  const fields = { company: ["company"], title: ["role", "title", "position"], url: ["apply link", "link", "url"], location: ["location / mode", "location"],
    posted: ["posted", "date posted"], deadline: ["deadline"], employment_type: ["term", "type"], id: ["job id", "id"] };
  $("#csvFile").onchange = async (e) => {
    csvText = await e.target.files[0].text();
    const header = (csvText.split(/\r?\n/)[0] || "").split(",").map((h) => h.replace(/^"|"$/g, "").trim());
    $("#csvMap").innerHTML = `<p class="muted">Match the columns:</p><div class="form-grid">${Object.entries(fields).map(([f, guesses]) => {
      const g = header.find((h) => guesses.includes(h.toLowerCase())) || "";
      return `<label class="field"><span>${f}</span><select data-map="${f}"><option value=""></option>${header.map((h) => `<option ${h === g ? "selected" : ""}>${esc(h)}</option>`).join("")}</select></label>`;
    }).join("")}</div>`;
    $("#csvGo").disabled = false;
  };
  $("#csvGo").onclick = async () => {
    const mapping = {}; $$("[data-map]").forEach((s) => s.value && (mapping[s.dataset.map] = s.value));
    try { const r = await api("/api/import-csv", { method: "POST", body: JSON.stringify({ csv_text: csvText, mapping, source_name: $("#csvName").value || "csv" }) });
      $("#csvOut").textContent = `${r.rows} rows read · ${r.new} new${r.first_import_baseline ? " (first import = baseline)" : ""}`; }
    catch (e) { $("#csvOut").textContent = e.message; }
  };
}

// ---------------- Runs ----------------
const RUN_KINDS = { scheduled: "Scheduled search", manual: "Search you started", "quick-add": "Job you added", sheets: "Shared sheets", import: "Import" };
async function pageRuns() {
  const runs = await api("/api/runs"), searches = runs.filter((r) => r.sources.length);
  const card = (r, open) => {
    const bad = r.sources.filter((x) => x.status === "failed"), notes = r.stats?.sources || {};
    const mins = r.finished_at ? Math.max(1, Math.round((new Date(r.finished_at) - new Date(r.started_at)) / 1000)) : 0;
    const rows = [...r.sources].sort((x, y) => (y.status === "failed") - (x.status === "failed") || y.new - x.new || y.seen - x.seen);
    return `<details class="card run" ${open ? "open" : ""}><summary><span class="dot ${r.status === "running" ? "" : bad.length ? "warn" : r.status === "failed" ? "bad" : "ok"}"></span>
      <b>${esc(RUN_KINDS[r.kind] || r.kind)}</b><span class="muted">${fmtDate(r.started_at)}${mins ? `, took ${mins < 90 ? `${mins}s` : `${Math.round(mins / 60)} min`}` : ""}</span>
      <span class="grow"></span><span>${r.status === "running" ? "Running" : r.stats?.cut_off ? "Stopped before it finished, then done again" : `<b>${r.stats?.new ?? 0}</b> new, ${r.stats?.top_picks ?? 0} top picks`}</span>${bad.length ? `<span class="badge b-no">${bad.length} of ${r.sources.length} sources failed</span>` : ""}</summary>
      ${r.stats?.ai_note ? `<p class="small muted">${esc(r.stats.ai_note)}</p>` : ""}
      <table><thead><tr><th>Source</th><th class="right">New</th><th class="right">Fitting your search</th><th class="right">Older than 24 h</th><th>Note</th></tr></thead><tbody>
      ${rows.map((x) => `<tr><td>${esc(sourceName(x.source))}</td><td class="right">${x.new || "–"}</td><td class="right">${x.seen || "–"}</td><td class="right">${notes[x.source]?.skipped_old || "–"}</td>
        <td class="small">${x.status === "failed" ? `<span class="badge b-no">Failed</span> ${esc(x.error || "")}` : esc(notes[x.source]?.note || (x.status === "running" ? "Running" : ""))}</td></tr>`).join("")}</tbody></table></details>`;
  };
  $("#main").innerHTML = `${pageHead("Searches", "What each source returned, and anything that went wrong.", `<button class="primary" data-do="runNow">Run search now</button>`)}
    ${searches.map((r, i) => card(r, i === 0)).join("") || empty("No searches yet", "Run one now. It takes about two minutes.", `<button class="primary" data-do="runNow">Run search now</button>`)}`;
}

// ---------------- Settings ----------------
const settingsTabs = {};
// The website's address, also when this page is the Mac's copy of it
const siteUrl = () => (state.me?.site || location.origin).replace(/\/$/, "");
async function pageSettings() {
  state.me ||= await api("/api/me");
  const tabs = state.me.owner
    ? [["setup", "Get started"], ["keys", "API keys"], ["chatgpt", "ChatGPT plan"], ["discord", "Discord bot"], ["extension", "Extension"], ...(state.me.live ? [["accounts", "Accounts"], ["bill", "Shared keys & bills"]] : []), ["scoring", "Scoring & budget"], ["advanced", "Resume, AI & data"], ...(state.me.sign_in ? [["security", "Sign-in"]] : [])]
    : [["setup", "Get started"], ["keys", "Gmail & API keys"], ["extension", "Extension"], ["scoring", "Scoring & budget"], ["bill", "Usage & bill"], ["security", "Sign-in"]];
  const asked = location.hash.split("/")[1];  // #settings/chatgpt opens that tab
  if (asked) { state.settingsTab = asked; history.replaceState(null, "", "#settings"); }
  if (!tabs.some(([k]) => k === state.settingsTab)) state.settingsTab = "setup";
  $("#main").innerHTML = `${pageHead("Settings")}<div class="tabs">${tabs.map(([k, l]) => `<button data-st="${k}" aria-pressed="${state.settingsTab === k}" class="${state.settingsTab === k ? "on" : ""}">${l}</button>`).join("")}</div><div id="stBody"></div>`;
  $$("[data-st]").forEach((b) => (b.onclick = () => { state.settingsTab = b.dataset.st; pageSettings(); }));
  await (settingsTabs[state.settingsTab] || settingsTabs.keys)($("#stBody"));
}

settingsTabs.keys = async (el) => {
  const res = await api("/api/secrets");
  const groups = {};
  res.keys.forEach((k) => (groups[k.group] ||= []).push(k));
  el.innerHTML = `<div class="banner info">${icon("key")}<span class="grow">Paste each key once and press Save. Keys are stored in the <b>${esc(res.where)}</b> and never shown again. They are only sent to the provider they belong to. You only need the ones you use: the Anthropic key turns on the AI features; everything else is optional.</span></div>
    ${Object.entries(groups).map(([g, list]) => `<div class="card"><h2>${esc(g)}</h2>${list.map((k) => `
      <div class="keyrow" data-key="${esc(k.name)}">
        <div><div class="name">${esc(k.label)}</div><div class="help">${esc(k.help)} ${k.link ? `<a href="${esc(k.link)}" target="_blank" rel="noopener">Get it ↗</a>` : ""}</div></div>
        <div class="inp"><input type="password" autocomplete="off" spellcheck="false" placeholder="${k.set ? "•••••••• saved — paste to replace" : esc(k.placeholder)}" aria-label="${esc(k.label)}"><button class="primary" data-a="save">Save</button></div>
        <div style="display:flex;gap:6px;align-items:center"><span class="keystate">${k.unreadable ? "Can’t read this key. Add it again." : k.set ? `<span class="dot ok"></span>Saved` : k.shared ? `<span class="dot ok"></span>Shared, on your bill` : `<span class="dot"></span>Not set`}</span>
          ${k.set ? `<button class="sm" data-a="test">Test</button><button class="sm ghost danger" data-a="del" title="Remove" aria-label="Remove">${icon("x", 14)}</button>` : ""}</div>
      </div>`).join("")}</div>`).join("")}
    <p class="tiny muted">“Test” only makes free checks (list models / who-am-I). It never spends budget.</p>`;
  $$(".keyrow", el).forEach((row) => {
    const name = row.dataset.key, inp = $("input", row);
    const save = async () => {
      if (!inp.value.trim()) return toast("Paste the key first", "err");
      try { await api(`/api/secrets/${encodeURIComponent(name)}`, { method: "POST", body: JSON.stringify({ value: inp.value }) }); inp.value = ""; toast("Saved", "ok"); settingsTabs.keys(el); refreshCounts(); }
      catch (e) { toast(e.message, "err"); }
    };
    $('[data-a="save"]', row).onclick = save;
    inp.addEventListener("keydown", (e) => e.key === "Enter" && save());
    const t = $('[data-a="test"]', row);
    if (t) t.onclick = async () => { t.disabled = true; t.textContent = "Testing…"; try { const r = await api(`/api/secrets/${encodeURIComponent(name)}/test`, { method: "POST" }); toast(`${r.ok === false ? "✗" : "✓"} ${r.detail}`, r.ok === false ? "err" : "ok"); } catch (e) { toast(e.message, "err"); } t.disabled = false; t.textContent = "Test"; };
    const d = $('[data-a="del"]', row);
    if (d) d.onclick = async () => { if (!(await sure("Remove this key?", "Whatever uses it stops working until you add a key again.", "Remove"))) return; await api(`/api/secrets/${encodeURIComponent(name)}`, { method: "DELETE" }); toast("Removed"); settingsTabs.keys(el); };
  });
};

// ---------------- Writing with your own ChatGPT plan (owner only; the sign-in works on the Mac) ----------------
settingsTabs.chatgpt = async (el) => {
  const c = await api("/api/chatgpt"), local = "http://127.0.0.1:8765";
  const usage = `<a href="${esc(c.usage)}" target="_blank" rel="noopener">Manage usage ↗</a>`;
  const seen = c.seen && Date.now() - new Date(c.seen) < 2 * 3600e3;
  const go = (id, label) => `<button class="gptbtn" id="${id}"><img src="/static/chatgpt.svg" alt="" width="18" height="18">${label}</button>`;
  const status = c.connected ? `<p class="small"><span class="dot ok"></span> Using ChatGPT plan${c.email ? `, signed in as <b>${esc(c.email)}</b>` : ""}. ${usage}</p>` : `<p class="small"><span class="dot"></span> Not signed in${c.on ? ", so the AI is waiting" : ""}.</p>`;
  el.innerHTML = `${c.note ? `<div class="banner bad" role="alert"><span class="grow">${esc(c.note)}</span></div>` : ""}
    ${c.paused ? `<div class="banner warn" role="status"><span class="grow"><b>Usage limit reached.</b> ${esc(c.paused.split(" See ")[0])} Job Radar tries again within half an hour.</span><a class="btn" href="${esc(c.usage)}" target="_blank" rel="noopener">Manage usage</a></div>` : ""}
    <div class="card"><h2>Use your ChatGPT plan</h2>
      <p class="small">Job Radar's AI uses what's included in your ChatGPT plan, not your paid API keys. Resumes and cover letters are written with ${esc(c.model)}. Jobs are matched with ${esc(c.light)}, a light model that uses little of your plan.</p>
      ${c.here ? `${status}<div class="actionbar">${c.connected ? `<button id="cgTest">Test</button><button id="cgOther">Use another account</button><button class="danger" id="cgOut">Sign out</button>` : `${go("cgGo", "Continue with ChatGPT")}${c.known ? `<button id="cgOther">Use another account</button>` : ""}`}</div>
        <p class="tiny muted">You sign in on OpenAI's own page. Job Radar never sees your password or your chats. The sign-in is kept in a file on this Mac that only you can read, never on your website.</p>`
      : `<p class="small">${c.on ? `<span class="dot ${seen ? "ok" : ""}"></span> On. ${c.seen ? `Your Mac was last on: ${esc(fmtDate(c.seen)).replace(/\.$/, "")}.` : ""}` : `<span class="dot"></span> Not set up.`} OpenAI allows this only for apps on your own computer, so it runs in the Job Radar on your Mac.</p>
        <div class="actionbar"><a class="btn primary" href="${local}/#settings/chatgpt" target="_blank" rel="noopener">Open it on this Mac</a></div>
        <p class="tiny muted">If that page doesn't open, start Job Radar there with <code>./run.sh --live</code>.</p>`}</div>
    ${c.here && !c.live ? `<div class="banner info"><span class="grow">This Job Radar uses its own data, not your website's. To write for your website, start it with <code>./run.sh --live</code>.</span></div>` : ""}
    <div class="card"><h2>When the plan can't be used</h2>
      <p class="small">Your Mac may be off, or you may have reached your limit. The AI then waits, and nothing is charged: ${c.on && !c.fallback ? "your paid AI keys are switched off" : "this switches your paid AI keys off"}.</p>
      <label class="check"><input type="checkbox" id="cgKey" ${c.fallback ? "checked" : ""}> Use my API keys instead of waiting (this costs money)</label>
      <p class="tiny muted">With this on, AI work on the website always uses the keys.</p>
      <h3>Resumes while your Mac is closed</h3>
      <label class="check"><input type="checkbox" id="cgBack" ${c.backup ? "checked" : ""} ${c.backup_key ? "" : "disabled"}> Let the website make the resumes for the last 24 hours' jobs with my OpenAI key (this costs money)</label>
      <label class="field" style="max-width:220px"><span>Most in one day, in US dollars</span><input id="cgDaily" type="number" min="0.1" max="5" step="0.1" value="${N(c.backup_daily)}"></label>
      <p class="tiny muted">${c.backup_key ? "It starts when your Mac has been away for 2 hours and stops when the Mac is back. A resume costs about 5 cents. Your other paid keys stay off." : "Save an OpenAI key under API keys first."}</p></div>
    <div class="card"><h2>What uses what</h2><ul class="small">
      <li><b>Your plan, once an hour while your Mac is on:</b> matching new jobs, resumes in advance and the day's Network drafts.</li>
      <li><b>Your plan, when you ask on your Mac:</b> everything else the AI writes. This website's AI buttons don't work while your paid keys are off.</li>
      <li><b>Still separate:</b> TheirStack, Hunter and Firecrawl aren't AI, so they keep using their own keys and credits.</li>
      <li><b>The extension:</b> under My details, Job Radar, change the address to <code>${local}</code>. The key stays the same.</li></ul></div>`;
  const begin = (another) => async (e) => { e.currentTarget.disabled = true; try { location.href = (await api("/api/chatgpt/start", { method: "POST", body: JSON.stringify({ another }) })).url; } catch (x) { toast(x.message, "err"); settingsTabs.chatgpt(el); } };
  if ($("#cgGo")) $("#cgGo").onclick = begin(false);
  if ($("#cgOther")) $("#cgOther").onclick = begin(true);
  if ($("#cgTest")) $("#cgTest").onclick = async (e) => { const b = e.currentTarget; b.disabled = true; try { const r = await api("/api/chatgpt/check"); toast(r.detail, r.ok ? "ok" : "err"); } catch (x) { toast(x.message, "err"); } b.disabled = false; };
  if ($("#cgOut")) $("#cgOut").onclick = async () => {
    if (!(await sure("Sign out of ChatGPT?", "Job Radar's AI goes back to your paid API keys.", "Sign out"))) return;
    const r = await api("/api/chatgpt/sign-out", { method: "POST" });
    toast(r.confirmed ? "Signed out" : "Signed out here. OpenAI didn't confirm it, so also disconnect Job Radar in ChatGPT's settings.", r.confirmed ? "ok" : "err"); settingsTabs.chatgpt(el); };
  $("#cgKey").onchange = async (e) => { try { await api("/api/chatgpt", { method: "PUT", body: JSON.stringify({ fallback: e.target.checked }) }); toast("Saved", "ok"); } catch (x) { e.target.checked = !e.target.checked; toast(x.message, "err"); } };
  const keep = async (body) => { try { await api("/api/chatgpt", { method: "PUT", body: JSON.stringify(body) }); toast("Saved", "ok"); } catch (x) { toast(x.message, "err"); settingsTabs.chatgpt(el); } };
  $("#cgBack").onchange = (e) => keep({ backup: e.target.checked });
  $("#cgDaily").onchange = (e) => keep({ backup_daily: +e.target.value || 1 });
  if (c.welcome) {
    const m = modal(`<h2>You're using your ChatGPT plan</h2><p class="small">Job Radar's AI now uses what's included in your plan. You can see it and set a limit for Job Radar in ChatGPT's settings.</p>
      <div class="actionbar" style="justify-content:flex-end"><a class="btn" href="${esc(c.usage)}" target="_blank" rel="noopener">Manage usage</a><button class="primary" id="cgOk">Got it</button></div>`, () => api("/api/chatgpt/got-it", { method: "POST" }).catch(() => {}));
    $("#cgOk", m).onclick = () => m.remove();
  }
};

// ---------------- Get started: 3 keys + what jobs you want ----------------
const SETUP_KEYS = [
  ["anthropic_api_key", "Anthropic API key", "Turns on the AI: reads your job wishes, scores jobs, writes resumes.",
    `<ol><li>Open <a href="https://console.anthropic.com/settings/keys" target="_blank" rel="noopener">console.anthropic.com → API keys ↗</a> and sign in.</li>
     <li>Add a few dollars of credit under <b>Billing</b> (reading your wishes costs well under a cent; a tailored resume about 6¢).</li>
     <li>Click <b>Create key</b>, name it “Job Radar”, copy it (it starts with <code>sk-ant-</code>) and paste it below.</li></ol>`],
  ["theirstack_api_key", "TheirStack API key (optional)", "Adds more postings, LinkedIn's included. The free sources work without it.",
    `<ol><li>Sign up at <a href="https://app.theirstack.com" target="_blank" rel="noopener">app.theirstack.com ↗</a>.</li>
     <li>Go to <a href="https://app.theirstack.com/settings/api-key" target="_blank" rel="noopener">Settings → API key ↗</a> and copy the key.</li>
     <li>Paste it below. Each job returned uses 1 credit; one search returns at most 25.</li></ol>`],
  ["discord_webhook", "Discord webhook URL (optional)", "Sends new jobs to your phone or computer through Discord.",
    `<ol><li>In your Discord server, hover a channel → ⚙ <b>Edit Channel</b> → <b>Integrations</b> → <b>Webhooks</b> → <b>New Webhook</b>.</li>
     <li>Click <b>Copy Webhook URL</b> and paste it below. Press <b>Test</b> to check it (nothing is posted).</li></ol>`],
];
settingsTabs.setup = async (el) => {
  const [keys, prefs] = await Promise.all([api("/api/secrets"), api("/api/prefs")]);
  const isSet = Object.fromEntries(keys.keys.map((k) => [k.name, k.set])), lent = Object.fromEntries(keys.keys.map((k) => [k.name, k.shared]));
  const f = prefs.filters;
  const chips = (label, xs) => (xs && xs.length ? `<div class="small" style="margin-top:4px"><span class="muted">${label}:</span> ${xs.map((x) => `<span class="chip">${esc(x)}</span>`).join(" ")}</div>` : "");
  el.innerHTML = `<div class="banner info">${icon("key")}<span class="grow">Choose the jobs you want. ${state.me.owner ? "Your ChatGPT plan has its own tab here." : "Connect your own AI provider below."} <a href="/guide#setup" target="_blank">Show me with pictures</a>. New searches look for internships, co-ops, new-grad roles and research assistant jobs posted in the last 24 hours${state.me.owner ? " (your two shared job sheets are copied in full, whatever the date)" : ""}.</span></div>
    <div class="card"><div class="step ${f ? "done" : ""}" style="align-items:flex-start;border:0"><span class="ic">${f ? "✓" : 1}</span><div class="grow">
      <h2 style="margin:0">What jobs do you want?</h2>
      <p class="small muted" style="margin:2px 0 8px">Write it the way you'd tell a friend. The search follows it. Example: “Software or data internships and new-grad roles in Canada, Toronto or remote. No sales or hardware.”</p>
      <textarea id="prefText" rows="4" maxlength="2000" style="width:100%" aria-label="Describe the jobs you want">${esc(prefs.text || "")}</textarea>
      <div style="display:flex;gap:8px;align-items:center;margin-top:8px"><button class="primary" id="prefSave">Save and update my search</button><span class="small muted" id="prefState" aria-live="polite"></span></div>
      <div id="prefOut">${f ? `<div class="small" style="margin-top:10px"><b>Searching for:</b> ${esc(f.summary || "")}</div>
        ${chips("Levels", f.levels.map((l) => (l === "intern" ? "Internships / co-ops" : "New grad")))}${chips("Title words", f.title_terms)}${chips("Countries", f.countries)}${chips("Cities", f.cities)}
        ${chips("Must mention", f.must_have_skills)}${chips("Never", f.exclude)}${f.remote_only ? chips("Workplace", ["Remote only"]) : ""}
        <p class="tiny muted" style="margin-top:6px">${prefs.how === "ai" ? "Read by your configured AI provider." : prefs.how === "set" ? "Set for you. Editing the text above and saving replaces these filters." : "Read by the simple parser (add an Anthropic key for smarter reading)."}</p>` : ""}</div>
    </div></div></div>
    ${SETUP_KEYS.filter(([name]) => !state.me.owner || name !== "anthropic_api_key").map(([name, label, why, how], i) => `<div class="card"><div class="step ${isSet[name] || lent[name] ? "done" : ""}" style="align-items:flex-start;border:0"><span class="ic">${isSet[name] || lent[name] ? "✓" : i + 2}</span>
      <div class="grow"><h2 style="margin:0">${label}</h2><p class="small muted" style="margin:2px 0 6px">${why}</p>${lent[name] ? `<p class="small">You're using the site owner's key, so you don't need one. What you use goes on your monthly bill. If you add your own key, it's used instead.</p>` : ""}<div class="small">${how}</div>
      <div class="setup-key" data-key="${name}" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:8px">
        <input type="password" autocomplete="off" spellcheck="false" style="flex:1;min-width:220px" placeholder="${isSet[name] ? "•••••••• saved. Paste to replace" : "Paste here"}" aria-label="${label}">
        <button class="primary" data-a="save">Save</button>
        ${isSet[name] ? `<span class="keystate"><span class="dot ok"></span>Saved</span><button class="sm" data-a="test">Test</button>` : `<span class="keystate"><span class="dot ${lent[name] ? "ok" : ""}"></span>${lent[name] ? "Shared" : "Not set"}</span>`}
      </div></div></div></div>`).join("")}`;
  $$(".setup-key", el).forEach((row) => {
    const name = row.dataset.key, inp = $("input", row);
    const save = async () => {
      if (!inp.value.trim()) return toast("Paste the key first", "err");
      try { await api(`/api/secrets/${encodeURIComponent(name)}`, { method: "POST", body: JSON.stringify({ value: inp.value }) }); toast("Saved", "ok"); settingsTabs.setup(el); refreshCounts(); }
      catch (e) { toast(e.message, "err"); }
    };
    $('[data-a="save"]', row).onclick = save;
    inp.addEventListener("keydown", (e) => e.key === "Enter" && save());
    const tb = $('[data-a="test"]', row);
    if (tb) tb.onclick = async () => { tb.disabled = true; try { const r = await api(`/api/secrets/${encodeURIComponent(name)}/test`, { method: "POST" }); toast(`${r.ok === false ? "✗" : "✓"} ${r.detail}`, r.ok === false ? "err" : "ok"); } catch (e) { toast(e.message, "err"); } tb.disabled = false; };
  });
  $("#prefSave").onclick = async () => {
    const b = $("#prefSave"); b.disabled = true; $("#prefState").textContent = "Reading…";
    try { await api("/api/prefs", { method: "PUT", body: JSON.stringify({ text: $("#prefText").value }) }); toast("Saved. The next search uses it.", "ok"); settingsTabs.setup(el); }
    catch (e) { toast(e.message, "err"); b.disabled = false; $("#prefState").textContent = ""; }
  };
};

// ---------------- Accounts (owner only) ----------------
settingsTabs.accounts = async (el) => {
  const a = await api("/api/admin/signup");
  const link = `${siteUrl()}/login`;
  el.innerHTML = `<div class="card"><h2>Who can sign up</h2>
      <div style="display:flex;gap:6px" role="group" aria-label="Sign-up mode">${[["off", "Closed"], ["invite", "Invite code"], ["open", "Anyone"]].map(([v, l]) => `<button class="${a.mode === v ? "primary" : ""}" data-mode="${v}" aria-pressed="${a.mode === v}">${l}</button>`).join("")}</div>
      ${a.mode === "invite" ? `<p class="small" style="margin-top:10px">Send people this link and code: <code>${esc(link)}</code> · code <code>${esc(a.code)}</code>
        <button class="sm" id="invCopy">Copy</button> <button class="sm ghost" id="invNew">New code</button></p>` : ""}
      <p class="tiny muted">Everyone gets their own jobs, keys, resumes and settings. They use their own API keys, unless you share yours with them under <a href="#settings" data-do="go" data-a="#settings" data-b="bill">Shared keys &amp; bills</a>.</p></div>
    <div class="card"><h2>Accounts (${a.users.length})</h2>${a.users.length ? `<table class="tbl"><thead><tr><th>Email</th><th>Joined</th><th>Last sign-in</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody>
      ${a.users.map((u) => `<tr><td>${esc(u.email)}${u.disabled ? " (disabled)" : ""}</td><td>${fmtDate(u.created_at)}</td><td>${fmtDate(u.last_login_at)}</td>
        <td><button class="sm ghost" data-uid="${u.id}" data-dis="${u.disabled ? 0 : 1}">${u.disabled ? "Enable" : "Disable"}</button> <button class="sm ghost" data-reset="${u.id}" data-email="${esc(u.email)}">Reset link</button></td></tr>`).join("")}</tbody></table>` : `<p class="small muted">No one else has signed up yet.</p>`}</div>`;
  $$("[data-mode]", el).forEach((b) => (b.onclick = async () => { await api("/api/admin/signup", { method: "POST", body: JSON.stringify({ mode: b.dataset.mode }) }); settingsTabs.accounts(el); }));
  if ($("#invCopy")) $("#invCopy").onclick = () => { navigator.clipboard.writeText(`${link}\nInvite code: ${a.code}`); toast("Copied", "ok"); };
  if ($("#invNew")) $("#invNew").onclick = async () => { await api("/api/admin/signup", { method: "POST", body: JSON.stringify({ mode: a.mode, new_code: true }) }); settingsTabs.accounts(el); };
  $$("[data-reset]", el).forEach((b) => (b.onclick = async () => {
    if (!(await sure(`Make a link that sets a new password for ${b.dataset.email}?`, "Send it only to that person: whoever opens it gets into the account.", "Make the link", "primary"))) return;
    const r = await api(`/api/admin/users/${b.dataset.reset}/reset-link`, { method: "POST" }), url = siteUrl() + r.path;
    const m = modal(`<h2>Reset link</h2><p class="small">Send this to <b>${esc(b.dataset.email)}</b>, at that address. It works once, for ${r.hours} hours. Job Radar doesn't send it for you.</p>
      <input readonly value="${esc(url)}" aria-label="Reset link" style="width:100%"><div class="actionbar"><button class="primary" id="rlCopy">Copy link</button></div>`);
    $("#rlCopy").onclick = () => navigator.clipboard.writeText(url).then(() => toast("Copied", "ok"));
  }));
  $$("[data-uid]", el).forEach((b) => (b.onclick = async () => { await api(`/api/admin/users/${b.dataset.uid}/disable?disabled=${b.dataset.dis === "1"}`, { method: "POST" }); settingsTabs.accounts(el); }));
};

// ---------------- Using the owner's keys: agreeing, what was used, and monthly bills ----------------
const usd = (cents) => `${cents < 0 ? "−" : ""}$${(Math.abs(cents) / 100).toFixed(2)}`;
const monthName = (m) => new Date(`${m}-15T12:00:00`).toLocaleDateString("en-CA", { month: "long", year: "numeric" });
const billState = (b) => (b.paid_at ? `<span class="chip good">Paid</span>` : b.late ? `<span class="chip bad">Late, was due ${esc(b.due)}</span>` : `<span class="chip">Due ${esc(b.due)}</span>`);
const useLines = (lines) => `<table class="tbl"><thead><tr><th>What</th><th class="num">Count</th><th class="num">Amount</th></tr></thead><tbody>${lines.map((x) =>
  `<tr><td>${esc(x.label)}</td><td class="num">${x.count || ""}</td><td class="num">${usd(x.cents)}</td></tr>`).join("")}</tbody></table>`;
settingsTabs.bill = async (el) => (state.me.owner ? ownerBills(el) : myBill(el));

async function myBill(el) {
  const d = await api("/api/bill"), p = d.prices, cap = d.cap.toFixed(2);
  const again = d.agreed_at && d.on && !d.current;
  const pct = d.cap ? Math.min(100, (d.now.cents / (d.cap * 100)) * 100) : 0;
  el.innerHTML = `
    ${d.late ? `<div class="banner bad" role="alert"><span class="grow">A bill is more than ${d.grace_days} days old, so this site's keys are paused for you. They come back when the owner marks it paid. Your own keys still work.</span></div>` : ""}
    ${d.on && !d.current ? `<div class="card"><h2>${again ? "The terms have changed" : "Use this site's API keys"}</h2>
      <p class="small">You don't need keys of your own. The site owner's are used for you, and you pay for what you use.</p>
      <ul class="small">
        <li>A resume for one job costs about ${Math.max(1, Math.round(p.resume * 100))}¢ with ${esc(p.model)}. Cover letters and reading jobs cost less.</li>
        ${p.jobs ? `<li>Each job posting the paid search finds costs ${(p.credit * 100).toFixed(2)}¢. It runs by itself twice a day, and may use at most half of your limit, spread over the month.</li>` : `<li>The paid job search (TheirStack) isn't included. The free sources are.</li>`}
        <li><b>You never pay more than $${cap} a month.</b> When you reach it, the AI${p.jobs ? " and the paid search stop" : " stops"} until the next month.</li>
        <li>At the end of each month you get a bill for your own use only, in US dollars. You pay the owner directly, within ${d.grace_days} days.</li>
        <li>What you ask the AI is sent to OpenAI or Anthropic through the owner's account there. <a href="/privacy" target="_blank">Privacy</a></li>
        ${p.jobs ? `<li>The job postings are for your own job hunt. Don't resell them, republish them as a list or feed, or build a competing data service with them.</li>` : ""}
      </ul>
      <div class="actionbar"><button class="primary" id="blYes">Agree, up to $${cap} a month</button></div></div>` : ""}
    ${!d.on && !d.bills.length && !d.now.cents ? `<div class="card"><h2>Nothing to pay here</h2><p class="small">You use your own API keys, so you pay those services yourself. If you'd rather use this site's keys and get a monthly bill, ask the person who runs it.</p></div>` : `
    <div class="card"><h2>${monthName(d.now.month)} so far</h2>
      <p style="margin:0 0 6px"><b style="font-size:22px">${usd(d.now.cents)}</b> <span class="muted">${d.active ? `of your $${cap} limit` : ""}</span></p>
      ${d.active ? `<div class="bar ${pct >= 100 ? "bad" : pct >= 80 ? "warn" : "ok"}"><div style="width:${pct}%"></div></div>` : ""}
      ${d.now.lines.length ? useLines(d.now.lines) : `<p class="small muted">Nothing used yet.</p>`}
      ${d.active ? `<div class="actionbar"><button class="sm ghost" id="blStop">Stop using this site's keys</button></div>` : ""}</div>
    <div class="card"><h2>Your bills</h2>${d.bills.length ? `<div class="tablewrap"><table class="tbl"><thead><tr><th>Month</th><th class="num">Total</th><th>Status</th><th><span class="sr-only">Open</span></th></tr></thead><tbody>
      ${d.bills.map((b) => `<tr><td>${monthName(b.month)}</td><td class="num">${usd(b.cents)}</td><td>${billState(b)}</td><td><a href="/bill/${b.id}" target="_blank">Open</a></td></tr>`).join("")}</tbody></table></div>
      ${d.pay_note && d.bills.some((b) => !b.paid_at) ? `<p class="small" style="margin-top:10px"><b>How to pay:</b> ${esc(d.pay_note)}</p>` : ""}` : `<p class="small muted">Your first bill comes when the month ends.</p>`}</div>`}`;
  const redo = async () => { state.me = await api("/api/me"); settingsTabs.bill(el); refreshCounts(); };
  if ($("#blYes")) $("#blYes").onclick = async () => {
    try { await api("/api/bill/agree", { method: "POST", body: JSON.stringify({ cap: d.cap, jobs: p.jobs, credit: p.credit }) }); toast("Agreed. You can start using it.", "ok"); } catch (e) { toast(e.message, "err"); }
    redo(); };
  if ($("#blStop")) $("#blStop").onclick = async () => {
    if (!(await sure("Stop using this site's keys?", "The AI stops working until you add your own key or agree again. You still get a bill for what you've used.", "Stop"))) return;
    await api("/api/bill/stop", { method: "POST" }); redo(); };
}

async function ownerBills(el) {
  const d = await api("/api/admin/bills"), t = d.terms, open = d.bills.filter((b) => !b.paid_at);
  const says = (p) => (p.disabled ? "Account disabled" : !p.on ? "Uses their own keys" : p.late ? "Paused: a bill is late" : !p.ready ? "Waiting for them to agree" : p.current ? "On" : "On for AI. Waiting for them to accept the job search price");
  el.innerHTML = `
    <div class="card"><h2>Who can use your keys</h2>
      <p class="small">Nobody can until you turn it on for them and they accept the prices. They never see your keys. You pay the services first, then collect from each person. ${d.most ? `<b>The most this can cost you this month is $${d.most.toFixed(2)}</b>, plus a few cents if requests are running when someone reaches their limit.` : ""}</p>
      ${d.people.length ? `<div class="tablewrap"><table class="tbl"><thead><tr><th>Person</th><th>Status</th><th class="num">${monthName(d.month)}</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody>
      ${d.people.map((p) => `<tr><td>${esc(p.email)}</td><td>${says(p)}</td><td class="num">${p.on || p.used ? `$${p.used.toFixed(2)}${p.on ? ` of $${p.cap.toFixed(2)}` : ""}` : ""}</td>
        <td><button class="sm" data-share="${p.id}">${p.on ? "Change" : "Share"}</button></td></tr>`).join("")}</tbody></table></div>` : `<p class="small muted">No one else has signed up yet. Invite people under Accounts.</p>`}</div>
    <div class="card"><h2>Bills${open.length ? `: ${usd(open.reduce((n, b) => n + b.cents, 0))} not paid yet` : ""}</h2>
      ${d.bills.length ? `<div class="tablewrap"><table class="tbl"><thead><tr><th>Month</th><th>Person</th><th class="num">Total</th><th>Status</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody>
      ${d.bills.map((b) => `<tr><td>${monthName(b.month)}</td><td>${esc(b.email)}</td><td class="num">${usd(b.cents)}</td><td>${billState(b)}</td>
        <td><a href="/bill/${b.id}" target="_blank">Open</a> <button class="sm ${b.paid_at ? "ghost" : ""}" data-paid="${b.id}" data-to="${b.paid_at ? "false" : "true"}">${b.paid_at ? "Not paid" : "Mark paid"}</button></td></tr>`).join("")}</tbody></table></div>`
        : `<p class="small muted">Bills are made by themselves on the first day of each month, one for each person who used your keys.</p>`}
      ${(t.left || []).map((x) => `<p class="small">${esc(x.email)} deleted their account and still owed ${usd(x.cents)} (${x.months.map(monthName).join(", ")}). <button class="sm ghost" data-left="${x.id}">Remove note</button></p>`).join("")}
      <p class="tiny muted">People pay you directly. A bill that isn't marked paid within ${d.grace_days} days pauses your keys for that person.</p></div>
    <form class="card" id="shForm"><h2>What is shared</h2>
      <p class="small">OpenAI ${d.keys.openai ? "✓" : "(no key saved)"} and Anthropic ${d.keys.anthropic ? "✓" : "(no key saved)"} are shared for the AI. Firecrawl, Hunter, Gmail and the rest never are: each person needs their own.</p>
      <label class="small" style="display:flex;gap:8px;align-items:flex-start"><input type="checkbox" id="shTs" ${t.theirstack ? "checked" : ""} ${d.keys.theirstack ? "" : "disabled"}><span>Also share TheirStack. I'm on a paid TheirStack plan. <span class="muted">Its terms don't allow data from the free plan to be shown to other people.</span></span></label>
      <label class="field"><span>Price of one TheirStack credit, in US cents</span><input type="number" id="shPrice" min="0.1" max="100" step="0.01" value="${+(t.credit_price * 100).toFixed(3)}" required></label>
      <p class="tiny muted">1.27¢ is $19 for 1,500 credits. One credit is one job posting. Change it if your plan is different; people have to accept a higher price first.</p>
      <label class="field"><span>How people pay you (shown on their bill)</span><input id="shNote" maxlength="300" value="${esc(t.pay_note)}" placeholder="For example: Interac e-Transfer to you@example.com"></label>
      <div class="actionbar"><button class="primary">Save</button></div></form>`;
  const act = async (path, body) => { try { await api(path, { method: "POST", ...(body ? { body: JSON.stringify(body) } : {}) }); } catch (e) { return toast(e.message, "err"); } ownerBills(el); };
  $$("[data-paid]", el).forEach((b) => (b.onclick = () => act(`/api/admin/bills/${b.dataset.paid}/paid?paid=${b.dataset.to}`)));
  $$("[data-left]", el).forEach((b) => (b.onclick = () => act(`/api/admin/bills/left/${b.dataset.left}/clear`)));
  $("#shForm").onsubmit = async (e) => { e.preventDefault(); await act("/api/admin/share", { theirstack: $("#shTs").checked, credit_price: +$("#shPrice").value / 100, pay_note: $("#shNote").value }); toast("Saved", "ok"); };
  $$("[data-share]", el).forEach((b) => (b.onclick = () => {
    const p = d.people.find((x) => x.id === +b.dataset.share);
    const m = modal(`<h2>${p.on ? "Change sharing" : "Share your keys"}</h2><p class="small">With <b>${esc(p.email)}</b>. They see the limit and prices, and have to agree before anything is used.</p>
      <form id="shOne"><label class="field"><span>Most they can use in a month (US dollars)</span><input type="number" id="shCap" min="1" max="200" step="0.5" value="${p.cap}" required></label>
      <p class="tiny muted">A tailored resume costs about 7¢ with the usual model, so $5 is about 70 of them and nothing else.</p>
      <div class="actionbar">${p.on ? `<button type="button" class="danger" id="shOff">Stop sharing</button>` : ""}<button class="primary">${p.on ? "Save" : "Share"}</button></div></form>`);
    $("#shOne", m).onsubmit = (e) => { e.preventDefault(); const cap = +$("#shCap", m).value; m.remove(); act(`/api/admin/users/${p.id}/share`, { on: true, cap }); };
    if ($("#shOff", m)) $("#shOff", m).onclick = () => { m.remove(); act(`/api/admin/users/${p.id}/share`, { on: false, cap: p.cap }); };
  }));
}

settingsTabs.security = async (el) => {
  const owner = state.me.owner;
  el.innerHTML = `<div class="card"><h2>Signed-in devices</h2>
      <p class="small">A sign-in lasts 30 days. If you used someone else's computer or lost a device, end every sign-in except this one. The browser extension isn't affected: its key is under Settings → Extension.</p>
      <div class="actionbar"><button id="secAll">Sign out everywhere else</button></div></div>
    <div class="card"><h2>Password</h2>${owner ? `<p class="small">Your password is <code>JR_PASSWORD</code> on the server. Change it there and redeploy, and every device is signed out.</p>`
      : `<form id="secPw"><label class="field"><span>Current password</span><input type="password" id="pwOld" autocomplete="current-password" required></label>
      <label class="field"><span>New password (at least 10 characters)</span><input type="password" id="pwNew" autocomplete="new-password" minlength="10" maxlength="200" required></label>
      <div class="actionbar"><button class="primary">Change password</button></div></form><p class="tiny muted">Your other devices are signed out when it changes.</p>`}</div>
    ${owner ? "" : `<div class="card"><h2>Recovery code</h2>
      <p class="small">${state.me.recovery ? "You have a recovery code. It sets a new password if you forget yours. If you lost it, make a new one here, and the old one stops working." : "You don't have a recovery code yet. Make one now: without it, a forgotten password can lock you out."}</p>
      <form id="secRc"><label class="field"><span>Current password</span><input type="password" id="rcPw" autocomplete="current-password" required></label>
      <div class="actionbar"><button${state.me.recovery ? "" : ' class="primary"'}>Make a new code</button></div></form><div id="rcOut" role="status"></div></div>
    <div class="card"><h2 style="color:var(--bad)">Delete my account</h2>
      <p class="small">Removes your account, jobs, applications, resumes, contacts and API keys from this site. It can't be undone. <a href="/privacy">What is stored</a></p>
      <form id="secDel"><label class="field"><span>Current password</span><input type="password" id="delPw" autocomplete="current-password" required></label>
      <div class="actionbar"><button class="danger">Delete my account</button></div></form></div>`}`;
  $("#secAll").onclick = async () => { await api("/api/account/sign-out-everywhere", { method: "POST" }); toast("Your other devices are signed out", "ok"); };
  if ($("#secRc")) $("#secRc").onsubmit = async (e) => { e.preventDefault();
    let r; try { r = await api("/api/account/recovery-code", { method: "POST", body: JSON.stringify({ password: $("#rcPw").value }) }); } catch (x) { return toast(x.message, "err"); }
    e.target.reset(); state.me.recovery = true;
    $("#rcOut").innerHTML = `<p class="small">Save this now. It's shown only once.</p><p><code style="font-size:16px;user-select:all">${esc(r.recovery_code)}</code> <button class="sm" id="rcCp">Copy</button></p>`;
    $("#rcCp").onclick = () => navigator.clipboard.writeText(r.recovery_code).then(() => toast("Copied", "ok")); };
  if ($("#secDel")) $("#secDel").onsubmit = async (e) => { e.preventDefault();
    if (!(await sure("Delete your account?", "Everything in it is erased. This can't be undone.", "Delete my account"))) return;
    try { await api("/api/account/delete", { method: "POST", body: JSON.stringify({ password: $("#delPw").value }) }); } catch (x) { return toast(x.message, "err"); }
    location.href = "/login"; };
  if ($("#secPw")) $("#secPw").onsubmit = async (e) => { e.preventDefault();
    try { await api("/api/account/password", { method: "POST", body: JSON.stringify({ current: $("#pwOld").value, new: $("#pwNew").value }) }); } catch (x) { return toast(x.message, "err"); }
    e.target.reset(); toast("Password changed", "ok"); };
};

// ---------------- Browser extension ----------------
settingsTabs.extension = async (el, key = "") => {
  const [st, ad, cg] = await Promise.all([api("/api/extension"), api("/api/advance"), state.me.owner ? api("/api/chatgpt") : {}]), t = ad.today;
  const covered = cg.on && cg.backup && cg.backup_key;  // the website makes them while the Mac is away
  const made = `${t.built} ${t.built === 1 ? "resume" : "resumes"} made today${t.cost ? ` for $${t.cost.toFixed(2)}` : ""}`;
  el.innerHTML = `<div class="card"><h2>Connect the job form extension</h2>
      <p class="small">The extension reads your apply list, has Resume Studio build a resume for each job, fills the form and stops before Submit. It uses its own key, which can't open your settings, API keys or other documents.</p>
      <p class="small">${st.connected ? `<span class="dot ok"></span> A key is active since ${fmtDate(st.since)}.` : `<span class="dot"></span> Not connected yet.`}</p>
      ${key ? `<label class="field"><span>Your key. It is shown only once: copy it, open the extension's “My details” page and paste it under “Job Radar”.</span><input id="exKey" readonly value="${esc(key)}"></label>` : ""}
      <div class="actionbar">${key ? `<button class="primary" id="exCopy">Copy key</button>` : `<button class="primary" id="exNew">${st.connected ? "Make a new key" : "Make a key"}</button>`}
        ${st.connected ? `<button class="danger" id="exOff">Disconnect</button>` : ""}</div>
      ${st.connected && !key ? `<p class="tiny muted">A new key replaces the old one straight away.</p>` : ""}</div>
    <div class="card"><h2>Cover letter and transcript</h2>
      <p class="small">When a posting asks for them, the extension can add a cover letter written for that job and your transcript, in one PDF if that is what the posting wants. Read the letter before you submit.</p>
      <label class="check"><input type="checkbox" id="exTr" ${st.transcript ? "checked" : ""}> Let the extension attach my transcript</label>
      <p class="tiny muted">${st.has_transcript ? "Used only where a form or posting asks for it, and never sent to the AI. While this is on, the extension's key can fetch your transcript." : "Add your transcript as a PDF on the Documents page first."}</p></div>
    <div class="card"><h2>Resumes made in advance</h2>
      <p class="small">Every hour, ${cg.on ? (covered ? "" : "while your Mac is awake, ") : state.me.live ? "even with your computer off, " : ""}Job Radar makes the resume for ${cg.on && !cg.fallback ? "jobs found in the last 3 days" : "jobs posted in the last 24 hours"}, best match first. It needs the whole job description. Where it can't read that, the resume is made when you open the job with the extension.</p>
      <label class="check"><input type="checkbox" id="adOn" ${ad.on ? "checked" : ""}> Make resumes in advance</label>
      <label class="field" style="max-width:220px"><span>Most in one day</span><input id="adMost" type="number" min="1" max="60" value="${N(ad.most)}"></label>
      <div class="actionbar"><button class="primary" id="adSave">Save</button></div>
      <p class="small">${esc(made)}. ${ad.on ? `${N(ad.waiting)} waiting. ${N(t.no_text)} had no full description to read.` : "Switched off."}</p>
      <p class="tiny muted">${cg.on ? `Made on your Mac with your ChatGPT plan, while it is on${cg.fallback ? ", else with your API key. With the key, today's" : covered ? `. When it has been away for 2 hours, the website makes those for the last 24 hours with your OpenAI key, up to $${N(cg.backup_daily).toFixed(2)} a day.` : ". See ChatGPT plan in Settings."}` : "Today's"}${cg.on && !cg.fallback ? "</p>" : ` limit is about $${ad.share.toFixed(2)}: an even share of what's left of this month's AI budget. Change the budget under Scoring & budget.</p>`}</div>
    ${state.me.live ? `<div class="card"><h2>Works while your computer is off</h2><ul class="small">
      <li>Job search at ${esc(ad.searches.join(" and "))}</li>${ad.sheets.length ? `<li>Job sheets at ${esc(ad.sheets.join(" and "))}</li>` : ""}
      <li>Job emails, if Gmail is connected, and the Network page every morning</li><li>Reminders, and replies to your networking emails, every hour</li>${cg.on && !covered ? "" : "<li>Resumes in advance, every hour</li>"}</ul>
      <p class="tiny muted">Times are Toronto time and can be up to an hour late.${ad.last_tick ? ` Last check: ${esc(fmtDate(ad.last_tick))}.` : ""}</p></div>` : ""}`;
  $("#adSave").onclick = async () => {
    try { await api("/api/advance", { method: "PUT", body: JSON.stringify({ on: $("#adOn").checked, most: +$("#adMost").value || 1 }) }); } catch (x) { return toast(x.message, "err"); }
    toast("Saved", "ok"); settingsTabs.extension(el); };
  $("#exTr").onchange = async (e) => { try { await api("/api/extension/papers", { method: "PUT", body: JSON.stringify({ transcript: e.target.checked }) }); toast("Saved", "ok"); } catch (x) { e.target.checked = !e.target.checked; toast(x.message, "err"); } };
  if ($("#exCopy")) $("#exCopy").onclick = () => { navigator.clipboard.writeText(key); toast("Copied", "ok"); };
  if ($("#exNew")) $("#exNew").onclick = async () => { if (st.connected && !(await sure("Replace the extension's key?", "The extension stops working until you paste the new key into it.", "Replace the key"))) return; settingsTabs.extension(el, (await api("/api/extension/key", { method: "POST" })).key); };
  if ($("#exOff")) $("#exOff").onclick = async () => { await api("/api/extension/key", { method: "DELETE" }); toast("Disconnected"); settingsTabs.extension(el); };
};

settingsTabs.discord = async (el) => {
  const [dc, { settings: s }] = await Promise.all([api("/api/discord/status"), api("/api/settings")]);
  const chans = ["top-picks", "urgent", "reminders", "weekly-digest", "system"];
  const ids = dc.channel_ids || {};
  const step = (done, title, body) => `<div class="step ${done ? "done" : ""}" style="align-items:flex-start"><span class="ic">${done ? "✓" : ""}</span><div class="grow"><b>${title}</b><div class="small" style="margin-top:4px">${body}</div></div></div>`;
  const ep = `${siteUrl()}/api/discord/interactions`;
  el.innerHTML = `<div class="card"><h2>Discord bot with buttons</h2>
    <p class="small muted">Alerts arrive in Discord with <b>Save</b>, <b>Already applied</b> and <b>Dismiss</b> buttons, and each top-picks message gets a pick-list. Reminders get <b>Done</b>, <b>Snooze</b> and <b>Close it…</b>, which asks again before closing. Only you can press them. Without the bot, webhooks still post plain messages.</p>
    <div class="steps">
      ${step(dc.bot_token, "1 · Create the bot", `In the <a href="https://discord.com/developers/applications" target="_blank" rel="noopener">Discord Developer Portal ↗</a>: New Application → name it “Job Radar” → <b>Bot</b> tab → Reset Token → paste it into <a href="#settings" data-do="go" data-a="#settings" data-b="keys">API keys → Discord bot token</a>. From <b>General Information</b>, copy the Application ID here:
        <div class="filters" style="margin-top:6px"><input id="dcApp" value="${esc(dc.application_id)}" aria-label="Application ID" placeholder="Application ID (numbers)" style="width:260px"><button id="dcAppSave">Save</button></div>`)}
      ${step(!!dc.invite_url && Object.values(ids).some(Boolean), "2 · Add it to your server", dc.invite_url ? `<a class="btn primary sm" href="${esc(dc.invite_url)}" target="_blank" rel="noopener">Invite the bot ↗</a> <span class="muted">Pick your server. It only asks to see channels and read and send messages.</span>` : `<span class="muted">Save the Application ID first.</span>`)}
      ${step(Object.values(ids).some(Boolean), "3 · Choose channels", `<button id="dcDetect" class="sm" ${dc.bot_token ? "" : "disabled"}>Find my channels</button> <span class="muted">Matches channels by name (top-picks, urgent, …). You can change them.</span>
        <div class="form-grid" id="dcChans" style="margin-top:8px">${chans.map((c) => `<label class="field"><span>#${c}</span><input data-ch="${c}" value="${esc(ids[c] || "")}" placeholder="channel ID"></label>`).join("")}</div>
        <div class="actionbar"><button class="primary sm" id="dcChanSave">Save channels</button></div>`)}
      ${step(dc.owner_set, "4 · Claim the buttons", `<button id="dcTest" class="sm" ${dc.bot_token && ids.system ? "" : "disabled"}>Send test message to #system</button> <span class="muted">${dc.owner_set ? "Owner set ✓. The test message has a button to try." : "Then click <b>I'm the owner</b> in Discord within 10 minutes. After that only your Discord account can use the buttons."}</span>`)}
      ${state.me.live ? step(dc.public_key, "5 · Receive clicks", `Developer Portal → General Information → <b>Interactions Endpoint URL</b>: <code>${esc(ep)}</code> <button class="sm" id="dcCopy">Copy</button><br>Then paste the <b>Public Key</b> from the same page into <a href="#settings" data-do="go" data-a="#settings" data-b="keys">API keys</a>, and click Save changes in the portal (Discord tests the URL).`)
      : step(dc.gateway?.status === "connected", "5 · Clicks on this Mac", `Listener: <b>${esc(dc.gateway?.status || "off")}</b>${dc.gateway?.error ? ` — ${esc(dc.gateway.error)}` : ""}. It starts with Job Radar once a bot token is saved, so restart Job Radar after saving the token. No public URL is needed. If you also host on Vercel and set its Interactions Endpoint URL, clicks go there instead.`)}
    </div></div>
    <div class="card"><h2>Links in alerts</h2><label class="field"><span>Your Job Radar web address (for “Open in Job Radar” buttons)</span><input id="dcPub" value="${esc(s.public_url || (state.me.live ? siteUrl() : ""))}" placeholder="https://your-app.vercel.app"></label>
      <div class="actionbar"><button id="dcPubSave">Save</button></div></div>`;
  const saveS = async (p, msg = "Saved") => { await api("/api/settings", { method: "PATCH", body: JSON.stringify(p) }); toast(msg, "ok"); settingsTabs.discord(el); };
  $("#dcAppSave").onclick = () => saveS({ discord: { application_id: $("#dcApp").value.trim() } });
  $("#dcChanSave").onclick = () => { const m = {}; $$("[data-ch]", el).forEach((i) => (m[i.dataset.ch] = i.value.trim())); saveS({ discord: { channel_ids: m } }, "Channels saved"); };
  $("#dcPubSave").onclick = () => saveS({ public_url: $("#dcPub").value.trim() });
  if ($("#dcCopy")) $("#dcCopy").onclick = () => { navigator.clipboard.writeText(ep); toast("Copied"); };
  $("#dcDetect").onclick = async () => {
    try {
      const { channels } = await api("/api/discord/channels");
      if (!channels.length) return toast("The bot isn't in any server yet — use step 2 first.", "err");
      $$("[data-ch]", el).forEach((inp) => {
        const want = inp.dataset.ch.replace(/[^a-z]/g, ""), cur = inp.value;
        const opts = channels.map((c) => `<option value="${c.id}" ${(cur ? c.id === cur : c.name.replace(/[^a-z]/g, "").includes(want)) ? "selected" : ""}>#${esc(c.name)} (${esc(c.guild)})</option>`).join("");
        const sel = document.createElement("select"); sel.dataset.ch = inp.dataset.ch; sel.innerHTML = `<option value="">— none —</option>${opts}`; inp.replaceWith(sel);
      });
      toast(`Found ${channels.length} channels`, "ok");
    } catch (e) { toast(e.message, "err"); }
  };
  $("#dcTest").onclick = async () => { try { await api("/api/discord/test", { method: "POST" }); toast("Sent — check #system in Discord", "ok"); } catch (e) { toast(e.message, "err"); } };
};

settingsTabs.scoring = async (el) => {
  const { settings: s } = await api("/api/settings");
  const NAMES = { role_fit: "Role", track_boost: "Extra points for your main track", tab_A: "Lowest score shown in Quant", tab_B: "Lowest score shown in SWE / Data", tab_C: "Lowest score shown in IT", top_picks: "Lowest score for a top pick", urgent: "Lowest score for an urgent alert",
    total_monthly: "Everything, per month", data_monthly: "Job data, per month", ai_monthly: "AI, per month", daily: "Everything, per day", confirm_single_request_over: "Most for a single request" };
  const lbl = (k) => NAMES[k] || (k[0].toUpperCase() + k.slice(1)).replace(/_/g, " ");
  const num = (path, v) => { const [a, b] = path.split("."); return `<input type="number" step="any" data-path="${path}" value="${v}" aria-label="${esc(a === "top_picks_quota" ? `Most top picks from ${TRACK[b]}` : b === "linkedin_max_per_run" ? "LinkedIn jobs per run" : b === "max_jobs_per_run" ? "Other sites, jobs per run" : lbl(b || a))}" style="width:100px">`; };
  el.innerHTML = `<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(320px,1fr))">
  <div class="card"><h2>Scoring weights</h2><div class="kv">${Object.entries(s.weights).map(([k, v]) => `<span>${lbl(k)}</span>${num("weights." + k, v)}`).join("")}</div></div>
  <div class="card"><h2>Cut-offs</h2><div class="kv">${Object.entries(s.cutoffs).map(([k, v]) => `<span>${lbl(k)}</span>${num("cutoffs." + k, v)}`).join("")}
    <span>Most top picks in all</span>${num("top_picks_max", s.top_picks_max)}${Object.entries(s.top_picks_quota).map(([k, v]) => `<span>Most top picks from ${TRACK[k]}</span>${num("top_picks_quota." + k, v)}`).join("")}</div></div>
  <div class="card"><h2>Budget caps (USD)</h2><div class="kv">${Object.entries(s.budget).map(([k, v]) => `<span>${lbl(k)}</span>${num("budget." + k, v)}`).join("")}</div>
    <p class="tiny muted">Also set spending limits in each provider's billing console as a second safety net.</p></div>
  <div class="card"><h2>TheirStack</h2><div class="kv"><span>LinkedIn jobs per run</span>${num("theirstack.linkedin_max_per_run", s.theirstack.linkedin_max_per_run)}<span>Other sites, jobs per run</span>${num("theirstack.max_jobs_per_run", s.theirstack.max_jobs_per_run)}</div></div></div>
  <div class="actionbar"><button class="primary" id="saveSettings">Save and re-score all jobs</button></div>`;
  $("#saveSettings").onclick = async () => {
    const patch = {};
    $$("[data-path]", el).forEach((i) => {
      const parts = i.dataset.path.split("."); let o = patch;
      parts.slice(0, -1).forEach((p) => (o = o[p] ||= {}));
      o[parts.at(-1)] = Number(i.value);
    });
    await api("/api/settings", { method: "PATCH", body: JSON.stringify(patch) });
    state.weights = null;
    const r = await api("/api/rescore", { method: "POST" });
    toast(`Saved · ${r.rescored} jobs re-scored`, "ok");
  };
};

// ---------------- drawer ----------------
let cameFrom = null;
function drawer(html) {
  const d = $("#drawer"), side = docked();
  if (!d.classList.contains("open") && !side) cameFrom = document.activeElement;
  d.innerHTML = html;
  d.inert = false;
  d.classList.add("open"); d.classList.toggle("docked", side); document.body.classList.toggle("has-dock", side);
  $("#scrim").classList.toggle("on", !side);
  $(".shell").inert = $("#dock").inert = !side; // what's behind the panel can't be reached by keyboard while it covers the page
  d.scrollTop = 0;
  if (!side) $(".close", d)?.focus();
  return d;
}
const closeBtn = () => `<button class="icon ghost close" data-do="closeDrawer" aria-label="Close">${icon("x")}</button>`;
function closeDrawer() {
  const d = $("#drawer"), was = d.classList.contains("open");
  d.classList.remove("open", "docked"); d.inert = true; document.body.classList.remove("has-dock"); $("#scrim").classList.remove("on");
  $(".shell").inert = $("#dock").inert = false;
  if (was && cameFrom?.isConnected) cameFrom.focus();
  cameFrom = null;
  if (/^#(job|app)\//.test(location.hash)) history.replaceState(null, "", "#" + (state.lastPage || "today"));
}
wide.addEventListener("change", closeDrawer);
async function openJob(id) {
  const ask = (state.askedJob = Symbol("job"));
  const j = await api(`/api/jobs/${id}`);
  if (state.askedJob !== ask) return; // j, j, j: only the last one is shown
  const b = j.breakdown || {}, ex = j.explanation || {};
  const w = (state.weights ||= (await api("/api/settings")).settings.weights);
  const facts = [["Posted", j.posted_at ? (dateOnly(j.posted_at) ? dayOf(j.posted_at) : `${ago(j.posted_at)} <span class="muted">(${fmtDate(j.posted_at)})</span>`) : "Not stated"], ["Type", esc(TYPES[j.employment_type] || "Not stated") + (j.term ? `, ${esc(j.term)}` : "")],
    j.salary && j.salary !== "unknown" && ["Pay", esc(j.salary)], j.deadline && ["Closes", esc(j.deadline)], b.years_required != null && ["Experience asked", `${b.years_required}+ years`],
    j.sponsorship && ["Sponsorship", esc(j.sponsorship)], ["Found on", (j.source_links || []).map((x) => (x.url ? `<a href="${esc(x.url)}" target="_blank" rel="noopener">${esc(sourceName(x.source))}</a>` : esc(sourceName(x.source)))).join(", ") || "Added by you"]].filter(Boolean);
  drawer(`<div class="dhead">${closeBtn()}
      <div style="display:flex;gap:14px;align-items:center">${scoreRing(j.relevance)}<div style="min-width:0"><h1>${esc(j.title)}</h1>
      <div class="muted small">${esc(j.company)} · ${esc((j.locations || []).join(" · ") || "Location not stated")}</div></div></div>
      <div style="margin-top:8px">${badges(j, true)}</div>
      <div class="actionbar">
        ${j.stage ? (j.application_id ? `<button data-do="openApp" data-a="${j.application_id}">Open in pipeline</button>` : "") : `<button class="primary" data-do="act" data-a="${j.id}" data-b="save">Save to pipeline</button>`}
        <a class="btn" href="${esc(postingUrl(j))}" target="_blank" rel="noopener"${j.apply_url ? "" : ' title="No link was given for this job"'}>${j.apply_url ? "Open posting" : "Search the web for it"} ${icon("ext", 14)}</a>
        ${j.resume_pdf ? `<a class="btn" href="/api/documents/${N(j.resume_pdf)}/file" target="_blank" rel="noopener">Open its resume</a>` : ""}<button data-do="tailorFor" data-a="${j.id}">${j.resume_pdf ? "Make another" : "Tailor resume"}</button><button data-do="coverFor" data-a="${j.id}">Cover letter</button>
        <button data-do="prep" data-a="${j.id}">Prep</button>
        <button data-do="act" data-a="${j.id}" data-b="already-applied">Already applied</button>
        ${j.dismissed ? `<button data-do="act" data-a="${j.id}" data-b="restore">Put back</button>` : `<button class="danger" data-do="act" data-a="${j.id}" data-b="dismiss">Dismiss</button>`}</div></div>
    <div class="dbody">
      <dl class="facts">${facts.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("")}</dl>
      ${(j.eligibility_reasons || []).length ? `<div class="banner ${j.eligibility === "no" ? "bad" : ""}" style="align-items:start"><div><b>${j.eligibility === "no" ? "Why you can't apply" : "Check before you apply"}</b><ul>${j.eligibility_reasons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div></div>` : ""}
      ${ex.why_it_matches ? `<h2>Why it matches</h2><p>${esc(ex.why_it_matches)}</p>
        <p class="small"><b>Education:</b> ${esc(ex.education_fit)}<br><b>Experience:</b> ${esc(ex.experience_fit)}</p>
        ${(ex.eligibility_concerns || []).length ? `<p class="small"><b>Concerns:</b> ${esc(ex.eligibility_concerns.join("; "))}</p>` : ""}
        <p><b class="recommend">Worth applying: ${esc(ex.worth_applying)}.</b> ${esc(ex.recommendation)}</p>` : ""}
      ${(b.matched_skills || []).length || (b.missing_skills || []).length ? `<h2>Skills it asks for</h2><p class="skills">${(b.matched_skills || []).map((x) => `<span class="badge b-ok">${icon("check", 11)}${esc(x)}</span>`).join("")}${(b.missing_skills || []).map((x) => `<span class="badge">${esc(x)}<span class="sr-only"> (not in your profile)</span></span>`).join("")}</p><p class="tiny muted">Ticked skills are in your profile.</p>` : ""}
      <h2>Description</h2>${j.description ? `<div class="desc">${esc(j.description)}</div>` : `<p class="muted">This source doesn't include the description. Open the posting to read it.</p>`}
      <details class="card" style="margin-top:22px"><summary>How the ${Math.round(j.relevance ?? 0)} was scored</summary><div class="bars" style="margin-top:12px">
        ${["skills", "role_fit", "experience", "education", "company", "track_boost"].map((k) => { const v = b[k] ?? 0, max = w[k] || 1; return `<span>${{ skills: "Skills", role_fit: "Role", experience: "Experience", education: "Education", company: "Company", track_boost: "Track" }[k]}</span><div class="bar"><div style="width:${Math.max(0, Math.min(100, (v / max) * 100))}%"></div></div><span class="right">${b[k] ?? "–"}/${max}</span>`; }).join("")}</div>
        ${(b.notes || []).length ? `<p class="small muted">${esc(b.notes.join("; "))}</p>` : ""}</details></div>`);
}
async function act(id, what) {
  try {
    const row = $(`#main .jrow[data-id="${id}"]`);
    if (row && ["dismiss", "save", "restore"].includes(what)) { if (what !== "save" && !docked()) closeDrawer(); await quickAct(id, what, row, () => route(true)); return what === "save" && !docked() ? openJob(id) : undefined; }
    const title = $("#drawer h1")?.textContent || "job";
    await api(`/api/jobs/${id}/${what}`, { method: "POST" });
    if (what === "dismiss") dismissed(id, title);
    else toast(what === "restore" ? `Put back: ${title}` : what === "save" ? "Saved to your pipeline" : "Marked as applied", "ok");
    if (what === "dismiss") closeDrawer(); else openJob(id);
    refreshCounts(); route(true);
  } catch (e) { toast(e.message, "err"); }
}

// ---------------- run ----------------
async function runNow() {
  if (BG.tasks.some((t) => t.kind === "search" && t.status === "running")) return toast("A search is already running");
  const btn = $("#runBtn"); btn.disabled = true; btn.textContent = "Searching…"; $("#runState").textContent = "";
  bgStart("search", "Searching for jobs", "/api/run", {});
}
BG.handlers.search = () => finishRun();
async function finishRun(lr) {
  const btn = $("#runBtn"); btn.disabled = false; btn.textContent = "Run search now";
  lr = lr || (await api("/api/status")).last_run;
  $("#runState").textContent = `Last: ${lr?.stats?.new ?? 0} new · ${lr?.stats?.top_picks ?? 0} top picks`;
  route(true); refreshCounts();
}

// ---------------- shell: counts, theme, palette, keys ----------------
async function refreshCounts() {
  try {
    const st = await api("/api/status");
    state.status = st;
    const due = (st.reminders_due || []).filter((r) => r.overdue).length;
    const set = (id, n, hot) => { const el = $(id); el.hidden = !n; el.textContent = n; el.classList.toggle("hot", !!hot); };
    set("#cnt-today", due, true);
    set("#cnt-pipe", ["Saved", "Preparing", "Ready to apply", "Applied", "Assessment", "Interviewing", "Offer"].reduce((n, k) => n + (st.pipeline_counts[k] || 0), 0));
    set("#cnt-emails", st.emails_todo, true);
    set("#cnt-settings", st.secrets.anthropic_api_key && st.secrets.theirstack_api_key ? 0 : "!", true);
    const mode = { local: ["ok", "Local · this Mac"], shared: ["ok", "Mac and website in sync"], cloud: ["ok", "Mac and website in sync"] }[st.mode] || ["", st.mode];
    $("#modePill").innerHTML = `<span class="dot ${mode[0]}"></span>${mode[1]}`;
    $("#logoutBtn").hidden = !st.login;
    if (!$("#runState").textContent && st.last_run) $("#runState").textContent = `Last search ${ago(st.last_run.started_at)}`;
  } catch (_) { /* offline */ }
}
function setTheme(t) { document.documentElement.dataset.theme = t; localStorage.setItem("jr-theme", t); $("#themeBtn").innerHTML = icon(t === "dark" ? "sun" : "moon", 16); }

const PAGES_META = { today: "Today", jobs: "Jobs", add: "Add / Import", pipeline: "Pipeline", emails: "Emails", network: "Network", studio: "Resume Studio", bank: "Bank editor", documents: "Documents", prep: "Interview prep", insights: "Insights", runs: "Searches", settings: "Settings", review: "Review document" };
function paletteItems(q) {
  const items = Object.entries(PAGES_META).filter(([k]) => k !== "review").map(([k, l]) => ({ label: `Go to ${l}`, hint: "page", run: () => (location.hash = "#" + k) }));
  items.push({ label: "Run search now", hint: "action", run: runNow }, { label: "Toggle dark mode", hint: "action", run: () => flipTheme() },
    { label: "Add API keys", hint: "settings", run: () => { state.settingsTab = "keys"; location.hash = "#settings"; route(); } },
    { label: "Open the guide", hint: "help", run: () => window.open("/guide", "_blank", "noopener") }, { label: "Take the tour", hint: "help", run: () => tour() },
    { label: "Set up Discord bot", hint: "settings", run: () => { state.settingsTab = "discord"; location.hash = "#settings"; route(); } });
  const f = q ? items.filter((i) => i.label.toLowerCase().includes(q.toLowerCase())) : items;
  if (q) f.push({ label: `Search jobs for “${q}”`, hint: "search", run: () => searchJobs(q) });
  return f;
}
function openPalette() {
  const p = $("#palette"), inp = $("#palIn"), from = document.activeElement;
  p.classList.add("on"); inp.value = ""; let sel = 0;
  const close = () => { p.classList.remove("on"); if (from?.isConnected) from.focus({ preventScroll: true }); };
  const render = () => {
    const items = paletteItems(inp.value.trim());
    sel = Math.max(0, Math.min(sel, items.length - 1));
    $("#palList").innerHTML = items.map((it, i) => `<li id="pal-${i}" role="option" aria-selected="${i === sel}" class="${i === sel ? "sel" : ""}" data-i="${i}"><span>${esc(it.label)}</span><span class="tiny muted">${it.hint}</span></li>`).join("");
    inp.setAttribute("aria-activedescendant", `pal-${sel}`); $("#palList .sel")?.scrollIntoView({ block: "nearest" });
    $$("#palList li").forEach((li) => (li.onclick = () => { close(); items[+li.dataset.i].run(); }));
  };
  inp.oninput = () => { sel = 0; render(); };
  inp.onkeydown = (e) => {
    const items = paletteItems(inp.value.trim());
    if (e.key === "ArrowDown") { sel = (sel + 1) % items.length; render(); e.preventDefault(); }
    else if (e.key === "ArrowUp") { sel = (sel - 1 + items.length) % items.length; render(); e.preventDefault(); }
    else if (e.key === "Tab") e.preventDefault();
    else if (e.key === "Enter") { close(); items[sel]?.run(); }
    else if (e.key === "Escape") { e.stopPropagation(); close(); }
  };
  p.onclick = (e) => e.target === p && close();
  render(); inp.focus();
}
function searchJobs(q) { state.q = q; state.tab = "all"; state.onlyNew = false; $("#gsearch").value = q; if (location.hash === "#jobs") pageJobs(); else location.hash = "#jobs"; }

document.addEventListener("keydown", (e) => {
  const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName) || document.activeElement?.isContentEditable;
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(); return; }
  if (e.key === "Escape") { // only what's on top
    const m = $$(".modal").at(-1);
    if (m) m.remove(); else if ($("#side").classList.contains("open")) $("#side").classList.remove("open"); else closeDrawer();
    return;
  }
  const open = $("#drawer").classList.contains("open");
  if (typing || e.metaKey || e.ctrlKey || e.altKey || $(".modal") || (open && !docked())) return;
  if (e.key === "/") { e.preventDefault(); ($("#fQ") || $("#gsearch")).focus(); return; }
  if (e.key === "?") { shortcuts(); return; }
  if (e.key === "u") { undoDismiss().catch((err) => toast(err.message, "err")); return; }
  const rows = $$("#main .jrow");
  if (!rows.length) return;
  if (["j", "k", "ArrowDown", "ArrowUp"].includes(e.key)) {
    if (e.key.startsWith("Arrow")) { if (!document.activeElement?.closest?.(".jlist")) return; e.preventDefault(); }
    const next = focusRow(state.kIdx + (e.key === "j" || e.key === "ArrowDown" ? 1 : -1));
    $(".t", next)?.focus({ preventScroll: true });
    if (docked()) { clearTimeout(state.peek); state.peek = setTimeout(() => openJob(+next.dataset.id).catch(() => {}), 120); }
    return;
  }
  const cur = document.activeElement?.closest?.(".jrow") || rows[state.kIdx];
  if (!cur) return;
  if (e.key === "s") cur.querySelector('[data-act="save"]')?.click();
  if (e.key === "d") cur.querySelector('[data-act="dismiss"]')?.click();
  if (e.key === "o") window.open(cur.querySelector('[data-act="open"]').href, "_blank", "noopener");
});
function shortcuts() {
  const keys = [["J", "Next job"], ["K", "Previous job"], ["S", "Save to pipeline"], ["D", "Dismiss"], ["U", "Undo the last dismissal"], ["O", "Open the posting"], ["/", "Search"], ["⌘K", "Go anywhere"], ["Esc", "Close"]];
  const m = modal(`<h2>Keyboard shortcuts</h2><div class="keys">${keys.map(([k, l]) => `<span class="kbd">${k}</span><span>${l}</span>`).join("")}</div><div class="actionbar" style="justify-content:flex-end"><button class="primary">Close</button></div>`);
  $("button", m).onclick = () => m.remove(); $("button", m).focus();
}

// ---------------- first-time tour ----------------
const TOUR = [
  [null, "Welcome to Job Radar", "It finds internships, co-ops and new-grad jobs, helps you write a resume for each, and keeps track of where you applied. This tour takes about a minute."],
  ['[data-page="settings"]', "1. Set it up", "Settings, then Get started. Say what jobs you want and add your AI key. Each step says where to get what it asks for."],
  ['[data-page="studio"]', "2. Tell it about you", "In Resume Studio, open Your facts. Add your details and what you've done. The AI may use only what's there, so it can't make things up."],
  ["#runBtn", "3. Find jobs", "Press this to search now. It also searches by itself twice a day."],
  ['[data-page="jobs"]', "4. Pick the good ones", "Best matches come first. Press Save on the ones you want, and Dismiss on the rest."],
  ['[data-page="pipeline"]', "5. Keep track", "Saved jobs wait here. Move each one along: applied, online assessment, interview, offer."],
  ['[data-page="emails"]', "6. Let email help", "Connect Gmail and it sorts replies, tests and interviews for you. This is optional."],
  ['a[href="/guide"]', "Stuck? Open Help", "The guide covers every page with pictures. The small ? beside a page's title opens the part about that page."],
];
function tour(i = 0) {
  $("#tour")?.remove();
  const end = (go) => { $("#tour")?.remove(); $("#side").classList.remove("open"); $("#side").style.transition = ""; document.removeEventListener("keydown", onKey, true); localStorage.setItem("jr.tour", "1"); if (go) { state.settingsTab = "setup"; location.hash = "#settings"; } };
  const [sel, title, text] = TOUR[i], last = i === TOUR.length - 1;
  const target = sel && $("#side " + sel);
  $("#side").style.transition = "none"; // the ring is placed from where the menu is, so it must be there already
  $("#side").classList.toggle("open", !!target && innerWidth <= 960);
  target?.scrollIntoView({ block: "nearest" });
  const box = document.createElement("div");
  box.id = "tour";
  box.innerHTML = `<div class="ring"></div><div class="tcard" role="dialog" aria-modal="true" aria-labelledby="tTi" aria-describedby="tTx"><h2 id="tTi">${title}</h2><p id="tTx">${text}</p>
    <div class="actionbar"><button class="ghost" data-t="end">${last ? "Close" : "Skip"}</button><span class="grow"></span>${i ? `<button data-t="back">Back</button>` : ""}<button class="primary" data-t="next">${last ? "Set it up now" : i ? "Next" : "Show me"}</button></div></div>`;
  document.body.append(box);
  const place = () => {
    const r = target?.getBoundingClientRect(), ring = $(".ring", box), card = $(".tcard", box);
    if (!r || !r.width) { ring.style.cssText = "left:50%;top:50%;width:0;height:0"; card.style.cssText = "left:50%;top:50%;transform:translate(-50%,-50%)"; return; }
    ring.style.cssText = `left:${r.left - 4}px;top:${r.top - 4}px;width:${r.width + 8}px;height:${r.height + 8}px`;
    const beside = r.right + 20 + card.offsetWidth < innerWidth;
    const x = beside ? r.right + 20 : Math.max(12, (innerWidth - card.offsetWidth) / 2), y = beside ? r.top - 12 : r.bottom + 16 + card.offsetHeight < innerHeight ? r.bottom + 16 : r.top - card.offsetHeight - 16;
    card.style.cssText = `left:${x}px;top:${Math.max(12, Math.min(y, innerHeight - card.offsetHeight - 12))}px`;
  };
  function onKey(e) {
    if (e.key === "Escape") { e.stopPropagation(); end(); }
    else if (e.key === "Tab") { const b = $$("#tour button"), k = b.indexOf(document.activeElement); e.preventDefault(); b[(k + (e.shiftKey ? b.length - 1 : 1)) % b.length].focus(); }
  }
  document.addEventListener("keydown", onKey, true);
  const step = (n) => { document.removeEventListener("keydown", onKey, true); tour(n); };
  $('[data-t="end"]', box).onclick = () => end();
  $('[data-t="next"]', box).onclick = () => (last ? end(true) : step(i + 1));
  if (i) $('[data-t="back"]', box).onclick = () => step(i - 1);
  place();
  $('[data-t="next"]', box).focus();
}

// ---------------- routing ----------------
const pages = { today: pageToday, jobs: pageJobs, pipeline: pagePipeline, emails: pageEmails, network: pageNetwork, add: pageAdd, runs: pageRuns, settings: pageSettings };
async function route(soft = false) {
  const raw = (location.hash || "#today").slice(1);
  const [p, arg] = raw.split("/");
  if (p === "job" || p === "app") {  // deep links from Discord: #job/12, #app/3
    if (!$("#main .page-head")) { state.lastPage = state.lastPage || (p === "job" ? "today" : "pipeline"); await (pages[state.lastPage])(); }
    return p === "job" ? openJob(+arg) : openApp(+arg);
  }
  state.lastPage = p;
  $$("#side a.nav").forEach((a) => { const on = a.dataset.page === p; a.classList.toggle("active", on); if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); });
  $("#crumb").textContent = PAGES_META[p] || "Today";
  document.title = `${PAGES_META[p] || "Today"} · Job Radar`;
  $("#side").classList.remove("open");
  $$("#dock a").forEach((a) => { if (a.dataset.page === p) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); });
  if (!soft) closeDrawer();
  const main = $("#main");
  main.classList.remove("enter");
  if (!soft) { main.innerHTML = skeleton(p); state.kIdx = -1; scrollTo(0, 0); }
  try { await (pages[p] || pageToday)(); if (!soft && state.lastPage === p) main.classList.add("enter"); }
  catch (e) { $("#main").innerHTML = `<div class="banner bad" role="alert"><span class="grow"><b>This page didn't load.</b> ${esc(e.message)}</span><button data-do="retry">Try again</button></div>`; }
}
window.addEventListener("hashchange", () => route());
// Without a connection a strip says so. When it returns, a page that failed to load tries again by itself.
const online = () => { const off = !navigator.onLine; $("#offline").hidden = !off; if (!off && $('#main [data-do="retry"]')) route(); };
addEventListener("online", online); addEventListener("offline", online);

// ---------------- boot ----------------
$$("#side a.nav, #dock a").forEach((a) => a.insertAdjacentHTML("afterbegin", icon(a.dataset.icon)));
$("#drawer").inert = true;
$("#hamb").innerHTML = icon("menu"); $("#searchIc").innerHTML = icon("search", 15); $("#logoutBtn").innerHTML = icon("logout", 16);
setTheme(document.documentElement.dataset.theme || "light");
const flipTheme = () => { setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"); shared.theme = document.documentElement.dataset.theme; shareView(); };
$("#themeBtn").onclick = flipTheme;
// Back on this tab: take over what was changed on the other one.
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  loadView().then((changed) => { if (changed && state.lastPage === "jobs" && !document.activeElement?.closest?.(".filters")) route(true); }).catch(() => {});
});
$("#logoutBtn").onclick = async () => { await api("/api/logout", { method: "POST" }); location.href = "/login"; };
$("#hamb").onclick = () => $("#side").classList.toggle("open");
$("#scrim").onclick = closeDrawer;
$("#runBtn").onclick = runNow;
$("#gsearch").addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.value.trim()) searchJobs(e.target.value.trim()); });
$(".search .kbd").addEventListener("click", openPalette);
refreshCounts().then(() => { // a new account sees the tour once; the guide can start it again
  const st = state.status, asked = new URLSearchParams(location.search).has("tour");
  if (asked) history.replaceState(null, "", "/" + location.hash);
  if (asked || (st && !st.last_run && state.settingsTab !== "chatgpt" && !localStorage.getItem("jr.tour"))) tour();
}); setInterval(refreshCounts, 60000);
bgRender(); bgPoll();
if (BG.tasks.some((t) => t.kind === "search" && t.status === "running")) { $("#runBtn").disabled = true; $("#runBtn").textContent = "Searching…"; }
// first render happens in studio.js after it registers its pages
