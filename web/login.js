const $ = (id) => document.getElementById(id);
let mode = "login", signupMode = "off", next = "/";
const link = new URLSearchParams(location.hash.slice(1)).get("reset") || "";
if (link) history.replaceState(null, "", location.pathname);  // so the link isn't left in the address bar or the history
fetch("/api/signup/info").then((r) => r.json()).then((j) => { signupMode = j.mode; setMode(mode); }).catch(() => {});
const TEXT = {
  login: ["Sign in to Job Radar", "Your private intern and new-grad job search.", "Sign in", "Password"],
  signup: ["Create your account", "Your private intern and new-grad job search.", "Create account", "Password (at least 10 characters)"],
  reset: ["Set a new password", "Enter your email and the recovery code you saved when you signed up.", "Set new password", "New password (at least 10 characters)"],
  link: ["Set a new password", "This link works once.", "Set new password", "New password (at least 10 characters)"],
};
function setMode(m) {
  mode = m;
  const [title, sub, go, pw] = TEXT[m], fresh = m !== "login";
  $("ttl").textContent = title; $("sub").textContent = sub; $("go").textContent = go; $("pwLbl").textContent = pw;
  $("swWrap").hidden = m === "login" && signupMode === "off";
  $("sw").textContent = m === "login" ? "New here? Create an account" : m === "signup" ? "Already have an account? Sign in" : "Back to sign in";
  $("fgWrap").hidden = m !== "login";
  $("lost").hidden = m !== "reset";
  $("invWrap").hidden = !(m === "signup" && signupMode === "invite");
  $("codeWrap").hidden = m !== "reset"; $("code").required = m === "reset";
  $("emWrap").hidden = m === "link"; $("em").required = m === "signup" || m === "reset"; $("emHint").hidden = fresh;
  $("pw").minLength = fresh ? 10 : 1;
  $("pw").autocomplete = fresh ? "new-password" : "current-password";
  $("err").textContent = "";
}
$("sw").onclick = (e) => { e.preventDefault(); setMode(mode === "login" ? "signup" : "login"); };
$("fg").onclick = (e) => { e.preventDefault(); setMode("reset"); ($("em").value ? $("code") : $("em")).focus(); };
setMode(link ? "link" : "login");
function showCode(code) {
  $("f").hidden = true; $("done").hidden = false; $("rc").textContent = code; $("dTtl").focus();
  $("rcCopy").onclick = () => navigator.clipboard.writeText(code).then(() => { $("rcCopy").textContent = "Copied"; });
  $("rcSave").onclick = () => {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([`Job Radar recovery code\n${location.origin}/login\n\n${code}\n\nIt sets a new password if you forget yours. Keep it private.\n`], { type: "text/plain" }));
    a.download = "job-radar-recovery-code.txt"; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  $("rcOk").onchange = () => { $("rcGo").disabled = !$("rcOk").checked; };
  $("rcGo").onclick = () => { location.href = next; };
}
$("f").onsubmit = async (e) => {
  e.preventDefault();
  const email = $("em").value, password = $("pw").value;
  const [url, body] = { login: ["/api/login", { email, password }], signup: ["/api/signup", { email, password, invite: $("inv").value }],
    reset: ["/api/reset", { email, code: $("code").value, new: password }], link: ["/api/reset", { link, new: password }] }[mode];
  $("go").disabled = true; $("err").textContent = "";
  try {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-JR": "1" }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { $("err").textContent = typeof j.detail === "string" ? j.detail : "That didn't work"; return; }
    next = mode === "signup" ? "/#settings" : new URLSearchParams(location.search).get("next") === "/widget" ? "/widget" : "/";
    if (mode === "login" && next === "/") { const back = sessionStorage.getItem("jr.back") || ""; if (/^#[\w/]+$/.test(back)) next += back; } // the page you were on when you were signed out
    sessionStorage.removeItem("jr.back");
    if (j.recovery_code) showCode(j.recovery_code); else location.href = next;
  } catch { $("err").textContent = "Job Radar can't be reached. Check your internet connection."; }
  finally { $("go").disabled = false; }
};
