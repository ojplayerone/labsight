import { icon, hasIcon } from "./icons.js";
import { signOutReason, startIdleWatch } from "./idle.js";
import { createCharts } from "./charts.js";
import { createTopology } from "./topology.js";
import { cancelled, createPasskey, passkeysSupported } from "./webauthn.js";

/* ============================================================ helpers */
const $ = (id) => document.getElementById(id);

// h("div", {class: "x", text: "hi", onclick: fn, style: {width: "4px"}}, child, ...) — never uses innerHTML.
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "style") Object.assign(el.style, v);
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

const pct = (x) => `${Math.round((x || 0) * 100)}%`;
const frac = (a, b) => (b ? Math.min(1, a / b) : 0);
const lvl = (f, warn = 0.75, crit = 0.9) => (f >= crit ? "crit" : f >= warn ? "warn" : "");

function bytes(n) {
  if (!n && n !== 0) return "–";
  const u = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n >= 100 || i === 0 ? Math.round(n) : n.toFixed(1)} ${u[i]}`;
}
function dur(s) {
  if (!s) return "–";
  const d = Math.floor(s / 86400), hr = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return d ? `${d}d ${hr}h` : hr ? `${hr}h ${m}m` : `${m}m`;
}
function ago(ts) {
  if (!ts) return "never";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return `${Math.round(s)}s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}
const stateClass = (st) => {
  const s = String(st || "").toLowerCase();
  if (["running", "online", "started", "up", "ok", "available", "home", "disarmed", "active"].includes(s)) return "ok";
  if (["stopped", "exited", "offline", "down", "error", "fence", "dead", "armed_away", "armed_home", "triggered"].includes(s)) return "crit";
  if (!s || s === "unchecked" || s === "not_home") return "off";
  return "warn";
};
const pill = (text, cls) => h("span", { class: `pill ${cls ?? stateClass(text)}`, text: String(text ?? "–").replace(/_/g, " ") });

/* ============================================================ state */
const VIEWS = [
  { id: "overview", label: "Overview", icon: "overview", group: "Dashboard" },
  { id: "history", label: "History", icon: "chart", group: "Dashboard" },
  { id: "network", label: "UniFi Network", icon: "network", group: "Infrastructure", src: ["unifi"] },
  { id: "topology", label: "Topology", icon: "topology", group: "Infrastructure", src: [] },
  { id: "protect", label: "UniFi Protect", icon: "camera", group: "Infrastructure", src: ["protect"] },
  { id: "drive", label: "UniFi Drive", icon: "hdd", group: "Infrastructure", src: [] },
  { id: "compute", label: "Proxmox", icon: "server", group: "Infrastructure", src: ["proxmox"] },
  { id: "vms", label: "VMs", icon: "monitor", group: "Infrastructure", src: [] },
  { id: "containers", label: "Containers", icon: "box", group: "Infrastructure", src: ["portainer", "docker"] },
  { id: "backups", label: "Backups", icon: "archive", group: "Infrastructure", src: ["pbs", "snapshots"] },
  { id: "github", label: "GitHub", icon: "branch", group: "Repo", src: ["github"] },
  { id: "websites", label: "Websites", icon: "globe", group: "Repo", src: ["websites"] },
  { id: "home", label: "Home Assistant", icon: "home", group: "Automation", src: ["homeassistant"] },
  { id: "mcp", label: "MCP", icon: "terminal", group: "Automation", src: ["mcp"] },
  { id: "services", label: "Services", icon: "globe", group: "Shortcuts", src: ["services"] },
  { id: "notes", label: "Notes", icon: "book", group: "Shortcuts" },
  { id: "alerts", label: "Alerts", icon: "bell", group: "_alerts" },
  { id: "disks", label: "Disks", icon: "disk", group: "_alerts" },
  { id: "updates", label: "Updates", icon: "download", group: "_alerts" },
];
// Where each alert source lives, so an alert can link to its page.
const SOURCE_VIEW = { ups: "network", nut: "network", pve_updates: "updates", portainer_updates: "updates", proxmox: "compute", disks: "disks", unas: "disks", snapshots: "backups", pbs: "backups", portainer: "containers", docker: "containers", unifi: "network",
  protect: "protect", github: "github", websites: "websites", homeassistant: "home", services: "services", mcp: "mcp", reminders: "alerts" };
const state = {
  data: null, view: "overview", lastOk: 0, loading: false,
  q: { guests: "", containers: "", notes: "", clients: "" }, showStopped: true,
  history: {}, note: null, notes: null, guestType: "all", layout: {}, editing: false,
  customizing: false, navMenu: null, navMsg: "", navReset: false,
};

/* ============================================================ chrome */
function buildChrome() {
  $("brand-mark").append(icon("logo"));
  $("avatar").addEventListener("click", toggleProfile);
  $("nav-custom").append(icon("sliders"), h("span", { text: "Customize sidebar" }));
  $("nav-custom").addEventListener("click", () => toggleCustomize());
  $("refresh-btn").append(icon("refresh"));
  $("edit-btn").append(icon("move"));
  $("edit-btn").addEventListener("click", () => setEditing(!state.editing));
  $("logout-btn").append(icon("logout"));
  setThemeIcon();
  $("theme-btn").addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    try { localStorage.setItem("hd-theme", next); } catch (e) { /* ignore */ }
    setThemeIcon();
  });
  $("refresh-btn").addEventListener("click", () => load(true));
  $("logout-btn").addEventListener("click", signOut);
  window.addEventListener("hashchange", route);
  initGlobalSearch();
}

/* ============================================================ profile */
const LOGO_NAMES = { auto: "Auto", "unifi-proxmox": "UniFi × Proxmox", classic: "Classic", emerald: "Emerald", aurora: "Aurora",
  sunset: "Sunset", berry: "Berry", midnight: "Midnight" };

// Display size is per device (a phone and a 4K screen want different things), so it lives in
// localStorage only. theme.js applies it before first paint. Compact (90%) is the default.
const DENSITIES = [["comfortable", "Comfortable", "100%"], ["compact", "Compact", "90%"], ["dense", "Dense", "80%"]];
function currentDensity() {
  const d = document.documentElement.getAttribute("data-density");
  return DENSITIES.some(([id]) => id === d) ? d : "compact";
}
function applyDensity(id) {
  document.documentElement.setAttribute("data-density", id);
  try { localStorage.setItem("hd-density", id); } catch (e) { /* ignore */ }
}

function applyLogo(logo) {
  if (!logo) return;
  document.documentElement.setAttribute("data-logo", logo);
  try { localStorage.setItem("hd-logo", logo); } catch (e) { /* ignore */ }
}

async function signOut() {
  try { await fetch("/api/logout", { method: "POST", credentials: "same-origin", headers: { "X-Requested-With": "homelab-dashboard" } }); } catch (e) { /* still leave */ }
  location.replace("/login");
}

let profileRevert = null; // undoes the live preview if the panel closes without Save
function closeProfile() {
  if (profileRevert) { profileRevert(); profileRevert = null; }
  document.querySelector(".profile-pop")?.remove();
  document.removeEventListener("keydown", profileKeys);
  document.removeEventListener("pointerdown", profileOutside, true);
}
function profileKeys(e) { if (e.key === "Escape") closeProfile(); }
function profileOutside(e) {
  const pop = document.querySelector(".profile-pop");
  if (pop && !pop.contains(e.target) && e.target !== $("avatar")) closeProfile();
}

async function toggleProfile() {
  if (document.querySelector(".profile-pop")) { closeProfile(); return; }
  const r = await fetch("/api/profile", { credentials: "same-origin" });
  if (r.status === 401) { location.replace(`/login?reason=${signOutReason()}`); return; }
  if (!r.ok) return;
  const p = await r.json();
  const tf = await fetch("/api/2fa", { credentials: "same-origin" }).then((x) => (x.ok ? x.json() : null)).catch(() => null);
  const startLogo = p.logo;
  let logo = p.logo;
  const nameIn = h("input", { type: "text", id: "profile-name", maxlength: "40", value: p.name || "", placeholder: "e.g. Oj", autocomplete: "off" });
  const msg = h("span", { class: "msg" });
  const opts = p.logos.map((id) => {
    const b = h("button", { type: "button", class: `logo-opt ${id === logo ? "on" : ""}`, title: id === "auto" ? "Aurora in light theme, Midnight in dark theme" : (LOGO_NAMES[id] || id), "data-logo": id },
      h("span", { class: "brand-mark" }, icon("logo")), h("span", { text: LOGO_NAMES[id] || id }));
    b.addEventListener("click", () => {
      logo = id;
      document.documentElement.setAttribute("data-logo", id); // live preview
      opts.forEach((o) => o.classList.toggle("on", o === b));
    });
    return b;
  });
  const startDensity = currentDensity();
  let density = startDensity;
  const dens = DENSITIES.map(([id, label, pct]) => {
    const b = h("button", { type: "button", class: `density-opt ${id === density ? "on" : ""}`, title: `${label}: everything at ${pct}` },
      h("span", { text: label }), h("small", { text: pct }));
    b.addEventListener("click", () => {
      density = id;
      document.documentElement.setAttribute("data-density", id); // live preview
      dens.forEach((o) => o.classList.toggle("on", o === b));
    });
    return b;
  });
  const cancel = h("button", { type: "button", class: "btn small ghost", text: "Cancel" });
  profileRevert = () => {
    document.documentElement.setAttribute("data-logo", startLogo);
    document.documentElement.setAttribute("data-density", startDensity);
  };
  cancel.addEventListener("click", closeProfile);
  const save = h("button", { type: "button", class: "btn small", text: "Save" });
  save.addEventListener("click", async () => {
    applyDensity(density); // per device, saved even if the server is unreachable
    profileRevert = () => document.documentElement.setAttribute("data-logo", startLogo);
    save.disabled = true;
    msg.textContent = "";
    try {
      const res = await fetch("/api/profile", { method: "POST", credentials: "same-origin", headers: jsonHeaders,
        body: JSON.stringify({ name: nameIn.value.trim(), logo }) });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) { msg.textContent = body.detail || "Could not save."; return; }
      profileRevert = null;
      applyLogo(body.logo);
      if (state.data) { state.data.user = body.name; state.data.logo = body.logo; }
      $("avatar").textContent = (body.name || "·").slice(0, 1).toUpperCase();
      closeProfile();
      render();
    } catch (e) {
      msg.textContent = "Cannot reach the server.";
    } finally {
      save.disabled = false;
    }
  });
  const pop = h("div", { class: "profile-pop", role: "dialog", "aria-label": "Profile" },
    h("h3", { text: "Profile" }),
    h("p", { class: "hint", text: "Name and logo are saved on the server, so every device sees the same. Display size is saved on this device." }),
    h("label", { for: "profile-name", text: "Name" }), nameIn,
    h("label", { text: "Logo colours" }), h("div", { class: "logo-grid" }, ...opts),
    h("p", { class: "tiny muted", text: "Also used for the home-screen app icon (Auto: light or dark, matching the theme). A phone keeps the icon it was added with: to change it, save, then remove the icon and add Labsight to the home screen again." }),
    h("label", { text: "Display size" }), h("div", { class: "density-grid" }, ...dens),
    tf ? h("div", { class: "sec-row" },
      icon(tf.enabled ? "shieldcheck" : "shield"),
      h("div", { class: "grow" },
        h("b", { text: tf.enabled ? "2FA is on" : "2FA is off" }),
        h("small", { text: tf.enabled ? `${tf.recovery_left} of ${tf.recovery_total} recovery codes left` : "Add an authenticator app" })),
      h("button", { type: "button", class: "btn small ghost", text: "Manage",
        onclick: () => { closeProfile(); openSecurity(); } })) : null,
    h("div", { class: "row-actions" }, msg, cancel, save),
    h("button", { type: "button", class: "profile-signout", onclick: () => { profileRevert = null; signOut(); } }, icon("logout"), " Sign out"));
  document.body.append(pop);
  nameIn.focus();
  nameIn.addEventListener("keydown", (e) => { if (e.key === "Enter") save.click(); });
  document.addEventListener("keydown", profileKeys);
  document.addEventListener("pointerdown", profileOutside, true);
}

/* ============================================================ passkeys (inside the sign-in security window) */
function deviceGuess() {
  const ua = navigator.userAgent;
  if (/iPhone/.test(ua)) return "iPhone";
  if (/iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return "iPad";
  if (/Android/.test(ua)) return "Android phone";
  if (/Macintosh/.test(ua)) return "Mac";
  if (/Windows/.test(ua)) return "Windows PC";
  return "Passkey";
}

async function passkeySection(tf, refresh) {
  const box = h("div", { class: "sec-section" }, h("h4", { text: "Passkeys" }));
  let st;
  try { st = await fetch("/api/passkeys", { credentials: "same-origin" }).then((r) => r.json()); } catch (e) { return box; }
  box.append(h("p", { class: "tiny muted", text: "Sign in with Face ID, Touch ID, Windows Hello or a password manager instead of typing the password and code. The password, 2FA and recovery codes keep working as a fallback." }));
  if (!st.available) {
    box.append(h("p", { class: "tiny", text: "Passkeys need a host name, not an IP address. Set DASH_NAME (for example labsight.home.arpa) in .env, point that name at Labsight in your DNS, and restart." }));
    return box;
  }
  const e = h("div", { class: "form-error", role: "alert" });
  const pw = h("input", { type: "password", autocomplete: "current-password", placeholder: "Your Labsight password" });
  if (st.keys.length) {
    const when = (t) => (t ? new Date(t * 1000).toLocaleDateString() : "never");
    box.append(h("ul", { class: "pk-list" }, st.keys.map((k) => {
      const rm = h("button", { type: "button", class: "btn small ghost danger", text: "Remove" });
      rm.addEventListener("click", async () => {
        e.textContent = "";
        if (!pw.value) { e.textContent = "Type your password below first."; pw.focus(); return; }
        rm.disabled = true;
        try { await secPost(`/api/passkeys/${encodeURIComponent(k.id)}/remove`, { password: pw.value }); await refresh(); }
        catch (x) { e.textContent = x.message; } finally { rm.disabled = false; }
      });
      return h("li", {}, icon("passkey"), h("div", { class: "grow" }, h("b", { text: k.name }),
        h("small", { text: `Added ${when(k.created)} · last used ${when(k.last_used)}${k.synced ? " · synced" : ""}` })), rm);
    })));
  } else {
    box.append(h("p", { class: "tiny", text: "No passkeys yet." }));
  }
  if (location.hostname !== st.rp_id) {
    const url = `https://${st.rp_id}${location.port ? `:${location.port}` : ""}/`;
    box.append(h("p", { class: "tiny" }, "To add one, open Labsight at ", h("a", { href: url, text: st.rp_id }), " (passkeys belong to the name, not the IP)."));
    if (st.keys.length) box.append(pw, e);
    return box;
  }
  if (!passkeysSupported()) {
    box.append(h("p", { class: "tiny", text: "This browser can't create passkeys." }));
    if (st.keys.length) box.append(pw, e);
    return box;
  }
  const name = h("input", { type: "text", maxlength: "40", value: deviceGuess(), placeholder: "Name, e.g. iPhone" });
  const code = tf.enabled ? h("input", { type: "text", inputmode: "text", autocomplete: "one-time-code", maxlength: "16", placeholder: "6-digit code or a recovery code" }) : null;
  const add = h("button", { type: "button", class: "btn small" }, icon("passkey"), " Add a passkey");
  add.addEventListener("click", async () => {
    e.textContent = ""; add.disabled = true;
    try {
      const s = await secPost("/api/passkeys/register/start", { password: pw.value, code: code ? code.value : "" });
      const credential = await createPasskey(s.options);
      await secPost("/api/passkeys/register/finish", { credential, name: name.value });
      await refresh();
    } catch (x) {
      e.textContent = cancelled(x) ? "Cancelled." : (x.name === "InvalidStateError" ? "This device already has a Labsight passkey." : x.message);
    } finally { add.disabled = false; }
  });
  box.append(...[h("label", { text: "Name for this passkey" }), name,
    h("label", { text: tf.enabled ? "Confirm with your password and a code" : "Confirm with your password" }), pw, code, e,
    h("div", { class: "row-actions" }, add)].filter(Boolean));
  return box;
}

/* ============================================================ sign-in security (2FA + recovery codes) */
function closeSecurity() {
  document.querySelector(".sec-modal")?.remove();
  document.removeEventListener("keydown", securityKeys);
}
function securityKeys(e) { if (e.key === "Escape") closeSecurity(); }

async function secPost(url, body) {
  const r = await fetch(url, { method: "POST", credentials: "same-origin", headers: jsonHeaders, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  // 401 "not authenticated" = the session ended; other 401s are a wrong password or code.
  if (r.status === 401 && data.detail === "not authenticated") location.replace(`/login?reason=${signOutReason()}`);
  if (!r.ok) throw new Error(data.detail || "Something went wrong.");
  return data;
}

function codesView(codes, done) {
  const text = codes.join("\n");
  const note = h("span", { class: "msg" });
  const copy = h("button", { type: "button", class: "btn small ghost", text: "Copy" });
  copy.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(text); note.textContent = "Copied."; } catch (e) { note.textContent = "Copy didn't work; select the codes instead."; }
  });
  const dl = h("button", { type: "button", class: "btn small ghost" }, icon("download"), " Download");
  dl.addEventListener("click", () => {
    const blob = new Blob([`Labsight recovery codes (${new Date().toISOString().slice(0, 10)})\nEach code works once.\n\n${text}\n`], { type: "text/plain" });
    const a = h("a", { href: URL.createObjectURL(blob), download: "labsight-recovery-codes.txt" });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  });
  const ok = h("button", { type: "button", class: "btn small", text: "I've saved them" });
  ok.addEventListener("click", done);
  return [
    h("p", { class: "sec-warn", text: "Save these recovery codes somewhere safe (a password manager is ideal). Each one signs you in once without the authenticator app. They won't be shown again." }),
    h("ol", { class: "rc-list" }, codes.map((c) => h("li", { text: c }))),
    h("div", { class: "row-actions" }, note, copy, dl, ok),
  ];
}

async function openSecurity() {
  closeSecurity();
  const body = h("div", { class: "sec-body" });
  const modal = h("div", { class: "live-modal sec-modal", role: "dialog", "aria-label": "Sign-in security",
    onclick: (e) => { if (e.target === modal) closeSecurity(); } },
  h("div", { class: "live-box sec-box" },
    h("div", { class: "live-head" }, icon("shieldcheck"), h("b", { text: "Sign-in security" }), h("span", { class: "grow" }),
      h("button", { class: "icon-btn", type: "button", title: "Close (Esc)", onclick: closeSecurity }, icon("x"))),
    body));
  document.body.append(modal);
  document.addEventListener("keydown", securityKeys);

  const pw = (ph = "Your Labsight password") => h("input", { type: "password", autocomplete: "current-password", placeholder: ph });
  const code = () => h("input", { type: "text", inputmode: "text", autocomplete: "one-time-code", maxlength: "16", placeholder: "6-digit code or a recovery code" });
  const err = () => h("div", { class: "form-error", role: "alert" });

  async function show() {
    const st = await fetch("/api/2fa", { credentials: "same-origin" }).then((r) => r.json());
    body.replaceChildren();
    if (!st.enabled) {
      const p = pw(); const e = err();
      const go = h("button", { type: "button", class: "btn small", text: "Set up 2FA" });
      go.addEventListener("click", async () => {
        e.textContent = ""; go.disabled = true;
        try { setupStep(await secPost("/api/2fa/start", { password: p.value })); } catch (x) { e.textContent = x.message; } finally { go.disabled = false; }
      });
      p.addEventListener("keydown", (ev) => { if (ev.key === "Enter") go.click(); });
      body.append(
        h("p", { text: "Two-factor sign-in (2FA) asks for a 6-digit code from an authenticator app (1Password, Google Authenticator, Microsoft Authenticator, Authy…) after your password. You also get 10 recovery codes for when your phone isn't to hand." }),
        h("label", { text: "Confirm your password to start" }), p, e, h("div", { class: "row-actions" }, go),
        await passkeySection(st, show));
      p.focus();
      return;
    }
    const left = st.recovery_left;
    const items = [
      h("div", { class: "sec-status" }, icon("shieldcheck"), h("div", {},
        h("b", { text: "2FA is on" }),
        h("small", { text: st.source === "env" ? "Set with DASH_TOTP_SECRET in .env (turn it off there)." : "Set up here, stored on the server." }))),
      h("div", { class: `sec-status ${left <= 2 ? "warn" : ""}` }, icon("lock"), h("div", {},
        h("b", { text: `${left} of ${st.recovery_total} recovery codes left` }),
        h("small", { text: left <= 2 ? "Make new codes soon." : "Each code works once." }))),
    ];
    const p = pw(); const c = code(); const e = err();
    const regen = h("button", { type: "button", class: "btn small ghost", text: "Make new recovery codes" });
    regen.addEventListener("click", async () => {
      e.textContent = ""; regen.disabled = true;
      try {
        const res = await secPost("/api/2fa/recovery", { password: p.value, code: c.value });
        body.replaceChildren(h("h4", { text: "New recovery codes" }), h("p", { class: "tiny muted", text: "The old codes no longer work." }), ...codesView(res.recovery_codes, closeSecurity));
      } catch (x) { e.textContent = x.message; } finally { regen.disabled = false; }
    });
    const off = h("button", { type: "button", class: "btn small ghost danger", text: "Turn off 2FA" });
    off.addEventListener("click", async () => {
      e.textContent = ""; off.disabled = true;
      try { await secPost("/api/2fa/disable", { password: p.value, code: c.value }); await show(); } catch (x) { e.textContent = x.message; } finally { off.disabled = false; }
    });
    body.append(...items,
      h("p", { class: "tiny muted", text: "Changes need your password and a current code (or a recovery code)." }),
      p, c, e, h("div", { class: "row-actions" }, regen, st.source === "env" ? null : off),
      await passkeySection(st, show));
  }

  function setupStep(s) {
    const c = h("input", { type: "text", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "7", placeholder: "123456" });
    const e = err();
    const turnOn = h("button", { type: "button", class: "btn small", text: "Turn on 2FA" });
    turnOn.addEventListener("click", async () => {
      e.textContent = ""; turnOn.disabled = true;
      try {
        const res = await secPost("/api/2fa/enable", { code: c.value });
        body.replaceChildren(h("h4", { text: "2FA is on" }), ...codesView(res.recovery_codes, closeSecurity));
      } catch (x) { e.textContent = x.message; } finally { turnOn.disabled = false; }
    });
    c.addEventListener("keydown", (ev) => { if (ev.key === "Enter") turnOn.click(); });
    const secret = s.secret.replace(/(.{4})/g, "$1 ").trim();
    body.replaceChildren(
      h("ol", { class: "sec-steps" },
        h("li", { text: "Open your authenticator app and add an account by scanning this QR code." }),
        h("li", { text: "Type the 6-digit code it shows to confirm." })),
      h("div", { class: "qr-wrap" },
        h("img", { class: "qr", alt: "QR code for your authenticator app", src: `data:image/svg+xml;charset=utf-8,${encodeURIComponent(s.qr)}` }),
        h("div", { class: "qr-side" },
          h("small", { class: "muted", text: "Can't scan? Enter this key:" }),
          h("code", { class: "secret", text: secret }),
          h("small", { class: "muted", text: "Time-based, 6 digits, 30 seconds." }))),
      h("label", { text: "Code from the app" }), c, e,
      h("div", { class: "row-actions" }, h("button", { type: "button", class: "btn small ghost", text: "Cancel", onclick: closeSecurity }), turnOn));
    c.focus();
  }

  try { await show(); } catch (e) { body.replaceChildren(h("p", { text: "Cannot reach the server." })); }
}

function setThemeIcon() {
  const dark = document.documentElement.getAttribute("data-theme") === "dark";
  $("theme-btn").replaceChildren(icon(dark ? "sun" : "moon"));
}

/* ============================================================ sidebar (customisable) */
// Which sources a page needs to have something to show, and which it "owns" (turning the page
// off stops polling these). Mirrors OWNS in main.py.
const NEEDS = { network: ["unifi"], topology: ["unifi", "proxmox"], protect: ["protect"], drive: ["unas", "unifi", "pbs", "proxmox"], compute: ["proxmox"],
  vms: ["proxmox"], containers: ["portainer"], backups: ["pbs"], github: ["github"], websites: ["websites"],
  home: ["homeassistant"], mcp: ["mcp"], services: ["services"] };
const OWNS = { network: ["unifi"], protect: ["protect"], compute: ["proxmox"],
  containers: ["portainer"], backups: ["pbs"], github: ["github"], websites: ["websites"], home: ["homeassistant"],
  mcp: ["mcp"], services: ["services"] };
const VIEW_BY_ID = Object.fromEntries(VIEWS.map((v) => [v.id, v]));
const itemLabel = (id) => VIEW_BY_ID[id]?.label || id;
const itemIcon = (id) => VIEW_BY_ID[id]?.icon || "dot";
const gid = (label) => label.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 20) || "group";

function defaultGroups() {
  const groups = [];
  for (const v of VIEWS) {
    if (v.group === "_alerts") continue;
    let g = groups.find((x) => x.label === v.group);
    if (!g) groups.push((g = { id: gid(v.group), label: v.group, items: [] }));
    g.items.push(v.id);
  }
  return groups;
}

function navModel() {
  const sb = state.data?.sidebar || {};
  const groups = (sb.groups?.length ? sb.groups : defaultGroups()).map((g) => ({ ...g, items: [...g.items] }));
  const placed = new Set(groups.flatMap((g) => g.items));
  for (const dg of defaultGroups()) {
    for (const it of dg.items) {
      if (placed.has(it)) continue;
      let g = groups.find((x) => x.label === dg.label);
      if (!g) groups.push((g = { id: `${dg.id}-${groups.length}`, label: dg.label, items: [] }));
      g.items.push(it);
      placed.add(it);
    }
  }
  return { groups, hidden: { ...(sb.hidden || {}) }, shown: [...(sb.shown || [])] };
}

// "on" | "hide" | "off" | "setup" (not connected yet, so hidden until you add it)
function pageState(id, m = navModel()) {
  if (m.hidden[id]) return m.hidden[id];
  const needs = NEEDS[id];
  if (!needs || m.shown.includes(id)) return "on";
  const conf = state.data?.configured || [];
  return needs.some((n) => conf.includes(n)) ? "on" : "setup";
}
const visible = (id, m) => pageState(id, m) === "on";

function renderNav() {
  if (state.customizing) { renderNavEdit(); return; }
  const alerts = state.data?.alerts || [];
  const nav = $("nav");
  nav.replaceChildren();
  const m = navModel();
  const badge = (list) => {
    if (!list.length) return null;
    const crit = list.some((a) => a.level === "critical");
    return h("span", { class: `count ${crit ? "" : "warn"}`, text: list.length });
  };
  const mineOf = (v) => alerts.filter((a) => (v.src || []).includes(a.source));
  const link = (v) => h("a", { href: `#${v.id}`, class: state.view === v.id ? "active" : "" },
    icon(v.icon), h("span", { text: v.label }), badge(mineOf(v)));
  for (const g of m.groups) {
    const items = g.items.filter((id) => visible(id, m));
    if (!items.length) continue;
    nav.append(h("div", { class: "nav-label", text: g.label }));
    for (const id of items) nav.append(link(VIEW_BY_ID[id]));
  }
  // Alerts, Disks and Updates always stay at the bottom.
  const crit = alerts.some((a) => a.level === "critical");
  const tone = !alerts.length ? "clear" : crit ? "crit" : "warn";
  nav.append(h("div", { class: "nav-sep" }));
  nav.append(h("a", { href: "#alerts", class: `nav-alerts ${tone} ${state.view === "alerts" ? "active" : ""}`,
    title: alerts.length ? `${alerts.length} open alert${alerts.length === 1 ? "" : "s"}` : "No alerts" },
    icon(crit ? "octagon" : alerts.length ? "alert" : "bell"), h("span", { text: "Alerts" }),
    alerts.length ? h("span", { class: "alert-count", text: alerts.length > 99 ? "99+" : alerts.length }) : h("span", { class: "alert-ok", text: "0" })));
  // Disks: own entry, coloured by the worst open disk alert (info, e.g. unsafe shutdowns, stays calm).
  if ((state.data?.configured || []).some((c) => c === "disks" || c === "unas")) {
    const dAl = alerts.filter((a) => (a.source === "disks" || a.source === "unas") && a.level !== "info");
    const dCrit = dAl.some((a) => a.level === "critical");
    const dTone = !dAl.length ? "clear" : dCrit ? "crit" : "warn";
    nav.append(h("a", { href: "#disks", class: `nav-alerts nav-disks ${dTone} ${state.view === "disks" ? "active" : ""}`,
      title: dAl.length ? `${dAl.length} disk problem${dAl.length === 1 ? "" : "s"}` : "All disks healthy" },
      icon("disk"), h("span", { text: "Disks" }),
      dAl.length ? h("span", { class: "alert-count", text: dAl.length }) : h("span", { class: "alert-ok", text: "OK" })));
  }
  const ups = state.data?.updates || [];
  nav.append(h("a", { href: "#updates", class: `nav-alerts nav-updates ${ups.length ? "has" : "clear"} ${state.view === "updates" ? "active" : ""}`,
    title: ups.length ? `${ups.length} update${ups.length === 1 ? "" : "s"} available` : "Everything up to date" },
    icon("download"), h("span", { text: "Updates" }),
    ups.length ? h("span", { class: "alert-count", text: ups.length > 99 ? "99+" : ups.length }) : h("span", { class: "alert-ok", text: "0" })));
}

/* ---------- customise mode: drag pages and groups, rename, hide / turn off, add back */
async function saveSidebar(m) {
  const body = m === null ? {} : { groups: m.groups.map((g) => ({ id: g.id, label: g.label, items: g.items })),
    hidden: m.hidden, shown: m.shown };
  try {
    const r = await fetch("/api/sidebar", { method: "POST", credentials: "same-origin", headers: jsonHeaders, body: JSON.stringify(body) });
    if (r.status === 401) { location.replace(`/login?reason=${signOutReason()}`); return; }
    const res = await r.json();
    state.data.sidebar = res.sidebar;
    state.navMsg = res.saved ? "Saved" : "Saved until restart (data folder is read-only)";
  } catch (e) {
    state.navMsg = "Could not save, check the connection";
  }
  renderNav();
  render();
  const turnedOff = Object.values(body.hidden || {}).includes("off");
  if (turnedOff || m === null) load(true); // stop/start polling right away
}

function toggleCustomize(on = !state.customizing) {
  state.customizing = on;
  state.navMsg = "";
  state.navMenu = null;
  state.navReset = false;
  document.body.classList.toggle("customizing", on);
  renderNav();
}

function removeItem(id, mode) {
  const m = navModel();
  m.hidden[id] = mode;
  m.shown = m.shown.filter((x) => x !== id);
  state.navMenu = null;
  saveSidebar(m);
}

function addItem(id) {
  const m = navModel();
  delete m.hidden[id];
  if (!m.shown.includes(id)) m.shown.push(id);
  saveSidebar(m);
}

function readNavDom() {
  const m = navModel();
  m.groups = [...$("nav").querySelectorAll(".nav-edit-group")].map((g) => ({
    id: g.dataset.gid, label: g.querySelector(".nav-edit-name").value.trim() || "Group",
    items: [...g.querySelectorAll(":scope > .nav-edit-list > .nav-edit-row")].map((r) => r.dataset.item),
  }));
  // Pages that are hidden aren't in the DOM: keep them in their current group so they come back there.
  const old = navModel();
  for (const og of old.groups) {
    for (const it of og.items) {
      if (m.groups.some((g) => g.items.includes(it))) continue;
      (m.groups.find((g) => g.id === og.id) || m.groups[0])?.items.push(it);
    }
  }
  return m;
}

function renderNavEdit() {
  const nav = $("nav");
  const m = navModel();
  const ownsTxt = (id) => (OWNS[id] || []).length;
  const menu = (id) => {
    if (state.navMenu !== id) return null;
    const off = ownsTxt(id);
    const usedBy = { compute: " VMs and Drive use Proxmox data too.", backups: " VMs and Drive use backup data too.",
      network: " UniFi Drive uses UniFi Network data too." }[id] || "";
    return h("div", { class: "nav-edit-menu" },
      h("button", { type: "button", class: "btn small ghost", onclick: () => removeItem(id, "hide") },
        icon("eyeoff"), h("span", {}, h("b", { text: "Hide from the menu" }), h("small", { text: "Alerts, updates and Overview tiles keep working." }))),
      off ? h("button", { type: "button", class: "btn small ghost", onclick: () => removeItem(id, "off") },
        icon("power"), h("span", {}, h("b", { text: "Turn off" }), h("small", { text: `Stop checking it: no data, alerts or updates.${usedBy}` }))) : null,
      h("button", { type: "button", class: "btn small ghost cancel", text: "Cancel", onclick: () => { state.navMenu = null; renderNav(); } }));
  };
  const row = (id) => h("div", { class: "nav-edit-row", "data-item": id },
      h("div", { class: "nav-edit-line" },
        h("span", { class: "drag-h", title: "Drag to move", "data-drag": "item" }, icon("grip")),
        icon(itemIcon(id)), h("span", { class: "nav-edit-label", text: itemLabel(id) }),
        id === "overview" ? null : h("button", { type: "button", class: "nav-edit-x", title: `Remove ${itemLabel(id)}`, "aria-label": `Remove ${itemLabel(id)}`,
          onclick: () => { state.navMenu = state.navMenu === id ? null : id; renderNav(); } }, icon("x"))),
      menu(id));
  const groups = m.groups.map((g) => {
    const items = g.items.filter((id) => visible(id, m));
    const name = h("input", { class: "nav-edit-name", value: g.label, maxlength: "24", "aria-label": "Group name" });
    name.addEventListener("change", () => saveSidebar(readNavDom()));
    name.addEventListener("keydown", (e) => { if (e.key === "Enter") name.blur(); });
    const empty = !g.items.length;
    return h("div", { class: "nav-edit-group", "data-gid": g.id },
      h("div", { class: "nav-edit-head" },
        h("span", { class: "drag-h", title: "Drag to move the group", "data-drag": "group" }, icon("grip")), name,
        empty ? h("button", { type: "button", class: "nav-edit-x", title: "Delete empty group", "aria-label": "Delete empty group",
          onclick: () => { const mm = readNavDom(); mm.groups = mm.groups.filter((x) => x.id !== g.id); saveSidebar(mm); } }, icon("x")) : null),
      h("div", { class: "nav-edit-list", "data-gid": g.id }, ...items.map((id) => row(id)),
        items.length ? null : h("div", { class: "nav-edit-empty", text: "Drag pages here" })));
  });
  const hiddenList = m.groups.flatMap((g) => g.items)
    .filter((id, i, a) => a.indexOf(id) === i && id !== "overview")
    .filter((id) => !visible(id, m));
  const tag = { hide: "hidden", off: "turned off", setup: "not set up" };
  const addNew = h("button", { type: "button", class: "btn small ghost", onclick: () => {
    const mm = readNavDom();
    let n = 1;
    while (mm.groups.some((g) => g.id === `group-${n}`)) n += 1;
    mm.groups.push({ id: `group-${n}`, label: "New group", items: [] });
    saveSidebar(mm);
  } }, icon("plus"), h("span", { text: "New group" }));
  const reset = h("button", { type: "button", class: `btn small ghost ${state.navReset ? "danger" : ""}`,
    text: state.navReset ? "Click again to reset" : "Reset to default",
    onclick: () => { if (state.navReset) { state.navReset = false; saveSidebar(null); } else { state.navReset = true; renderNav(); } } });
  nav.replaceChildren(
    h("div", { class: "nav-edit-top" }, h("b", { text: "Customize sidebar" }),
      h("button", { type: "button", class: "btn small", text: "Done", onclick: () => toggleCustomize(false) })),
    h("p", { class: "nav-edit-hint", text: "Drag pages and groups to reorder. Rename a group by clicking its name." }),
    h("div", { class: "nav-edit-groups" }, ...groups),
    h("div", { class: "nav-edit-actions" }, addNew, reset),
    hiddenList.length ? h("div", { class: "nav-label", text: "Add a section" }) : null,
    ...hiddenList.map((id) => h("div", { class: "nav-edit-add" }, icon(itemIcon(id)),
      h("span", { class: "nav-edit-label", text: itemLabel(id) }), h("span", { class: `tag ${pageState(id, m)}`, text: tag[pageState(id, m)] }),
      h("button", { type: "button", class: "nav-edit-plus", title: `Add ${itemLabel(id)}`, "aria-label": `Add ${itemLabel(id)}`,
        onclick: () => addItem(id) }, icon("plus")))),
    state.navMsg ? h("div", { class: "nav-edit-msg", role: "status", text: state.navMsg }) : null);
}

// Pointer-based dragging in customise mode (works with mouse, pen and touch).
let navDrag = null;
document.addEventListener("pointerdown", (e) => {
  if (!state.customizing || e.button !== 0) return;
  const handle = e.target.closest("#nav [data-drag]");
  if (!handle) return;
  const kind = handle.dataset.drag;
  const el = handle.closest(kind === "group" ? ".nav-edit-group" : ".nav-edit-row");
  if (!el) return;
  e.preventDefault();
  navDrag = { kind, el, moved: false };
  el.classList.add("dragging");
});
document.addEventListener("pointermove", (e) => {
  if (!navDrag) return;
  const under = document.elementFromPoint(e.clientX, e.clientY);
  if (!under) return;
  const { kind, el } = navDrag;
  const place = (target, container) => {
    const r = target.getBoundingClientRect();
    container.insertBefore(el, e.clientY > r.top + r.height / 2 ? target.nextSibling : target);
    navDrag.moved = true;
  };
  if (kind === "group") {
    const g = under.closest(".nav-edit-group");
    if (g && g !== el) place(g, g.parentElement);
  } else {
    const r = under.closest(".nav-edit-list > .nav-edit-row");
    if (r && r !== el && !el.contains(r)) { place(r, r.parentElement); return; }
    const list = under.closest(".nav-edit-list") || under.closest(".nav-edit-group")?.querySelector(".nav-edit-list");
    if (list && el.parentElement !== list && !list.querySelector(":scope > .nav-edit-row")) {
      list.querySelector(".nav-edit-empty")?.remove();
      list.append(el);
      navDrag.moved = true;
    }
  }
});
document.addEventListener("pointerup", () => {
  if (!navDrag) return;
  navDrag.el.classList.remove("dragging");
  const moved = navDrag.moved;
  navDrag = null;
  if (moved) saveSidebar(readNavDom());
});

function tickUpdated() {
  const el = $("updated");
  if (!state.lastOk) return;
  const stale = Date.now() / 1000 - state.lastOk > (state.data?.refresh || 30) * 3;
  el.replaceChildren(h("span", { class: `pulse-dot ${stale ? "stale" : ""}` }),
    h("span", { class: "txt", text: `Updated ${ago(state.lastOk)}` }));
}

/* ============================================================ data */
async function load(force = false) {
  if (state.loading) return;
  state.loading = true;
  $("refresh-btn").classList.add("spin");
  try {
    const r = await fetch(`/api/data${force ? "?force=true" : ""}`, { credentials: "same-origin" });
    if (r.status === 401) { location.replace(`/login?reason=${signOutReason()}`); return; }
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    state.data = await r.json();
    state.lastOk = state.data.generated;
    recordHistory();
    $("site-name").textContent = state.data.site;
    $("crumb").textContent = state.data.site;
    document.title = state.data.site;
    $("avatar").textContent = (state.data.user || "·").slice(0, 1).toUpperCase();
    applyLogo(state.data.logo);
    $("sidebar-foot").textContent = `Labsight v${state.data.version} · refresh ${state.data.refresh}s`;
    renderNav();
    if (state.view !== "notes" || !state.notes) render();
  } catch (e) {
    $("updated").replaceChildren(h("span", { class: "pulse-dot stale" }), h("span", { class: "txt", text: "Connection problem" }));
  } finally {
    state.loading = false;
    $("refresh-btn").classList.remove("spin");
    tickUpdated();
  }
}

function recordHistory() {
  const px = src("proxmox");
  for (const n of px?.nodes || []) {
    const arr = (state.history[n.name] ||= []);
    arr.push(n.cpu || 0);
    if (arr.length > 40) arr.shift();
  }
}

const src = (name) => state.data?.sources?.[name]?.data || null;

/* ---------- setup guides for sections that aren't connected yet */
const README = "https://github.com/ojplayerone/labsight#";
const GUIDES = {
  proxmox: { title: "Connect Proxmox VE", anchor: "read-only-credentials-for-each-source", steps: [
    "In Proxmox: Datacenter → Permissions → Users → Add: dashboard@pve (realm Proxmox VE, no password needed).",
    "API Tokens → Add: user dashboard@pve, token ID dash, Privilege Separation on. Copy the secret.",
    "Permissions → Add both the user and the token on path / with role PVEAuditor (read-only)."],
    config: "proxmox:\n  url: https://<PROXMOX_IP>:8006\n  token: ${PROXMOX_TOKEN}\n  verify_tls: false",
    env: "PROXMOX_TOKEN=dashboard@pve!dash=<SECRET>" },
  pbs: { title: "Connect Proxmox Backup Server", anchor: "read-only-credentials-for-each-source", steps: [
    "In PBS: Configuration → Access Control → User Management → Add: dashboard@pbs.",
    "API Token → Add: user dashboard@pbs, token name dash. Copy the secret.",
    "Permissions → Add for the user and the token: DatastoreAudit on /datastore, and Audit on / with Propagate off."],
    config: "pbs:\n  url: https://<PBS_IP>:8007\n  token: ${PBS_TOKEN}\n  verify_tls: false",
    env: "PBS_TOKEN=dashboard@pbs!dash:<SECRET>" },
  portainer: { title: "Connect Portainer", anchor: "read-only-credentials-for-each-source", steps: [
    "In Portainer: Administration → Users → Add a standard (non-admin) user dashboard.",
    "Environments → open your environment → give the dashboard user access.",
    "For each stack: Access control → Restricted → add dashboard (a standard user only sees shared stacks).",
    "Log in as dashboard → My account → Access tokens → Add. Copy the token. Repeat per Portainer instance."],
    config: "portainer:\n  - name: docker-host\n    url: https://<PORTAINER_IP>:9443\n    api_key: ${PORTAINER1_API_KEY}\n    verify_tls: false",
    env: "PORTAINER1_API_KEY=<TOKEN>" },
  unifi: { title: "Connect UniFi", anchor: "read-only-credentials-for-each-source", steps: [
    "In UniFi Network: Settings → Integrations (Control Plane) → Create API Key. One key covers Network and Protect.",
    "The key carries the rights of the admin who made it; Labsight only reads. Keep it in .env only."],
    config: "unifi:\n  url: https://<CONSOLE_IP>\n  api_key: ${UNIFI_API_KEY}\n  verify_tls: false\n  site: default",
    env: "UNIFI_API_KEY=<KEY>" },
  protect: { title: "Connect UniFi Protect", anchor: "read-only-credentials-for-each-source", steps: [
    "Protect uses the UniFi console and API key from the unifi: section. Set that up first.",
    "Then add an empty protect: section."],
    config: "protect: {}", env: "" },
  homeassistant: { title: "Connect Home Assistant", anchor: "home-assistant-push", steps: [
    "Create a shared secret on the Labsight host: docker compose run --rm --no-deps dashboard python -m app.cli push-secret",
    "In Home Assistant, save deploy/homeassistant/labsight.yaml as /config/packages/labsight.yaml and load packages in configuration.yaml.",
    "Add labsight_push_url and labsight_push_auth to Home Assistant's secrets.yaml, check the configuration and restart.",
    "Labsight then needs no Home Assistant account or token at all."],
    config: "homeassistant:\n  url: http://<HA_IP>:8123\n  push_token: ${HA_PUSH_TOKEN}\n  push_from: [<HA_IP>/32]",
    env: "HA_PUSH_TOKEN=<SECRET FROM push-secret>" },
  github: { title: "Connect GitHub", anchor: "read-only-credentials-for-each-source", steps: [
    "On GitHub: Settings → Developer settings → Fine-grained tokens → Generate new token.",
    "Repository access: Only select repositories. Permissions, all Read-only: Actions, Contents, Dependabot alerts, Metadata, Pull requests."],
    config: "github:\n  token: ${GITHUB_TOKEN}\n  repos: [<you>/<repo>]", env: "GITHUB_TOKEN=<github_pat_...>" },
  websites: { title: "Add your websites", anchor: "websites", steps: [
    "List the public sites you run. Labsight checks each one from this host: up/down, response time, TLS certificate expiry and security headers. No token needed for that.",
    "Optional: github: <you>/<repo> shows the site's CI (uses the token from the github: section; give that token access to the repo).",
    "Optional, for Cloudflare-hosted sites: create a read-only API token (My Profile → API Tokens → Custom token) with Account: Workers Scripts Read (+ a read-only Registrar permission if offered, for domain expiry), and Zone: Zone Read and Analytics Read, limited to your account and the site's zone. It shows the latest deploy, domain expiry/auto-renew and 24 h traffic."],
    config: "websites:\n  cloudflare:                       # optional\n    token: ${CLOUDFLARE_API_TOKEN}\n    account_id: <ACCOUNT_ID>\n  sites:\n    - name: example.com\n      url: https://example.com\n      redirects: [https://www.example.com]   # optional: should 301 to url\n      github: <you>/<website-repo>          # optional\n      worker: <worker-name>                 # optional (Cloudflare Workers)",
    env: "CLOUDFLARE_API_TOKEN=<read-only token>" },
  mcp: { title: "Connect labsight-mcp", anchor: "mcp", steps: [
    "Needs labsight-mcp 0.2.0+ running on the same Docker host (github.com/ojplayerone/labsight-mcp).",
    "In labsight-mcp's folder, create a stats token without printing it: grep -q '^MCP_STATS_TOKEN=' .env || echo \"MCP_STATS_TOKEN=$(openssl rand -base64 36 | tr -d '/+=' | cut -c1-48)\" >> .env, then docker compose up -d.",
    "Copy that MCP_STATS_TOKEN= line into Labsight's .env. It only opens the call counts, never the MCP tools."],
    config: "mcp:\n  url: http://mcp:8765          # labsight-mcp on the Docker network\n  token: ${MCP_STATS_TOKEN}\n  # auth_alert: 5               # warn at this many failed tokens per hour",
    env: "MCP_STATS_TOKEN=<same value as in labsight-mcp's .env>" },
  services: { title: "Add your services", anchor: "configuration-reference", steps: [
    "List the web apps you want as tiles with an up/down check. No token needed."],
    config: "services:\n  - { name: Proxmox, url: \"https://<IP>:8006\", group: Infrastructure, icon: server }\n  - { name: Jellyfin, url: \"http://<IP>:8096\", group: Media, icon: play }",
    env: "" },
};

function setupGuide(name, label) {
  const g = GUIDES[name];
  if (!g) return h("div", { class: "banner info" }, icon("link"), h("span", { text: `${label} is not connected yet.` }));
  const copy = (txt) => {
    const b = h("button", { type: "button", class: "btn small ghost", text: "Copy" });
    b.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(txt); b.textContent = "Copied"; } catch (e) { b.textContent = "Select and copy"; }
      setTimeout(() => { b.textContent = "Copy"; }, 1500);
    });
    return b;
  };
  const block = (title, txt, file) => h("div", { class: "guide-block" },
    h("div", { class: "guide-block-head" }, h("b", { text: title }), h("span", { class: "sub", text: file }), copy(txt)),
    h("pre", { class: "code", text: txt }));
  return h("div", { class: "card guide" },
    h("div", { class: "card-title" }, icon("link"), g.title, h("span", { class: "sub right", text: "not connected yet" })),
    h("p", { class: "muted", text: `Labsight only reads. Create a read-only credential, then add it on the server. Secrets go in .env and never into config.yaml, the browser or git.` }),
    h("ol", { class: "guide-steps" }, ...g.steps.map((t) => h("li", { text: t }))),
    block("config/config.yaml", g.config, "add this section"),
    g.env ? block(".env", g.env, "add this line (the file is chmod 600)") : null,
    h("div", { class: "guide-block" }, h("b", { text: "Apply" }), h("pre", { class: "code", text: "docker compose up -d" })),
    h("p", { class: "muted" }, "Full details: ", h("a", { href: README + g.anchor, target: "_blank", rel: "noopener noreferrer", text: "README" }),
      ". Don't need this section? Remove it with Customize sidebar."));
}

function banner(name, label) {
  const s = state.data?.sources?.[name];
  if (!s) {
    const conf = (state.data?.configured || []).includes(name);
    if (conf) {
      return h("div", { class: "banner info" }, icon("power"),
        h("span", { text: `${label} is turned off in the sidebar. Use Customize sidebar → Add a section to turn it back on.` }));
    }
    if (state.view === "overview") {
      return h("div", { class: "banner info" }, icon("link"), h("span", { text: `${label} is not connected yet.` }));
    }
    return setupGuide(name, label);
  }
  if (!s.ok) {
    return h("div", { class: "banner crit" }, icon("octagon"),
      h("span", { text: `${label}: ${s.error}${s.data ? ` — showing data from ${ago(s.fetched)}` : ""}` }));
  }
  return null;
}

/* ============================================================ widgets */
function ring(f, label, valueText) {
  const r = 34, c = 2 * Math.PI * r;
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 84 84");
  const mk = (cls, off) => {
    const ci = document.createElementNS(NS, "circle");
    ci.setAttribute("cx", 42); ci.setAttribute("cy", 42); ci.setAttribute("r", r);
    ci.setAttribute("class", cls);
    if (off !== undefined) { ci.setAttribute("stroke-dasharray", c); ci.setAttribute("stroke-dashoffset", off); }
    return ci;
  };
  svg.append(mk("trk"), mk(`val ${lvl(f)}`, c * (1 - Math.min(1, f))));
  return h("div", { class: "ring" }, svg, h("div", { class: "ring-label" }, h("b", { text: valueText ?? pct(f) }), h("span", { text: label })));
}

function meter(f, text, warn, crit) {
  return h("div", { class: "meter" },
    h("div", { class: "meter-track" }, h("div", { class: `meter-fill ${lvl(f, warn, crit)}`, style: { width: pct(f) } })),
    h("span", { class: "meter-val", text: text ?? pct(f) }));
}

function spark(values) {
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("class", "spark");
  svg.setAttribute("viewBox", "0 0 200 38");
  svg.setAttribute("preserveAspectRatio", "none");
  if (values.length < 2) return svg;
  const max = Math.max(0.25, ...values);
  const pts = values.map((v, i) => [(i / (values.length - 1)) * 200, 36 - (v / max) * 32]);
  const d = pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
  const area = document.createElementNS(NS, "path");
  area.setAttribute("class", "area"); area.setAttribute("d", `${d} L200,38 L0,38 Z`);
  const line = document.createElementNS(NS, "path");
  line.setAttribute("class", "line"); line.setAttribute("d", d);
  svg.append(area, line);
  return svg;
}

function kpi({ ico, tone = "", label, value, unit, foot, go }) {
  return h("div", { class: `card kpi ${go ? "link clickable" : ""}`, "data-key": label,
    onclick: go ? () => { if (!state.editing) location.hash = go; } : null },
    h("div", { class: "kpi-top" }, h("div", { class: `kpi-ico ${tone}` }, icon(ico)), label),
    h("div", { class: "kpi-val" }, value, unit ? h("small", { text: ` ${unit}` }) : null),
    h("div", { class: "kpi-foot", text: foot || "" }));
}

/* ---------- movable cards: layout saved on the server so it follows you between devices */
const quotaNote = (d) => (d.quota ? h("p", { class: "tiny muted", text: d.quota === "used" ? "Size of the backups at the last garbage collection, against your quota."
  : "The quota needs a finished garbage collection. Showing the whole disk until then." }) : null);
const keyed = (el, key) => { if (el) el.dataset.key = String(key); return el; };
function sortGrid(id, grid) {
  grid.dataset.sort = id;
  grid.classList.add("sortable");
  const order = state.layout[id];
  if (Array.isArray(order) && order.length) {
    const pos = new Map(order.map((k, i) => [k, i]));
    const kids = [...grid.children];
    kids.sort((a, b) => (pos.has(a.dataset.key) ? pos.get(a.dataset.key) : 1e6 + kids.indexOf(a))
      - (pos.has(b.dataset.key) ? pos.get(b.dataset.key) : 1e6 + kids.indexOf(b)));
    grid.append(...kids);
  }
  return grid;
}
async function saveLayout(id, order) {
  if (order.length) state.layout[id] = order; else delete state.layout[id];
  try {
    await fetch("/api/layout", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Requested-With": "homelab-dashboard" },
      body: JSON.stringify({ id, order }) });
  } catch (e) { /* keeps working locally */ }
}
let drag = null;
document.addEventListener("pointerdown", (e) => {
  if (!document.body.classList.contains("editing") || e.button !== 0) return;
  const card = e.target.closest(".sortable > [data-key]");
  if (!card || e.target.closest("input, button, select, textarea")) return;
  e.preventDefault();
  drag = { card, grid: card.parentElement, moved: false };
  card.classList.add("dragging");
  card.setPointerCapture?.(e.pointerId);
});
document.addEventListener("pointermove", (e) => {
  if (!drag) return;
  const under = document.elementFromPoint(e.clientX, e.clientY)?.closest(".sortable > [data-key]");
  if (!under || under === drag.card || under.parentElement !== drag.grid) return;
  const r = under.getBoundingClientRect();
  const sameRow = e.clientY > r.top && e.clientY < r.bottom;
  const after = sameRow ? e.clientX > r.left + r.width / 2 : e.clientY > r.top + r.height / 2;
  under.parentElement.insertBefore(drag.card, after ? under.nextSibling : under);
  drag.moved = true;
});
document.addEventListener("pointerup", () => {
  if (!drag) return;
  drag.card.classList.remove("dragging");
  if (drag.moved) saveLayout(drag.grid.dataset.sort, [...drag.grid.children].map((c) => c.dataset.key).filter(Boolean));
  drag = null;
});
document.addEventListener("click", (e) => {
  if (document.body.classList.contains("editing") && e.target.closest(".sortable a, .sortable img")) e.preventDefault();
}, true);
function setEditing(on) {
  state.editing = on;
  document.body.classList.toggle("editing", on);
  $("edit-btn").classList.toggle("on", on);
  $("edit-btn").title = on ? "Done editing" : "Edit layout";
  render();
}

// Tiles in even rows: e.g. 8 tiles -> 4 + 4 instead of 7 + 1.
const TILE_MIN = 170;
function kpiRow(...tiles) {
  const list = tiles.flat(Infinity).filter(Boolean);
  const el = h("div", { class: "grid g-kpi balanced", "data-n": list.length }, list);
  sortGrid(`${state.view}:tiles`, el);
  balance(el);
  return el;
}
function balance(el) {
  const n = Number(el.dataset.n) || 1;
  const width = ($("content")?.clientWidth || window.innerWidth) - 56;
  const maxCols = Math.max(1, Math.floor((width + 16) / (TILE_MIN + 16)));
  const rows = Math.ceil(n / maxCols);
  // At least 4 columns (when they fit), so 2-3 tiles don't stretch across the whole page.
  const cols = Math.max(Math.ceil(n / rows), Math.min(maxCols, 4));
  el.style.gridTemplateColumns = `repeat(${cols}, minmax(0, 1fr))`;
}
let resizeTimer;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => document.querySelectorAll(".g-kpi.balanced").forEach(balance), 120);
});
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

function section(title, tag, ...kids) {
  return h("div", { class: "section" },
    h("div", { class: "section-head" }, h("h2", { text: title }), tag ? h("span", { class: "tag", text: tag }) : null, h("span", { class: "spacer" })),
    ...kids);
}

function table(cols, rows, empty = "Nothing to show") {
  if (!rows.length) return h("div", { class: "empty" }, h("span", { text: empty }));
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, cols.map((c) => h("th", { text: c })))),
    h("tbody", {}, rows.map((r) => h("tr", {}, r.map((cell) => (cell instanceof Node && cell.tagName === "TD") ? cell : h("td", {}, cell)))))));
}

function searchBox(key, placeholder) {
  const input = h("input", { id: `search-${key}`, placeholder, value: state.q[key], type: "search", autocomplete: "off" });
  input.addEventListener("input", () => { state.q[key] = input.value; key === "notes" ? loadNotes() : render(); });
  return h("label", { class: "search" }, icon("search"), input);
}

function alertList(alerts, limit = 50) {
  if (!alerts.length) {
    return h("div", { class: "empty" }, h("div", { class: "big" }, icon("shieldcheck")),
      h("b", { text: "All clear" }), h("span", { class: "tiny", text: "No warnings from any source." }));
  }
  return h("div", { class: "alerts" }, alerts.slice(0, limit).map((a) =>
    h("div", { class: `alert ${a.level}` },
      h("div", { class: "ico" }, icon(a.level === "critical" ? "octagon" : "alert")),
      h("div", {}, h("div", { class: "src", text: a.source }), h("div", { class: "txt", text: a.text })))));
}

function nodeCard(n, guests) {
  const online = n.status === "online";
  const mine = guests.filter((g) => g.node === n.name);
  return h("div", { class: "card" },
    h("div", { class: "node-head" }, h("span", { class: `dot ${online ? "ok" : "crit"}` }),
      h("span", { class: "name", text: n.name }), h("span", { class: "right" },
        hist.button(n.name, ["cpu", "mem", "netin", "netout"].map((f) => `pve/node/${n.name}/${f}`), ""), pill(n.status))),
    h("div", { class: "node-body" },
      h("div", { class: "rings" }, ring(n.cpu, "CPU"), ring(frac(n.mem, n.maxmem), "RAM")),
      h("div", { class: "spark-wrap" }, h("div", { class: "tiny muted", text: "CPU trend" }), spark(state.history[n.name] || []))),
    h("div", { class: "node-stats mt" },
      h("div", { class: "kv" }, h("span", { text: "Memory" }), h("b", { text: `${bytes(n.mem)} of ${bytes(n.maxmem)}` })),
      h("div", { class: "kv" }, h("span", { text: "Guests" }), h("b", { text: `${mine.filter((g) => g.status === "running").length} running` })),
      h("div", { class: "kv" }, h("span", { text: "Uptime" }), h("b", { text: dur(n.uptime) }))));
}

/* ============================================================ views */
const VIEW_FN = {};

VIEW_FN.overview = () => {
  const d = state.data, px = src("proxmox"), pb = src("pbs"), pt = src("portainer"), uf = src("unifi"), ha = src("homeassistant"), sv = src("services");
  const crit = d.alerts.filter((a) => a.level === "critical").length, warn = d.alerts.length - crit;
  const healthCls = crit ? "crit" : warn ? "warn" : "ok";
  const healthTxt = crit ? `${crit} critical, ${warn} warning${warn === 1 ? "" : "s"}` : warn ? `${warn} warning${warn === 1 ? "" : "s"}` : "All systems operational";

  const tiles = [];
  if (px) {
    const on = px.nodes.filter((n) => n.status === "online").length;
    const run = px.guests.filter((g) => g.status === "running").length;
    tiles.push(kpi({ ico: "server", label: "Nodes", value: `${on}`, unit: `/ ${px.nodes.length}`, tone: on === px.nodes.length ? "" : "crit",
      foot: px.cluster.quorate ? `Cluster ${px.cluster.name || ""} quorate` : "No quorum!", go: "compute" }));
    tiles.push(kpi({ ico: "layers", tone: "teal", label: "Guests", value: `${run}`, unit: `/ ${px.guests.length}`,
      foot: `${px.ha.filter((x) => x.state === "started").length} HA started`, go: "compute" }));
  }
  const pr = src("protect");
  if (pr) {
    const cams = pr.devices.filter((x) => x.kind === "Camera");
    const on = cams.filter((x) => x.state === "online").length;
    tiles.push(kpi({ ico: "camera", tone: on === cams.length ? "teal" : "crit", label: "Cameras", value: `${on}`, unit: `/ ${cams.length}`,
      foot: `${plural(pr.devices.filter((x) => x.kind === "Sensor" && x.open).length, "sensor", "sensors")} open`, go: "protect" }));
  }
  if (pt) {
    const all = pt.instances.flatMap((i) => i.hosts.flatMap((x) => x.containers));
    tiles.push(kpi({ ico: "box", label: "Containers", value: `${all.filter((c) => c.state === "running").length}`, unit: `/ ${all.length}`,
      foot: `${pt.instances.length} Portainer host${pt.instances.length === 1 ? "" : "s"}`, go: "containers" }));
  }
  if (uf) {
    const on = uf.devices.filter((x) => x.state === "ONLINE").length;
    tiles.push(kpi({ ico: "network", tone: on === uf.devices.length ? "teal" : "warn", label: "UniFi devices", value: `${on}`, unit: `/ ${uf.devices.length}`,
      foot: `${uf.clients} clients connected`, go: "network" }));
  }
  {
    const units = allUps();
    for (const u of units) {
      const mins = typeof u.runtime_s === "number" ? Math.round(u.runtime_s / 60) : null;
      tiles.push(kpi({ ico: "battery", tone: !u.online ? "crit" : u.on_battery ? "crit" : (u.battery_pct ?? 100) < 50 ? "warn" : "ok",
        label: units.length > 1 ? u.name : u.on_battery ? "On battery" : "UPS", value: mins === null ? "–" : `${mins}`, unit: "min",
        foot: !u.online ? "can't be read" : [`${u.battery_pct ?? "–"}% battery`, typeof u.load_w === "number" ? `${Math.round(u.load_w)} W load` : null,
          u.on_battery ? "on battery" : "on mains"].filter(Boolean).join(" · "),
        go: uf ? "network" : "compute" }));
    }
  }
  if (pb) {
    const oldest = pb.backups.reduce((m, b) => Math.min(m, b.last || 0), Infinity);
    const ds = pb.datastores[0];
    const age = oldest === Infinity ? null : (Date.now() / 1000 - oldest) / 3600;
    tiles.push(kpi({ ico: "archive", tone: age !== null && age > 26 ? "warn" : "ok", label: "Backups",
      value: age === null ? "–" : `${Math.round(age)}`, unit: age === null ? "" : "h oldest",
      foot: ds ? `${pb.backups.length} guests · ${ds.store} ${pct(frac(ds.used, ds.total))} used` : "", go: "backups" }));
  }
  const gh = src("github");
  if (gh) {
    const withCi = gh.repos.filter((r) => r.ci);
    const ok = withCi.filter((r) => r.ci.conclusion === "success").length;
    tiles.push(kpi({ ico: "branch", tone: ok === withCi.length ? "ok" : "warn", label: "GitHub CI", value: `${ok}`, unit: `/ ${withCi.length}`,
      foot: `${gh.repos.reduce((s, r) => s + (r.open_prs || 0), 0)} open PR${gh.repos.reduce((s, r) => s + (r.open_prs || 0), 0) === 1 ? "" : "s"}`, go: "github" }));
  }
  const ws = src("websites");
  if (ws) {
    const up = ws.sites.filter((s) => s.http?.state === "up").length;
    const cmin = Math.min(...ws.sites.map((s) => s.cert?.days).filter((x) => typeof x === "number"));
    tiles.push(kpi({ ico: "globe", tone: up === ws.sites.length ? "ok" : "crit", label: "Websites", value: `${up}`, unit: `/ ${ws.sites.length} up`,
      foot: Number.isFinite(cmin) ? `TLS ${cmin} days left` : "", go: "websites" }));
  }
  const mc = src("mcp");
  if (mc) {
    const today = mc.per_day[new Date().toISOString().slice(0, 10)] || 0;
    const fails = mc.auth_failures?.last_24h || 0;
    tiles.push(kpi({ ico: "terminal", tone: fails ? "warn" : "teal", label: "AI assistant", value: `${today}`, unit: today === 1 ? "call today" : "calls today",
      foot: fails ? `${plural(fails, "failed login", "failed logins")} in 24 h` : `labsight-mcp ${mc.version}`, go: "mcp" }));
  }
  if (ha) {
    const alarm = ha.entities.find((e) => e.entity_id.startsWith("alarm_control_panel."));
    const people = ha.entities.filter((e) => e.entity_id.startsWith("person."));
    tiles.push(kpi({ ico: alarm && alarm.state.startsWith("armed") ? "lock" : "home", tone: alarm && alarm.state.startsWith("armed") ? "crit" : "ok",
      label: "Home", value: alarm ? alarm.state.replace(/_/g, " ") : `${ha.entity_count}`, unit: alarm ? "" : "entities",
      foot: people.length ? `${people.filter((p) => p.state === "home").length} of ${plural(people.length, "person", "people")} home` : `HA ${ha.version}`, go: "home" }));
  }

  const cluster = px
    ? section("Cluster", `${px.cluster.name || ""} · ${px.nodes.length} nodes`, sortGrid("overview:nodes", h("div", { class: "grid g-3" }, px.nodes.map((n) => keyed(nodeCard(n, px.guests), n.name)))))
    : h("div", { class: "section" }, banner("proxmox", "Proxmox"));
  const services = sv
    ? h("div", {}, h("div", { class: "section-head" }, h("h2", { text: "Services" }), h("span", { class: "tag", text: `${sv.services.filter((x) => x.state === "up").length}/${sv.services.length} up` })),
      sortGrid("overview:services", h("div", { class: "grid g-cards" }, sv.services.map((s) => keyed(svcTile(s), s.name)))))
    : h("div", {}, banner("services", "Service checks"));
  const name = d.user || "";

  return [
    h("div", { class: "hero" },
      h("div", {}, h("h2", { text: name ? `Welcome back, ${name}` : "Welcome back" }), h("p", { text: `Here's how ${d.site} is doing right now.` })),
      h("span", { class: "spacer" }),
      h("a", { class: `health ${healthCls}`, href: "#alerts", title: "Open Alerts" }, icon(crit ? "octagon" : warn ? "alert" : "shieldcheck"), healthTxt)),
    kpiRow(tiles),
    cluster,
    h("div", { class: "section" }, services),
  ];
};

// Power-on time, readable at a glance: "259 h · 11 d" under a year, "1.2 y · 438 d" after; exact hours on hover.
function powerOnText(hours) {
  if (typeof hours !== "number" || hours < 0) return "–";
  const days = Math.floor(hours / 24);
  if (hours < 48) return `${hours} h`;
  if (hours < 8766) return `${hours.toLocaleString()} h · ${days} d`;
  return `${(hours / 8766).toFixed(1)} y · ${days.toLocaleString()} d`;
}
function powerOn(hours) {
  if (typeof hours !== "number") return "–";
  return h("span", { class: "nowrap", title: `${hours.toLocaleString()} hours (${(hours / 24).toFixed(1)} days)`, text: powerOnText(hours) });
}

// S.M.A.R.T. per physical disk (source "disks", checked every 30 min).
function disksSection(title = "Disks") {
  const entry = state.data?.sources?.disks;
  if (!entry) return null;
  const list = entry.data?.disks || [];
  const bad = (d) => (d.health && !["PASSED", "OK", "UNKNOWN"].includes(d.health)) || d.critical_warning || d.media_errors
    || d.reallocated || d.pending || d.uncorrectable;
  const used = (d) => (typeof d.used_pct === "number" ? d.used_pct : typeof d.life_left_pct === "number" ? 100 - d.life_left_pct : null);
  const problems = list.filter((d) => d.error || bad(d) || used(d) >= 80 || d.temp_c >= 70).length;
  const num = (v, unit = "") => (typeof v === "number" ? `${v.toLocaleString()}${unit}` : "–");
  const errs = (d) => {
    const n = (d.media_errors || 0) + (d.reallocated || 0) + (d.pending || 0) + (d.uncorrectable || 0);
    return n ? pill(String(n), "crit") : h("span", { class: "muted", text: "0" });
  };
  const temp = (t) => (typeof t === "number" ? h("span", { class: t >= 70 ? "t-crit" : t >= 60 ? "t-warn" : "", text: `${t} °C` }) : "–");
  const diskKey = (d) => `disk/${d.node}/${String(d.dev || d.serial || "disk").replace(/^\/dev\//, "")}`;
  const rows = list.map((d) => d.error ? [d.node, h("span", { class: "muted", text: d.error }), "", "", "", "", "", "", "", ""] : [
    d.node,
    h("div", { class: "disk-name" }, h("b", { text: d.model || d.type }), h("small", { class: "mono", text: `${d.dev} · ${bytes(d.size)}` })),
    d.used_for || "–",
    pill(d.health === "PASSED" || d.health === "OK" ? "healthy" : d.health.toLowerCase(), bad(d) ? "crit" : d.health === "UNKNOWN" ? "off" : "ok"),
    typeof used(d) === "number" ? meter(used(d) / 100, `${used(d)}%`, 0.8, 1) : "–",
    temp(d.temp_c),
    powerOn(d.power_on_hours),
    num(d.unsafe_shutdowns),
    errs(d),
    hist.button(`${d.node} ${d.model || d.dev}`, [`${diskKey(d)}/temp`, `${diskKey(d)}/wear`], ""),
  ]);
  return section(title, entry.ok === false ? "can't read S.M.A.R.T." : problems ? `${problems} need attention` : `${list.length} healthy · S.M.A.R.T.`,
    h("div", { class: "card flush" }, table(["Node", "Disk", "Used for", "Health", "Life used", "Temp", "Power-on", "Unsafe shutdowns", "Errors", ""],
      rows, entry.ok === false ? `Can't read disk health: ${entry.error}` : "No physical disks reported")));
}

// UniFi Drive (UNAS): pool / RAID / cache line + one row per bay and cache slot (source "unas").
function unasSection() {
  const entry = state.data?.sources?.unas;
  if (!entry) return null;
  const d = entry.data || {};
  const pools = d.pools || [], disks = d.disks || [];
  const okState = (s) => ["optimal", "normal", "healthy"].includes(s);
  const bad = (x) => !okState(x.state) || x.risks?.length || x.bad_sectors || x.uncorrectable;
  const human = (s) => String(s || "–").replace(/([a-z])([A-Z])/g, "$1 $2").toLowerCase();
  const poolCards = pools.map((p) => {
    const g = p.raid?.[0] || {};
    const degraded = typeof g.can_lose === "number" && typeof g.expected_can_lose === "number" && g.can_lose < g.expected_can_lose;
    const poolOk = p.status === "fullyOperational";
    return h("div", { class: "card unas-pool" },
      h("div", { class: "unas-pool-row" },
        h("b", { text: `Pool ${p.number ?? ""}` }),
        pill(poolOk ? "fully operational" : human(p.status), poolOk ? "ok" : "crit"),
        h("span", { text: `${String(g.level || "").toUpperCase()} · survives ${g.can_lose ?? "?"} drive failure${g.can_lose === 1 ? "" : "s"}` }),
        degraded ? pill(`degraded (expected ${g.expected_can_lose})`, "warn") : null,
        p.cache ? h("span", { class: "muted", text: `SSD cache ${human(p.cache.mode)} · ${human(p.cache.status)}` }) : null,
        p.scrub ? h("span", { class: "muted", text: `last scrub ${human(p.scrub.last || p.scrub.status)}` }) : null),
      p.capacity ? meter(p.usage / p.capacity, `${bytes(p.usage)} of ${bytes(p.capacity)}`, 0.8, 0.9) : null);
  });
  const rows = disks.map((x) => [
    x.cache ? `Cache ${x.slot}` : `Bay ${x.slot}`,
    h("div", { class: "disk-name" }, h("b", { text: x.model || x.type }), h("small", { class: "mono", text: `${x.type} · ${bytes(x.size)}${x.hot_spare ? " · hot spare" : ""}` })),
    pill(okState(x.state) ? "healthy" : human(x.state), bad(x) ? "crit" : "ok"),
    typeof x.life_left_pct === "number" ? meter((100 - x.life_left_pct) / 100, `${100 - x.life_left_pct}%`, 0.7, 0.9) : h("span", { class: "muted", text: "n/a (HDD)" }),
    typeof x.temp_c === "number" ? h("span", { class: x.temp_c >= (x.type === "HDD" ? 58 : 80) ? "t-crit" : x.temp_c >= (x.type === "HDD" ? 50 : 70) ? "t-warn" : "", text: `${x.temp_c} °C` }) : "–",
    powerOn(x.power_on_hours),
    (x.bad_sectors || x.uncorrectable) ? pill(`${(x.bad_sectors || 0) + (x.uncorrectable || 0)}`, "crit") : h("span", { class: "muted", text: "0" }),
    x.risks?.length ? pill(x.risks.join(", "), "crit") : h("span", { class: "muted", text: "none" }),
  ]);
  const problems = disks.filter(bad).length + pools.filter((p) => p.status !== "fullyOperational").length;
  return section("UniFi Drive (UNAS)", entry.ok === false ? "can't read UniFi Drive" : problems ? `${problems} need attention` : `${disks.length} healthy`,
    ...poolCards,
    h("div", { class: "card flush" }, table(["Slot", "Drive", "Health", "Life used", "Temp", "Power-on", "Bad sectors", "Risk"],
      rows, entry.ok === false ? `Can't read UniFi Drive: ${entry.error}` : "No drives reported")));
}

VIEW_FN.disks = () => {
  const entry = state.data?.sources?.disks;
  const uEntry = state.data?.sources?.unas;
  const uDisks = uEntry?.data?.disks || [];
  const list = [...(entry?.data?.disks || []).filter((d) => !d.error), ...uDisks];
  if (!entry && !uEntry) return [h("div", { class: "card" }, h("p", { text: "Disk health needs Proxmox (proxmox.smart) or UniFi Drive (unas) in config.yaml." }))];
  const used = (d) => (typeof d.used_pct === "number" ? d.used_pct : typeof d.life_left_pct === "number" ? 100 - d.life_left_pct : null);
  const al = (state.data.alerts || []).filter((a) => a.source === "disks" || a.source === "unas");
  const crit = al.filter((a) => a.level === "critical").length, warn = al.filter((a) => a.level === "warning").length;
  const temps = list.map((d) => d.temp_c).filter((t) => typeof t === "number");
  const wear = list.map(used).filter((u) => typeof u === "number");
  const unsafe = list.reduce((n, d) => n + (d.unsafe_shutdowns || 0), 0);
  const hot = temps.length ? Math.max(...temps) : null, worn = wear.length ? Math.max(...wear) : null;
  return [
    kpiRow(
      kpi({ ico: "disk", tone: crit ? "crit" : warn ? "warn" : "ok", label: "Disks", value: crit || warn ? `${crit + warn}` : "Healthy",
        unit: crit || warn ? (crit + warn === 1 ? "problem" : "problems") : "",
        foot: `${list.length} drives · ${[entry ? `${new Set((entry.data?.disks || []).map((d) => d.node)).size} nodes` : "", uEntry ? "UNAS" : ""].filter(Boolean).join(" + ")}` }),
      kpi({ ico: "thermometer", tone: hot >= 70 ? "crit" : hot >= 60 ? "warn" : "teal", label: "Hottest", value: hot == null ? "–" : `${hot}`, unit: "°C", foot: "NVMe warn 70 · HDD warn 50" }),
      kpi({ ico: "gauge", tone: worn >= 80 ? "warn" : "teal", label: "Most worn", value: worn == null ? "–" : `${worn}%`, foot: "of rated life used" }),
      kpi({ ico: "power", tone: "teal", label: "Unsafe shutdowns", value: `${unsafe.toLocaleString()}`, foot: "Proxmox disks · power cuts, hard resets" })),
    al.length ? section("Disk alerts", `${al.length} open`, alertList(al)) : null,
    disksSection("Proxmox nodes"),
    unasSection(),
  ];
};

VIEW_FN.compute = () => {
  const px = src("proxmox");
  const b = banner("proxmox", "Proxmox");
  if (!px) return [b];
  const cpuUsed = px.nodes.reduce((s, n) => s + n.cpu * n.maxcpu, 0), cpuMax = px.nodes.reduce((s, n) => s + n.maxcpu, 0);
  const memUsed = px.nodes.reduce((s, n) => s + n.mem, 0), memMax = px.nodes.reduce((s, n) => s + n.maxmem, 0);
  const replFail = px.replication.filter((r) => r.fail_count).length;
  const byStore = {};
  for (const s of px.storage) (byStore[s.storage] ||= []).push(s);
  const guestName = Object.fromEntries(px.guests.map((g) => [String(g.vmid), g.name]));

  return [
    b,
    kpiRow(
      kpi({ ico: "shieldcheck", tone: px.cluster.quorate ? "ok" : "crit", label: "Cluster", value: px.cluster.quorate ? "Quorate" : "No quorum", foot: `${px.cluster.name || ""} · config v${px.cluster.version ?? "?"}` }),
      kpi({ ico: "cpu", label: "Cluster CPU", value: pct(frac(cpuUsed, cpuMax)), foot: `${cpuMax} threads total` }),
      kpi({ ico: "layers", tone: "teal", label: "Cluster memory", value: pct(frac(memUsed, memMax)), foot: `${bytes(memUsed)} of ${bytes(memMax)}` }),
      kpi({ ico: "replicate", tone: replFail ? "warn" : "ok", label: "Replication", value: `${px.replication.length - replFail}`, unit: `/ ${px.replication.length} OK`, foot: "jobs across all nodes" }),
      kpi({ ico: "monitor", tone: "teal", label: "Guests", value: `${px.guests.filter((g) => g.status === "running").length}`, unit: `/ ${px.guests.length}`, foot: "running · see VMs", go: "vms" })),
    src("unifi") ? null : upsSection(),   // normally on the UniFi Network page
    section("Nodes", null, sortGrid("compute:nodes", h("div", { class: "grid g-3" }, px.nodes.map((n) => keyed(nodeCard(n, px.guests), n.name)))),
      limitsNote("node")),
    section("Storage", null, sortGrid("compute:storage", h("div", { class: "grid g-3" }, Object.entries(byStore).map(([name, list]) =>
      keyed(h("div", { class: "card" },
        h("div", { class: "card-title" }, icon("disk"), name, h("span", { class: "sub", text: list[0].shared ? "shared" : list[0].plugin || "" }),
          hist.button(name, (list[0].shared ? [`storage/${name}`] : list.map((s) => `storage/${name}/${s.node}`))
            .flatMap((k) => [`${k}/used_pct`, `${k}/used`]).slice(0, 12), "")),
        h("div", { class: "stack" }, list.map((s) => h("div", {},
          h("div", { class: "meter-label" }, h("span", { text: s.shared ? "all nodes" : s.node }), h("b", { text: `${bytes(s.disk)} / ${bytes(s.maxdisk)}` })),
          meter(frac(s.disk, s.maxdisk), undefined, 0.75, 0.85))))), name))))),
    state.data?.sources?.disks ? h("a", { href: "#disks", class: "card disk-link" }, icon("disk"),
      h("span", { text: "Disk health (S.M.A.R.T.) has its own page" }), icon("chevron")) : null,
    section("Replication", replFail ? `${replFail} failing` : "all healthy",
      h("div", { class: "card flush" }, table(["Job", "Guest", "Target", "Last sync", "Status"], px.replication.map((r) => [
        h("span", { class: "mono", text: r.id }), `${r.guest} ${guestName[String(r.guest)] || ""}`, r.target, ago(r.last_sync),
        r.fail_count ? h("span", { title: r.error }, pill(`failed ×${r.fail_count}`, "crit")) : pill("OK", "ok"),
      ]), "No replication jobs"))),
  ];
};

VIEW_FN.backups = () => {
  const pb = src("pbs");
  const b = banner("pbs", "Proxmox Backup Server");
  if (!pb) return [b];
  const names = Object.fromEntries((src("proxmox")?.guests || []).map((g) => [String(g.vmid), g.name]));
  const maxAge = (state.data?.limits?.backup_hours || 26) * 3600;
  return [
    b,
    h("div", { class: "grid g-3" }, pb.datastores.map((d) => h("div", { class: "card" },
      h("div", { class: "card-title" }, icon("archive"), d.store, h("span", { class: "sub", text: "datastore" })),
      h("div", { class: "node-body" }, ring(frac(d.used, d.total), "used"),
        h("div", { class: "node-stats" },
          h("div", { class: "kv" }, h("span", { text: "Used" }), h("b", { text: bytes(d.used) })),
          h("div", { class: "kv" }, h("span", { text: "Free" }), h("b", { text: bytes(d.avail) })),
          h("div", { class: "kv" }, h("span", { text: d.quota === "used" ? "Quota" : "Total" }), h("b", { text: bytes(d.total) })),
          quotaNote(d),
          d.error ? h("div", { class: "kv" }, h("span", { text: "Error" }), h("b", { text: d.error })) : null))))),
    section("Backup groups", `${pb.backups.length} groups`,
      h("div", { class: "card flush" }, table(["Type", "ID", "Guest", "Last backup", "Snapshots", "Status"], pb.backups.map((x) => {
        const age = Date.now() / 1000 - (x.last || 0);
        return [
          h("span", { class: `type-badge ${x.type === "ct" ? "ct" : ""}`, text: (x.type || "").toUpperCase() }),
          h("span", { class: "mono", text: x.id }), names[x.id] || x.comment || h("span", { class: "muted", text: "–" }),
          h("span", { title: x.last ? new Date(x.last * 1000).toLocaleString() : "" }, ago(x.last)),
          h("td", { class: "num", text: x.count }),
          age > maxAge ? pill("overdue", "warn") : pill("OK", "ok"),
        ];
      }), "No backups yet"))),
    snapshotsSection(),
  ];
};

// Proxmox snapshots (source "snapshots", every 15 min): oldest first, old ones flagged.
function snapshotsSection() {
  const entry = state.data?.sources?.snapshots;
  if (!entry) return null;
  const maxDays = state.data?.limits?.snapshot_days;
  const list = (entry.data?.snapshots || []).filter((x) => !x.error);
  const now = Date.now() / 1000;
  const old = (x) => maxDays && x.time && now - x.time > maxDays * 86400;
  const nOld = list.filter(old).length;
  return section("Snapshots", entry.ok === false ? "can't list snapshots"
    : list.length ? `${list.length} on ${new Set(list.map((x) => x.vmid)).size} guest${new Set(list.map((x) => x.vmid)).size === 1 ? "" : "s"}${nOld ? ` · ${nOld} older than ${maxDays} days` : ""}` : "none",
    h("div", { class: "card flush" }, table(["Guest", "Snapshot", "Taken", "RAM", "Description", ""], list.map((x) => [
      h("div", { class: "cell-name" }, h("span", { class: `type-badge ${x.type === "CT" ? "ct" : ""}`, text: x.type }),
        h("span", { text: `${x.guest} ` }), h("span", { class: "muted mono", text: x.vmid })),
      h("span", { class: "mono", text: x.name }),
      h("span", { title: x.time ? new Date(x.time * 1000).toLocaleString() : "" }, ago(x.time)),
      x.ram ? pill("with RAM", "off") : h("span", { class: "muted", text: "–" }),
      x.description ? h("span", { class: "muted", text: x.description }) : h("span", { class: "muted", text: "–" }),
      old(x) ? pill(`older than ${maxDays} d`, "warn") : pill("OK", "ok"),
    ]), entry.ok === false ? `Can't list snapshots: ${entry.error}`
      : "No snapshots. Good: snapshots are for short-term safety before a change, not backups.")),
    h("p", { class: "tiny muted mt", text: maxDays
      ? `Snapshots older than ${maxDays} days raise a warning (proxmox.snapshot_max_age_days). Old snapshots keep growing and slow replication.`
      : "Old-snapshot alerts are off (proxmox.snapshot_max_age_days: 0)." }));
}

// Bytes/second pair, e.g. disk read/write or network in/out.
function bpsText(bps) {
  if (typeof bps !== "number" || !isFinite(bps)) return "–";
  if (bps < 1024) return `${Math.round(bps)} B/s`;
  const u = ["KB/s", "MB/s", "GB/s"];
  let v = bps / 1024, i = 0;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i += 1; }
  return `${v >= 100 ? v.toFixed(0) : v.toFixed(1)} ${u[i]}`;
}
function ioPair(a, b, la, lb) {
  if (typeof a !== "number" && typeof b !== "number") return h("span", { class: "muted", title: "needs two samples (one refresh)", text: "–" });
  return h("div", { class: "io-pair" },
    h("span", { title: la, text: `↓ ${bpsText(a)}` }), h("span", { title: lb, text: `↑ ${bpsText(b)}` }));
}

// The alert limits in force for a page (thresholds in config.yaml; see README).
function limitsNote(kind) {
  const L = state.data?.limits;
  if (!L) return null;
  const fmt = (l, k) => (l?.[k] == null || l[k] === false ? "off" : `>${l[k]}%`);
  const text = kind === "node"
    ? `Alerts: node CPU ${fmt(L.node, "cpu")} or memory ${fmt(L.node, "memory")} for ${L.node.for_minutes} min · storage >${L.storage}%.`
    : `Alerts: VM CPU ${fmt(L.vm, "cpu")} for ${L.vm.for_minutes} min, VM memory ${fmt(L.vm, "memory")} (VMs count page cache as used) · container CPU ${fmt(L.ct, "cpu")} or memory ${fmt(L.ct, "memory")} for ${L.ct.for_minutes} min.`;
  return h("p", { class: "tiny muted mt", text: `${text} Change them under thresholds: in config.yaml.` });
}

VIEW_FN.containers = () => {
  const pt = src("portainer");
  const b = banner("portainer", "Portainer");
  if (!pt) return [b];
  const q = state.q.containers.toLowerCase();
  const stoppedToggle = h("input", { type: "checkbox", id: "show-stopped" });
  stoppedToggle.checked = state.showStopped;
  stoppedToggle.addEventListener("change", () => { state.showStopped = stoppedToggle.checked; render(); });
  return [
    b,
    h("div", { class: "toolbar" }, searchBox("containers", "Filter by name, image or stack…"),
      h("label", { class: "toggle" }, stoppedToggle, "Show stopped")),
    pt.instances.map((inst) => {
      let host = "";
      try { host = new URL(inst.url).hostname; } catch (e) { /* ignore */ }
      const all = inst.hosts.flatMap((x) => x.containers);
      const rows = all.filter((c) => (state.showStopped || c.state === "running")
        && (!q || `${c.name} ${c.image} ${c.stack || ""}`.toLowerCase().includes(q)));
      return section(inst.name, `${all.filter((c) => c.state === "running").length}/${all.length} running`,
        inst.error ? h("div", { class: "banner crit" }, icon("octagon"), inst.error) : null,
        h("div", { class: "card flush" }, table(["Container", "Stack", "Image", "State", "Status", "Ports"], rows.map((c) => [
          h("div", { class: "cell-name" }, h("span", { class: `dot ${stateClass(c.state)}` }), c.name),
          c.stack ? h("span", { class: "chip", text: c.stack }) : h("span", { class: "muted", text: "–" }),
          h("span", { class: "mono muted", text: c.image }), pill(c.state), h("span", { class: "muted", text: c.status }),
          h("div", { class: "row" }, c.ports.map((p) => host
            ? h("a", { href: `${p === 443 || p === 8443 || p === 9443 ? "https" : "http"}://${host}:${p}`, target: "_blank", rel: "noopener noreferrer", class: "chip", text: p })
            : h("span", { class: "chip", text: p }))),
        ]), "No containers match")),
        h("div", { class: "tiny muted mt" }, h("a", { href: inst.url, target: "_blank", rel: "noopener noreferrer" }, "Open Portainer ", icon("external"))));
    }),
  ];
};


VIEW_FN.vms = () => {
  const px = src("proxmox");
  const b = banner("proxmox", "Proxmox");
  if (!px) return [b];
  const q = state.q.guests.toLowerCase();
  const lastBackup = {};
  for (const x of src("pbs")?.backups || []) lastBackup[String(x.id)] = x.last;
  const list = px.guests.filter((g) => (state.guestType === "all" || g.type === state.guestType)
    && (!q || `${g.vmid} ${g.name} ${g.node} ${g.status} ${g.type}`.toLowerCase().includes(q)));
  const vms = px.guests.filter((g) => g.type === "VM"), cts = px.guests.filter((g) => g.type === "CT");
  const run = (l) => l.filter((g) => g.status === "running").length;
  const vcpu = px.guests.reduce((s, g) => s + (g.maxcpu || 0), 0);
  const ram = px.guests.reduce((s, g) => s + (g.maxmem || 0), 0);
  const seg = h("div", { class: "seg" }, [["all", "All"], ["VM", "VMs"], ["CT", "Containers (LXC)"]].map(([k, label]) =>
    h("button", { class: state.guestType === k ? "on" : "", type: "button", onclick: () => { state.guestType = k; render(); } }, label)));
  return [
    b,
    kpiRow(
      kpi({ ico: "monitor", label: "Virtual machines", value: `${run(vms)}`, unit: `/ ${vms.length}`, foot: "running" }),
      kpi({ ico: "box", tone: "teal", label: "LXC containers", value: `${run(cts)}`, unit: `/ ${cts.length}`, foot: "running" }),
      kpi({ ico: "cpu", label: "vCPUs assigned", value: `${vcpu}`, foot: `${px.nodes.reduce((s, n) => s + n.maxcpu, 0)} threads in the cluster` }),
      kpi({ ico: "layers", tone: "teal", label: "RAM assigned", value: bytes(ram), foot: `${bytes(px.nodes.reduce((s, n) => s + n.maxmem, 0))} in the cluster` })),
    section("Guests", `${run(px.guests)} of ${px.guests.length} running`,
      h("div", { class: "toolbar" }, searchBox("guests", "Filter by ID, name or node…"), seg),
      h("div", { class: "card flush mt" }, table(["ID", "Name", "Node", "Status", "HA", "CPU", "Memory", "Disk I/O", "Network", "Uptime", "Last backup", ""], list.map((g) => {
        const lb = lastBackup[String(g.vmid)];
        const old = lb && Date.now() / 1000 - lb > 26 * 3600;
        return [
          h("td", { class: "num mono", text: g.vmid }),
          h("div", { class: "cell-name" }, h("span", { class: `type-badge ${g.type === "CT" ? "ct" : ""}`, text: g.type }), g.name),
          g.node, pill(g.status), g.hastate ? pill(g.hastate) : h("span", { class: "muted", text: "–" }),
          meter(g.cpu), meter(frac(g.mem, g.maxmem), bytes(g.mem)),
          ioPair(g.diskread_bps, g.diskwrite_bps, "read", "write"), ioPair(g.netin_bps, g.netout_bps, "in", "out"),
          h("td", { class: "num", text: dur(g.uptime) }),
          lb ? h("span", { class: old ? "pill warn plain" : "muted" , text: ago(lb) }) : h("span", { class: "muted", text: "–" }),
          hist.button(g.name || `${g.type} ${g.vmid}`, ["cpu", "mem", "diskread", "diskwrite", "netin", "netout"].map((f) => `pve/guest/${g.vmid}/${f}`), ""),
        ];
      }), "No guests match the filter")),
      limitsNote("guest")),
  ];
};

function batteryBar(pctVal) {
  const cls = pctVal < 20 ? "crit" : pctVal < 40 ? "warn" : "";
  return h("div", { class: "meter" },
    h("div", { class: "meter-track" }, h("div", { class: `meter-fill ${cls}`, style: { width: `${pctVal}%` } })),
    h("span", { class: "meter-val", text: `${pctVal}%` }));
}

function protectIcon(kind, d) {
  if (kind === "Sensor" && d?.env) return "activity";
  return { Camera: "camera", Sensor: "sensor", Light: "bulb", Chime: "bell", Siren: "alert", Viewer: "monitor" }[kind] || "shield";
}

function signalBar(q) {
  if (typeof q !== "number") return null;
  return h("div", { class: "kv-meter" }, h("span", { text: "Signal" }), meter(q / 100, `${q}%`, 2, 2));
}

const DETECT = { alrmSmoke: "smoke alarm", alrmCmonx: "CO alarm", alrmSiren: "siren", alrmBabyCry: "baby cry",
  alrmSpeak: "speech", alrmBark: "dog bark", alrmBurglar: "burglar alarm", alrmCarHorn: "car horn",
  alrmGlassBreak: "glass break", licensePlate: "license plate" };
const detectLabel = (t) => DETECT[t] || String(t).replace(/^alrm/, "").replace(/([a-z])([A-Z])/g, "$1 $2").replace(/_/g, " ").toLowerCase();

function cameraCard(d) {
  const slot = Math.floor(Date.now() / 30000);
  const img = d.snapshot ? h("img", { class: "snap clickable", alt: `${d.name} snapshot`, loading: "lazy", title: "Open live view",
    src: `/api/protect/snapshot/${encodeURIComponent(d.id)}?t=${slot}` }) : null;
  if (img) img.addEventListener("click", () => openLive(d));
  if (img) img.addEventListener("error", () => img.replaceWith(h("div", { class: "snap empty" }, icon("camera"), "No snapshot")));
  return h("div", { class: "card flush cam" },
    img || h("div", { class: "snap empty" }, icon("camera"), d.state === "online" ? "No snapshot" : "Offline"),
    h("div", { class: "cam-body" },
      h("div", { class: "dev" }, h("div", {}, h("div", { class: "dev-name", text: d.name }), h("div", { class: "dev-meta", text: d.model })),
        h("span", { class: "grow" }), pill(d.state)),
      h("div", { class: "row mt" },
        h("span", { class: "chip", text: `Mic ${d.mic ? "on" : "off"}` }),
        d.hdr ? h("span", { class: "chip", text: `HDR ${d.hdr}` }) : null,
        d.package_cam ? h("span", { class: "chip", text: "Package cam" }) : null,
        d.speaker ? h("span", { class: "chip", text: "Speaker" }) : null),
      d.smart?.length ? h("div", { class: "detect mt" }, h("span", { class: "l", text: "Smart detect" }),
        h("div", { class: "row" }, d.smart.map((t) => h("span", { class: "chip", text: detectLabel(t) })))) : null,
      d.smart_audio?.length ? h("div", { class: "detect" }, h("span", { class: "l", text: "Audio detect" }),
        h("div", { class: "row" }, d.smart_audio.map((t) => h("span", { class: "chip", text: detectLabel(t) })))) : null));
}

// Near-live view: a large snapshot refreshed about every 2 s while the window is open.
let liveTimer = null;
function closeLive() {
  clearTimeout(liveTimer);
  liveTimer = null;
  document.querySelector(".live-modal")?.remove();
  document.removeEventListener("keydown", liveKeys);
}
function liveKeys(e) { if (e.key === "Escape") closeLive(); }
function openLive(cam) {
  closeLive();
  const img = h("img", { class: "live-img", alt: `${cam.name} live view` });
  const status = h("span", { class: "tiny muted", text: "connecting…" });
  const modal = h("div", { class: "live-modal", role: "dialog", "aria-label": `${cam.name} live view`,
    onclick: (e) => { if (e.target === modal) closeLive(); } },
  h("div", { class: "live-box" },
    h("div", { class: "live-head" }, h("span", { class: "dot ok" }), h("b", { text: cam.name }), h("span", { class: "chip", text: "≈ live · every 2 s" }),
      h("span", { class: "grow" }), status,
      h("button", { class: "icon-btn", type: "button", title: "Close (Esc)", onclick: closeLive }, icon("x"))),
    img));
  document.body.append(modal);
  document.addEventListener("keydown", liveKeys);
  const tick = () => {
    const next = new Image();
    const started = Date.now();
    next.onload = () => {
      img.src = next.src;
      status.textContent = `updated ${new Date().toLocaleTimeString()}`;
      liveTimer = setTimeout(tick, Math.max(0, 2000 - (Date.now() - started)));
    };
    next.onerror = () => { status.textContent = "no picture, retrying…"; liveTimer = setTimeout(tick, 4000); };
    next.src = `/api/protect/snapshot/${encodeURIComponent(cam.id)}?live=true&t=${Date.now()}`;
  };
  tick();
}

function protectCard(d) {
  const rows = [];
  if (d.kind === "Sensor") {
    if (d.open !== null && d.open !== undefined) rows.push(h("div", { class: "kv" }, h("span", { text: "Contact" }), pill(d.open ? "open" : "closed", d.open ? "warn" : "ok")));
    if (d.motion) rows.push(h("div", { class: "kv" }, h("span", { text: "Motion" }), pill("detected", "warn")));
    if (d.leak) rows.push(h("div", { class: "kv" }, h("span", { text: "Leak" }), pill("detected", "crit")));
    if (d.tamper) rows.push(h("div", { class: "kv" }, h("span", { text: "Tamper" }), pill("detected", "warn")));
    if (d.env) {
      rows.push(h("div", { class: "env" },
        h("div", {}, h("b", { text: typeof d.temperature === "number" ? `${d.temperature.toFixed(1)}°` : "–" }), h("span", { text: "Temp" })),
        h("div", {}, h("b", { text: typeof d.humidity === "number" ? `${Math.round(d.humidity)}%` : "–" }), h("span", { text: "Humidity" })),
        h("div", {}, h("b", { text: typeof d.light === "number" ? `${Math.round(d.light)}` : "–" }), h("span", { text: "Light (lx)" }))));
    }
  } else if (d.kind === "Light") {
    rows.push(h("div", { class: "kv" }, h("span", { text: "Light" }), pill(d.on ? "on" : "off", d.on ? "warn" : "off")));
    rows.push(h("div", { class: "kv" }, h("span", { text: "Mode" }), h("b", { text: [d.mode, d.when].filter(Boolean).join(" · ") || "–" })));
    if (typeof d.pir === "number") rows.push(h("div", { class: "kv" }, h("span", { text: "Motion sensitivity" }), h("b", { text: `${d.pir}%` })));
    rows.push(h("div", { class: "kv" }, h("span", { text: "Last motion" }), h("b", { text: d.last_motion ? ago(d.last_motion) : "–" })));
  } else if (d.kind === "Chime") {
    rows.push(h("div", { class: "kv" }, h("span", { text: "Volume" }), h("b", { text: d.volume ?? "–" })));
    rows.push(h("div", { class: "kv" }, h("span", { text: "Linked doorbells" }), h("b", { text: d.cameras ?? "–" })));
  } else if (d.kind === "Siren") {
    rows.push(h("div", { class: "kv" }, h("span", { text: "Status" }), pill(d.active ? "sounding" : "quiet", d.active ? "crit" : "ok")));
    rows.push(h("div", { class: "kv" }, h("span", { text: "Volume" }), h("b", { text: d.volume ?? "–" })));
    if (d.connection && !/^[a-z]+\d+$/i.test(d.connection)) rows.push(h("div", { class: "kv" }, h("span", { text: "Connection" }), h("b", { text: d.connection })));
  }
  return h("div", { class: `card ${d.leak || d.active ? "alarmed" : ""}` },
    h("div", { class: "dev" }, h("div", { class: "dev-ico" }, icon(protectIcon(d.kind, d))),
      h("div", {}, h("div", { class: "dev-name", text: d.name }),
        d.model && d.model.toLowerCase() !== d.kind.toLowerCase() ? h("div", { class: "dev-meta", text: d.model }) : null),
      h("span", { class: "grow" }), pill(d.state)),
    h("div", { class: "stack mt" }, rows,
      typeof d.battery === "number" ? h("div", { class: "batt" }, icon("battery"), batteryBar(d.battery)) : null,
      signalBar(d.signal)));
}

VIEW_FN.protect = () => {
  const pr = src("protect");
  const b = banner("protect", "UniFi Protect");
  if (!pr) return [b];
  const cams = pr.devices.filter((d) => d.kind === "Camera");
  const sensors = pr.devices.filter((d) => d.kind === "Sensor");
  const env = sensors.filter((d) => d.env && typeof d.temperature === "number");
  const lowBatt = pr.devices.filter((d) => d.battery_low || (typeof d.battery === "number" && d.battery < 20));
  const open = sensors.filter((d) => d.open === true);
  const sensorsList = pr.devices.filter((d) => d.kind === "Sensor");
  const extras = pr.devices.filter((d) => ["Light", "Siren", "Chime", "Viewer"].includes(d.kind));
  const nvr = pr.nvr || {};
  const alarmText = nvr.breach ? "Breach!" : nvr.external_alarm ? "Alarm Manager" : (nvr.arm_status || "–");
  return [
    b,
    pr.errors?.length ? h("div", { class: "banner info" }, icon("alert"), `Some device types could not be read: ${pr.errors.join("; ")}`) : null,
    kpiRow(
      kpi({ ico: "camera", tone: cams.every((c) => c.state === "online") ? "ok" : "crit", label: "Cameras online", value: `${cams.filter((c) => c.state === "online").length}`, unit: `/ ${cams.length}`, foot: `Protect ${pr.version || ""}` }),
      kpi({ ico: "sensor", tone: open.length ? "warn" : "ok", label: "Doors & windows", value: open.length ? `${open.length}` : "Closed", unit: open.length ? "open" : "", foot: `${plural(sensors.filter((d) => d.open !== null && d.open !== undefined).length, "contact sensor", "contact sensors")}` }),
      env.length ? kpi({ ico: "activity", tone: "teal", label: env.length === 1 ? env[0].name : "Climate", value: `${env[0].temperature.toFixed(1)}°`, foot: `${Math.round(env[0].humidity)}% humidity` }) : null,
      kpi({ ico: "battery", tone: lowBatt.length ? "warn" : "ok", label: "Low batteries", value: `${lowBatt.length}`, foot: "below 20%" }),
      kpi({ ico: "shield", tone: nvr.breach ? "crit" : "teal", label: "Alarm", value: alarmText, foot: nvr.external_alarm ? "managed by Alarm Manager" : "Protect arm mode" })),
    cams.length ? section("Cameras", "snapshots refresh every 30 s · click a picture for the live view",
      sortGrid("protect:cameras", h("div", { class: "grid g-cams" }, cams.map((d) => keyed(cameraCard(d), d.id))))) : null,
    sensorsList.length ? section("Sensors", `${sensorsList.filter((d) => d.state === "online").length}/${sensorsList.length} online`,
      sortGrid("protect:sensors", h("div", { class: "grid g-cards" }, sensorsList.map((d) => keyed(protectCard(d), d.id))))) : null,
    extras.length ? section("Lights, sirens & chimes", `${extras.filter((d) => d.state === "online").length}/${extras.length} online`,
      sortGrid("protect:extras", h("div", { class: "grid g-cards" }, extras.map((d) => keyed(protectCard(d), d.id))))) : null,
  ];
};

VIEW_FN.drive = () => {
  const uf = src("unifi"), px = src("proxmox"), pb = src("pbs");
  const nas = (uf?.devices || []).filter((d) => /UNAS|UNVR|NAS|DRIVE/i.test(`${d.model} ${d.name}`));
  // UNAS units are managed by the Drive app, not Network, so fall back to the service checks.
  const nasChecks = (src("services")?.services || []).filter((s) => s.icon === "hdd" || /UNAS|NAS|Drive/i.test(s.name));
  const shares = (px?.storage || []).filter((s) => ["nfs", "cifs"].includes(s.plugin));
  const uniqueShares = Object.values(Object.fromEntries(shares.map((s) => [s.storage, s])));
  const hasUnas = !!state.data?.sources?.unas;
  return [
    h("div", { class: "banner info" }, icon("hdd"), hasUnas
      ? "Drive and pool health come from the UniFi Drive app (the same data as the Disks page); share usage comes from Proxmox and PBS."
      : "UniFi Drive has no public API yet, so this page combines the NAS status from UniFi Network with the share usage that Proxmox and PBS report. Add unas: to config.yaml to see pool and drive health here."),
    !uf ? banner("unifi", "UniFi") : null,
    unasSection(),
    nas.length ? section("NAS", null, h("div", { class: "grid g-cards" }, nas.map((d) => h("div", { class: "card" },
      h("div", { class: "dev" }, h("div", { class: "dev-ico" }, icon("hdd")),
        h("div", {}, h("div", { class: "dev-name", text: d.name }), h("div", { class: "dev-meta", text: d.model })),
        h("span", { class: "grow" }), pill(d.state === "ONLINE" ? "online" : (d.state || "unknown").toLowerCase())),
      h("div", { class: "kv mt" }, h("span", { text: "IP" }), ipText(d.ip)))))) : null,
    !nas.length && nasChecks.length ? section("NAS", "from service checks", h("div", { class: "grid g-cards" }, nasChecks.map((s) =>
      h("a", { class: "card link", href: s.url, target: "_blank", rel: "noopener noreferrer" },
        h("div", { class: "dev" }, h("div", { class: "dev-ico" }, icon("hdd")),
          h("div", {}, h("div", { class: "dev-name", text: s.name }), h("div", { class: "dev-meta", text: (s.url || "").replace(/^https?:\/\//, "") })),
          h("span", { class: "grow" }), pill(s.state === "up" ? "online" : s.state)),
        h("div", { class: "kv mt" }, h("span", { text: "Response" }), h("b", { text: s.ms !== null && s.ms !== undefined ? `${s.ms} ms` : "–" })))))) : null,
    !nas.length && !nasChecks.length && !hasUnas ? h("div", { class: "banner info" }, icon("link"),
      "Add your NAS to services: in config.yaml (icon: hdd) to see its status here.") : null,
    section("Shares used by Proxmox", uniqueShares.length ? `${uniqueShares.length}` : "none",
      uniqueShares.length ? h("div", { class: "grid g-3" }, uniqueShares.map((s) => h("div", { class: "card" },
        h("div", { class: "card-title" }, icon("disk"), s.storage, h("span", { class: "sub", text: s.plugin.toUpperCase() })),
        h("div", { class: "meter-label" }, h("span", { text: "used" }), h("b", { text: `${bytes(s.disk)} / ${bytes(s.maxdisk)}` })),
        meter(frac(s.disk, s.maxdisk), undefined, 0.75, 0.85))))
        : h("div", { class: "card" }, h("div", { class: "empty" }, h("span", { text: px ? "No NFS/SMB storage in Proxmox." : "Connect Proxmox to see share usage." })))),
    pb ? section("Backup datastores (PBS)", null, h("div", { class: "grid g-3" }, pb.datastores.map((d) => h("div", { class: "card" },
      h("div", { class: "card-title" }, icon("archive"), d.store, h("span", { class: "sub", text: "datastore" })),
      h("div", { class: "meter-label" }, h("span", { text: "used" }), h("b", { text: `${bytes(d.used)} / ${bytes(d.total)}` })),
      meter(frac(d.used, d.total), undefined, 0.75, 0.85), quotaNote(d))))) : null,
  ];
};

function ciPill(ci) {
  if (!ci) return pill("no runs", "off");
  if (ci.status !== "completed") return pill("running", "warn");
  return ci.conclusion === "success" ? pill("passing", "ok") : pill(ci.conclusion || "unknown", "crit");
}

VIEW_FN.github = () => {
  const gh = src("github");
  const b = banner("github", "GitHub");
  if (!gh) return [b];
  const repos = gh.repos;
  const passing = repos.filter((r) => r.ci?.conclusion === "success").length;
  const alerts = repos.reduce((s, r) => s + (r.dependabot_alerts || 0), 0);
  const prs = repos.reduce((s, r) => s + (r.open_prs || 0), 0);
  const ext = (href, ...kids) => h("a", { href, target: "_blank", rel: "noopener noreferrer" }, ...kids);
  return [
    b,
    kpiRow(
      kpi({ ico: "branch", label: "Repositories", value: `${repos.length}`, foot: `${repos.filter((r) => r.private).length} private` }),
      kpi({ ico: "shieldcheck", tone: passing === repos.filter((r) => r.ci).length ? "ok" : "warn", label: "CI passing", value: `${passing}`, unit: `/ ${repos.filter((r) => r.ci).length}`, foot: "default branch" }),
      kpi({ ico: "pr", tone: "teal", label: "Open pull requests", value: `${prs}`, foot: "across all repos" }),
      kpi({ ico: "alert", tone: alerts ? "warn" : "ok", label: "Dependabot alerts", value: `${alerts}`, foot: "open vulnerabilities" })),
    section("Repositories", null, sortGrid("github:repos", h("div", { class: "grid g-3" }, repos.map((r) => keyed(h("div", { class: "card" },
      h("div", { class: "repo-head" }, icon("branch"), ext(r.url, h("span", { class: "repo-name", text: r.name })),
        h("span", { class: "grow" }), r.error ? pill("error", "crit") : pill(r.private ? "private" : "public", r.private ? "off" : "ok")),
      h("div", { class: "repo-desc", text: r.error || r.description || "" }),
      r.error ? null : h("div", { class: "repo-stats" },
        h("div", { class: "repo-stat" }, h("div", { class: "l", text: "CI" }), h("div", { class: "v" }, r.ci?.url ? ext(r.ci.url, ciPill(r.ci)) : ciPill(r.ci))),
        h("div", { class: "repo-stat" }, h("div", { class: "l", text: "Latest release" }), h("div", { class: "v" },
          r.release ? ext(r.release.url, icon("tag"), r.release.tag) : h("span", { class: "muted", text: "none" }))),
        h("div", { class: "repo-stat" }, h("div", { class: "l", text: "Open PRs" }), h("div", { class: "v", text: r.open_prs ?? "–" })),
        h("div", { class: "repo-stat" }, h("div", { class: "l", text: "Dependabot alerts" }), h("div", { class: "v" },
          r.dependabot_alerts === null || r.dependabot_alerts === undefined ? h("span", { class: "muted", text: "no access" })
            : r.dependabot_alerts ? pill(`${r.dependabot_alerts} open`, "warn") : pill("none", "ok")))),
      r.error ? null : h("div", { class: "kv mt" }, h("span", { text: [r.language, r.stars ? `★ ${r.stars}` : null].filter(Boolean).join(" · ") || " " }),
        h("b", { text: r.pushed_at ? `pushed ${ago(Date.parse(r.pushed_at) / 1000)}` : "" }))), r.full_name))))),
  ];
};

const daysTo = (iso) => (iso ? Math.round((Date.parse(iso) - Date.now()) / 86400000) : null);
const shortNum = (n) => (n >= 10000 ? `${Math.round(n / 1000)}k` : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : `${n}`);

VIEW_FN.websites = () => {
  const ws = src("websites");
  const b = banner("websites", "Websites");
  if (!ws) return [b];
  const sites = ws.sites;
  const up = sites.filter((s) => s.http?.state === "up").length;
  const ms = sites.map((s) => s.http?.ms).filter((x) => typeof x === "number");
  const certMin = Math.min(...sites.map((s) => s.cert?.days).filter((x) => typeof x === "number"));
  const reqs = sites.reduce((t, s) => t + (s.cloudflare?.traffic?.requests || 0), 0);
  const visitors = sites.reduce((t, s) => t + (s.cloudflare?.traffic?.visitors || 0), 0);
  const hasTraffic = sites.some((s) => s.cloudflare?.traffic);
  const ext = (href, ...kids) => h("a", { href, target: "_blank", rel: "noopener noreferrer" }, ...kids);
  const row = (label, value) => h("div", { class: "kv" }, h("span", { text: label }), typeof value === "string" ? h("b", { text: value }) : h("b", {}, value));
  const card = (s) => {
    if (s.error) {
      return h("div", { class: "card" }, h("div", { class: "repo-head" }, icon("globe"), h("span", { class: "repo-name", text: s.name }),
        h("span", { class: "grow" }), pill("error", "crit")), h("div", { class: "repo-desc", text: s.error }));
    }
    const hd = s.http?.headers || {};
    const missing = Object.entries(hd).filter(([, ok]) => !ok).map(([k]) => k);
    const cf = s.cloudflare || {};
    const dom = cf.domain;
    const dleft = daysTo(dom?.expires);
    const ci = s.github?.ci;
    return h("div", { class: "card" },
      h("div", { class: "repo-head" }, icon("globe"), ext(s.url, h("span", { class: "repo-name", text: s.name })), h("span", { class: "grow" }),
        s.http?.state === "up" ? pill("up", "ok") : pill("down", "crit")),
      h("div", { class: "repo-stats" },
        h("div", { class: "repo-stat" }, h("div", { class: "l", text: "Response" }), h("div", { class: "v",
          text: s.http?.ms != null ? `${s.http.ms} ms · HTTP ${s.http.code}` : (s.http?.error || "–") })),
        h("div", { class: "repo-stat" }, h("div", { class: "l", text: "TLS certificate" }), h("div", { class: "v" },
          typeof s.cert?.days === "number" ? pill(`${s.cert.days} days`, s.cert.days < 7 ? "crit" : s.cert.days < 14 ? "warn" : "ok")
            : h("span", { class: "muted", text: s.cert?.error || "–" }))),
        h("div", { class: "repo-stat" }, h("div", { class: "l", text: "Security headers" }), h("div", { class: "v" },
          Object.keys(hd).length ? (missing.length ? pill(`${missing.length} missing`, "warn") : pill(`${Object.keys(hd).length}/${Object.keys(hd).length}`, "ok"))
            : h("span", { class: "muted", text: "–" }))),
        h("div", { class: "repo-stat" }, h("div", { class: "l", text: "CI" }), h("div", { class: "v" },
          s.github ? (s.github.error ? pill("error", "crit") : (ci?.url ? ext(ci.url, ciPill(ci)) : ciPill(ci))) : h("span", { class: "muted", text: "not linked" })))),
      h("div", { class: "site-rows mt" },
        s.cert?.issuer ? row("Certificate issuer", s.cert.issuer) : null,
        ...(s.redirects || []).map((r) => row(r.url.replace(/^https?:\/\//, ""), r.code === 301 || r.code === 308 ? `→ ${r.code} redirect` : `HTTP ${r.code ?? r.error}`)),
        missing.length ? row("Missing headers", missing.join(", ")) : null,
        cf.deploy ? row("Last deploy", `${ago(Date.parse(cf.deploy.when) / 1000)}${cf.deploy.trigger ? ` · ${cf.deploy.trigger}` : ""}`) : null,
        dom ? row("Domain", h("span", {}, dleft !== null ? `expires in ${dleft} d · ` : "", dom.auto_renew ? "auto-renew on" : "auto-renew OFF",
          dom.locked ? " · locked" : " · unlocked")) : null,
        cf.traffic ? row("Last 24 h", `${shortNum(cf.traffic.requests)} requests · ${shortNum(cf.traffic.visitors)} visitors · ${cf.traffic.threats} threats`) : null,
        s.github?.repo ? row("Repo", s.github.url ? ext(s.github.url, s.github.repo) : s.github.repo) : null,
        ...(cf.errors || []).map((e) => row("Cloudflare", e))));
  };
  return [
    b,
    kpiRow(
      kpi({ ico: "globe", tone: up === sites.length ? "ok" : "crit", label: "Sites up", value: `${up}`, unit: `/ ${sites.length}`, foot: "checked from this host" }),
      kpi({ ico: "activity", tone: "teal", label: "Response time", value: ms.length ? `${Math.max(...ms)}` : "–", unit: ms.length ? "ms" : "", foot: ms.length > 1 ? "slowest site" : "time to first response" }),
      kpi({ ico: "lock", tone: certMin < 14 ? "warn" : "ok", label: "TLS certificate", value: Number.isFinite(certMin) ? `${certMin}` : "–", unit: Number.isFinite(certMin) ? "days" : "", foot: "until the next expiry" }),
      hasTraffic ? kpi({ ico: "chart", tone: "teal", label: "Requests (24 h)", value: shortNum(reqs), foot: `${shortNum(visitors)} visitors` }) : null),
    section("Sites", null, sortGrid("websites:sites", h("div", { class: "grid g-3" }, sites.map((s) => keyed(card(s), s.url))))),
  ];
};

// Public (internet) IPs are hidden until clicked, so screenshots don't leak them.
function isPrivateIp(ip) {
  if (!ip) return true;
  const m = /^(\d+)\.(\d+)\./.exec(ip);
  if (!m) return /^(fe80|fc|fd|::1)/i.test(ip);
  const a = +m[1], b = +m[2];
  return a === 10 || a === 127 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168)
    || (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254);
}
function ipText(ip) {
  if (!ip) return h("b", { class: "mono", text: "–" });
  if (isPrivateIp(ip)) return h("b", { class: "mono", text: ip });
  const el = h("button", { class: "mono reveal", type: "button", title: "Public IP: click to show", text: "••• public" });
  el.addEventListener("click", () => {
    const shown = el.dataset.shown === "1";
    el.dataset.shown = shown ? "0" : "1";
    el.textContent = shown ? "••• public" : ip;
  });
  return el;
}

function devIcon(d) {
  const m = `${d.model || ""}`.toUpperCase();
  if ((d.features || []).includes("accessPoint") || /^U[67]|AP|NANOHD|LITE/.test(m)) return "wifi";
  if (/UDM|UCG|UXG|UDR|GATEWAY|CLOUD/.test(m)) return "router";
  if (/NAS|UNAS/.test(m)) return "disk";
  if ((d.features || []).includes("switching") || /USW|SWITCH/.test(m)) return "switch";
  return "network";
}

function rate(bps) {
  if (bps === null || bps === undefined) return "–";
  const u = ["bps", "Kbps", "Mbps", "Gbps"];
  let i = 0, n = bps;
  while (n >= 1000 && i < u.length - 1) { n /= 1000; i++; }
  return `${n >= 100 || i === 0 ? Math.round(n) : n.toFixed(1)} ${u[i]}`;
}
const pctMeter = (v) => (typeof v === "number" ? meter(v / 100) : h("span", { class: "muted", text: "–" }));

const poeOn = (v) => v === true || ["UP", "ON", "ACTIVE", "POWERED"].includes(String(v || "").toUpperCase());

function portStrip(ports) {
  return h("div", { class: "ports" }, ports.map((p) => {
    const up = p.state === "UP";
    const fast = (p.speed || 0) >= 10000 ? "x10" : (p.speed || 0) >= 2500 ? "x25" : "";
    return h("span", { class: `port ${up ? "up" : "down"} ${fast} ${p.connector === "SFPPLUS" ? "sfp" : ""}`,
      title: `Port ${p.idx}: ${up ? `${p.speed >= 1000 ? `${p.speed / 1000} G` : `${p.speed} M`}` : "down"}${p.connector ? ` · ${p.connector}` : ""}${poeOn(p.poe) ? " · PoE on" : ""}` },
    h("i", { text: p.idx }), poeOn(p.poe) ? h("b", { class: "poe" }) : null);
  }));
}

function netDeviceCard(d) {
  const ap = (d.features || []).includes("accessPoint");
  const ports = d.ports || [];
  const upPorts = ports.filter((p) => p.state === "UP").length;
  return h("div", { class: "card" },
    h("div", { class: "dev" }, h("div", { class: "dev-ico" }, icon(devIcon(d))),
      h("div", {}, h("div", { class: "dev-name", text: d.name || d.mac }), h("div", { class: "dev-meta", text: d.model || "" })),
      h("span", { class: "grow" }), pill(d.state === "ONLINE" ? "online" : (d.state || "unknown").toLowerCase())),
    h("div", { class: "stack mt" },
      h("div", { class: "kv" }, h("span", { text: isPrivateIp(d.ip) ? "IP" : "WAN IP" }), ipText(d.ip)),
      h("div", { class: "kv" }, h("span", { text: "Firmware" }), h("b", {}, d.firmware || "–", d.update ? h("span", { class: "pill warn plain mini", text: "update" }) : null)),
      h("div", { class: "kv" }, h("span", { text: "Uptime" }), h("b", { text: dur(d.uptime) })),
      d.uplink_to ? h("div", { class: "kv" }, h("span", { text: "Uplink" }), h("b", { text: d.uplink_to })) : null,
      h("div", { class: "kv" }, h("span", { text: "Traffic" }), h("b", { class: "mono" }, `↓ ${rate(d.rx)}  ↑ ${rate(d.tx)}`)),
      h("div", { class: "kv-meter" }, h("span", { text: "CPU" }), pctMeter(d.cpu)),
      h("div", { class: "kv-meter" }, h("span", { text: "RAM" }), pctMeter(d.mem)),
      ap ? h("div", { class: "kv" }, h("span", { text: "Clients" }), h("b", { text: d.clients })) : null,
      ap && d.radios?.length ? h("div", { class: "row" }, d.radios.map((r) => h("span", { class: "chip", title: r.standard || "",
        text: `${r.ghz} GHz · ch ${r.channel ?? "?"} · ${r.width ?? "?"} MHz${typeof r.retries === "number" ? ` · ${r.retries}% retry` : ""}` }))) : null,
      ports.length ? h("div", {}, h("div", { class: "meter-label" }, h("span", { text: "Ports" }), h("b", { text: `${upPorts} / ${ports.length} up` })), portStrip(ports)) : null));
}

/* ---------------------------------------------------------- UPS (UniFi UPS from UniFi Network, any other over NUT) */
function allUps() { return [...(src("unifi")?.ups || []), ...(src("nut")?.ups || [])]; }

function minutesText(sec) {
  if (typeof sec !== "number") return "–";
  const m = Math.round(sec / 60);
  return m >= 90 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m} min`;
}

function upsCard(u) {
  const bat = typeof u.battery_pct === "number" ? u.battery_pct : null;
  const mins = typeof u.runtime_s === "number" ? u.runtime_s / 60 : null;
  const low = u.on_battery && ((mins !== null && mins <= Math.max(15, (u.shutdown_minutes || 10) + 5)) || (bat !== null && bat <= 25));
  const status = !u.online ? pill("offline", "crit") : u.on_battery ? pill(low ? "on battery · low" : "on battery", low ? "crit" : "warn")
    : pill(u.charging && bat !== null && bat < 100 ? "on mains · charging" : "on mains", "ok");
  const r = ring(bat === null ? 0 : bat / 100, "battery", bat === null ? "–" : `${bat}%`);
  r.querySelector("circle.val")?.setAttribute("class", `val ${bat === null ? "" : bat <= 25 ? "crit" : bat <= 50 ? "warn" : ""}`);
  const testDays = u.last_self_test ? Math.floor((Date.now() / 1000 - u.last_self_test) / 86400) : null;
  const every = u.self_test_interval_s ? Math.round(u.self_test_interval_s / 86400) : null;
  const kv = (k, v) => h("div", { class: "kv" }, h("span", { text: k }), typeof v === "string" ? h("b", { text: v }) : v);
  const outlets = (u.outlets || []).map((o) => h("div", {
    class: `ups-outlet ${o.on ? (u.on_battery && !o.battery ? "dark" : "on") : "off"} ${o.battery ? "batt" : "surge"}`,
    title: `${o.name}: ${o.battery ? "battery + surge" : "surge only"} · ${o.on ? "on" : "off"}` },
  h("span", { class: "ups-outlet-n", text: String(o.index) }), o.battery ? icon("battery") : icon("power")));
  return h("div", { class: `card ups-card${u.on_battery ? " ups-alarm" : ""}` },
    h("div", { class: "dev" }, h("div", { class: "dev-ico" }, icon("battery")),
      h("div", {}, h("div", { class: "dev-name", text: u.name }), h("div", { class: "dev-meta", text: `${u.model === "USWDA26" ? "UPS 2U" : u.model || "UPS"}${u.firmware ? ` · ${u.firmware}` : ""}` })),
      h("span", { class: "grow" }), hist.button(u.name, ["battery", "runtime", "load", "input_v"].map((f) => `ups/${u.name}/${f}`), ""), status),
    h("div", { class: "ups-body mt" },
      r,
      h("div", { class: "ups-main" },
        h("div", { class: "ups-runtime" }, h("b", { text: minutesText(u.runtime_s) }), h("span", { text: u.on_battery ? "left on battery" : "runtime at current load" })),
        h("div", { class: "meter-label" }, h("span", { text: "load" }), h("b", { text: typeof u.load_w === "number" ? `${Math.round(u.load_w)} W of ${u.budget_w ?? "?"} W`
          : typeof u.load_pct === "number" ? `${Math.round(u.load_pct)}%` : u.via === "nut" ? "not reported by this UPS" : "–" })),
        typeof u.load_pct === "number" ? meter(u.load_pct / 100, `${Math.round(u.load_pct)}%`, 0.6, 0.8) : null)),
    u.error ? h("p", { class: "small muted mt", text: `Can't be read: ${u.error}` }) : null,
    u.via === "nut" ? h("div", { class: "node-stats mt" },
      typeof u.input_v === "number" ? kv("Input", `${u.input_v.toFixed(0)} V`) : null,
      typeof u.output_v === "number" ? kv("Output", `${u.output_v.toFixed(0)} V`) : null,
      kv("Battery", !u.online ? pill("unknown", "off") : (u.flags || []).includes("RB") ? pill("replace", "crit") : pill(u.charging ? "charging" : "ready", "ok")),
      typeof u.battery_v === "number" ? kv("Battery voltage", `${u.battery_v.toFixed(1)} V`) : null,
      kv("Read over", "NUT")) : h("div", { class: "node-stats mt" },
      kv("Input / output", typeof u.input_v === "number" ? `${u.input_v.toFixed(0)} V / ${(u.output_v ?? 0).toFixed(0)} V` : "–"),
      kv("Power factor", typeof u.power_factor === "number" ? u.power_factor.toFixed(2) : "–"),
      kv("Battery", u.anomaly ? pill(`fault ${u.anomaly}`, "crit") : pill(u.charging ? "charging" : "ready", "ok")),
      kv("Last self-test", testDays === null ? "never" : `${testDays === 0 ? "today" : `${testDays} d ago`}${every ? ` · every ${every} d` : ""}`),
      kv("Safe shutdown", typeof u.shutdown_minutes === "number" ? `paired devices at ${u.shutdown_minutes} min left` : "–"),
      kv("Power back on", u.power_cycle_on_restore ? "outlets cycle when mains returns" : "off")),
    outlets.length ? h("div", { class: "ups-outlets mt" }, h("div", { class: "tiny muted", text: "Outlets: battery + surge (1–4) · surge only, off in a power cut (5–8)" }),
      h("div", { class: "ups-outlet-row" }, outlets)) : null);
}

function upsSection() {
  const list = allUps();
  if (!list.length) return null;
  const onBatt = list.filter((u) => u.on_battery).length;
  return section("Power", onBatt ? `${onBatt} on battery` : list.length === 1 ? "on mains" : `${list.length} UPS on mains`,
    h("div", { class: "grid g-2" }, list.map(upsCard)));
}

VIEW_FN.network = () => {
  const uf = src("unifi");
  const b = banner("unifi", "UniFi");
  if (!uf) return [b, upsSection()];
  const colors = ["var(--accent)", "var(--accent-2)", "var(--warn)", "var(--crit)", "var(--off)"];
  const types = Object.entries(uf.clients_by_type || {});
  const total = types.reduce((s, [, n]) => s + n, 0) || 1;
  const on = uf.devices.filter((x) => x.state === "ONLINE").length;
  const updates = uf.devices.filter((x) => x.update).length;
  const q = (state.q.clients || "").toLowerCase();
  const kind = state.clientType || "all";
  const clients = (uf.client_list || []).filter((c) => (kind === "all" || c.type === kind)
    && (!q || `${c.name} ${c.ip} ${c.via}`.toLowerCase().includes(q)));
  const seg = h("div", { class: "seg" }, [["all", "All"], ["Wireless", "Wi-Fi"], ["Wired", "Wired"]].map(([k, label]) =>
    h("button", { class: kind === k ? "on" : "", type: "button", onclick: () => { state.clientType = k; render(); } }, label)));
  return [
    b,
    kpiRow(
      kpi({ ico: "network", tone: on === uf.devices.length ? "ok" : "warn", label: "Devices online", value: `${on}`, unit: `/ ${uf.devices.length}`, foot: `UniFi Network ${uf.version || ""}` }),
      kpi({ ico: "users", tone: "teal", label: "Clients", value: `${uf.clients}`, foot: types.map(([t, n]) => `${n} ${t.toLowerCase()}`).join(" · ") }),
      kpi({ ico: "wifi", label: "Wi-Fi networks", value: `${(uf.wifi || []).filter((w) => w.enabled).length}`, foot: "broadcasting" }),
      kpi({ ico: "layers", tone: "teal", label: "Networks", value: `${(uf.networks || []).length}`, foot: "VLANs" }),
      kpi({ ico: "refresh", tone: updates ? "warn" : "ok", label: "Firmware", value: updates ? `${updates}` : "Current", unit: updates ? "updates" : "", foot: updates ? "available" : "all devices" })),
    upsSection(),
    section("Devices", null, sortGrid("network:devices", h("div", { class: "grid g-3" }, uf.devices.map((d) => keyed(netDeviceCard(d), d.id || d.name))))),
    h("div", { class: "grid g-2 section" },
      h("div", {}, h("div", { class: "section-head" }, h("h2", { text: "Networks" })),
        h("div", { class: "card flush" }, table(["Name", "VLAN", "Status"], (uf.networks || []).map((n) => [
          h("div", { class: "cell-name" }, n.name, n.default ? h("span", { class: "chip", text: "default" }) : null),
          h("td", { class: "num mono", text: n.vlan ?? "–" }), pill(n.enabled ? "enabled" : "disabled", n.enabled ? "ok" : "off")]), "No networks"))),
      h("div", {}, h("div", { class: "section-head" }, h("h2", { text: "Wi-Fi" })),
        h("div", { class: "card flush" }, table(["SSID", "Security", "Bands", "Network"], (uf.wifi || []).map((w) => [
          h("div", { class: "cell-name" }, h("span", { class: `dot ${w.enabled ? "ok" : ""}` }), w.name),
          h("span", { class: "tiny", text: w.security }), h("div", { class: "row" }, w.bands.map((g) => h("span", { class: "chip", text: `${g}` }))), w.network]), "No Wi-Fi")))),
    types.length ? section("Clients by connection", null, h("div", { class: "card" },
      h("div", { class: "stackbar" }, types.map(([, n], i) => h("span", { style: { width: pct(n / total), background: colors[i % colors.length] } }))),
      h("div", { class: "legend" }, types.map(([t, n], i) => h("span", {}, h("i", { style: { background: colors[i % colors.length] } }), `${t} ${n}`))))) : null,
    uf.client_list ? section("Clients", `${clients.length} shown`,
      h("div", { class: "toolbar" }, searchBox("clients", "Filter by name, IP or device…"), seg),
      h("div", { class: "card flush mt" }, table(["Name", "Type", "IP", "Connected to", "Since"], clients.map((c) => [
        h("div", { class: "cell-name" }, icon(c.type === "Wired" ? "switch" : "wifi"), c.name || "–"),
        c.type, ipText(c.ip), c.via || "–", h("span", { class: "muted", text: c.since ? ago(Date.parse(c.since) / 1000) : "–" })]), "No clients match"))) : null,
  ];
};

function sensorIcon(e) {
  const dc = e.device_class;
  if (dc === "window") return "window";
  if (dc === "motion") return "motion";
  return "door";
}

VIEW_FN.home = () => {
  const ha = src("homeassistant");
  const b = banner("homeassistant", "Home Assistant");
  if (!ha) return [b];
  const alarm = ha.entities.find((e) => e.entity_id.startsWith("alarm_control_panel."));
  const people = ha.entities.filter((e) => e.entity_id.startsWith("person."));
  const sensors = ha.entities.filter((e) => e.entity_id.startsWith("binary_sensor."));
  const others = ha.entities.filter((e) => !/^(alarm_control_panel|person|binary_sensor)\./.test(e.entity_id));
  const open = sensors.filter((s) => s.state === "on").length;
  const alarmCls = !alarm ? "" : alarm.state.startsWith("armed") || alarm.state === "triggered" ? "armed" : alarm.state === "disarmed" ? "disarmed" : "pending";
  return [
    b,
    h("div", { class: "grid g-3" },
      alarm ? h("div", { class: "card" }, h("div", { class: `alarm ${alarmCls}` },
        h("div", { class: "alarm-ico" }, icon(alarmCls === "disarmed" ? "unlock" : "lock")),
        h("div", {}, h("div", { class: "muted tiny", text: alarm.name }), h("div", { class: "alarm-state", text: alarm.state.replace(/_/g, " ") })))) : null,
      people.length ? h("div", { class: "card" }, h("div", { class: "card-title" }, icon("users"), "People"),
        h("div", { class: "people" }, people.map((p) => h("div", { class: "person" },
          h("div", { class: `avatar ${p.state === "home" ? "" : "away"}`, text: (p.name || "?").slice(0, 1) }),
          h("div", {}, h("div", { text: p.name }), h("div", { class: "tiny muted", text: p.state === "home" ? "Home" : p.state === "not_home" ? "Away" : p.state })))))) : null,
      h("div", { class: "card" }, h("div", { class: "card-title" }, icon("home"), "Home Assistant", h("span", { class: "sub right", text: ha.version })),
        h("div", { class: "stack" },
          h("div", { class: "kv" }, h("span", { text: "Entities" }), h("b", { text: ha.entity_count })),
          h("div", { class: "kv" }, h("span", { text: "Lights on" }), h("b", { text: ha.lights_on })),
          h("div", { class: "kv" }, h("span", { text: "Unavailable" }), h("b", { text: ha.unavailable_count }))))),
    sensors.length ? section("Doors, windows & motion", open ? `${open} open / active` : "all closed",
      sortGrid("home:sensors", h("div", { class: "grid g-cards" }, sensors.map((s) => keyed(h("div", { class: `sensor ${s.state === "on" ? "open" : ""}` },
        h("div", { class: "s-ico" }, icon(sensorIcon(s))),
        h("div", {}, h("div", { text: s.name }), h("div", { class: "s-state", text: s.state === "on" ? (s.device_class === "motion" ? "Motion" : "Open") : s.state === "off" ? (s.device_class === "motion" ? "Clear" : "Closed") : s.state }))), s.entity_id))))) : null,
    others.length ? section("Other entities", null, h("div", { class: "card flush" }, table(["Entity", "State"], others.map((e) => [
      h("div", { class: "cell-name" }, e.name, h("span", { class: "sub mono", text: e.entity_id })), `${e.state}${e.unit ? ` ${e.unit}` : ""}`])))) : null,
    ha.unavailable_count ? section("Unavailable entities", `${ha.unavailable_count}`, h("div", { class: "card" },
      h("div", { class: "row" }, ha.unavailable.map((u) => h("span", { class: "chip mono", text: u }))))) : null,
  ];
};

function svcTile(s) {
  const ico = hasIcon(s.icon) ? s.icon : "globe";
  return h("a", { class: "card link svc", href: s.url, target: "_blank", rel: "noopener noreferrer" },
    h("div", { class: "svc-ico" }, icon(ico)),
    h("div", { style: { minWidth: "0" } }, h("div", { class: "svc-name", text: s.name }),
      h("div", { class: "svc-meta", text: s.description || (s.url || "").replace(/^https?:\/\//, "") })),
    h("div", { class: "svc-right" }, s.state === "unchecked" ? h("span", { class: "dot" }) : h("span", { class: `dot ${s.state === "up" ? "ok" : "crit"}` }),
      s.ms !== null && s.ms !== undefined ? h("span", { class: "svc-ms", text: `${s.ms} ms` }) : null));
}

VIEW_FN.services = () => {
  const sv = src("services");
  const b = banner("services", "Service checks");
  if (!sv) return [b];
  const groups = {};
  for (const s of sv.services) (groups[s.group] ||= []).push(s);
  return [b, Object.entries(groups).map(([g, list]) =>
    section(g, `${list.filter((x) => x.state === "up").length}/${list.length} up`,
      sortGrid(`services:${g}`, h("div", { class: "grid g-cards" }, list.map((s) => keyed(svcTile(s), s.name))))))];
};

// Acknowledge (until it changes) or silence (for N hours) an alert; both stop notifications.
const MUTE_CHOICES = [["1", "1 hour"], ["4", "4 hours"], ["24", "1 day"], ["168", "1 week"]];
async function alertAction(id, verb, body) {
  try {
    const r = await fetch(`/api/alerts/${encodeURIComponent(id)}/${verb}`, { method: "POST", credentials: "same-origin",
      headers: jsonHeaders, body: JSON.stringify(body || {}) });
    if (r.status === 401) { location.replace(`/login?reason=${signOutReason()}`); return; }
  } catch { /* network problem: the next refresh shows the real state */ }
  await load();
}
async function notifyTest(btn) {
  btn.disabled = true;
  try {
    const r = await fetch("/api/notify/test", { method: "POST", credentials: "same-origin", headers: jsonHeaders });
    const j = await r.json().catch(() => ({}));
    btn.textContent = r.ok ? "Sent: check your phone" : `Failed: ${j.detail || r.status}`;
  } catch { btn.textContent = "Failed: no connection"; }
  setTimeout(() => load(), 1500);
}

VIEW_FN.alerts = () => {
  const d = state.data;
  const all = d.alerts;
  const quiet = d.silenced || [];
  const nt = d.notify || { enabled: false };
  const crit = all.filter((a) => a.level === "critical"), warn = all.filter((a) => a.level !== "critical");
  const sources = Object.keys(d.sources);
  const failing = sources.filter((s) => !d.sources[s].ok);
  const counts = {};
  for (const a of all) counts[a.source] = (counts[a.source] || 0) + 1;
  const open = (a) => (SOURCE_VIEW[a.source] ? h("a", { class: "chip", href: `#${SOURCE_VIEW[a.source]}` }, "Open ", icon("chevron")) : null);
  const row = (a) => {
    const mute = h("select", { class: "chip mute-pick", "aria-label": "Silence for", title: "Silence for a while (no notifications)" },
      h("option", { value: "", text: "Silence…" }), MUTE_CHOICES.map(([v, t]) => h("option", { value: v, text: t })));
    mute.addEventListener("change", () => { if (mute.value) alertAction(a.id, "mute", { hours: Number(mute.value) }); });
    return h("div", { class: `alert ${a.level}` },
      h("div", { class: "ico" }, icon(a.level === "critical" ? "octagon" : "alert")),
      h("div", { class: "grow" }, h("div", { class: "src", text: a.source }), h("div", { class: "txt", text: a.text })),
      h("div", { class: "alert-acts" },
        h("button", { class: "chip act", type: "button", title: "Acknowledge: hide it until it changes or clears",
          onclick: () => alertAction(a.id, "ack") }, icon("check"), "Ack"),
        mute, open(a)));
  };
  const quietRow = (a) => h("div", { class: `alert quiet ${a.level}` },
    h("div", { class: "ico" }, icon(a.muted_until ? "eyeoff" : "check")),
    h("div", { class: "grow" }, h("div", { class: "src", text: a.source }), h("div", { class: "txt", text: a.text }),
      h("div", { class: "tiny muted", text: a.muted_until
        ? `Silenced until ${new Date(a.muted_until * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })}`
        : `Acknowledged ${ago(a.acked_at)}: comes back if it changes` })),
    h("div", { class: "alert-acts" },
      h("button", { class: "chip act", type: "button", onclick: () => alertAction(a.id, "clear") }, "Bring back"), open(a)));
  const notifyCard = nt.enabled
    ? h("div", { class: "card notify-card" },
        h("div", { class: "notify-head" }, icon("bell"), h("b", { text: `Notifications on (${nt.channel}, topic ${nt.topic})` }),
          h("button", { class: "btn small ghost", type: "button", onclick: (e) => notifyTest(e.currentTarget) }, "Send test")),
        h("div", { class: "tiny muted", text:
          `${nt.min_level === "critical" ? "Critical only" : "Warnings and critical"}, after ${Math.round(nt.delay_seconds / 60)} min` +
          `${nt.include_security ? ", incl. Protect" : ", Protect left out"}. ` +
          (nt.last_error ? "" : nt.last_ok ? `Last sent ${ago(nt.last_ok)}.` : "Nothing sent yet.") }),
        nt.last_error ? h("div", { class: "banner crit" }, icon("alert"), `Last send failed: ${nt.last_error}`) : null)
    : h("div", { class: "card notify-card" }, h("div", { class: "notify-head" }, icon("bell"),
        h("span", { class: "muted", text: "Notifications are off. Add notify: to config.yaml to get alerts on your phone (README → Notifications)." })));
  return [
    kpiRow(
      kpi({ ico: "octagon", tone: crit.length ? "crit" : "ok", label: "Critical", value: `${crit.length}`, foot: "need attention now" }),
      kpi({ ico: "alert", tone: warn.length ? "warn" : "ok", label: "Warnings", value: `${warn.length}`, foot: quiet.length ? `${quiet.length} more silenced` : "worth a look" }),
      kpi({ ico: "activity", tone: failing.length ? "crit" : "ok", label: "Sources reachable", value: `${sources.length - failing.length}`, unit: `/ ${sources.length}`, foot: failing.length ? `failing: ${failing.join(", ")}` : "all connected" }),
      kpi({ ico: "clock", tone: "teal", label: "Last check", value: ago(d.generated).replace(" ago", ""), unit: "ago", foot: `every ${d.refresh}s` })),
    notifyCard,
    !all.length ? h("div", { class: "card section" }, alertList([])) : null,
    crit.length ? section("Critical", `${crit.length}`, h("div", { class: "card" }, h("div", { class: "alerts" }, crit.map(row)))) : null,
    warn.length ? section("Warnings", `${warn.length}`, h("div", { class: "card" }, h("div", { class: "alerts" }, warn.map(row)))) : null,
    quiet.length ? section("Acknowledged and silenced", `${quiet.length}`, h("div", { class: "card" }, h("div", { class: "alerts" }, quiet.map(quietRow)))) : null,
    (d.reminders || []).length ? section("Reminders", "from config.yaml", h("div", { class: "card flush" }, table(["What", "Date", "Left", "Note"], d.reminders.map((r) => [
      h("b", { text: r.name }), r.date || "–",
      r.days_left === null ? pill("can't read date", "warn") : pill(r.days_left < 0 ? `${-r.days_left} d overdue` : r.days_left === 0 ? "today" : `${r.days_left} days`, r.days_left <= r.lead ? "warn" : "ok"),
      r.note || ""])))) : null,
    all.length ? section("By source", null, h("div", { class: "row" }, Object.entries(counts).sort((a, b) => b[1] - a[1]).map(([s, n]) =>
      h("span", { class: "chip", text: `${s} · ${n}` })))) : null,
  ];
};

VIEW_FN.mcp = () => {
  const b = banner("mcp", "labsight-mcp");
  const mc = src("mcp");
  if (!mc) return [b];
  const af = mc.auth_failures || {};
  // labsight-mcp only reports days with calls: show all 14 UTC days, zero days included
  const perDay = mc.per_day || {};
  const days = Array.from({ length: 14 }, (_, i) => {
    const d = new Date(Date.now() - (13 - i) * 86400000).toISOString().slice(0, 10);
    return [d, perDay[d] || 0];
  });
  const maxDay = Math.max(1, ...days.map(([, n]) => n));
  const tools = Object.entries(mc.per_tool || {});
  const maxTool = Math.max(1, ...tools.map(([, n]) => n));
  const today = mc.per_day?.[new Date().toISOString().slice(0, 10)] || 0;
  const time = (t) => new Date(t * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  return [
    b,
    kpiRow(
      kpi({ ico: "terminal", tone: "teal", label: "Server", value: `v${mc.version}`, foot: `up ${dur(mc.uptime_seconds)} · counts reset on restart` }),
      kpi({ ico: "activity", tone: "ok", label: "Tool calls", value: `${mc.calls_total}`, foot: `${today} today` }),
      kpi({ ico: "alert", tone: mc.errors_total ? "warn" : "ok", label: "Failed calls", value: `${mc.errors_total}`, foot: "tool errors since start" }),
      kpi({ ico: "lock", tone: af.last_hour ? "crit" : af.last_24h ? "warn" : "ok", label: "Failed logins", value: `${af.last_24h || 0}`, unit: "/ 24 h",
        foot: af.last_at ? `last ${ago(af.last_at)} · ${af.total} since start` : "none since start" })),
    h("div", { class: "grid g-2 section" },
      h("div", { class: "card" }, h("div", { class: "card-title" }, icon("chart"), "Calls per day", h("span", { class: "sub right", text: "last 14 days (UTC)" })),
        mc.calls_total ? h("div", { class: "mcp-days" }, days.map(([d, n]) => h("div", { class: "mcp-day", title: `${d}: ${n}` },
          h("span", { class: "mcp-n", text: n ? `${n}` : "" }),
          h("div", { class: "mcp-col", style: { height: `${Math.max(2, Math.round((n / maxDay) * 100))}%` } }),
          h("span", { class: "mcp-d", text: d.slice(8) }))))
          : h("div", { class: "empty" }, h("span", { text: "No calls yet" }))),
      h("div", { class: "card" }, h("div", { class: "card-title" }, icon("layers"), "Calls per tool"),
        tools.length ? h("div", { class: "mcp-tools" }, tools.map(([t, n]) => h("div", { class: "mcp-tool" },
          h("span", { class: "mono", text: t }), h("div", { class: "mcp-track" }, h("div", { class: "mcp-fill", style: { width: `${Math.round((n / maxTool) * 100)}%` } })),
          h("b", { text: `${n}` }))))
          : h("div", { class: "empty" }, h("span", { text: "No calls yet" })))),
    section("Last calls", `${mc.recent.length}`, h("div", { class: "card mcp-calls" }, table(["When", "Tool", "Result", "Time"],
      mc.recent.map((r) => [time(r.t), h("span", { class: "mono", text: r.tool }), pill(r.ok ? "ok" : "error", r.ok ? "ok" : "crit"), `${r.ms ?? "–"} ms`]),
      "No calls since the server started"))),
    h("p", { class: "muted tiny", text: "labsight-mcp records which tool was called, when and whether it worked. Never what was asked or returned." }),
  ];
};

const UPDATE_LABEL = { proxmox: "Proxmox nodes", pbs: "Backup Server", unifi: "UniFi firmware", portainer: "Portainer",
  docker: "Container images", homeassistant: "Home Assistant", github: "GitHub (Dependabot)" };
const UPDATE_ICON = { proxmox: "server", pbs: "archive", unifi: "network", portainer: "box", docker: "layers",
  homeassistant: "home", github: "branch" };

VIEW_FN.updates = () => {
  const ups = state.data.updates || [];
  const groups = {};
  for (const u of ups) (groups[u.source] ||= []).push(u);
  const checked = ["pve_updates", "portainer_updates", "unifi", "homeassistant", "github", "pbs"].filter((s) => state.data.sources[s]);
  const row = (u) => {
    const versions = u.current || u.latest ? h("span", { class: "mono tiny" }, `${u.current || "?"}`, u.latest ? ` → ${u.latest}` : "") : null;
    const list = u.items?.length ? h("details", { class: "pkgs" }, h("summary", { text: `Show ${u.items.length} package${u.items.length === 1 ? "" : "s"}` }),
      table(["Package", "Installed", "New"], u.items.map((p) => [h("span", { class: "mono", text: p.name }),
        h("span", { class: "mono muted", text: p.current || "–" }), h("span", { class: "mono", text: p.latest || "–" })]))) : null;
    return h("div", { class: "update" },
      h("div", { class: "update-main" },
        h("div", {}, h("div", { class: "txt" }, h("b", { text: u.name }), versions ? " " : "", versions),
          u.detail ? h("div", { class: "tiny muted", text: u.detail }) : null),
        h("span", { class: "grow" }),
        u.url ? h("a", { class: "chip", href: u.url, target: "_blank", rel: "noopener noreferrer" }, "Open ", icon("external"))
          : u.view ? h("a", { class: "chip", href: `#${u.view}` }, "Open ", icon("chevron")) : null),
      list);
  };
  return [
    kpiRow(
      kpi({ ico: "download", tone: ups.length ? "teal" : "ok", label: "Updates available", value: `${ups.length}`, foot: ups.length ? "across your lab" : "everything is current" }),
      Object.keys(UPDATE_LABEL).filter((k) => groups[k]).map((k) =>
        kpi({ ico: UPDATE_ICON[k], tone: "teal", label: UPDATE_LABEL[k], value: `${groups[k].length}`, foot: k === "proxmox" ? "nodes with packages" : "waiting" }))),
    !ups.length ? h("div", { class: "card section" }, h("div", { class: "empty" }, h("div", { class: "big" }, icon("shieldcheck")),
      h("b", { text: "Everything is up to date" }), h("span", { class: "tiny", text: `Checked: ${checked.map((s) => s.replace("_updates", "")).join(", ") || "nothing connected yet"}` }))) : null,
    Object.keys(UPDATE_LABEL).filter((k) => groups[k]).map((k) => section(UPDATE_LABEL[k], `${groups[k].length}`,
      h("div", { class: "card" }, groups[k][0].help ? h("div", { class: "update-help" }, icon("book"), groups[k][0].help) : null,
        h("div", { class: "updates" }, groups[k].map(row))))),
    h("div", { class: "tiny muted section", text: "Proxmox packages are checked every 30 min, container images every hour, the rest every refresh. Nothing is installed from here." }),
  ];
};

/* ---------------------------------------------------------- notes */
async function loadNotes() {
  const r = await fetch(`/api/notes?q=${encodeURIComponent(state.q.notes)}`);
  if (r.status === 401) { location.replace(`/login?reason=${signOutReason()}`); return; }
  const data = await r.json();
  state.notes = data.notes;
  state.notesWritable = !!data.writable;
  state.noteFolders = data.folders || [];
  if (!state.note && state.notes.length) await openNote(state.notes[0].path, false);
  render();
}
async function openNote(path, rerender = true) {
  const r = await fetch(`/api/notes/${path.split("/").map(encodeURIComponent).join("/")}`);
  state.note = r.ok ? await r.json() : null;
  if (rerender) render();
}

const jsonHeaders = { "Content-Type": "application/json", "X-Requested-With": "homelab-dashboard" };

function startNote(mode) {
  state.noteEdit = mode === "new"
    ? { mode, title: "", folder: "", content: "", tab: "write", error: "" }
    : { mode, path: state.note.path, title: state.note.title, content: state.note.source || "", tab: "write", error: "" };
  render();
  setTimeout(() => $(mode === "new" ? "note-title" : "note-text")?.focus(), 0);
}

async function saveNote() {
  const ed = state.noteEdit;
  if (!ed || ed.saving) return;
  ed.saving = true; ed.error = "";
  try {
    const r = ed.mode === "new"
      ? await fetch("/api/notes", { method: "POST", headers: jsonHeaders, credentials: "same-origin",
        body: JSON.stringify({ title: ed.title, folder: ed.folder, content: ed.content }) })
      : await fetch(`/api/notes/${ed.path.split("/").map(encodeURIComponent).join("/")}`, { method: "PUT", headers: jsonHeaders,
        credentials: "same-origin", body: JSON.stringify({ content: ed.content }) });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) { ed.error = body.detail || `Save failed (HTTP ${r.status})`; ed.saving = false; render(); return; }
    state.noteEdit = null;
    state.notes = null;
    await openNote(body.path, false);
    await loadNotes();
  } catch (e) {
    ed.error = "Cannot reach the server."; ed.saving = false; render();
  }
}

async function deleteNote() {
  const path = state.note?.path;
  if (!path) return;
  const r = await fetch(`/api/notes/${path.split("/").map(encodeURIComponent).join("/")}`, { method: "DELETE", headers: jsonHeaders, credentials: "same-origin" });
  if (!r.ok) { const b = await r.json().catch(() => ({})); state.noteError = b.detail || "Delete failed"; render(); return; }
  state.confirmDelete = false; state.note = null; state.notes = null;
  await loadNotes();
}

function noteEditor() {
  const ed = state.noteEdit;
  const text = h("textarea", { id: "note-text", class: "note-text", spellcheck: "true", placeholder: "Write in Markdown…  # Heading, **bold**, - list, | table |" });
  text.value = ed.content;
  text.addEventListener("input", () => { ed.content = text.value; });
  text.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); saveNote(); }
    if (e.key === "Tab") { e.preventDefault(); const s = text.selectionStart; text.setRangeText("  ", s, text.selectionEnd, "end"); ed.content = text.value; }
  });
  const preview = h("article", { class: "prose note-preview" });
  if (ed.tab === "preview") {
    fetch("/api/notes-preview", { method: "POST", headers: jsonHeaders, credentials: "same-origin", body: JSON.stringify({ content: ed.content }) })
      .then((r) => r.json()).then((b) => { preview.innerHTML = b.html || ""; });
  }
  const title = h("input", { id: "note-title", class: "note-input", placeholder: "Title, e.g. UPS install", maxlength: "70", value: ed.title });
  title.addEventListener("input", () => { ed.title = title.value; });
  const folder = h("select", { class: "note-input" }, h("option", { value: "", text: "Top level" }),
    (state.noteFolders || []).map((f) => h("option", { value: f, text: f })));
  folder.value = ed.folder || "";
  folder.addEventListener("change", () => { ed.folder = folder.value; });
  const tab = (k, label) => h("button", { type: "button", class: ed.tab === k ? "on" : "", onclick: () => { ed.tab = k; render(); } }, label);
  return h("div", { class: "card note-editor" },
    h("div", { class: "row" }, h("b", { text: ed.mode === "new" ? "New note" : `Editing ${ed.path}` }), h("span", { class: "grow" }),
      h("div", { class: "seg" }, tab("write", "Write"), tab("preview", "Preview"))),
    ed.mode === "new" ? h("div", { class: "note-fields" }, title, folder) : null,
    ed.tab === "write" ? text : preview,
    ed.error ? h("div", { class: "form-error", text: ed.error }) : null,
    h("div", { class: "row note-actions" },
      h("span", { class: "tiny muted", text: "Markdown · Ctrl+S to save" }), h("span", { class: "grow" }),
      h("button", { type: "button", class: "btn ghost", onclick: () => { state.noteEdit = null; render(); } }, "Cancel"),
      h("button", { type: "button", class: "btn small", onclick: saveNote }, ed.saving ? "Saving…" : "Save")));
}

VIEW_FN.notes = () => {
  if (!state.notes) { loadNotes(); return [h("div", { class: "skel", style: { height: "300px" } })]; }
  const newBtn = h("button", { type: "button", class: "btn small", disabled: !state.notesWritable,
    title: state.notesWritable ? "Create a note" : "The notes folder is read-only (see README → Notes)",
    onclick: () => startNote("new") }, "+ New note");
  const list = h("div", { class: "card note-list" },
    h("div", { class: "row" }, searchBox("notes", "Search…"), newBtn),
    state.notesWritable ? null : h("div", { class: "tiny muted", text: "Read-only: the dashboard can't write to the notes folder (see README → Notes)." }),
    state.notes.length ? state.notes.map((n) => h("button", { class: `note-item ${state.note?.path === n.path ? "active" : ""}`,
      onclick: () => { state.noteEdit = null; state.confirmDelete = false; openNote(n.path); } },
      h("div", { class: "t", text: n.title }), h("div", { class: "m", text: `${n.folder ? `${n.folder} · ` : ""}${ago(n.modified)}` }),
      (n.hits || []).map((x) => h("div", { class: "hit", text: x }))))
      : h("div", { class: "empty" }, h("span", { text: "No notes yet. Click “New note” to write the first one." })));
  if (state.noteEdit) return [h("div", { class: "notes" }, list, noteEditor())];
  const body = h("div", { class: "card" });
  if (state.note) {
    const prose = h("article", { class: "prose" });
    prose.innerHTML = state.note.html; // rendered server-side by markdown-it with raw HTML disabled
    for (const a of prose.querySelectorAll("a[href]")) {
      const href = a.getAttribute("href");
      if (/^https?:/i.test(href)) { a.target = "_blank"; a.rel = "noopener noreferrer"; continue; }
      if (/\.md(#.*)?$/i.test(href)) {
        const base = state.note.path.split("/").slice(0, -1);
        for (const part of href.replace(/#.*$/, "").split("/")) { if (part === "..") base.pop(); else if (part && part !== ".") base.push(part); }
        const target = base.join("/");
        a.addEventListener("click", (ev) => { ev.preventDefault(); openNote(target); });
      }
    }
    const canEdit = state.notesWritable && state.note.writable;
    const actions = h("div", { class: "row note-head" },
      h("span", { class: "tiny muted", text: `${state.note.path} · updated ${ago(state.note.modified)}` }), h("span", { class: "grow" }),
      canEdit ? h("button", { type: "button", class: "btn ghost small", onclick: () => startNote("edit") }, "Edit") : null,
      canEdit && !state.confirmDelete ? h("button", { type: "button", class: "btn ghost small danger", onclick: () => { state.confirmDelete = true; render(); } }, "Delete") : null,
      state.confirmDelete ? h("span", { class: "confirm" }, "Delete this note for good?",
        h("button", { type: "button", class: "btn small danger-solid", onclick: deleteNote }, "Delete"),
        h("button", { type: "button", class: "btn ghost small", onclick: () => { state.confirmDelete = false; render(); } }, "Keep")) : null);
    body.append(...[actions, state.noteError ? h("div", { class: "form-error", text: state.noteError }) : null, prose].filter(Boolean));
    state.noteError = "";
  } else {
    body.append(h("div", { class: "empty" }, h("span", { text: "Pick a note on the left, or create a new one." })));
  }
  return [h("div", { class: "notes" }, list, body)];
};

/* ============================================================ global search */
// One search box in the top bar. Searches what Labsight already has in memory (every source's
// data, the alerts and the page names) plus the text of the notes (server-side, /api/notes?q=).
// Press "/" or Ctrl/Cmd+K to focus it; arrows + Enter to pick; Esc to close.
/* ---------------------------------------------------------- Topology (js/topology.js) */
const hist = createCharts({ h, bytes, ago });
VIEW_FN.history = () => {
  const s = state.data?.history || {};
  const since = s.oldest ? new Date(s.oldest * 1000).toLocaleDateString() : null;
  const line = !s.enabled ? "Labsight isn't recording (history: false in config.yaml). Proxmox charts still work."
    : s.error ? `Recording problem: ${s.error}`
      : `Recording every ${state.data?.history?.sample_seconds || 60} s · ${s.metrics ?? 0} metrics · ${s.size_mb ?? 0} of ${s.max_mb ?? "?"} MB${since ? ` · since ${since}` : ""}. Proxmox node and guest charts come from Proxmox itself.`;
  return [hist.page(h("p", { class: "tiny muted mt", text: line }))];
};
const topo = createTopology({ h, dur, ago, bytes, ipText, pill,
  post: (url, body) => fetch(url, { method: "POST", credentials: "same-origin", headers: jsonHeaders, body: JSON.stringify(body) }),
  onSignedOut: () => location.replace(`/login?reason=${signOutReason()}`),
  openDevice: (name, view = "network") => { location.hash = `#${view}`; setTimeout(() => flashText(name), 60); } });
VIEW_FN.topology = () => {
  if (!src("unifi") && !src("proxmox")) return [banner("unifi", "UniFi")];
  setTimeout(topo.refresh, 0);   // after the page is in place: the map needs its size
  return [topo.root];
};

const gs = { q: "", open: false, sel: 0, items: [], notes: [], notesFor: "", timer: null };

const SRC_LABEL = { ups: "UPS", nut: "UPS (NUT)", proxmox: "Proxmox", unifi: "UniFi Network", protect: "UniFi Protect", unas: "UniFi Drive", disks: "Disks",
  pbs: "Backups", snapshots: "Snapshots", portainer: "Containers", portainer_updates: "Updates", pve_updates: "Updates",
  homeassistant: "Home Assistant", github: "GitHub", websites: "Websites", services: "Services", mcp: "MCP" };

function searchRecords() {
  const out = [];
  const add = (view, ico, label, sub, ...words) => {
    if (!label) return;
    out.push({ view, ico, label: String(label), sub, hay: [label, sub, ...words].filter((w) => w !== null && w !== undefined && w !== "")
      .join(" ").toLowerCase() });
  };
  for (const v of VIEWS) add(v.id, v.icon, v.label, "Page", v.group.replace("_", ""));
  const S = (k) => state.data?.sources?.[k]?.data;
  const px = S("proxmox");
  if (px) {
    (px.nodes || []).forEach((n) => add("compute", "server", n.name, `Proxmox node · ${n.status}`));
    (px.guests || []).forEach((g) => add("vms", g.type === "lxc" ? "box" : "monitor", `${g.name}`,
      `${g.type === "lxc" ? "Container (LXC)" : "VM"} ${g.vmid} · ${g.node} · ${g.status}`, g.vmid, g.hastate, "guest"));
    (px.storage || []).forEach((st) => add("compute", "disk", st.storage, `Proxmox storage · ${st.node} · ${st.plugin || ""}`));
  }
  const uf = S("unifi");
  if (uf) {
    (uf.devices || []).forEach((d) => add("network", "network", d.name, `UniFi device · ${d.model} · ${d.ip || ""}`, d.firmware, d.mac, d.state));
    (uf.client_list || []).forEach((c) => add("network", "monitor", c.name, `Client · ${c.ip || ""} · ${c.via || ""}`, c.type, c.access));
    (uf.networks || []).forEach((n) => add("network", "network", n.name, `Network${n.vlan ? ` · VLAN ${n.vlan}` : ""}`));
  }
  {
    allUps().forEach((u) => {
      add(uf ? "network" : "compute", "battery", u.name, `UPS · ${u.on_battery ? "on battery" : "on mains"} · ${u.battery_pct ?? "–"}% · ${minutesText(u.runtime_s)}`, "ups power battery runtime");
      (u.outlets || []).forEach((o) => add("network", "power", `${u.name} ${o.name}`, `UPS outlet ${o.index} · ${o.battery ? "battery + surge" : "surge only"} · ${o.on ? "on" : "off"}`));
    });
  }
  (S("protect")?.devices || []).forEach((d) => add("protect", "camera", d.name, `Protect ${d.kind || "device"} · ${d.model || ""} · ${d.state || ""}`));
  const un = S("unas");
  if (un) {
    (un.pools || []).forEach((p) => add("drive", "hdd", `Pool ${p.number ?? ""}`, `UniFi Drive pool · ${p.status || ""}`, (p.raid || []).map((r) => r.level).join(" ")));
    (un.disks || []).forEach((x) => add("drive", "hdd", `${x.cache ? "Cache" : "Bay"} ${x.slot} · ${x.model || x.type}`, `UniFi Drive · ${x.type} · ${x.state}`));
  }
  (S("disks")?.disks || []).forEach((x) => add("disks", "disk", `${x.node} ${x.dev}`, `Disk · ${x.model || x.type} · ${x.used_for || ""}`, x.serial, x.health));
  const pb = S("pbs");
  if (pb) {
    (pb.datastores || []).forEach((d) => add("backups", "archive", d.store, "PBS datastore"));
    (pb.backups || []).forEach((b) => add("backups", "archive", `${b.type}/${b.id}${b.comment ? ` ${b.comment}` : ""}`, `Backup group · ${b.store} · ${b.count} snapshots`));
  }
  (S("snapshots")?.snapshots || []).forEach((x) => add("backups", "archive", `${x.guest}: ${x.name}`, `Snapshot · ${x.node}`, x.vmid, x.description));
  (S("portainer")?.instances || []).forEach((i) => (i.hosts || []).forEach((hst) => (hst.containers || []).forEach((c) =>
    add("containers", "box", c.name, `Container · ${hst.endpoint || i.name} · ${c.state}`, c.image, c.stack, (c.ports || []).join(" ")))));
  (S("portainer_updates")?.instances || []).forEach((i) => (i.images || []).filter((im) => im.outdated).forEach((im) =>
    add("updates", "download", im.container, `Image update · ${im.image}`, im.stack)));
  (S("pve_updates")?.nodes || []).forEach((n) => (n.packages || []).forEach((pk) =>
    add("updates", "download", pk.name, `Package update · ${n.node} · ${pk.current} → ${pk.latest}`)));
  const ha = S("homeassistant");
  if (ha) {
    (ha.entities || []).forEach((e) => add("home", "home", e.name || e.entity_id, `${e.entity_id} · ${e.state}`));
    (ha.updates || []).forEach((u) => add("home", "download", u.title, `HA update · ${u.installed} → ${u.latest}`));
  }
  (S("github")?.repos || []).forEach((r) => add("github", "branch", r.name, `Repo · ${r.release?.tag || "no release"} · CI ${r.ci?.conclusion || r.ci?.status || "–"}`, r.description, r.language));
  (S("websites")?.sites || []).forEach((w) => add("websites", "globe", w.name, `Website · ${w.url}`));
  (S("services")?.services || []).forEach((v) => add("services", v.icon && hasIcon(v.icon) ? v.icon : "globe", v.name, `Service · ${v.group || ""} · ${v.state}`, v.url, v.description));
  const mc = S("mcp");
  if (mc) add("mcp", "terminal", `labsight-mcp ${mc.version || ""}`, "MCP server");
  (state.data?.alerts || []).forEach((a) => add(SOURCE_VIEW[a.source] || "alerts", "alert", a.text, `Alert · ${a.level} · ${SRC_LABEL[a.source] || a.source}`));
  return out;
}

function runSearch(q) {
  const terms = q.toLowerCase().split(/\s+/).filter(Boolean);
  if (!terms.length) return [];
  const score = (r) => {
    const l = r.label.toLowerCase(), ql = q.toLowerCase();
    const words = l.split(/[^a-z0-9]+/);
    const wordStart = (t) => words.some((w) => w.startsWith(t));
    return (l === ql ? 0 : words.includes(ql) ? 1 : l.startsWith(ql) ? 1.5 : wordStart(ql) ? 2 : l.includes(ql) ? 3 : wordStart(terms[0]) ? 4
      : l.includes(terms[0]) ? 5 : 6) + (r.sub === "Page" ? -0.5 : 0);
  };
  return searchRecords().filter((r) => terms.every((t) => r.hay.includes(t))).sort((a, b) => score(a) - score(b)).slice(0, 40);
}

function closeSearch() {
  gs.open = false;
  $("gsearch-panel")?.remove();
}

function renderSearch() {
  $("gsearch-panel")?.remove();
  if (!gs.open || gs.q.trim().length < 2) return;
  const notes = gs.notesFor === gs.q ? gs.notes.slice(0, 6).map((n) => ({ note: n.path, ico: "book", label: n.title,
    sub: n.hits?.[0] ? n.hits[0] : `Note${n.folder ? ` · ${n.folder}` : ""}` })) : [];
  gs.items = [...gs.items.filter((i) => !i.note), ...notes];
  gs.sel = Math.min(gs.sel, Math.max(0, gs.items.length - 1));
  const rows = gs.items.map((it, i) => h("button", { type: "button", class: `gs-item${i === gs.sel ? " on" : ""}`, role: "option",
    "aria-selected": i === gs.sel ? "true" : "false",
    onmousedown: (e) => { e.preventDefault(); pickSearch(it); } },
    h("span", { class: "gs-ico" }, icon(hasIcon(it.ico) ? it.ico : "search")),
    h("span", { class: "gs-txt" }, h("b", { text: it.label }), h("small", { text: it.sub || "" })),
    h("span", { class: "gs-where", text: it.note ? "Notes" : (VIEW_BY_ID[it.view]?.label || "") })));
  const pending = gs.notesFor !== gs.q;
  const panel = h("div", { class: "gs-panel", id: "gsearch-panel", role: "listbox" },
    rows.length ? rows : h("div", { class: "gs-empty", text: pending ? "Searching…" : `Nothing matches “${gs.q}”.` }),
    pending && rows.length ? h("div", { class: "gs-foot", text: "Searching notes…" }) : null);
  $("gsearch").append(panel);
  panel.querySelector(".gs-item.on")?.scrollIntoView({ block: "nearest" });
}

function onSearchInput(value) {
  gs.q = value;
  gs.open = true;
  gs.sel = 0;
  gs.items = value.trim().length >= 2 ? runSearch(value.trim()) : [];
  clearTimeout(gs.timer);
  if (value.trim().length >= 2) {
    gs.timer = setTimeout(async () => {
      const q = gs.q;
      try {
        const r = await fetch(`/api/notes?q=${encodeURIComponent(q.trim())}`, { credentials: "same-origin" });
        gs.notes = r.ok ? (await r.json()).notes || [] : [];
      } catch (e) { gs.notes = []; }
      gs.notesFor = q;
      if (gs.q === q) renderSearch();
    }, 220);
  }
  renderSearch();
}

async function pickSearch(it) {
  closeSearch();
  $("gsearch-input").blur();
  if (it.note) {
    location.hash = "#notes";
    state.q.notes = "";
    await openNote(it.note);
    return;
  }
  // Pages with their own filter box: narrow them to the result so it's the first thing you see.
  if (it.view === "vms") state.q.guests = it.label;
  if (it.view === "containers") state.q.containers = it.label;
  if (location.hash.slice(1) === it.view) render(); else location.hash = `#${it.view}`;
  if (it.sub !== "Page") setTimeout(() => flashText(it.label), 60);
}

// Scroll to and briefly highlight the first card or row on the page that contains the text.
function flashText(text) {
  const needle = text.toLowerCase().slice(0, 60);
  const walker = document.createTreeWalker($("content"), NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    if (!n.nodeValue.toLowerCase().includes(needle)) continue;
    const box = n.parentElement.closest("tr, .card, .alert, .dev, .unas-pool-row") || n.parentElement;
    box.scrollIntoView({ block: "center", behavior: "smooth" });
    box.classList.add("gs-flash");
    setTimeout(() => box.classList.remove("gs-flash"), 2200);
    return;
  }
}

function initGlobalSearch() {
  const input = h("input", { id: "gsearch-input", type: "search", placeholder: "Search Labsight…", autocomplete: "off",
    "aria-label": "Search everything in Labsight", spellcheck: "false" });
  input.addEventListener("input", () => onSearchInput(input.value));
  input.addEventListener("focus", () => { if (input.value.trim().length >= 2) onSearchInput(input.value); });
  input.addEventListener("blur", () => setTimeout(closeSearch, 120));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { input.value = ""; gs.q = ""; closeSearch(); input.blur(); return; }
    if (!gs.items.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      gs.sel = (gs.sel + (e.key === "ArrowDown" ? 1 : -1) + gs.items.length) % gs.items.length;
      renderSearch();
    } else if (e.key === "Enter") {
      e.preventDefault();
      pickSearch(gs.items[gs.sel]);
    }
  });
  $("gsearch").append(h("label", { class: "search gs-box" }, icon("search"), input, h("kbd", { class: "gs-kbd", text: "/" })));
  document.addEventListener("keydown", (e) => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || "") || document.activeElement?.isContentEditable;
    if ((e.key === "/" && !typing) || (e.key.toLowerCase() === "k" && (e.ctrlKey || e.metaKey))) {
      e.preventDefault();
      input.focus();
      input.select();
    }
  });
}

/* ============================================================ render & routing */
function render() {
  if (drag) return;
  if (!state.data && state.view !== "notes") {
    $("content").replaceChildren(h("div", { class: "grid g-kpi" }, [1, 2, 3, 4, 5, 6].map(() => h("div", { class: "skel", style: { height: "118px" } }))));
    return;
  }
  // History keeps its picks and charts: redraw in place (at most once a minute).
  if (state.view === "history" && !state.editing && hist.mounted()) { hist.refresh(); return; }
  // The map keeps its zoom, position and open panel: refresh it in place.
  if (state.view === "topology" && !state.editing && (src("unifi") || src("proxmox")) && topo.mounted()) { topo.refresh(); return; }
  const active = document.activeElement;
  const focusId = active && active.id ? active.id : null;
  const caret = focusId && active.selectionStart;
  const v = VIEWS.find((x) => x.id === state.view);
  $("title").textContent = v.label;
  const kids = [];
  if (state.data?.demo) kids.push(h("div", { class: "demo-banner" }, icon("alert"), "Demo mode: sample data, not your lab."));
  if (state.editing) {
    kids.push(h("div", { class: "edit-banner" }, icon("move"),
      h("span", { text: "Drag cards to reorder them within their section. Changes save automatically." }),
      h("span", { class: "grow" }),
      h("button", { type: "button", class: "chip", onclick: async () => {
        for (const id of Object.keys(state.layout).filter((k) => k.startsWith(`${state.view}:`))) await saveLayout(id, []);
        render();
      } }, "Reset this page"),
      h("button", { type: "button", class: "chip on", onclick: () => setEditing(false) }, "Done")));
  }
  const viewFn = Object.hasOwn(VIEW_FN, state.view) ? VIEW_FN[state.view] : VIEW_FN.overview; // only our own views
  kids.push(...[viewFn()].flat(Infinity));
  $("content").replaceChildren(...kids.filter(Boolean));
  if (focusId) {
    const el = $(focusId);
    if (el) { el.focus(); if (caret !== null && el.setSelectionRange) el.setSelectionRange(caret, caret); }
  }
}

function route() {
  const id = (location.hash || "#overview").slice(1);
  state.view = VIEWS.some((v) => v.id === id) ? id : "overview";
  if (state.view === "notes") state.notes = null;
  renderNav();
  render();
  window.scrollTo({ top: 0 });
}

buildChrome();
route();
fetch("/api/layout", { credentials: "same-origin" }).then((r) => (r.ok ? r.json() : {})).then((l) => {
  state.layout = l.layout || {};
  render();
}).catch(() => {});
load();
(function poll() {
  setTimeout(async () => { if (!document.hidden) await load(); poll(); }, 1000 * (state.data?.refresh || 30));
})();
setInterval(tickUpdated, 1000);
startIdleWatch();
document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
