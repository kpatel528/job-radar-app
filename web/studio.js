// Job Radar M5–M8 screens: application detail, calendar, reminders, Resume Studio, Prep, Insights, Documents, ops.
const post = (p, body) => api(p, { method: "POST", body: JSON.stringify(body || {}) });
const patch = (p, body) => api(p, { method: "PATCH", body: JSON.stringify(body || {}) });
const toLocalInput = (iso) => (iso ? new Date(iso).toLocaleString("sv-SE", { timeZone: "America/Toronto" }).slice(0, 16).replace(" ", "T") : "");
const LBL = { verified: "✔ verified", recommendation: "💡 recommendation" };

// ---------------- Pipeline extra views ----------------
state.calMonth = state.calMonth || new Date().toISOString().slice(0, 7);
async function calendarView(el) {
  const ev = await api("/api/calendar");
  const [y, m] = state.calMonth.split("-").map(Number);
  const first = new Date(y, m - 1, 1), start = new Date(first); start.setDate(1 - ((first.getDay() + 6) % 7));
  const todayIso = new Date().toLocaleDateString("sv-SE", { timeZone: "America/Toronto" });
  let cells = "";
  for (let i = 0; i < 42; i++) {
    const d = new Date(start); d.setDate(start.getDate() + i);
    const iso = d.toLocaleDateString("sv-SE");
    cells += `<div class="d ${iso === todayIso ? "today" : ""} ${d.getMonth() !== m - 1 ? "out" : ""}"><b>${d.getDate()}</b>
      ${ev.filter((e) => e.date === iso).map((e) => `<button class="ev ${e.kind}" title="${esc(e.label)}" data-do="openApp" data-a="${e.app_id}">${e.time ? e.time + " " : ""}${esc(e.label)}</button>`).join("")}</div>`;
  }
  el.innerHTML = `<div class="filters"><button id="cp" aria-label="Previous month">◀</button><b>${first.toLocaleString("en-CA", { month: "long", year: "numeric" })}</b><button id="cn" aria-label="Next month">▶</button>
    <span class="small muted">Interviews, assessments, deadlines and the days you applied</span></div>
    <div class="cal">${["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((d) => `<div class="small muted">${d}</div>`).join("")}${cells}</div>`;
  const shift = (k) => { const d = new Date(y, m - 1 + k, 1); state.calMonth = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`; pages.pipeline(); };
  $("#cp").onclick = () => shift(-1); $("#cn").onclick = () => shift(1);
}
// ---------------- Application detail drawer ----------------
// What's typed in the panel is kept until it's saved, even if the panel closes or redraws (adding an interview redraws it).
const TYPED = ["adDeadline", "cName", "cEmail", "cNotes", "adNotes", "adOutDet"];
function keepTyped(id) {
  const kept = ((state.typed ||= {})[id] ||= {}), note = () => { $("#adUnsaved").hidden = !Object.keys(kept).length; };
  for (const f of TYPED) {
    const el = $("#" + f);
    if (f in kept) el.value = kept[f];
    el.oninput = () => { if (el.value === el.defaultValue) delete kept[f]; else kept[f] = el.value; note(); };
  }
  note();
}
// One line of an application's history, in words.
function eventText(e) {
  const d = e.detail || {}, by = d.by === "email" ? ", from an email" : "";
  if (e.kind === "created") return `Added to ${stageName(d.stage || "Saved")}${by}`;
  if (e.kind === "stage") return `Moved to ${stageName(d.stage)}${d.outcome ? `: ${d.outcome}` : ""}${by}`;
  if (e.kind === "submitted_packet") return d.documents?.length ? `Kept a copy of what you sent (${d.documents.length} ${d.documents.length === 1 ? "file" : "files"})` : "Applied, with no resume saved here";
  if (e.kind === "interview") return `Interview added: ${d.round || ""}${d.at ? `, ${fmtDate(d.at)}` : ""}`;
  if (e.kind === "email") return `Email received${d.subject ? `: “${d.subject}”` : ""}`;
  return e.kind.replace(/_/g, " ");
}
async function openApp(id) {
  const a = await api(`/api/applications/${id}`);
  const c = a.contact || {};
  drawer(`<div class="dhead">${closeBtn()}
    <h1>${esc(a.job.title)}</h1><div class="muted small">${esc([a.job.company, ...(a.job.locations || [])].join(" · "))}</div>
    <div style="margin-top:8px"><span class="badge b-acc">${esc(stageName(a.stage))}</span>${a.outcome ? `<span class="badge">${esc(a.outcome)}</span>` : ""}${a.archived ? '<span class="badge">Archived</span>' : ""}</div>
    <div class="actionbar"><a class="btn" href="${esc(a.job.apply_url)}" target="_blank" rel="noopener">Open posting ${icon("ext", 14)}</a><button data-do="openJob" data-a="${a.job.id}">Job details</button>
      <button data-do="tailorFor" data-a="${a.job.id}">Tailor resume</button><button data-do="coverFor" data-a="${a.job.id}">Cover letter</button><button data-do="packetFor" data-a="${id}">Merge PDFs…</button></div></div>
    <div class="dbody"><div class="card kv small">
      <span>Stage</span><span><select id="adStage" aria-label="Stage">${a.stages.map((s) => `<option value="${esc(s)}" ${s === a.stage ? "selected" : ""}>${esc(stageName(s))}</option>`).join("")}</select>
        <select id="adOutcome" aria-label="Outcome" ${a.stage === "Closed" || a.outcome ? "" : "hidden"}><option value="">How did it end?</option>${a.outcomes.map((o) => `<option ${o === a.outcome ? "selected" : ""}>${o}</option>`).join("")}</select></span>
      <span>Deadline</span><span><input id="adDeadline" aria-label="Deadline" ${/^(\d{4}-\d\d-\d\d)?$/.test(a.deadline || "") ? 'type="date"' : ""} value="${esc(a.deadline || "")}"></span>
      <span>Applied</span><span>${a.applied_at ? fmtDate(a.applied_at) : "—"} ${a.first_response_at ? "· first response " + fmtDate(a.first_response_at) : a.applied_at ? `<button id="adResp">Mark response received</button>` : ""}</span>
      <span>Contact<br><span class="tiny">stored encrypted</span></span><span><input id="cName" aria-label="Contact's name" placeholder="Name" value="${esc(c.name || "")}"> <input id="cEmail" type="email" aria-label="Contact's email" placeholder="Email" value="${esc(c.email || "")}"><br><input id="cNotes" aria-label="Notes about this contact" placeholder="Notes about them" style="width:100%;margin-top:4px" value="${esc(c.notes || "")}"></span>
      <span>Notes</span><span><textarea id="adNotes" aria-label="Notes" style="min-height:60px">${esc(a.notes || "")}</textarea></span>
      <span>How it ended</span><span><input id="adOutDet" aria-label="How it ended" placeholder="Anything worth remembering" style="width:100%" value="${esc(a.outcome_details || "")}"></span>
      <span></span><span class="actionbar" style="margin:0"><button class="primary" id="adSave">Save changes</button><button id="adArchive">${a.archived ? "Unarchive" : "Archive"}</button><span class="small conf" id="adUnsaved" role="status" hidden>Not saved yet</span></span></div>
    <h2>Interviews</h2>${a.interviews.map((i) => `<div class="card small"><b>${esc(i.round)}</b> ${esc(i.kind || "")} · ${fmtDate(i.at)} ${esc(i.location || "")}
       ${!i.calendar_reminder_dismissed ? `<div class="banner" style="margin:6px 0">Add this interview to your phone calendar. <button data-do="calNoted" data-a="${i.id}" data-b="${id}">Done</button></div>` : ""}
       <div>${esc(i.notes || "")}</div><button data-do="delInterview" data-a="${i.id}" data-b="${id}">Delete</button></div>`).join("") || '<p class="small muted">None yet.</p>'}
    <div class="filters"><input id="ivRound" aria-label="Interview name" value="Round ${a.interviews.length + 1}" style="width:90px"><select id="ivKind" aria-label="Kind of interview"><option>phone</option><option>technical</option><option>behavioral</option><option>onsite</option><option>final</option></select>
      <input type="datetime-local" id="ivAt" aria-label="Interview date and time"><input id="ivLoc" aria-label="Place or video link" placeholder="Place or video link"><button id="ivAdd">Add interview</button></div>
    <h2>Assessments</h2>${a.assessments.map((t) => `<div class="small"><label><input type="checkbox" ${t.done ? "checked" : ""} data-do="assessDone" data-a="${t.id}"> ${esc(t.kind)} — due ${fmtDate(t.due_at)}</label></div>`).join("") || '<p class="small muted">None yet.</p>'}
    <div class="filters"><input id="asKind" aria-label="Assessment name" value="Online assessment"><input type="datetime-local" id="asDue" aria-label="Assessment due"><button id="asAdd">Add assessment</button></div>
    <h2>Documents</h2>${docsList(a.documents, id)}
    <h2>Reminders</h2>${remindersBlock(a.reminders)}
    <h2>Timeline</h2><ul class="small">${a.timeline.map((e) => `<li><span class="muted">${fmtDate(e.at)}</span> ${esc(eventText(e))}</li>`).join("")}</ul>
    ${a.jd_snapshot ? `<h2>Job description snapshot</h2><pre>${esc(a.jd_snapshot)}</pre>` : ""}</div>`);
  keepTyped(id);
  $("#adStage").onchange = (e) => { $("#adOutcome").hidden = e.target.value !== "Closed" && !a.outcome; };
  $("#adSave").onclick = async () => {
    const body = { notes: $("#adNotes").value, deadline: $("#adDeadline").value, outcome_details: $("#adOutDet").value,
      contact: { name: $("#cName").value, email: $("#cEmail").value, notes: $("#cNotes").value } };
    if ($("#adOutcome").value || a.outcome) body.outcome = $("#adOutcome").value;
    if ($("#adStage").value !== a.stage) body.stage = $("#adStage").value;
    if (body.stage === "Closed" && !$("#adOutcome").value) { $("#adOutcome").focus(); return toast("Choose how it ended, then save", "err"); }
    try { await patch(`/api/applications/${id}`, body); delete state.typed[id]; toast("Saved", "ok"); if (location.hash === "#pipeline") pageLoadPipe(); openApp(id); } catch (e) { toast(e.message, "err"); }
  };
  $("#adArchive").onclick = async () => { await patch(`/api/applications/${id}`, { archived: !a.archived }); if (location.hash === "#pipeline") pageLoadPipe(); openApp(id); };
  if ($("#adResp")) $("#adResp").onclick = async () => { await patch(`/api/applications/${id}`, { first_response: true }); openApp(id); };
  $("#ivAdd").onclick = async () => {
    if (!$("#ivAt").value) { $("#ivAt").focus(); return toast("Choose the interview's date and time first", "err"); }
    const r = await post(`/api/applications/${id}/interviews`, { round: $("#ivRound").value, kind: $("#ivKind").value, at: $("#ivAt").value, location: $("#ivLoc").value });
    toast(r.calendar_note, "ok"); openApp(id);
  };
  $("#asAdd").onclick = async () => { await post(`/api/applications/${id}/assessments`, { kind: $("#asKind").value, due_at: $("#asDue").value || null }); openApp(id); };
}
function docsList(docs, appId) {
  if (!docs.length) return '<p class="small muted">No documents yet.</p>';
  return `<table><tr><th>Document</th><th>Status</th><th>Checks</th><th><span class="sr-only">Actions</span></th></tr>${docs.map((d) => `<tr>
    <td class="small">${d.status === "submitted" ? "📌 " : ""}${d.encrypted ? "🔒 " : ""}<a href="/api/documents/${d.id}/file" target="_blank">${esc(d.name)}</a><div class="muted">${esc(d.kind)}</div></td>
    <td class="small">${esc(d.status)}</td>
    <td class="small">${d.checks ? (d.checks.compiled === false ? "⚠️ not compiled" : d.checks.issues && d.checks.issues.length ? "⚠️ " + esc(d.checks.issues.join("; ")) : "✅ " + (d.checks.fill_pct ? d.checks.fill_pct + "% full" : "ok")) : ""}</td>
    <td>${d.kind === "resume" && d.status === "draft" ? `<button data-do="reviewDoc" data-a="${d.id}">Review</button>` : ""}${d.kind === "cover_letter" && d.status === "draft" ? `<button data-do="reviewDoc" data-a="${d.id}">Review</button>` : ""}</td></tr>`).join("")}</table>`;
}

async function tailorFor(jobId) {
  const how = await choose("How should this resume be made?", "The AI writes one for this job from your facts, for a few cents: you see the price before it starts. Or use your saved bullets as they are, for free.", [["free", "Use my saved bullets"], ["ai", "Write it with AI", "primary"]]);
  if (!how) return;
  if (how === "ai") {
    const j = await api(`/api/jobs/${jobId}`);
    localStorage.setItem("jr.draft", JSON.stringify({ jd: j.description || "", company: j.company || "", title: j.title || "", url: j.apply_url || "", job_id: jobId }));
    studio.tab = "tailor"; studio.cur = studio.cmp = null; localStorage.removeItem("jr.cmp"); closeDrawer();
    if (location.hash === "#studio") pageStudio(); else location.hash = "#studio";
    if ((j.description || "").length < 200) toast("This job came without its full description. Paste it from the posting first.");
    return;
  }
  $("#runState").textContent = "Tailoring resume…";
  try {
    const r = await post(`/api/jobs/${jobId}/tailor`, { use_ai: false });
    $("#runState").textContent = "";
    reviewDoc(r.document_id);
  } catch (e) { $("#runState").textContent = ""; alert(e.message); }
}
async function coverFor(jobId) {
  if (!(await sure("Write a cover letter for this job?", "The AI writes it from your facts. It costs a few cents.", "Write it", "primary"))) return;
  $("#runState").textContent = "Writing cover letter…";
  try { const r = await post(`/api/jobs/${jobId}/cover-letter`); $("#runState").textContent = ""; reviewDoc(r.document_id); }
  catch (e) { $("#runState").textContent = ""; alert(e.message); }
}
async function packetFor(appId) {
  const docs = (await api(`/api/documents?application_id=${appId}`)).concat(await api("/api/documents?library=true")).filter((d) => d.is_pdf && d.kind !== "packet");
  if (docs.length < 2) return toast("You need at least two PDFs here. Add them on the Documents page, or make a resume for this job.", "err");
  const ids = [];
  const m = modal(`<h2>Merge PDFs into one file</h2><p class="small">Tick them in the order you want them.</p>
    ${docs.map((d) => `<label class="check" style="display:flex;margin:8px 0"><input type="checkbox" value="${d.id}"><span class="grow">${esc(d.name)} <span class="muted">${esc(d.kind.replace(/_/g, " "))}</span></span><b data-n="${d.id}"></b></label>`).join("")}
    <div class="actionbar" style="justify-content:flex-end"><button id="pkNo">Cancel</button><button class="primary" id="pkYes" disabled>Merge</button></div>`);
  $$("input", m).forEach((i) => (i.onchange = () => {
    if (i.checked) ids.push(+i.value); else ids.splice(ids.indexOf(+i.value), 1);
    $$("[data-n]", m).forEach((n) => { const k = ids.indexOf(+n.dataset.n); n.textContent = k < 0 ? "" : k + 1; });
    $("#pkYes", m).disabled = ids.length < 2;
  }));
  $("#pkNo", m).onclick = () => m.remove();
  $("#pkYes", m).onclick = async () => {
    $("#pkYes", m).disabled = true;
    try { await post("/api/packets", { application_id: appId, document_ids: ids, name: "Application_Packet.pdf" }); m.remove(); toast("Merged. It's in this application's documents.", "ok"); openApp(appId); }
    catch (e) { $("#pkYes", m).disabled = false; toast(e.message, "err"); }
  };
}

// ---------------- review screen (diff + approvals) ----------------
async function reviewDoc(docId) {
  closeDrawer();
  location.hash = "#review";
  const d = await api(`/api/documents/${docId}`);
  const m = d.meta || {};
  const kws = new Set((m.keywords_matched || []).map((k) => k.toLowerCase()));
  const hl = (t) => esc(t).replace(/[A-Za-z][A-Za-z+#.\-]{2,}/g, (w) => (kws.has(w.toLowerCase()) ? `<span class="kw">${w}</span>` : w));
  const props = (m.proposals || []);
  const ch = m.checks || {};
  $("#main").innerHTML = `${pageHead("Review: " + esc(d.name), d.kind === "resume" ? "Check the PDF, accept or reject each rewrite, then approve to freeze this version." : "Check every sentence before you use it.")}
    <p class="small">${ch.compiled === false ? `⚠️ Not compiled: ${esc(ch.error)} — the .tex is saved.` : `Checks: ${ch.pages} page · ${ch.fill_pct ?? "?"}% full · ${(ch.issues || []).length ? "⚠️ " + esc(ch.issues.join("; ")) : "✅ passed"}${(ch.short_last_lines || []).length ? ` · ${ch.short_last_lines.length} bullet(s) may end with a short last line` : ""}`}
    ${ch.owner_check ? `<br>check_resume.py exit ${ch.owner_check.exit}` : ""}</p>
    ${m.ai_error ? `<div class="banner">AI rewrites skipped: ${esc(m.ai_error)}</div>` : ""}
    <div class="split"><div>
      ${d.kind === "resume" ? `
      <div class="card"><b>Job keywords covered</b> <span class="small">${(m.keywords_matched || []).map((k) => `<span class="kw">${esc(k)}</span>`).join(" ")}</span>
        ${(m.keywords_missing || []).length ? `<div class="small muted">Required skills not on the page (not added, because they aren't in your bank): ${esc(m.keywords_missing.join(", "))}</div>` : ""}</div>
      <div class="card"><b>Proposed rewrites (${props.length})</b> <span class="small muted">accept or reject each; blocked ones failed the claim checker</span>
        ${props.map((p) => `<div class="cand"><div class="diff-del small">${esc(p.original)}</div><div class="diff-add small">${hl(p.proposed)}</div>
          ${p.problems.length ? `<div class="conf">Blocked: ${esc(p.problems.join("; "))}</div>` : p.status === "pending" ? `<label><input type="radio" name="p_${p.variant_id}" value="accept"> accept</label> <label><input type="radio" name="p_${p.variant_id}" value="reject" checked> reject</label>` : `<i>${esc(p.status)}</i>`}</div>`).join("") || '<p class="small muted">No AI rewrites (bank bullets used as approved).</p>'}</div>
      <div class="card"><b>Compared with your base resume</b>
        ${(m.diff?.added || []).map((t) => `<div class="diff-add small">+ ${hl(t)}</div>`).join("")}${(m.diff?.removed || []).map((t) => `<div class="diff-del small">− ${esc(t)}</div>`).join("") || ""}
        ${!(m.diff?.added || []).length && !(m.diff?.removed || []).length ? '<p class="small muted">Same bullets as the base resume (order and skills may differ).</p>' : ""}</div>`
      : `<div class="card"><b>Facts used</b><ul class="small">${(m.facts_used || []).map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
         ${(m.claim_problems || []).length ? `<div class="conf">Claim checker: ${esc(m.claim_problems.join("; "))} — edit or regenerate before using.</div>` : '<div class="small t2">Claim checker: no unsupported numbers or skills found.</div>'}</div>`}
      ${d.status === "draft" ? `<p><button class="primary" id="approveDoc">Approve${d.kind === "resume" ? " and freeze this version" : ""}</button></p>` : `<p><b>Status: ${esc(d.status)}</b></p>`}
      <p><a href="#pipeline" data-do="backToApp" data-a="${d.application_id}">Back to the application</a></p>
    </div><div>${d.is_pdf ? `<iframe class="pdf" title="${esc(d.name)}" src="/api/documents/${d.id}/file"></iframe>` : `<pre>${esc("(PDF not compiled; open the .tex)")}</pre>`}</div></div>`;
  if ($("#approveDoc")) $("#approveDoc").onclick = async () => {
    const decisions = {};
    props.filter((p) => p.status === "pending" && !p.problems.length).forEach((p) => { decisions[p.variant_id] = document.querySelector(`input[name="p_${p.variant_id}"]:checked`)?.value || "reject"; });
    $("#approveDoc").disabled = true; $("#approveDoc").textContent = "Building final version…";
    try { reviewDoc((await post(`/api/documents/${docId}/finalize`, { decisions })).document_id); }
    catch (e) { $("#approveDoc").disabled = false; $("#approveDoc").textContent = "Try again"; toast(e.message, "err"); }
  };
}
pages.review = async () => { $("#main").innerHTML = '<div class="card muted">Open a document from an application to review it.</div>'; };

// ---------------- Resume Studio (simple) ----------------
const studio = { tab: "tailor", cur: null, busy: false, pendingId: null, models: null, cmp: JSON.parse(localStorage.getItem("jr.cmp") || "null") };
async function pageStudio() {
  const tabs = [["tailor", "Tailor"], ["history", "My resumes"], ["grow", "Close the gaps"], ["facts", "Your facts"]];
  $("#main").innerHTML = `${pageHead("Resume Studio", "Paste a job description. The AI writes a one-page resume from your facts only, then you apply and record it.",
      `<a class="small muted" href="#bank">Advanced: import / bank editor</a>`)}
    <div class="tabs">${tabs.map(([k, l]) => `<button data-sx="${k}" aria-pressed="${studio.tab === k}" class="${studio.tab === k ? "on" : ""}">${l}</button>`).join("")}</div><div id="sxBody"></div>`;
  $$("[data-sx]").forEach((b) => (b.onclick = () => { studio.tab = b.dataset.sx; pageStudio(); }));
  const el = $("#sxBody");
  if (studio.tab === "tailor") return studioTailor(el);
  if (studio.tab === "history") return studioHistory(el);
  if (studio.tab === "grow") return studioGrow(el);
  return studioFacts(el);
}
const money = (v) => (v == null ? "—" : v < 0.01 ? `${(v * 100).toFixed(2)}¢` : `$${v.toFixed(v < 1 ? 3 : 2)}`);
async function studioModels(force) {
  if (!studio.models || force) studio.models = await api("/api/tailor/models");
  return studio.models;
}
function studioDraft(save) {
  if (save) {
    const was = studioDraft(), now = { jd: $("#txJd").value, company: $("#txCo").value, title: $("#txTi").value, url: $("#txUrl").value };
    if (was.job_id && was.company === now.company && was.title === now.title && was.url === now.url) now.job_id = was.job_id; // still the job it was opened for
    localStorage.setItem("jr.draft", JSON.stringify(now));
  }
  return JSON.parse(localStorage.getItem("jr.draft") || "{}");
}
BG.handlers.tailor = async (t, result) => {
  if (t.group) { if (studio.cmp && studio.cmp.group === t.group && $("#cmpView")) studioCompare($("#sxBody")); return; }
  if (t.id !== studio.pendingId || t.status !== "done") { if ($("#txState") && t.id === studio.pendingId) studioTailor($("#sxBody")); return; }
  studio.pendingId = null;
  if (!$("#txGo")) return; // the user is elsewhere; the tray has an Open button
  studio.cur = result?.tex ? result : await api(`/api/tailor/${t.doc}`);
  studioTailor($("#sxBody"));
};
async function studioTailor(el) {
  if (studio.cmp) return studioCompare(el);
  if (studio.cur) return studioResult(el, studio.cur);
  let mm;
  try { mm = await studioModels(); } catch (e) { mm = { models: [], default: "" }; }
  const d = studioDraft();
  const groups = [...new Set(mm.models.map((m) => m.provider_label))];
  const onPlan = (m) => m.provider === "chatgpt", price = (m) => (onPlan(m) ? "your plan" : `~${money(m.typical_cost)}`), pl = mm.plan || {};
  const why = (m) => (m.available ? "" : onPlan(m) ? (pl.signed_in ? " (not in your plan)" : " (sign in on your Mac)") : pl.only ? " (keys off)" : " (add key)");
  const opt = (m) => `<option value="${m.id}" ${m.id === mm.default ? "selected" : ""} ${m.available ? "" : "disabled"}>${esc(m.label)} · ${price(m)}${why(m)}</option>`;
  const running = BG.tasks.find((t) => t.id === studio.pendingId && t.status === "running");
  const canFast = mm.models.filter((m) => m.available && (mm.fast_price || {})[m.id]);
  el.innerHTML = `<div class="card"><div class="form-grid">
      <label class="field"><span>Company (optional — read from the posting)</span><input id="txCo" value="${esc(d.company || "")}"></label>
      <label class="field"><span>Job title (optional)</span><input id="txTi" value="${esc(d.title || "")}"></label>
      <label class="field" style="grid-column:1/-1"><span>Job link (optional, saved with the application)</span><input id="txUrl" placeholder="https://…" value="${esc(d.url || "")}"></label></div>
    <label class="field" style="margin-top:10px"><span>Job description</span><textarea id="txJd" style="min-height:300px" placeholder="Paste the whole posting here">${esc(d.jd || "")}</textarea></label>
    <div class="actionbar" style="flex-wrap:wrap"><label class="field" style="margin:0;min-width:300px"><span>AI model</span>
        <select id="txModel">${groups.map((g) => `<optgroup label="${esc(g)}">${mm.models.filter((m) => m.provider_label === g).map(opt).join("")}</optgroup>`).join("")}</select></label>
      <button class="primary" id="txGo" ${running ? "disabled" : ""}>${running ? "Working…" : "Tailor my resume"}</button>
      <span class="small muted" id="txState">${running ? "Writing in the background — you can leave this page. It shows in the corner when it's ready." : "Price is a typical estimate; the real cost is shown after."}</span></div>
    ${pl.only && pl.signed_in ? `<p class="small"><span class="dot ok"></span> Using ChatGPT plan · <a href="${esc(pl.usage)}" target="_blank" rel="noopener">Manage usage ↗</a></p>` : pl.only ? `<div class="banner info"><span class="grow">The AI is off here because you use only your ChatGPT plan. ${state.me?.cloud ? "Tailor resumes in Job Radar on your Mac." : "Sign in under Settings → API keys."}</span></div>` : ""}
    ${canFast.length ? `<label class="check" style="margin-top:10px"><input type="checkbox" id="txFast" ${mm.fast ? "checked" : ""}> Write faster with ${esc(canFast.map((m) => m.label).join(", "))}</label>
    <p class="tiny muted">About 15 seconds instead of 25, at ${N(mm.fast_price[canFast[0].id])} times the price. Also used when the extension makes a resume while you wait. Resumes made in advance and comparisons keep the normal price.</p>` : ""}
    <details id="txCmp" style="margin-top:10px"><summary class="small"><b>Compare models</b> — tailor this job with several models at once and see them side by side</summary>
      <div class="mpick">${mm.models.map((m) => `<label class="${m.available ? "" : "off"}"><input type="checkbox" value="${m.id}" ${m.available ? "" : "disabled"}>
        <span>${esc(m.label)} <span class="tiny muted">${price(m)}${why(m)}</span></span></label>`).join("")}</div>
      <div class="actionbar"><button id="txCmpGo">Compare selected</button><span class="small muted" id="txCmpState">Each model is a separate run and is charged separately. All of them run at the same time.</span></div></details></div>`;
  ["#txCo", "#txTi", "#txUrl", "#txJd"].forEach((s) => ($(s).oninput = () => studioDraft(true)));
  const job = () => ({ jd: $("#txJd").value, company: $("#txCo").value, title: $("#txTi").value, url: $("#txUrl").value, job_id: studioDraft().job_id || null });
  const label = (j, m) => `${(j.title || "Resume").slice(0, 40)}${j.company ? " · " + j.company.slice(0, 30) : ""} — ${m}`;
  const short = () => ($("#txJd").value.trim().length < 200 ? (toast("Paste the full job description first (at least a few paragraphs).", "err"), true) : false);
  if ($("#txFast")) $("#txFast").onchange = async (e) => {
    try { mm.fast = (await api("/api/tailor/models/fast", { method: "PUT", body: JSON.stringify({ on: e.target.checked }) })).fast; toast("Saved", "ok"); }
    catch (x) { e.target.checked = !e.target.checked; toast(x.message, "err"); }
  };
  $("#txGo").onclick = () => {
    if (short()) return;
    const sel = mm.models.find((m) => m.id === $("#txModel").value);
    const t = bgStart("tailor", label(job(), sel?.label || "AI"), "/api/tailor", { ...job(), model: $("#txModel").value });
    studio.pendingId = t.id; studioTailor(el);
  };
  $("#txCmpGo").onclick = async () => {
    if (short()) return;
    const ids = $$("#txCmp input:checked").map((x) => x.value);
    if (ids.length < 2) return toast("Tick at least two models to compare", "err");
    const est = ids.reduce((n, id) => n + (mm.models.find((m) => m.id === id)?.typical_cost || 0), 0);
    if (!(await sure(`Run ${ids.length} models on this job?`, `Each one is charged. About ${money(est)} in all.`, "Run them", "primary"))) return;
    const j = job(), group = newId();
    studio.cmp = { group, title: j.title, company: j.company, items: ids.map((id) => {
      const m = mm.models.find((x) => x.id === id);
      return { model: id, label: m.label, task: bgStart("tailor", label(j, m.label), "/api/tailor", { ...j, model: id, fast: false }, { group, quiet: true }).id };
    }) };
    localStorage.setItem("jr.cmp", JSON.stringify(studio.cmp));
    studioCompare(el);
  };
}
function studioCompare(el) {
  const c = studio.cmp;
  const tasks = c.items.map((it) => ({ ...it, t: BG.tasks.find((x) => x.id === it.task) || { status: "error", error: "Lost — run it again" } }));
  const done = tasks.filter((x) => x.t.status === "done");
  const cheapest = done.length ? Math.min(...done.map((x) => x.t.res?.cost ?? 9)) : null;
  el.innerHTML = `<div class="card" id="cmpView"><div class="page-head" style="margin:0"><div><h2 style="margin:0">Model comparison${c.title ? " — " + esc(c.title) : ""}${c.company ? " · " + esc(c.company) : ""}</h2>
      <p class="small muted">${done.length} of ${tasks.length} finished. Fewer "fixes" means the model stuck to your facts better. Each result is also saved in My resumes.</p></div>
      <div class="actionbar" style="margin:0"><button id="cmpBack">Back to the form</button></div></div></div>
    <div class="cmp">${tasks.map((x) => {
      const t = x.t, r = t.res || {};
      const secs = Math.round(((t.finished || Date.now()) - t.started) / 1000);
      if (t.status === "running") return `<div class="card"><h3>${esc(x.label)}</h3><p class="small"><span class="spin"></span> Working… ${secs}s</p></div>`;
      if (t.status === "error") return `<div class="card"><h3>${esc(x.label)}</h3><p class="small conf">✖ ${esc(t.error || "Failed")}</p></div>`;
      const pg = !r.pages ? `<span class="badge b-unclear">.tex only</span>` : r.pages === 1 ? `<span class="badge b-ok">1 page${r.fill ? " · " + r.fill + "% full" : ""}</span>` : `<span class="badge b-no">${r.pages} pages</span>`;
      return `<div class="card"><div class="page-head" style="margin:0 0 6px"><h3 style="margin:0">${esc(x.label)}</h3>${r.cost === cheapest ? '<span class="badge b-ok">cheapest</span>' : ""}</div>
        <p class="small"><b>${money(r.cost)}</b> · ${r.secs ?? secs}s · ${pg} · <span class="badge ${r.fixes ? "b-unclear" : "b-ok"}">${r.fixes} fix${r.fixes === 1 ? "" : "es"}</span> · ${r.matched} keywords matched</p>
        ${r.pdf ? `<iframe title="${esc(x.label)} PDF" loading="lazy" src="/api/documents/${r.pdf}/file#view=FitH&toolbar=0"></iframe>` : ""}
        <div class="actionbar"><button class="sm" data-copen="${t.doc}">Open</button><button class="sm" data-cdef="${x.model}">Use this model by default</button></div></div>`;
    }).join("")}</div>`;
  $("#cmpBack").onclick = () => { studio.cmp = null; localStorage.removeItem("jr.cmp"); studioTailor(el); };
  $$("[data-copen]", el).forEach((b) => (b.onclick = async () => { studio.cur = await api(`/api/tailor/${b.dataset.copen}`); studio.cmp = null; localStorage.removeItem("jr.cmp"); studioTailor(el); }));
  $$("[data-cdef]", el).forEach((b) => (b.onclick = async () => {
    await api("/api/tailor/models/default", { method: "PUT", body: JSON.stringify({ model: b.dataset.cdef }) });
    studio.models = null; toast("Default model saved", "ok");
  }));
}
function studioResult(el, r) {
  const ch = r.checks || {}, locked = r.status === "submitted";
  const badge = !ch.compiled ? `<span class="badge b-no">Not compiled</span>` : ch.pages === 1 ? `<span class="badge b-ok">1 page${ch.fill_pct ? ` · ${ch.fill_pct}% full` : ""}</span>` : `<span class="badge b-no">${ch.pages} pages</span>`;
  el.innerHTML = `<div class="card"><div class="page-head" style="margin:0"><div><h2 style="margin:0">${esc(r.title || "Resume")} — ${esc(r.company || "")}</h2>
      <p class="small muted">${badge} ${locked ? `<span class="badge b-violet">Applied · locked</span>` : ""}${r.run ? ` · written by ${esc(r.run.model_label)} · ${money(r.run.cost)} · ${r.run.seconds}s` : ""}</p></div>
      <div class="actionbar" style="margin:0"><button id="rsNew">New job</button>
      ${r.pdf_doc_id ? `<a class="btn" href="/api/documents/${r.pdf_doc_id}/file?download=1"><button>Download PDF</button></a>` : ""}
      <a href="/api/documents/${r.tex_doc_id}/file?download=1"><button>Download .tex</button></a>
      ${locked ? "" : `<button class="primary" id="rsApplied">I applied with this resume</button>`}</div></div></div>
    ${!ch.compiled ? `<div class="banner">${esc(ch.error || "The PDF couldn't be compiled here.")} You can still download the .tex and compile it in Overleaf or on your Mac.</div>` : ""}
    <div class="cols-2"><div class="card" style="padding:0;overflow:hidden">${r.pdf_doc_id ? `<iframe title="Resume PDF" src="/api/documents/${r.pdf_doc_id}/file#view=FitH" style="width:100%;height:860px;border:0"></iframe>` : `<p class="muted" style="padding:16px">No PDF yet.</p>`}</div>
      <div><div class="card"><h2>Checks</h2>
        ${(r.fixes || []).length ? `<p class="small">Fixed automatically so nothing untrue gets in:</p><ul class="small">${r.fixes.map((f) => `<li>${esc(f)}</li>`).join("")}</ul>` : `<p class="small">✔ Every bullet is backed by your facts.</p>`}
        ${(ch.issues || []).length ? `<ul class="small">${ch.issues.map((i) => `<li class="conf">${esc(i)}</li>`).join("")}</ul>` : ""}
        ${ch.bullets_added ? `<p class="small muted">${ch.bullets_added} of your own facts added, word for word, to fill the page. Check they fit this job.</p>` : ""}
        ${ch.bullets_cut ? `<p class="small muted">${ch.bullets_cut} lowest-priority bullet(s) cut to fit one page.</p>` : ""}
        ${(r.matched || []).length ? `<p class="small"><b>Matches:</b> ${r.matched.map((k) => `<span class="badge b-ok">${esc(k)}</span>`).join(" ")}</p>` : ""}
        ${(r.missing || []).length ? `<p class="small"><b>Not on your resume (you don't have facts for these):</b> ${r.missing.map((k) => `<span class="badge b-unclear">${esc(k)}</span>`).join(" ")}</p>
          <div class="actionbar" style="margin-top:4px"><button class="sm" id="rsIdeas">Get project ideas for these gaps</button><span class="tiny muted">Ideas for small projects you could build, so these become true.</span></div>` : ""}</div>
      <div class="card"><h2>LaTeX</h2><p class="small muted">${locked ? "Locked: this is exactly what you sent." : "Edit and recompile if you want to change a word. Saved as a new version."}</p>
        <textarea id="rsTex" aria-label="The resume's LaTeX" style="min-height:420px;font:11.5px var(--mono)" ${locked ? "readonly" : ""}>${esc(r.tex)}</textarea>
        ${locked ? "" : `<div class="actionbar"><button id="rsCompile">Recompile</button><span id="rsOut" class="small"></span></div>`}</div></div></div>`;
  $("#rsNew").onclick = () => { studio.cur = null; localStorage.removeItem("jr.draft"); pageStudio(); };
  if ($("#rsIdeas")) $("#rsIdeas").onclick = () => { coachIdeas(r.missing.slice(0, 12)); studio.tab = "grow"; pageStudio(); };
  if ($("#rsCompile")) $("#rsCompile").onclick = async () => {
    $("#rsOut").textContent = "Compiling…";
    try { studio.cur = await post(`/api/tailor/${r.tex_doc_id}/compile`, { tex: $("#rsTex").value }); studioResult(el, studio.cur); }
    catch (e) { $("#rsOut").textContent = e.message; }
  };
  if ($("#rsApplied")) $("#rsApplied").onclick = () => {
    const m = modal(`<h2>Record this application</h2><p class="small muted">Saves the job as Applied in your Pipeline and locks this resume to it (it can't be edited afterwards). Nothing is sent anywhere.</p>
      <div class="form-grid"><label class="field"><span>Company</span><input id="apCo" value="${esc(r.company)}"></label><label class="field"><span>Job title</span><input id="apTi" value="${esc(r.title)}"></label>
      <label class="field" style="grid-column:1/-1"><span>Job link</span><input id="apUrl" value="${esc(r.url || "")}"></label></div>
      <div class="actionbar" style="justify-content:flex-end"><button id="apNo">Cancel</button><button class="primary" id="apYes">Save as applied</button></div>`);
    $("#apNo", m).onclick = () => m.remove();
    $("#apYes", m).onclick = async () => {
      try { await post(`/api/tailor/${r.tex_doc_id}/applied`, { company: $("#apCo", m).value, title: $("#apTi", m).value, url: $("#apUrl", m).value });
        m.remove(); toast("Saved: applied with this resume", "ok"); studio.cur = await api(`/api/tailor/${r.tex_doc_id}`); studioResult(el, studio.cur); }
      catch (e) { toast(e.message, "err"); }
    };
  };
}
async function studioHistory(el) {
  const rows = await api("/api/tailor");
  if (!rows.length) { el.innerHTML = empty("No tailored resumes yet", "Tailor one from a job description and it shows up here."); return; }
  el.innerHTML = `<div class="card" style="padding:0"><table><tr><th>Job</th><th>Created</th><th>Model</th><th>PDF</th><th>Status</th><th><span class="sr-only">Actions</span></th></tr>
    ${rows.map((r) => `<tr><td><b>${esc(r.title)}</b><div class="small muted">${esc(r.company)}</div></td><td class="small">${fmtDate(r.created)}</td><td class="small">${esc(r.model || "Claude Opus 5.5")}${r.cost != null ? `<div class="tiny muted">${money(r.cost)}</div>` : ""}</td>
      <td>${r.compiled ? (r.pages === 1 ? '<span class="badge b-ok">1 page</span>' : `<span class="badge b-no">${r.pages} pages</span>`) : '<span class="badge b-unclear">.tex only</span>'}</td>
      <td>${r.applied_at ? `<span class="badge b-violet">${esc(r.stage || "Applied")}</span> <span class="small muted">${fmtDate(r.applied_at)}</span>` : '<span class="small muted">not applied</span>'}</td>
      <td class="nowrap"><button class="sm" data-open="${r.tex_doc_id}">Open</button>${r.status === "submitted" ? "" : ` <button class="sm" data-del="${r.tex_doc_id}">Delete</button>`}</td></tr>`).join("")}</table></div>`;
  $$("[data-open]", el).forEach((b) => (b.onclick = async () => { studio.cur = await api(`/api/tailor/${b.dataset.open}`); studio.tab = "tailor"; pageStudio(); }));
  $$("[data-del]", el).forEach((b) => (b.onclick = async () => { if (!(await sure("Delete this draft resume?", "It can't be undone.", "Delete"))) return; await api(`/api/tailor/${b.dataset.del}`, { method: "DELETE" }); studioHistory(el); }));
}
async function studioFacts(el) {
  const f = await api("/api/facts");
  const on = f.entries.reduce((n, e) => n + e.facts.filter((x) => x.on).length, 0);
  const c = f.contact, box = (id, label, v, ph = "", type = "text") => `<label class="field"><span>${label}</span><input id="${id}" type="${type}" value="${esc(v)}" placeholder="${ph}"></label>`;
  const school = (e = {}) => `<div class="form-grid school" style="margin:8px 0 14px">${[["school", "School"], ["degree", "Degree or program"], ["dates", "Dates", "Sep 2024 – Apr 2028"], ["location", "City", "Toronto, ON"]].map(([k, l, ph = ""]) => `<label class="field"><span>${l}</span><input data-k="${k}" value="${esc(e[k] || "")}" placeholder="${ph}"></label>`).join("")}
      <label class="field" style="grid-column:1/-1"><span>Courses worth naming (optional, separated by commas)</span><input data-k="coursework" value="${esc(e.coursework || "")}"></label></div>`;
  el.innerHTML = `<details class="card" id="details" ${c.name ? "" : "open"}><summary><b>Your details</b> <span class="small muted">${c.name ? esc([c.name, f.education[0]?.school].filter(Boolean).join(", ")) : "Start here: name, school and skills. Every resume needs them."}</span></summary>
      <div class="form-grid" style="margin-top:12px">${box("dtName", "Full name", c.name)}${box("dtEmail", "Email", c.email, "you@example.com", "email")}${box("dtPhone", "Phone (optional)", c.phone, "", "tel")}${box("dtLocation", "City", c.location, "Toronto, ON")}
        ${box("dtLinkedin", "LinkedIn (optional)", c.linkedin, "linkedin.com/in/your-name")}${box("dtGithub", "GitHub (optional)", c.github, "github.com/your-name")}${box("dtWebsite", 'Your website (optional, shown as "Portfolio")', c.website, "yourname.com")}</div>
      <h2 class="h3">Education</h2><div id="dtSchools">${(f.education.length ? f.education : [{}]).map(school).join("")}</div><button type="button" class="sm" id="dtSchool">Add another school</button>
      <h2 class="h3">Skills</h2><label class="field"><span>Tools, languages and methods you have really used, separated by commas. Jobs are matched to these.</span><textarea id="dtSkills" rows="3" placeholder="Python, SQL, React, Excel">${esc(f.skill_list.join(", "))}</textarea></label>
      <div class="actionbar"><button class="primary" id="dtGo">Save my details</button></div></details>
    <div class="card"><h2>What you've done</h2><p class="small">These are the only things the AI may say about you. <b>${on}</b> facts are ticked. Unticked facts are never used. A fact
      from an old resume starts unticked when your resumes disagree about it. Tick anything that's true.</p>
      <details class="small" ${f.entries.length ? "" : "open"}><summary>Add an experience or project</summary><div class="form-grid" style="margin-top:8px">
        <label class="field"><span>Type</span><select id="neSec"><option value="project">Project</option><option value="experience">Experience</option></select></label>
        <label class="field"><span>Title</span><input id="neTi"></label><label class="field"><span>Organization</span><input id="neOrg"></label>
        <label class="field"><span>Dates</span><input id="neDa" placeholder="Jan 2026 – Present"></label><label class="field"><span>Role / tech line</span><input id="neSub"></label></div>
        <button id="neGo">Add</button></details></div>
    ${f.entries.map((e) => `<div class="card"><div class="page-head" style="margin:0 0 6px"><div><h2 style="margin:0">${esc(e.title)}</h2>
        <p class="small muted">${esc(e.section === "experience" ? "Experience" : "Project")} · ${esc(e.org)} · ${esc(e.dates)} · ${e.facts.filter((x) => x.on).length}/${e.facts.length} ticked</p>${e.note ? `<p class="small conf">${esc(e.note)}</p>` : ""}</div></div>
      ${e.facts.map((x) => `<div class="fact ${x.on ? "" : "off"}"><input type="checkbox" aria-label="Use this fact" data-tog="${e.id}|${x.id}" ${x.on ? "checked" : ""}>
        <div style="flex:1"><div contenteditable="true" role="textbox" aria-multiline="true" aria-label="Fact, edit it here" class="ftxt" data-ed="${e.id}|${x.id}">${esc(x.text)}</div>
        <div class="small muted">${esc(x.source)}${x.note ? ` · <span class="conf">${esc(x.note)}</span>` : ""}</div></div>
        <button class="sm" data-rm="${e.id}|${x.id}" title="Delete" aria-label="Delete this fact">✕</button></div>`).join("")}
      <div class="actionbar"><input id="nf-${e.id}" aria-label="Add a fact about ${esc(e.title)}" placeholder="Add a true fact about this…" style="flex:1"><button class="sm" data-add="${e.id}">Add</button></div>
      <div class="actionbar" style="margin-top:2px"><button class="sm" data-cw="${e.id}">✍ Write facts with AI</button>
        <button class="sm" data-cr="${e.id}" ${e.facts.some((x) => x.on) ? "" : "disabled"}>✨ Suggest stronger wording</button></div>
      <div class="coach" data-co="${e.id}"></div></div>`).join("")}`;
  const ids = (s) => s.split("|");
  $$("[data-tog]", el).forEach((c) => (c.onchange = async () => { const [a, b] = ids(c.dataset.tog); try { await patch(`/api/facts/${a}/${b}`, { on: c.checked }); } catch (e) { c.checked = !c.checked; return toast(`That didn't save. ${e.message}`, "err"); } c.closest(".fact").classList.toggle("off", !c.checked); }));
  $$("[data-ed]", el).forEach((d) => { const orig = d.textContent; d.onblur = async () => { if (d.textContent.trim() === orig.trim()) return; const [a, b] = ids(d.dataset.ed); await patch(`/api/facts/${a}/${b}`, { text: d.textContent }); toast("Fact saved", "ok"); }; });
  $$("[data-rm]", el).forEach((b) => (b.onclick = async () => { if (!(await sure("Delete this fact?", "To stop using it but keep it, untick it instead.", "Delete"))) return; const [a, c] = ids(b.dataset.rm); await api(`/api/facts/${a}/${c}`, { method: "DELETE" }); studioFacts(el); }));
  $$("[data-add]", el).forEach((b) => (b.onclick = async () => { const t = $(`#nf-${b.dataset.add}`).value; try { await post(`/api/facts/${b.dataset.add}`, { text: t }); studioFacts(el); } catch (e) { toast(e.message, "err"); } }));
  $("#dtSchool").onclick = () => { $("#dtSchools").insertAdjacentHTML("beforeend", school()); $("#dtSchools").lastElementChild.querySelector("input").focus(); };
  $("#dtGo").onclick = async () => {
    const v = (id) => $(id).value.trim(), skills = v("#dtSkills").split(/[,\n]/).map((x) => x.trim()).filter(Boolean);
    const body = { name: v("#dtName"), email: v("#dtEmail"), phone: v("#dtPhone"), location: v("#dtLocation"), linkedin: v("#dtLinkedin"), github: v("#dtGithub"), website: v("#dtWebsite"), skills,
      education: $$("#dtSchools .school").map((d) => Object.fromEntries($$("[data-k]", d).map((i) => [i.dataset.k, i.value.trim()]))) };
    try { await api("/api/details", { method: "PUT", body: JSON.stringify(body) }); } catch (e) { return toast(e.message, "err"); }
    if (skills.join() !== f.skill_list.join()) api("/api/rescore", { method: "POST" }).catch(() => {});
    toast("Saved. New resumes will use it.", "ok"); studioFacts(el);
  };
  $("#neGo").onclick = async () => { try { const r = await post("/api/facts", { section: $("#neSec").value, title: $("#neTi").value, org: $("#neOrg").value, dates: $("#neDa").value, subtitle: $("#neSub").value });
    if (studio.writeFor === "new") studio.writeFor = r.id; studioFacts(el); } catch (e) { toast(e.message, "err"); } };
  if (studio.writeFor === "new") { $("#neTi").closest("details").open = true; $("#neTi").value = studio.newTitle || ""; $("#neTi").focus(); }
  $$("[data-cw]", el).forEach((b) => (b.onclick = () => { studio.writeFor = studio.writeFor === b.dataset.cw ? null : b.dataset.cw; coachRender(b.dataset.cw); }));
  $$("[data-cr]", el).forEach((b) => (b.onclick = () => coachRewrite(b.dataset.cr)));
  f.entries.forEach((e) => coachRender(e.id));
  if (studio.writeFor && studio.writeFor !== "new") $(`[data-co="${studio.writeFor}"]`)?.scrollIntoView({ block: "center" });
}

// ---------------- Close the gaps: gap report, project ideas, fact writer, stronger wording ----------------
studio.coach = JSON.parse(localStorage.getItem("jr.coach") || "{}");  // {entry_id: {write?: result, rewrite?: result}}
const coachSave = () => localStorage.setItem("jr.coach", JSON.stringify(studio.coach));
const coachModel = () => localStorage.getItem("jr.coachModel") || "";
const coachBusy = (kind, eid) => BG.tasks.find((t) => t.kind === kind && t.status === "running" && (!eid || t.entry === eid));
async function coachModelPicker() {
  let mm; try { mm = await studioModels(); } catch (e) { return ""; }
  const cur = coachModel() || mm.default;
  return `<label class="field" style="margin:0;min-width:280px"><span>AI model for suggestions</span><select id="coModel">${mm.models.map((m) =>
    `<option value="${m.id}" ${m.id === cur ? "selected" : ""} ${m.available ? "" : "disabled"}>${esc(m.label)}${m.provider === "chatgpt" ? " · ChatGPT plan" : ""}${m.available ? "" : " (not available)"}</option>`).join("")}</select></label>`;
}
function coachPickerWire() { if ($("#coModel")) $("#coModel").onchange = (e) => localStorage.setItem("jr.coachModel", e.target.value); }
function coachIdeas(terms) {
  if (coachBusy("ideas")) return toast("Project ideas are already being written");
  bgStart("ideas", "Project ideas for your gaps", "/api/coach/ideas", { terms, model: coachModel() });
}
async function studioGrow(el) {
  el.innerHTML = '<div class="card muted small"><span class="spin"></span> Finding gaps…</div>';
  const [g, saved, picker] = await Promise.all([api("/api/coach/gaps"), api("/api/coach/ideas"), coachModelPicker()]);
  const busy = coachBusy("ideas");
  el.innerHTML = `<div class="card"><h2 style="margin-top:0">What jobs ask for that your facts don't cover yet</h2>
      <p class="small muted">Built from the "not on your resume" lists of your tailored resumes, counted across your ${g.open_jobs} open jobs (many postings only show a short summary, so job counts run low). Free — no AI.
        Close a gap by building something real, then add it in Your facts. The AI never adds these to a resume by itself.</p>
      ${g.gaps.length ? `<table><tr><th><span class="sr-only">Actions</span></th><th>Skill or requirement</th><th>Open jobs asking</th><th>Missing from your resumes</th></tr>
        ${g.gaps.map((x, i) => `<tr><td><input type="checkbox" class="gpick" value="${esc(x.term)}" ${i < 6 ? "checked" : ""} aria-label="Pick ${esc(x.term)}"></td>
          <td><b>${esc(x.term)}</b>${x.job_examples.length ? `<div class="tiny muted">e.g. ${esc(x.job_examples.join(" · "))}</div>` : ""}</td>
          <td>${x.jobs}</td><td>${x.resumes}${x.examples.length ? `<div class="tiny muted">${esc(x.examples.join(" · "))}</div>` : ""}</td></tr>`).join("")}</table>`
      : `<p class="small">No gaps yet. Tailor a few resumes first: each one notes what the job wanted that your facts couldn't back up.</p>`}
      <div class="actionbar" style="flex-wrap:wrap">${picker}<button class="primary" id="grGo" ${busy || !g.gaps.length ? "disabled" : ""}>${busy ? "Writing ideas…" : "Get project ideas for the ticked gaps"}</button>
        <span class="small muted">${busy ? "Working in the background — you can leave this page." : "One AI call, usually a few cents."}</span></div></div>
    ${saved.map((s, n) => n === 0 ? coachIdeasCard(s) : `<details class="card"><summary class="small"><b>Earlier ideas</b> · ${fmtDate(s.created_at)} · ${esc((s.gaps || []).slice(0, 5).join(", "))}</summary>${coachIdeasCard(s, true)}</details>`).join("")}`;
  coachPickerWire();
  if ($("#grGo")) $("#grGo").onclick = () => {
    const terms = $$(".gpick:checked", el).map((x) => x.value);
    if (!terms.length) return toast("Tick at least one gap", "err");
    coachIdeas(terms); studioGrow(el);
  };
  $$("[data-build]", el).forEach((b) => (b.onclick = () => {
    const [eid, title] = [b.dataset.build, b.dataset.title];
    studio.writeFor = eid || "new"; studio.newTitle = title; studio.tab = "facts"; pageStudio();
  }));
}
function coachIdeasCard(s, inner) {
  const ideas = s.ideas || [];
  return `<div class="${inner ? "" : "card"}">${inner ? "" : `<h2 style="margin-top:0">Project ideas</h2>`}
    <p class="small muted">For: ${esc((s.gaps || []).join(", "))} · ${fmtDate(s.created_at)}${s.run ? ` · ${esc(s.run.model_label)} · ${money(s.run.cost)}` : ""}</p>
    <div class="ideas">${ideas.map((i) => `<div class="idea"><h3>${esc(i.title)}</h3>
      <p class="small">${i.gaps_covered.map((x) => `<span class="badge b-acc">${esc(x)}</span>`).join(" ")} <span class="muted">· ${esc(i.effort)}${i.builds_on_title ? ` · extends <b>${esc(i.builds_on_title)}</b>` : " · new project"}</span></p>
      <p class="small">${esc(i.why)}</p>
      <ol class="small">${i.steps.map((x) => `<li>${esc(x)}</li>`).join("")}</ol>
      <p class="small"><b>What you could honestly write once it's done</b> <span class="muted">(fill the [brackets] with what you measure)</span></p>
      <ul class="small">${i.proof.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
      <button class="sm" data-build="${esc(i.builds_on)}" data-title="${esc(i.title)}">I built this — turn it into facts</button></div>`).join("") || '<p class="small muted">No ideas came back. Try again.</p>'}</div></div>`;
}
function coachWrite(eid) {
  const d = $(`[data-cwd="${eid}"]`).value.trim();
  if (d.length < 20) return toast("Describe what you did in a sentence or two first", "err");
  studio.coach[eid] = { ...(studio.coach[eid] || {}), draft: d, write: null }; coachSave();
  bgStart("facts_write", "Writing facts from your description", "/api/coach/write-facts", { entry_id: eid, description: d, model: coachModel() }, { entry: eid, quiet: true });
  coachRender(eid);
}
async function coachRewrite(eid) {
  if (coachBusy("facts_rewrite", eid)) return;
  const jd = (studioDraft().jd || "").trim();
  const how = jd.length > 200 ? await choose("What should the wording suit?", "The Tailor tab has a job description in it.", [["any", "Any job"], ["jd", "That job", "primary"]]) : "any";
  if (!how) return;
  const useJd = how === "jd";
  studio.coach[eid] = { ...(studio.coach[eid] || {}), rewrite: null }; coachSave();
  bgStart("facts_rewrite", "Suggesting stronger wording", "/api/coach/rewrite", { entry_id: eid, jd: useJd ? jd : "", model: coachModel() }, { entry: eid, quiet: true });
  coachRender(eid);
}
function coachRender(eid) {
  const box = $(`[data-co="${eid}"]`); if (!box) return;
  const c = studio.coach[eid] || {}, wb = coachBusy("facts_write", eid), rb = coachBusy("facts_rewrite", eid);
  const probs = (p) => (p.length ? `<div class="conf tiny">⚠ ${esc(p.join("; "))}. Edit it so it's true, or skip it.</div>` : "");
  let h = "";
  if (studio.writeFor === eid || wb || c.write) {
    h += `<div class="cbox"><b class="small">Describe what you did, in your own words</b>
      <p class="tiny muted">Rough notes are fine: what you built, the tools, who used it, any numbers you know. The AI only rewrites what you say — it won't add numbers or tools.</p>
      <textarea data-cwd="${eid}" aria-label="What you did, in your own words" style="min-height:90px" placeholder="e.g. Added a GitHub Actions pipeline to my job app that runs 72 tests and deploys to Vercel on every push. Deploys used to take me about 10 minutes by hand, now 2.">${esc(c.draft || "")}</textarea>
      <div class="actionbar"><button class="sm primary" data-cwgo="${eid}" ${wb ? "disabled" : ""}>${wb ? "Writing…" : "Write facts"}</button>${wb ? '<span class="spin"></span>' : ""}</div>`;
    if (c.write) {
      h += (c.write.facts || []).map((x, i) => `<div class="sugg"><textarea aria-label="Suggested fact ${i + 1} (edit before adding)" data-wt="${eid}|${i}" data-orig="${esc(x.text)}" data-bad="${x.problems.length ? 1 : 0}">${esc(x.text)}</textarea>${probs(x.problems)}
        <div class="actionbar" style="margin:4px 0 0"><button class="sm" data-wadd="${eid}|${i}">Add to my facts</button><button class="sm ghost" data-wskip="${eid}|${i}">Skip</button></div></div>`).join("")
        || '<p class="small muted">No facts came back. Add more detail and try again.</p>';
      if ((c.write.questions || []).length) h += `<div class="small"><b>Make them stronger:</b> add answers to your description above and write again.<ul>${c.write.questions.map((q) => `<li>${esc(q)}</li>`).join("")}</ul></div>`;
      if (c.write.run) h += `<p class="tiny muted">${esc(c.write.run.model_label)} · ${money(c.write.run.cost)}</p>`;
    }
    h += "</div>";
  }
  if (rb) h += `<div class="cbox small"><span class="spin"></span> Looking for stronger wording…</div>`;
  else if (c.rewrite) {
    const rw = c.rewrite.rewrites || [];
    h += `<div class="cbox"><div class="page-head" style="margin:0"><b class="small">Stronger wording (${rw.length})</b><button class="sm ghost" data-rclose="${eid}">Close</button></div>
      ${rw.map((x, i) => `<div class="sugg"><div class="diff-del small">${esc(x.original)}</div><textarea aria-label="Suggested rewrite ${i + 1} (edit before using)" data-rt="${eid}|${i}" data-orig="${esc(x.text)}" data-bad="${x.problems.length ? 1 : 0}">${esc(x.text)}</textarea>
        <div class="tiny muted">${esc(x.why)}</div>${probs(x.problems)}
        <div class="actionbar" style="margin:4px 0 0"><button class="sm" data-ruse="${eid}|${i}">Use this</button><button class="sm ghost" data-rskip="${eid}|${i}">Keep mine</button></div></div>`).join("")
        || '<p class="small muted">Your facts here are already strong — nothing to improve.</p>'}
      ${c.rewrite.run ? `<p class="tiny muted">${esc(c.rewrite.run.model_label)} · ${money(c.rewrite.run.cost)}</p>` : ""}</div>`;
  }
  box.innerHTML = h;
  const ids = (s) => { const [a, b] = s.split("|"); return [a, +b]; };
  const okText = (ta) => (ta.dataset.bad === "1" && ta.value.trim() === ta.dataset.orig.trim() ? (toast("Edit this one first so it only says what's true", "err"), null) : ta.value.trim());
  $$("[data-cwgo]", box).forEach((b) => (b.onclick = () => coachWrite(eid)));
  $$("[data-cwd]", box).forEach((ta) => (ta.oninput = () => { studio.coach[eid] = { ...(studio.coach[eid] || {}), draft: ta.value }; coachSave(); }));
  const drop = (kind, i) => { c[kind][kind === "write" ? "facts" : "rewrites"].splice(i, 1); coachSave(); coachRender(eid); };
  $$("[data-wskip]", box).forEach((b) => (b.onclick = () => drop("write", ids(b.dataset.wskip)[1])));
  $$("[data-rskip]", box).forEach((b) => (b.onclick = () => drop("rewrite", ids(b.dataset.rskip)[1])));
  $$("[data-wadd]", box).forEach((b) => (b.onclick = async () => {
    const i = ids(b.dataset.wadd)[1], text = okText($(`[data-wt="${eid}|${i}"]`, box)); if (!text) return;
    try { await post(`/api/facts/${eid}`, { text, source: "ai" }); toast("Added to your facts", "ok"); drop("write", i); studioFacts($("#sxBody")); } catch (e) { toast(e.message, "err"); }
  }));
  $$("[data-ruse]", box).forEach((b) => (b.onclick = async () => {
    const i = ids(b.dataset.ruse)[1], text = okText($(`[data-rt="${eid}|${i}"]`, box)); if (!text) return;
    try { await patch(`/api/facts/${eid}/${c.rewrite.rewrites[i].fact_id}`, { text, source: "ai" }); toast("Fact updated", "ok"); drop("rewrite", i); studioFacts($("#sxBody")); } catch (e) { toast(e.message, "err"); }
  }));
  $$("[data-rclose]", box).forEach((b) => (b.onclick = () => { delete c.rewrite; coachSave(); coachRender(eid); }));
}
BG.handlers.ideas = (t) => { if (studio.tab === "grow" && $("#grGo")) { t.seen = true; bgSave(); bgRender(); studioGrow($("#sxBody")); } };
for (const kind of ["facts_write", "facts_rewrite"]) {
  BG.handlers[kind] = (t, result) => {
    if (t.status === "done" && result) {
      studio.coach[t.entry] = { ...(studio.coach[t.entry] || {}), [kind === "facts_write" ? "write" : "rewrite"]: result }; coachSave();
      if (!$(`[data-co="${t.entry}"]`)) toast(kind === "facts_write" ? "New facts are ready in Your facts" : "Wording suggestions are ready in Your facts", "ok");
    }
    coachRender(t.entry);
  };
}

// ---------------- Bank editor (advanced) ----------------
async function pageBank() {
  const b = await api("/api/bank");
  const cands = await api("/api/bank/candidates");
  const bank = b.bank;
  $("#main").innerHTML = `${pageHead("Bank editor (advanced)", "Import old resumes and edit the raw bank. For everyday use, go to Resume Studio.", `<a class=\"small\" href=\"#studio\">← Resume Studio</a>`)}
    ${!b.pdflatex ? `<div class="banner">No LaTeX compiler found, so resumes are saved as .tex only. Install BasicTeX or MacTeX (or run scripts/fetch_tectonic.sh).</div>` : ""}
    <div class="grid"><div class="card stat"><div class="muted small">Approved bullets in bank</div><div class="n">${b.approved_variants}</div></div>
      <div class="card stat"><div class="muted small">Waiting for review</div><div class="n">${b.candidate_counts.pending || 0}</div></div>
      <div class="card stat"><div class="muted small">Experiences / projects</div><div class="n">${bank.entries.length}</div></div></div>
    <div class="card"><h2>1 · Set up / import</h2>
      <p class="small">Start from your best finished .tex resume (it also becomes the LaTeX template). Then add older resumes (PDF or .tex) as candidates to review.</p>
      <div class="filters"><label class="field"><span>Finished .tex resume</span><input type="file" id="bsFile" accept=".tex"></label><button class="primary" id="bsGo" style="align-self:flex-end">Set up bank</button></div>
      <div class="filters"><label class="field"><span>Older resumes (choose several)</span><input type="file" id="imFiles" accept=".pdf,.tex" multiple></label><button id="imGo" style="align-self:flex-end">Import as candidates</button><span id="imOut" class="small" style="align-self:flex-end"></span></div>
      ${state.status?.mode === "cloud" ? "" : `<details class="small"><summary>Or use a path on this Mac (e.g. a whole folder)</summary><div class="filters" style="margin-top:8px"><input id="imPath" aria-label="Folder on this Mac" style="width:420px" placeholder="/Users/you/Documents/old-resumes"><button id="imPathGo">Import folder</button></div></details>`}</div>
    <div class="card"><h2>2 · Review candidates (${cands.groups.length} groups)</h2>
      <p class="small muted">Near-duplicates are grouped: approving one rejects its siblings. <span class="t2">Trust 2</span> = finished .tex, <span class="t3">trust 3</span> = older resumes (unverified). Only approved text is ever used.</p>
      ${[...new Set(cands.groups.flatMap((g) => g.items.filter((i) => i.trust <= 2).map((i) => i.source)))].map((src) => `<button data-do="approveSource" data-a="${esc(src)}">Approve all conflict-free bullets from ${esc(src)}</button>`).join(" ")}
      <div id="candList">${cands.groups.slice(0, 60).map((g) => `<div class="group"><div class="small"><b>${esc(g.entry_title)}</b></div>
        ${g.items.map((i) => `<div class="cand"><textarea id="ct${i.id}" aria-label="Bullet to review">${esc(i.text)}</textarea>
          <div class="small"><span class="${i.trust <= 2 ? "t2" : "t3"}">trust ${i.trust}</span> · ${esc(i.source)} · ${esc((i.tags || []).join(", "))}</div>
          ${(i.conflicts || []).map((c) => `<div class="conf">⚠️ ${esc(c)}</div>`).join("")}
          <select id="ce${i.id}" aria-label="Experience or project it belongs to"><option value="" ${g.entry_id ? "" : "selected"}>— choose experience/project —</option>${cands.entries.map((e) => `<option value="${e.id}" ${e.id === g.entry_id ? "selected" : ""}>${esc(e.title)}</option>`).join("")}</select>
          <button class="primary" data-do="candAct" data-a="${i.id}" data-b="approve">Approve</button> <button data-do="candAct" data-a="${i.id}" data-b="reject">Reject</button></div>`).join("")}</div>`).join("") || '<p class="small muted">Nothing to review.</p>'}</div></div>
    <div class="card"><h2>3 · Bank (edit directly)</h2>
      <p class="small muted">Edit facts, claims to avoid, skill lines and bullet variants. ${state.status?.mode === "local" ? "Saved to content_bank/bank.yaml (local, not in git)." : "Saved in your database."}</p>
      <textarea id="bankYaml" aria-label="Your facts, as text" style="min-height:360px;font:12px ui-monospace,monospace"></textarea><p><button class="primary" id="bankSave">Save bank</button> <span id="bankOut" class="small"></span></p></div>
    <div class="card"><h2>4 · Writing-model bake-off</h2><div id="bake"></div></div>`;
  const upload = async (files, mode) => { const fd = new FormData(); [...files].forEach((f) => fd.append("files", f)); fd.append("mode", mode);
    const r = await fetch("/api/bank/upload", { method: "POST", body: fd, headers: { "X-JR": "1" } }); const j = await r.json(); if (!r.ok) throw new Error(j.detail || "Upload failed"); return j; };
  $("#bsGo").onclick = async () => { if (!$("#bsFile").files.length) return toast("Choose your .tex file first", "err");
    try { const r = await upload($("#bsFile").files, "setup"); toast(`Bank set up: ${r.entries} entries, ${r.candidates} bullets to review`, "ok"); pageBank(); } catch (e) { toast(e.message, "err"); } };
  if ($("#imPathGo")) $("#imPathGo").onclick = async () => { $("#imOut").textContent = "Importing…"; try { const r = await post("/api/bank/import", { path: $("#imPath").value.trim() }); $("#imOut").textContent = `${r.candidates} new candidates from ${r.files.length} files`; pageBank(); } catch (e) { $("#imOut").textContent = e.message; } };
  $("#imGo").onclick = async () => { if (!$("#imFiles").files.length) return toast("Choose one or more files", "err"); $("#imOut").textContent = "Importing…";
    try { const r = await upload($("#imFiles").files, "import"); toast(`${r.candidates} new candidates from ${r.files.length} files`, "ok"); pageBank(); } catch (e) { $("#imOut").textContent = e.message; } };
  $("#bankYaml").value = (await api("/api/bank/yaml")).yaml;
  $("#bankSave").onclick = async () => { try { await api("/api/bank/yaml", { method: "PUT", body: JSON.stringify({ yaml: $("#bankYaml").value }) }); $("#bankOut").textContent = "Saved"; } catch (e) { $("#bankOut").textContent = e.message; } };
  bakeoffPanel($("#bake"));
}
async function candAct(id, a) {
  try { await post(`/api/bank/candidates/${id}/${a}`, a === "approve" ? { text: $(`#ct${id}`).value, entry_id: $(`#ce${id}`).value } : {}); pageBank(); } catch (e) { alert(e.message); }
}
async function approveSource(src) { const r = await post("/api/bank/approve-source", { path: src }); alert(`${r.approved} approved`); pageBank(); }
async function bakeoffPanel(el) {
  const s = await api("/api/bakeoff");
  const st = (await api("/api/settings")).settings.writing;
  el.innerHTML = `<p class="small">Current writing model: <b>${esc(st.provider)} / ${esc(st.model)}</b>. The bake-off runs rewrite proposals for up to 10 jobs in your pipeline on each model whose key is set (about $3–5), then you vote blind.</p>
    <button id="bkRun">Run bake-off on my pipeline jobs</button>
    ${s.table ? `<table style="margin-top:8px"><tr><th>Model</th><th>Score</th><th>Claim-fail rate</th><th>Keyword hits</th><th>Your votes</th><th>Errors</th><th><span class="sr-only">Actions</span></th></tr>
      ${s.table.map((t) => `<tr><td>${esc(t.model)}</td><td>${t.score}</td><td>${t.claim_fail_rate}</td><td>${t.keyword_hits}</td><td>${t.votes}</td><td>${t.errors}</td>
        <td><button data-do="chooseModel" data-a="${esc(t.model)}">Use this</button></td></tr>`).join("")}</table>
      ${s.results.map((r) => `<div class="card small"><b>${esc(r.title)} — ${esc(r.company)}</b> ${r.vote ? `(you picked ${r.vote})` : ""}
        ${r.outputs.map((o) => `<div class="cand"><b>${o.blind}</b> ${o.error ? `<span class="conf">${esc(o.error)}</span>` : (o.proposals || []).map((p) => `<div>${esc(p.proposed)}${p.problems.length ? ' <span class="conf">(blocked)</span>' : ""}</div>`).join("")}
          <button data-do="vote" data-a="${s.id}" data-b="${r.job_id}" data-c="${esc(o.blind)}">Best</button></div>`).join("")}</div>`).join("")}` : ""}`;
  $("#bkRun").onclick = async () => { if (!(await sure("Compare writing models on your jobs?", "This costs about $3 to $5 and takes a few minutes.", "Run it", "primary"))) return; $("#bkRun").disabled = true; $("#bkRun").textContent = "Running… (a few minutes)"; try { await post("/api/bakeoff/run", {}); } catch (e) { alert(e.message); } bakeoffPanel(el); };
}
async function chooseModel(model) {
  const s = (await api("/api/settings")).settings.writing;
  const c = s.candidates.find((x) => x.model === model);
  await post("/api/bakeoff/choose", { provider: c.provider, model: c.model }); bakeoffPanel($("#bake"));
}

// ---------------- Prep ----------------
async function pagePrep() {
  const apps = (await api("/api/applications")).applications;
  const jobId = state.prepJob || apps[0]?.job.id;
  const outs = await api("/api/assist" + (jobId ? `?job_id=${jobId}` : ""));
  const star = await api("/api/assist?kind=star_bank");
  $("#main").innerHTML = `${pageHead("Interview prep", "Notes made only from the posting and your own facts.")}
    <div class="filters"><select id="pjJob" aria-label="Application to prepare for">${apps.map((a) => `<option value="${a.job.id}" ${a.job.id === jobId ? "selected" : ""}>${esc(a.job.title)} — ${esc(a.job.company)}</option>`).join("")}</select>
      <input id="pjNotes" aria-label="Notes about the interview or test" placeholder="What you know, e.g. HackerRank, 90 min, SQL" style="width:320px"></div>
    <div class="filters">${[["technical_prep", "Technical prep"], ["behavioral_prep", "Behavioral prep (STAR)"], ["assessment_helper", "Assessment practice plan"], ["networking", "Networking drafts"]].map(([k, l]) => `<button data-k="${k}">${l}</button>`).join("")}
      <button data-k="star_bank">Rebuild STAR story bank</button> <span id="pjOut" class="small"></span></div>
    <p class="small muted">Each button asks the AI, which costs a few cents. Every line says whether it's ✔ verified (from the posting or your facts) or a 💡 recommendation. Messages are drafts: you send them yourself.</p>
    <div id="pjList">${outs.concat(star.slice(0, 1)).map(prepCard).join("") || empty("No prep notes yet", apps.length ? "Choose a kind of prep above." : "Save a job to your pipeline first, then prepare for it here.")}</div>`;
  $("#pjJob").onchange = (e) => { state.prepJob = +e.target.value; pagePrep(); };
  $("#main").querySelectorAll("[data-k]").forEach((b) => (b.onclick = async () => {
    $("#pjOut").textContent = "Working… (up to a minute)";
    try { await post(`/api/assist/${b.dataset.k}`, { job_id: +$("#pjJob").value || null, notes: $("#pjNotes").value }); state.prepJob = +$("#pjJob").value; pagePrep(); }
    catch (e) { $("#pjOut").textContent = e.message; }
  }));
}
function prepCard(o) {
  const c = o.content || {};
  return `<div class="card prep"><b>${esc(c.title || o.kind)}</b> <span class="small muted">${esc(o.kind)} · ${fmtDate(o.created_at)} · ${esc(o.model || "")}</span>
    ${(c.sections || []).map((s) => `<h3>${esc(s.heading)}</h3><ul>${(s.items || []).map((i) => `<li><span class="lbl-${i.label}">${LBL[i.label] || ""}</span> ${esc(i.text)} ${i.source && i.source !== "advice" ? `<span class="small muted">(${esc(i.source)})</span>` : ""}</li>`).join("")}</ul>`).join("")}</div>`;
}

// ---------------- Insights ----------------
async function pageInsights() {
  const x = await api("/api/insights");
  const digests = await api("/api/assist?kind=weekly_digest");
  const kv = (o) => Object.entries(o).map(([k, v]) => `<tr><td>${esc(k)}</td><td>${v ?? "—"}</td></tr>`).join("") || '<tr><td class="muted">no data</td></tr>';
  $("#main").innerHTML = `${pageHead("Insights", "What's working in your search.")}
    <div class="grid">${Object.entries(x.totals).map(([k, v]) => `<div class="card stat"><div class="muted small">${k}</div><div class="n">${v}</div></div>`).join("")}</div>
    <div class="grid">${Object.entries(x.rates).map(([k, v]) => `<div class="card stat"><div class="muted small">${k} rate</div><div class="n">${v == null ? "—" : v + "%"}</div></div>`).join("")}
      <div class="card stat"><div class="muted small">median days to response</div><div class="n">${x.time_to_response_days.median ?? "—"}</div><div class="small muted">n=${x.time_to_response_days.n}</div></div></div>
    <div class="split"><div><h2>Funnel by track</h2><table class="funnel scroll-x"><tr><th>Track</th><th>Saved</th><th>Applied</th><th>Responded</th><th>Interview</th><th>Offer</th></tr>
      ${Object.entries(x.funnel).map(([t, f]) => `<tr><td>${t}</td>${["saved", "applied", "responded", "interview", "offer"].map((k) => `<td>${f[k] || 0}</td>`).join("")}</tr>`).join("") || '<tr><td class="muted">no data</td></tr>'}</table>
      <h2>Applications per week</h2><table>${kv(x.per_week)}</table><h2>Per month</h2><table>${kv(x.per_month)}</table></div>
    <div><h2>By source</h2><table>${kv(x.by_source)}</table><h2>By type</h2><table>${kv(x.by_category)}</table>
      <h2>Resume versions</h2><table><tr><th>Version</th><th>Uses</th><th>Response rate</th><th><span class="sr-only">Actions</span></th></tr>${x.resume_versions.map((v) => `<tr><td>${esc(v.version)}</td><td>${v.uses}</td><td>${v.rate ?? "—"}%</td><td class="small muted">${esc(v.note)}</td></tr>`).join("") || '<tr><td class="muted" colspan=4>no data</td></tr>'}</table>
      <h2>Job volume by relevance (cut-off tuning)</h2><table>${kv(x.relevance_bands)}</table></div></div>
    <h2>Weekly digest</h2><button id="dgRun">Run the digest now</button>
    ${digests.slice(0, 3).map((d) => `<div class="card small"><b>${fmtDate(d.created_at)}</b> · new relevant ${d.content.new_relevant} · applied ${d.content.applied_this_week}<br>Gaps: ${esc((d.content.gaps || []).map((g) => g.join(" ×")).join(", ") || "none")}
      ${(d.content.suggestions || []).map((s) => `<div><span class="lbl-recommendation">💡</span> ${esc(s)}</div>`).join("")}</div>`).join("")}`;
  $("#dgRun").onclick = async () => { await post("/api/assist/weekly_digest", {}); pageInsights(); };
}

// ---------------- Documents library ----------------
async function pageDocuments() {
  const lib = await api("/api/documents?library=true");
  $("#main").innerHTML = `${pageHead("Documents", "Reusable files: transcript (encrypted), certificates, references, portfolio.")}
    <div class="card"><b>Add to the reusable library</b><div class="filters" style="margin-top:6px"><input type="file" id="upFile" aria-label="Document to add">
      <select id="upKind" aria-label="Document kind"><option value="transcript">Transcript (encrypted, never sent to AI)</option><option value="certificate">Certificate</option><option value="reference">Reference</option><option value="portfolio">Portfolio</option><option value="other">Other</option></select>
      <label class="small"><input type="checkbox" id="upEnc"> Encrypt it</label><button class="primary" id="upGo">Upload</button></div></div>
    ${lib.length ? `<table><tr><th>Name</th><th>Kind</th><th>Added</th><th><span class="sr-only">Actions</span></th></tr>${lib.map((d) => `<tr><td>${d.encrypted ? "🔒 " : ""}<a href="/api/documents/${d.id}/file" target="_blank">${esc(d.name)}</a></td><td>${esc(d.kind)}</td><td class="small">${fmtDate(d.created_at)}</td>
      <td><button class="danger" data-do="delDoc" data-a="${d.id}" data-b="${esc(d.name)}">Delete</button></td></tr>`).join("")}</table>` : empty("No files yet", "Add your transcript, certificates or references once, then use them in any application.")}
    <p class="tiny muted">${state.status?.mode === "local" ? "Files stay on this Mac under documents/." : "Files are stored in your own database."} Nothing is ever submitted anywhere by the app.</p>`;
  $("#upGo").onclick = async () => {
    const f = $("#upFile").files[0], b = $("#upGo"); if (!f) { $("#upFile").focus(); return toast("Choose a file first", "err"); }
    b.disabled = true; b.textContent = "Uploading…";
    const fd = new FormData(); fd.append("file", f); fd.append("kind", $("#upKind").value); fd.append("encrypt", $("#upEnc").checked ? "1" : "0");
    const r = await fetch("/api/documents/upload", { method: "POST", body: fd, headers: { "X-JR": "1" } }).catch(() => null);
    if (r?.ok) { toast("Added", "ok"); return pageDocuments(); }
    b.disabled = false; b.textContent = "Upload"; // the chosen file stays, so it can be sent again
    const why = await r?.json().catch(() => null);
    toast(!r ? "Job Radar can't be reached. Check your internet connection and try again." : typeof why?.detail === "string" ? why.detail : "That file couldn't be added. Try again.", "err");
  };
}

// ---------------- Settings extras ----------------
settingsTabs.advanced = async (el) => {
  const [{ settings: s }, inv] = await Promise.all([api("/api/settings"), api("/api/inventory")]);
  const cloud = state.status?.mode === "cloud";
  el.innerHTML = `
  <div class="card"><h2>Resume toolchain</h2>${cloud ? '<p class="small muted">On the hosted version these are the names of files uploaded in Resume Studio.</p>' : ""}<div class="kv small">
    <span>Template .tex</span><input aria-label="Template .tex" data-sp="latex.template_tex" value="${esc(s.latex.template_tex)}" style="width:100%">
    <span>Base resume .tex</span><input aria-label="Base resume .tex" data-sp="latex.base_resume_tex" value="${esc(s.latex.base_resume_tex)}" style="width:100%">
    <span>check_resume.py</span><input aria-label="Resume checker" data-sp="latex.check_script" value="${esc(s.latex.check_script)}" placeholder="path to your checker (optional)" style="width:100%"></div></div>
  <div class="card"><h2>Writing model</h2><div class="kv small"><span>provider</span><input aria-label="Writing model provider" data-sp="writing.provider" value="${esc(s.writing.provider)}"><span>model</span><input aria-label="Writing model" data-sp="writing.model" value="${esc(s.writing.model)}"></div>
    <p class="small muted">Candidates: ${s.writing.candidates.map((c) => `${c.provider}/${c.model}`).join(", ")}. gemini-4-neon's API id is unconfirmed; the bake-off will report an error if it's wrong.</p></div>
  <div class="card"><h2>Employer job boards (public APIs)</h2>
    <textarea id="boards" aria-label="Employer job boards" style="min-height:110px;font:12px ui-monospace,monospace">${esc(JSON.stringify(s.employer_boards, null, 1))}</textarea>
    <p class="small muted">Each: {"ats":"greenhouse|lever|ashby","token":"board name","company":"Name"}. New boards start with a baseline (no flood of old jobs).</p></div>
  <div class="card"><h2>Reminder timings</h2><textarea id="remT" aria-label="Reminder timings" style="min-height:90px;font:12px ui-monospace,monospace">${esc(JSON.stringify(s.reminders, null, 1))}</textarea>
    <label class="small"><input type="checkbox" id="expRem" ${s.export.monthly_reminder ? "checked" : ""}> Monthly export reminder</label></div>
  <div class="actionbar"><button class="primary" id="saveMore">Save these settings</button></div>
  <div class="card"><h2>Export everything</h2><p class="small">One passphrase-encrypted archive of the database, content bank, documents and profile. ${s.export.last_export ? "Last export: " + fmtDate(s.export.last_export) : "Never exported."}</p>
    <div class="filters"><input type="password" id="expPw" aria-label="Passphrase for the export" autocomplete="new-password" placeholder="passphrase (10+ characters)"><button id="expGo">Export</button><span id="expOut" class="small"></span></div></div>
  <div class="card"><h2>Data inventory</h2><table>${inv.locations.map((l) => `<tr><td>${esc(l.what)}</td><td class="small">${esc(l.where)}</td><td class="small">${l.bytes == null ? "" : (l.bytes / 1024).toFixed(0) + " KB"}</td><td class="small">${esc(l.sensitive)}</td></tr>`).join("")}</table>
    <p class="small">Sent to AI: ${esc(inv.sent_to_ai)}<br>FileVault: ${esc(inv.filevault)}</p>
    <details class="small"><summary>Row counts</summary>${inv.tables.map((t) => `${esc(t.table)}: ${t.rows}`).join(" · ")}</details></div>
  <div class="card"><h2 style="color:var(--bad)">Delete everything</h2><p class="small">Erases jobs, pipeline, documents and the content bank${cloud ? " in the database" : " on this Mac"}. Keeps ${cloud ? "your API keys" : "PROFILE.yaml, Keychain keys and exports"}. Cannot be undone.</p>
    <div class="filters"><input id="delTxt" aria-label="Type DELETE EVERYTHING to confirm" placeholder="type DELETE EVERYTHING"><button class="danger" id="delGo">Delete</button></div></div>`;
  $("#saveMore").onclick = async () => {
    const p = {}; document.querySelectorAll("[data-sp]").forEach((el) => { const [a, b] = el.dataset.sp.split("."); (p[a] ||= {})[b] = el.value.trim(); });
    for (const [id, key, name] of [["#boards", "employer_boards", "Employer job boards"], ["#remT", "reminders", "Reminder timings"]]) {
      try { p[key] = JSON.parse($(id).value); } catch { $(id).focus(); return toast(`Nothing was saved: “${name}” has a typing mistake. Look for a missing comma, quote or bracket.`, "err"); }
    }
    p.export = { monthly_reminder: $("#expRem").checked };
    await patch("/api/settings", p); toast("Saved", "ok");
  };
  $("#expGo").onclick = async () => {
    $("#expOut").textContent = "Exporting…";
    try {
      const r = await post("/api/export", { passphrase: $("#expPw").value });
      if (r instanceof Response) {  // hosted: the encrypted file comes straight back as a download
        const blob = await r.blob(), a = document.createElement("a");
        a.href = URL.createObjectURL(blob); a.download = (r.headers.get("content-disposition") || "").match(/filename="(.+)"/)?.[1] || "jobradar-export.jrx"; a.click();
        $("#expOut").textContent = `Downloaded (${(blob.size / 1e6).toFixed(1)} MB). Keep the passphrase safe.`;
      } else $("#expOut").textContent = `Saved ${r.path} (${(r.bytes / 1e6).toFixed(1)} MB)`;
    } catch (e) { $("#expOut").textContent = e.message; }
  };
  $("#delGo").onclick = async () => { if (!(await sure("Erase all Job Radar data?", "This can't be undone.", "Erase everything"))) return; try { await post("/api/delete-everything", { confirm: $("#delTxt").value }); toast("Deleted."); location.hash = "#today"; } catch (e) { toast(e.message, "err"); } };
};

Object.assign(pages, { studio: pageStudio, bank: pageBank, prep: pagePrep, insights: pageInsights, documents: pageDocuments });
route();
