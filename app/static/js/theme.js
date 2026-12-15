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
