import { icon } from "./icons.js";
import { cancelled, getPasskey, passkeysSupported } from "./webauthn.js";

const $ = (id) => document.getElementById(id);
// Running from the home screen (installed app): the server gives it its own, shorter idle limit.
const asApp = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;

function setThemeIcon() {
  const dark = document.documentElement.getAttribute("data-theme") === "dark";
  $("theme-btn").replaceChildren(icon(dark ? "sun" : "moon"));
}

$("brand-mark").append(icon("logo"));
$("lock-note").append(icon("lock"), document.createTextNode(" Encrypted connection"));
setThemeIcon();
$("theme-btn").addEventListener("click", () => {
  const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  try { localStorage.setItem("hd-theme", next); } catch (e) { /* ignore */ }
  setThemeIcon();
});

if (location.protocol !== "https:" && !["localhost", "127.0.0.1"].includes(location.hostname)) {
  $("lock-note").replaceChildren(icon("unlock"), document.createTextNode(" Not using HTTPS"));
  $("lock-note").style.color = "var(--crit)";
}

const REASONS = {
  idle: "You were signed out after a period of inactivity.",
  expired: "Your session ended. Please sign in again.",
};
const reason = new URLSearchParams(location.search).get("reason");
if (REASONS[reason]) { $("notice").textContent = REASONS[reason]; $("notice").classList.remove("hidden"); }
history.replaceState(null, "", "/login");

fetch("/api/login-info").then((r) => r.json()).then((info) => {
  if (info.otp) $("otp-field").classList.remove("hidden");
  if (info.site) { $("site-name").textContent = info.site; document.title = `Sign in · ${info.site}`; }
  if (info.demo) $("demo-note").textContent = "Demo data";
  if (info.passkey && passkeysSupported()) {
    if (location.hostname === info.passkey) {
      $("passkey-box").classList.remove("hidden");
    } else {
      // Passkeys belong to the name, not the IP: point to the address where they work.
      const url = `https://${info.passkey}${location.port ? `:${location.port}` : ""}/login`;
      $("passkey-hint").replaceChildren(document.createTextNode("Passkeys work at "),
        Object.assign(document.createElement("a"), { href: url, textContent: info.passkey }));
      $("passkey-hint").classList.remove("hidden");
    }
  }
  if (info.logo) {
    document.documentElement.setAttribute("data-logo", info.logo);
    try { localStorage.setItem("hd-logo", info.logo); } catch (e) { /* ignore */ }
  }
}).catch(() => {});

$("otp-switch").addEventListener("click", () => {
  const rec = $("otp").getAttribute("inputmode") === "numeric";
  $("otp").setAttribute("inputmode", rec ? "text" : "numeric");
  $("otp").setAttribute("autocomplete", rec ? "off" : "one-time-code");
  $("otp").setAttribute("placeholder", rec ? "XXXX-XXXX-XXXX" : "");
  $("otp").setAttribute("autocapitalize", rec ? "characters" : "off");
  $("otp-label").textContent = rec ? "Recovery code" : "Authenticator code";
  $("otp-switch").textContent = rec ? "Use the authenticator app instead" : "Use a recovery code instead";
  $("otp").value = "";
  $("otp").focus();
});

$("login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const btn = $("submit");
  btn.disabled = true;
  $("error").textContent = "";
  try {
    const r = await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "homelab-dashboard" },
      body: JSON.stringify({ username: $("username").value, password: $("password").value, otp: $("otp").value, app: asApp }),
      credentials: "same-origin",
    });
    if (r.ok) { location.replace("/"); return; }
    const body = await r.json().catch(() => ({}));
    $("error").textContent = body.detail || "Sign-in failed.";
    $("password").value = "";
    $("otp").value = "";
    $("password").focus();
  } catch (e) {
    $("error").textContent = "Cannot reach the server.";
  } finally {
    btn.disabled = false;
  }
});

$("passkey-btn").prepend(icon("passkey"));
$("passkey-btn").addEventListener("click", async () => {
  const btn = $("passkey-btn");
  btn.disabled = true;
  $("error").textContent = "";
  const post = (url, body) => fetch(url, {
    method: "POST", credentials: "same-origin", body: JSON.stringify(body || {}),
    headers: { "Content-Type": "application/json", "X-Requested-With": "homelab-dashboard" },
  });
  try {
    const start = await post("/api/passkey/login/start");
    const s = await start.json().catch(() => ({}));
    if (!start.ok) { $("error").textContent = s.detail || "Passkey sign-in isn't available."; return; }
    const credential = await getPasskey(s.options);
    const r = await post("/api/passkey/login/finish", { id: s.id, credential, app: asApp });
    if (r.ok) { location.replace("/"); return; }
    const body = await r.json().catch(() => ({}));
    $("error").textContent = body.detail || "Passkey sign-in failed.";
  } catch (e) {
    if (!cancelled(e)) $("error").textContent = "Passkey sign-in failed. Use your password instead.";
  } finally {
    btn.disabled = false;
  }
});
