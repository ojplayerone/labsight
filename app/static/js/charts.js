// History charts (2.0.0): the History page and the chart window that node, guest, UPS, disk and service cards open.
// Data: GET /api/history (Proxmox's own RRD for nodes and guests, Labsight's history.db for the rest) and
// GET /api/events (alerts, backups, migrations, power, updates, network). Charts are uPlot, vendored in
// /static/vendor and loaded the first time a chart is shown. Strict CSP: no inline scripts or style attributes.
import { icon } from "./icons.js";

const LIB = "/static/vendor/uplot-1.6.32.min.js";
const CSS = "/static/vendor/uplot-1.6.32.min.css";
export const RANGES = [["1h", "1 h"], ["6h", "6 h"], ["24h", "24 h"], ["7d", "7 d"], ["30d", "30 d"], ["90d", "90 d"], ["1y", "1 y"]];
const KIND_LABEL = { alert: "Alerts", security: "Security", backup: "Backups", migration: "Migrations", power: "Power",
  update: "Updates", network: "Network", note: "Notes" };
const KEEP = "hd-history";
const MAX_KEYS = 12;

let lib = null;
function loadLib() {
  lib ||= new Promise((ok, fail) => {
    if (!document.querySelector(`link[href="${CSS}"]`)) {
      const l = document.createElement("link");
      l.rel = "stylesheet";
      l.href = CSS;
      document.head.append(l);
    }
    const s = document.createElement("script");
    s.src = LIB;
    s.onload = () => ok(window.uPlot);
    s.onerror = () => { lib = null; fail(new Error("could not load the chart library")); };
    document.head.append(s);
  });
  return lib;
}

const store = {
  get() { try { return JSON.parse(localStorage.getItem(KEEP) || "{}"); } catch (e) { return {}; } },
  set(v) { try { localStorage.setItem(KEEP, JSON.stringify(v)); } catch (e) { /* private mode */ } },
};

export function createCharts({ h, bytes, ago }) {
  const fmt = (unit, v) => {
    if (v == null || Number.isNaN(v)) return "–";
    const n = (x) => (Math.abs(x) < 10 ? x.toFixed(1) : Math.round(x).toString());
    switch (unit) {
      case "%": return `${n(v)}%`;
      case "B": return bytes(v);
      case "B/s": return `${bytes(v)}/s`;
      case "ms": return `${Math.round(v)} ms`;
      case "count": return `${Math.round(v)}`;
      case "bool": return v >= 0.5 ? "up" : "down";
      case "load": return v.toFixed(2);
      default: return `${n(v)} ${unit}`;
    }
  };

  async function getJSON(url) {
    const r = await fetch(url, { credentials: "same-origin" });
    if (r.status === 401) { location.replace("/login"); throw new Error("signed out"); }
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
  }
  const fetchSeries = (keys, range) => getJSON(`/api/history?range=${encodeURIComponent(range)}&keys=${encodeURIComponent(keys.join(","))}`);
  const fetchEvents = (range) => getJSON(`/api/events?range=${encodeURIComponent(range)}`);

  function palette() {
    const css = getComputedStyle(document.documentElement);
    const v = (n, d) => css.getPropertyValue(n).trim() || d;
    return {
      lines: [v("--accent", "#4060f6"), v("--accent-2", "#0fb5a0"), "#a78bfa", "#f472b6", v("--warn", "#d98a06"), "#60a5fa", "#84cc16", "#fb923c"],
      grid: v("--border", "rgba(127,127,127,.2)"), text: v("--muted", "#8791a7"),
      level: { critical: v("--crit", "#e03a4a"), warning: v("--warn", "#d98a06"), ok: v("--ok", "#12a26b"), info: v("--muted", "#8791a7") },
    };
  }

  // Vertical marks for events, drawn under the lines.
  function eventMarks(events, pal) {
    return {
      hooks: {
        drawAxes: [(u) => {
          const { ctx } = u;
          const [x0, x1] = [u.scales.x.min, u.scales.x.max];
          ctx.save();
          ctx.lineWidth = Math.max(1, devicePixelRatio);
          for (const e of events) {
            if (e.ts < x0 || e.ts > x1) continue;
            const x = Math.round(u.valToPos(e.ts, "x", true));
            ctx.strokeStyle = pal.level[e.level] || pal.level.info;
            ctx.globalAlpha = e.level === "info" ? 0.35 : 0.7;
            ctx.setLineDash(e.level === "ok" ? [3 * devicePixelRatio, 3 * devicePixelRatio] : []);
            ctx.beginPath();
            ctx.moveTo(x, u.bbox.top);
            ctx.lineTo(x, u.bbox.top + u.bbox.height);
            ctx.stroke();
          }
          ctx.restore();
        }],
      },
    };
  }

  // One chart per unit, so a percentage and a byte rate never share an axis.
  function byUnit(series) {
    const groups = new Map();
    for (const s of series) {
      if (!groups.has(s.unit)) groups.set(s.unit, []);
      groups.get(s.unit).push(s);
    }
    return [...groups.entries()];
  }

  // Charts are drawn on a canvas, so a switch between light and dark needs a redraw.
  new MutationObserver(() => {
    for (const p of document.querySelectorAll(".hist-panel")) p.redraw?.();
  }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

  const charts = new Set();
  const resize = new ResizeObserver((entries) => {
    for (const en of entries) {
      const u = en.target.__chart;
      if (u && en.contentRect.width > 40) u.setSize({ width: Math.floor(en.contentRect.width), height: u.height });
    }
  });

  // Y axis as wide as its longest label, so "3.8 MiB/s" isn't cut off on a phone (uPlot's axis-autosize recipe).
  function axisSize(u, values, axisIdx, cycleNum) {
    const axis = u.axes[axisIdx];
    if (cycleNum > 1) return axis._size;
    let size = axis.ticks.size + axis.gap;
    const longest = (values || []).reduce((a, v) => (String(v).length > a.length ? String(v) : a), "");
    if (longest) { u.ctx.font = axis.font[0]; size += u.ctx.measureText(longest).width / devicePixelRatio; }
    return Math.ceil(size);
  }

  function drawChart(uPlot, host, unit, series, events, height, span) {
    const pal = palette();
    const tables = series.map((s) => [s.points.map((p) => p[0]), s.points.map((p) => p[1])]);
    const data = tables.length > 1 ? uPlot.join(tables) : tables[0];
    const opts = {
      width: Math.max(280, host.clientWidth || 600), height,
      cursor: { drag: { x: true, y: false } },
      legend: { live: true },
      scales: { x: { time: true }, y: unit === "bool" ? { range: [0, 1.05] } : { range: (u, lo, hi) => {
        const pad = (hi - lo) * 0.12 || Math.abs(hi) * 0.1 || 1;
        return [unit === "%" || unit === "count" || lo >= 0 ? Math.max(0, lo - pad) : lo - pad, hi + pad];
      } } },
      axes: [
        { stroke: pal.text, grid: { stroke: pal.grid, width: 1 }, ticks: { stroke: pal.grid } },
        { stroke: pal.text, grid: { stroke: pal.grid, width: 1 }, ticks: { stroke: pal.grid }, size: axisSize,
          values: (u, ticks) => ticks.map((t) => fmt(unit, t)) },
      ],
      series: [{ value: (u, v) => (v == null ? "–" : new Date(v * 1000).toLocaleString()) },
        ...series.map((s, i) => ({ label: s.label, stroke: pal.lines[i % pal.lines.length], width: 1.6,
          paths: unit === "bool" ? uPlot.paths.stepped({ align: 1 }) : undefined,
          fill: series.length === 1 ? `${pal.lines[0]}1f` : undefined,
          value: (u, v) => fmt(unit, v) }))],
      plugins: [eventMarks(events, pal), { hooks: { ready: [(u) => { if (span) u.setScale("x", { min: span[0], max: span[1] }); }] } }],
    };
    const u = new uPlot(opts, data, host);
    host.__chart = u;
    charts.add(u);
    resize.observe(host);
    return u;
  }

  function destroy(root) {
    for (const el of root.querySelectorAll(".hist-plot")) {
      if (el.__chart) { resize.unobserve(el); charts.delete(el.__chart); el.__chart.destroy(); el.__chart = null; }
    }
  }

  // A panel: range buttons, one chart per unit, event marks. Used by the chart window and the History page.
  function panel({ keys, range = "24h", height = 220, onRange, showEvents = true }) {
    const wrap = h("div", { class: "hist-panel" });
    const body = h("div", { class: "hist-body" }, h("div", { class: "skel hist-skel" }));
    const seg = h("div", { class: "seg hist-ranges" }, RANGES.map(([k, label]) =>
      h("button", { type: "button", class: k === range ? "on" : "", onclick: () => { range = k; onRange?.(k); draw(); } }, label)));
    const foot = h("div", { class: "tiny muted hist-foot" });
    wrap.append(h("div", { class: "hist-tools" }, seg), body, foot);

    let seq = 0;
    async function draw() {
      const mine = ++seq;
      for (const b of seg.children) b.classList.toggle("on", b.textContent === Object.fromEntries(RANGES)[range]);
      if (!keys.length) {
        destroy(body);
        body.replaceChildren(h("div", { class: "empty", text: "Pick something to chart." }));
        return;
      }
      try {
        const [uPlot, d, ev] = await Promise.all([loadLib(), fetchSeries(keys, range),
          showEvents ? fetchEvents(range).catch(() => ({ events: [] })) : { events: [] }]);
        if (mine !== seq || !wrap.isConnected) return;
        destroy(body);
        const series = d.series.filter((s) => s.points.length);
        if (!series.length) {
          const missing = d.series.find((s) => s.error);
          body.replaceChildren(h("div", { class: "empty" }, missing ? `Can't read this history: ${missing.error}`
            : "No history for this range yet. Labsight starts recording when 2.0 is installed; Proxmox charts go back further."));
          foot.textContent = "";
          return;
        }
        const plots = [];
        body.replaceChildren(...byUnit(series).map(([unit, list]) => {
          const host = h("div", { class: "hist-plot" });
          plots.push([host, unit, list]);
          return h("div", { class: "hist-chart" }, h("div", { class: "hist-unit tiny muted", text: unitName(unit) }), host);
        }));
        for (const [host, unit, list] of plots) drawChart(uPlot, host, unit, list, ev.events || [], height, [d.from, d.to]);
        const sources = ["Proxmox", "Labsight"].filter((x) => series.some((s) => (s.source || "labsight").includes(x.toLowerCase()))).join(" and ");
        const n = (ev.events || []).length;
        foot.textContent = `${sources} history${showEvents && n ? ` · ${n} event${n === 1 ? "" : "s"} marked` : ""} · drag across a chart to zoom, double-click to reset`;
      } catch (e) {
        if (mine === seq) body.replaceChildren(h("div", { class: "empty", text: `Couldn't load the history: ${e.message}` }));
      }
    }
    wrap.redraw = draw;
    wrap.setKeys = (k) => { keys = k; draw(); };
    draw();
    return wrap;
  }

  const unitName = (u) => ({ "%": "percent", B: "bytes", "B/s": "per second", ms: "milliseconds", W: "watts", V: "volts",
    min: "minutes", "°C": "°C", count: "count", bool: "up / down", load: "load average" }[u] || u);

  // ---------------------------------------------------------------- chart window
  function closeWindow() {
    const m = document.querySelector(".hist-modal");
    if (m) { destroy(m); m.remove(); }
    document.removeEventListener("keydown", winKeys);
  }
  function winKeys(e) { if (e.key === "Escape") closeWindow(); }
  function open(title, keys, range) {
    closeWindow();
    const saved = store.get();
    const p = panel({ keys, range: range || saved.windowRange || "24h", height: 200,
      onRange: (r) => store.set({ ...store.get(), windowRange: r }) });
    const modal = h("div", { class: "hist-modal", role: "dialog", "aria-label": `${title} history`,
      onclick: (e) => { if (e.target === modal) closeWindow(); } },
    h("div", { class: "hist-box" },
      h("div", { class: "live-head" }, icon("chart"), h("b", { text: title }), h("span", { class: "grow" }),
        h("a", { class: "chip", href: "#history", onclick: () => { store.set({ ...store.get(), keys }); closeWindow(); } }, "Open in History"),
        h("button", { class: "icon-btn", type: "button", title: "Close (Esc)", onclick: closeWindow }, icon("x"))),
      h("div", { class: "hist-box-body" }, p)));
    document.body.append(modal);
    document.addEventListener("keydown", winKeys);
  }

  // A small chart button for cards and table rows.
  const button = (title, keys, label = "History") => h("button", { type: "button", class: "chip hist-btn", title: `${title}: history`,
    onclick: (e) => { e.preventDefault(); e.stopPropagation(); open(title, keys); } }, icon("chart"), label);

  // ---------------------------------------------------------------- History page
  const page = { el: null, panel: null, metrics: null, keys: [], range: "24h", q: "", kinds: null, fetched: 0 };

  function pickDefaults(metrics) {
    const has = (k) => metrics.some((m) => m.key === k);
    const first = (re) => metrics.find((m) => re.test(m.key))?.key;
    return [first(/^ups\/.*\/load$/), first(/^pve\/node\/[^/]+\/cpu$/), first(/^pbs\/.*\/used_pct$/),
      has("alerts/warning") && "alerts/warning", has("alerts/critical") && "alerts/critical"].filter(Boolean);
  }

  function picker() {
    const groups = new Map();
    const q = page.q.toLowerCase();
    for (const m of page.metrics) {
      if (q && !`${m.label} ${m.group}`.toLowerCase().includes(q)) continue;
      if (!groups.has(m.group)) groups.set(m.group, []);
      groups.get(m.group).push(m);
    }
    const search = h("input", { type: "search", class: "search", id: "hist-q", placeholder: "Find a metric…", value: page.q,
      oninput: () => { page.q = search.value; page.list.replaceChildren(...listItems()); } });
    function listItems() {
      const items = [];
      for (const [g, list] of groups) {
        items.push(h("div", { class: "hist-group tiny muted", text: g }));
        for (const m of list) {
          const on = page.keys.includes(m.key);
          const box = h("input", { type: "checkbox" });
          box.checked = on;
          box.disabled = !on && page.keys.length >= MAX_KEYS;
          box.addEventListener("change", () => {
            page.keys = box.checked ? [...page.keys, m.key] : page.keys.filter((k) => k !== m.key);
            store.set({ ...store.get(), keys: page.keys });
            page.panel.setKeys(page.keys);
            page.list.replaceChildren(...listItems());
            page.count.textContent = `${page.keys.length} of ${MAX_KEYS}`;
          });
          items.push(h("label", { class: `hist-item ${on ? "on" : ""}` }, box, h("span", { text: m.label }),
            h("span", { class: "tiny muted", text: m.unit === "bool" ? "up/down" : m.unit })));
        }
      }
      return items.length ? items : [h("div", { class: "empty", text: "Nothing matches." })];
    }
    page.list = h("div", { class: "hist-list" });
    page.count = h("span", { class: "tag", text: `${page.keys.length} of ${MAX_KEYS}` });
    page.list.replaceChildren(...listItems());
    return h("div", { class: "card hist-picker" },
      h("div", { class: "section-head" }, h("h2", { text: "Metrics" }), page.count,
        h("button", { type: "button", class: "chip", onclick: () => {
          page.keys = [];
          store.set({ ...store.get(), keys: [] });
          page.panel.setKeys([]);
          page.list.replaceChildren(...listItems());
          page.count.textContent = `0 of ${MAX_KEYS}`;
        } }, "Clear")),
      search, page.list);
  }

  async function eventList() {
    const box = h("div", { class: "card hist-events" });
    let ev = [];
    try { ev = (await fetchEvents(page.range)).events || []; } catch (e) { /* shown empty */ }
    const kinds = [...new Set(ev.map((e) => e.kind))];
    page.kinds ||= new Set(kinds.filter((k) => k !== "network"));   // network events are many: off until asked
    const chips = h("div", { class: "row wrap" }, kinds.map((k) => h("button", { type: "button",
      class: `chip ${page.kinds.has(k) ? "on" : ""}`,
      onclick: () => { if (page.kinds.has(k)) page.kinds.delete(k); else page.kinds.add(k); fill(); } },
    `${KIND_LABEL[k] || k} · ${ev.filter((e) => e.kind === k).length}`)));
    const list = h("div", { class: "hist-event-list" });
    function fill() {
      for (const [i, c] of [...chips.children].entries()) c.classList.toggle("on", page.kinds.has(kinds[i]));
      const rows = ev.filter((e) => page.kinds.has(e.kind)).slice(0, 200);
      list.replaceChildren(...(rows.length ? rows.map((e) => h("div", { class: `hist-event ${e.level}` },
        h("span", { class: `dot ${e.level === "critical" ? "crit" : e.level === "warning" ? "warn" : e.level === "ok" ? "ok" : "muted"}` }),
        h("span", { class: "tiny muted mono", title: new Date(e.ts * 1000).toLocaleString(), text: when(e.ts) }),
        h("span", { class: "chip", text: KIND_LABEL[e.kind] || e.kind }), h("span", { text: e.text })))
        : [h("div", { class: "empty", text: "No events in this range." })]));
    }
    fill();
    box.append(h("div", { class: "section-head" }, h("h2", { text: "Events" }), h("span", { class: "tag", text: RANGES.find((r) => r[0] === page.range)?.[1] || "" })),
      chips, list);
    return box;
  }
  const when = (ts) => {
    const d = new Date(ts * 1000);
    const today = new Date().toDateString() === d.toDateString();
    return today ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : d.toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  };

  async function mountPage(el, status) {
    page.el = el;
    try {
      const d = await getJSON("/api/history/metrics");
      page.metrics = d.metrics;
      if (!d.enabled && !d.metrics.length) {
        el.replaceChildren(h("div", { class: "empty", text: "History is turned off (history: false in config.yaml)." }));
        return;
      }
    } catch (e) {
      el.replaceChildren(h("div", { class: "empty", text: `Couldn't load the metric list: ${e.message}` }));
      return;
    }
    const saved = store.get();
    const known = new Set(page.metrics.map((m) => m.key));
    page.keys = (saved.keys || []).filter((k) => known.has(k)).slice(0, MAX_KEYS);
    if (!page.keys.length) page.keys = pickDefaults(page.metrics);
    page.range = saved.range || "24h";
    const evSlot = h("div", {});
    const refreshEvents = async () => evSlot.replaceChildren(await eventList());
    page.panel = panel({ keys: page.keys, range: page.range, height: 240,
      onRange: (r) => { page.range = r; store.set({ ...store.get(), range: r }); refreshEvents(); } });
    page.refreshEvents = refreshEvents;
    el.replaceChildren(h("div", { class: "hist-layout" }, picker(),
      h("div", { class: "hist-main" }, h("div", { class: "card" }, page.panel), evSlot)), status);
    page.fetched = Date.now();
    refreshEvents();
  }

  return {
    button, open, fmt,
    page(statusLine) {
      const el = h("div", { class: "hist-page" }, h("div", { class: "skel hist-skel" }));
      mountPage(el, statusLine);
      return el;
    },
    mounted: () => !!page.el?.isConnected,
    refresh() {   // called on every dashboard refresh: redraw at most once a minute, keep picks and zoom-free state
      if (Date.now() - page.fetched < 60000) return;
      page.fetched = Date.now();
      page.panel?.redraw();
      page.refreshEvents?.();
    },
    ago,
  };
}
