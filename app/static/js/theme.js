// Loaded in <head> so the page never flashes the wrong theme.
(function () {
  var t = null;
  try { t = localStorage.getItem("hd-theme"); } catch (e) { /* storage blocked */ }
  if (t !== "light" && t !== "dark") {
    t = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  document.documentElement.setAttribute("data-theme", t);
  var l = null;
  try { l = localStorage.getItem("hd-logo"); } catch (e) { /* storage blocked */ }
  if (l && /^[a-z-]{1,20}$/.test(l)) document.documentElement.setAttribute("data-logo", l);
  var d = null;
  try { d = localStorage.getItem("hd-density"); } catch (e) { /* storage blocked */ }
  if (d === "comfortable" || d === "compact" || d === "dense") document.documentElement.setAttribute("data-density", d);
})();

// Home-screen icon: point the page at the icon that matches what it shows right now, so
// "Add to Home Screen" / "Install app" saves that one. Auto = Aurora in light, Midnight in dark.
// Phones copy the icon when it is added and never refresh it: to change it, remove and re-add.
(function () {
  var ICONS = ["aurora", "midnight", "unifi-proxmox", "emerald", "sunset", "berry"];
  function variant() {
    var root = document.documentElement;
    var dark = root.getAttribute("data-theme") === "dark";
    var logo = root.getAttribute("data-logo") || "auto";
    if (logo === "auto") return dark ? "midnight" : "aurora";
    if (logo === "classic") return dark ? "classic-dark" : "classic-light";
    return ICONS.indexOf(logo) >= 0 ? logo : (dark ? "midnight" : "aurora");
  }
  function link(rel) {
    var el = document.head.querySelector('link[rel="' + rel + '"]');
    if (!el) { el = document.createElement("link"); el.rel = rel; document.head.appendChild(el); }
    return el;
  }
  function sync() {
    if (!document.head) return;
    var v = variant(), dark = document.documentElement.getAttribute("data-theme") === "dark";
    var touch = "/static/img/icons/" + v + "-180.png";
    var manifest = "/manifest.webmanifest?icon=" + v + "&theme=" + (dark ? "dark" : "light");
    var t = link("apple-touch-icon"); if (t.getAttribute("href") !== touch) t.setAttribute("href", touch);
    var m = link("manifest"); if (m.getAttribute("href") !== manifest) m.setAttribute("href", manifest);
    var c = document.head.querySelector('meta[name="theme-color"]');
    if (c) c.setAttribute("content", dark ? "#0a0e16" : "#f3f5f9");
  }
  window.labsightIconVariant = variant;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", sync); else sync();
  if (window.MutationObserver) {
    new MutationObserver(sync).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "data-logo"] });
  }
})();
