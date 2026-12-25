const $ = (id) => document.getElementById(id);
let mode = "login", signupMode = "off";
fetch("/api/signup/info").then((r) => r.json()).then((j) => { signupMode = j.mode; $("swWrap").hidden = signupMode === "off"; }).catch(() => {});
function setMode(m) {
  mode = m;
  const up = m === "signup";
  $("ttl").textContent = up ? "Create your account" : "Sign in to Job Radar";
  $("go").textContent = up ? "Create account" : "Sign in";
  $("sw").textContent = up ? "Already have an account? Sign in" : "New here? Create an account";
  $("invWrap").hidden = !(up && signupMode === "invite");
  $("em").required = up;
  $("pw").minLength = up ? 10 : 1;
  $("pw").autocomplete = up ? "new-password" : "current-password";
  $("err").textContent = "";
}
$("sw").onclick = (e) => { e.preventDefault(); setMode(mode === "login" ? "signup" : "login"); };
$("f").onsubmit = async (e) => {
  e.preventDefault();
  const body = mode === "signup"
    ? { email: $("em").value, password: $("pw").value, invite: $("inv").value }
    : { email: $("em").value, password: $("pw").value };
  const r = await fetch(mode === "signup" ? "/api/signup" : "/api/login",
    { method: "POST", headers: { "Content-Type": "application/json", "X-JR": "1" }, body: JSON.stringify(body) });
  if (r.ok) location.href = mode === "signup" ? "/#settings" : new URLSearchParams(location.search).get("next") === "/widget" ? "/widget" : "/";
  else $("err").textContent = ((await r.json().catch(() => ({}))).detail) || "That didn't work";
};
