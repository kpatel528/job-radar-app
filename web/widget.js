const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const link = (u) => (/^https?:\/\//i.test(u || "") ? u : "/#jobs");
async function get(u) {
  const r = await fetch(u);
  if (r.status === 401) { location.href = "/login?next=/widget"; throw new Error("signed out"); }
  if (!r.ok) throw new Error("HTTP " + r.status);
  return r.json();
}
async function load() {
  try {
    const [res, st] = await Promise.all([get("/api/jobs?tab=all&only_new=false"), get("/api/status")]);
    const jobs = res.jobs.filter((j) => !j.stage && !j.international && j.status === "open"), due = (st.reminders_due || []).length;
    $("n").textContent = jobs.length;
    $("l").innerHTML = `${jobs.length === 1 ? "job" : "jobs"} to apply to` + (due ? `<br>${due} reminder${due === 1 ? "" : "s"} due` : "");
    $("list").innerHTML = jobs.slice(0, 25).map((j) => `<a href="${esc(link(j.apply_url))}" target="_blank" rel="noopener" title="${esc(j.title)}">
      <span class="s ${j.relevance >= 75 ? "hi" : ""}">${j.relevance == null ? "–" : Math.round(j.relevance)}</span>
      <span style="min-width:0"><b>${esc(j.title)}</b><small>${esc(j.company)} · ${esc((j.locations || [])[0] || "Location not stated")}</small></span></a>`).join("")
      || `<div id="msg">No open jobs right now. New ones appear after the next search.</div>`;
    $("f").textContent = "Updated " + new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  } catch (e) { if (e.message !== "signed out") $("f").textContent = "Can't reach Job Radar. Retrying."; }
}
load();
setInterval(load, 15 * 60e3);
addEventListener("online", load);
document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
