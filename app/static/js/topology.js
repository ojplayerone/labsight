// Infrastructure -> Topology: the network drawn as a tree (gateway on top) with Cytoscape.js.
// Data: GET /api/topology (see app/topology.py). dagre works out the positions; both libraries are
// vendored in /static/vendor and loaded the first time the page is opened.
// Look: a terminal window with rack hardware in it. It stays dark in both themes, like a real rack.
import { icon } from "./icons.js";

const LIBS = ["/static/vendor/cytoscape-3.35.1.min.js", "/static/vendor/dagre-3.1.5.min.js"];

// Icon per device type; the colours are --topo-* in app.css. Each type also has its own hardware drawing (see art).
const ICONS = { gateway: "router", switch: "switch", ap: "wifi", proxmox: "server", nas: "hdd", backup: "archive", server: "server",
  pc: "monitor", ups: "battery", device: "network" };
const SIZE = { gateway: [168, 38], switch: [168, 38], nas: [168, 38], ups: [168, 54], ap: [54, 54], pc: [66, 54], device: [84, 38] };
const BOX_SIZE = [118, 54];               // Proxmox nodes and other servers
const NODE = 54, BOX = 180, PILL_W = 158, PILL_H = 24, PILL_GAP = 6;
const FONT = '"JetBrains Mono", ui-monospace, Menlo, Consolas, monospace';
const STP_BAD = ["blocking", "discarding", "broken"];
const LINK_TEXT = { ok: "OK", slow: "Slower than it could be", blocked: "Blocked by spanning tree (STP)", down: "Down" };

const speed = (m) => (!m ? "" : m >= 1000 ? `${m / 1000}G` : `${m}M`);
const short = (s, n) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);

let libs = null;
function loadLibs() {
  libs ||= LIBS.reduce((p, src) => p.then(() => new Promise((ok, fail) => {
    const s = document.createElement("script");
    s.src = src;
    s.onload = ok;
    s.onerror = () => fail(new Error(`could not load ${src}`));
    document.head.append(s);
  })), Promise.resolve()).catch((e) => { libs = null; throw e; });
  return libs;
}

/* ---------------------------------------------------------- hardware drawings (SVG, used as node pictures) */
const sizeOf = (n) => SIZE[n.type] || BOX_SIZE;
const rect = (x, y, w, hh, fill, extra = "") => `<rect x="${x}" y="${y}" width="${w}" height="${hh}" fill="${fill}" ${extra}/>`;
const dot = (x, y, r, fill) => `<circle cx="${x}" cy="${y}" r="${r}" fill="${fill}"/>`;

function portArt(ports, x, y, w, hh, c) {
  if (!ports.length) return "";
  const rows = ports.length > 12 ? 2 : 1, cols = Math.ceil(ports.length / rows), step = Math.min(10, w / cols), size = step - 2;
  const tall = rows === 1 ? Math.min(11, hh) : 8, top = y + (hh - rows * tall - (rows - 1) * 3) / 2;
  return ports.map((p, i) => {
    const px = x + Math.floor(i / rows) * step, py = top + (i % rows) * (tall + 3);
    const lit = STP_BAD.includes(p.stp) ? c.red : p.up ? c.green : "#3a414b";
    return rect(px, py, size, tall, "#1d2229", /SFP/.test(p.connector || "") ? 'stroke="#8a939e" stroke-width="1"' : "")
      + rect(px + 1.2, py + tall - 4.6, size - 2.4, 3.4, lit);
  }).join("");
}

// A device as rack hardware: its real ports, lit when up; the coloured tag on the left is the device type.
function art(n, c) {
  const [w, hh] = sizeOf(n), led = { ok: "#2ea043", warn: c.amber, crit: c.red }[n.health] || "#8b949e", tag = c.type;
  const sym = (x, y, size, ink = "#0a0e13") => {
    const svg = icon(ICONS[n.type] || ICONS.device);
    for (const [k, v] of Object.entries({ x, y, width: size, height: size, stroke: ink, fill: "none", "stroke-width": 2,
      "stroke-linecap": "round", "stroke-linejoin": "round" })) svg.setAttribute(k, v);
    return new XMLSerializer().serializeToString(svg);
  };
  const grad = (id, a, b, x2 = 0) => `<linearGradient id="${id}" x1="0" y1="0" x2="${x2}" y2="1"><stop offset="0" stop-color="${a}"/><stop offset="1" stop-color="${b}"/></linearGradient>`;
  const defs = `<defs>${grad("p", "#f4f5f7", "#d3d8df")}${grad("d", "#2b323b", "#0d0f12")}${grad("l", "#0b3d91", "#1f6feb", 1)}`
    + `<clipPath id="k"><rect x="1" y="1" width="${w - 2}" height="${hh - 2}" rx="4"/></clipPath></defs>`;
  const strip = `<g clip-path="url(#k)">${rect(1, 1, 25, hh, tag)}</g>${sym(5.5, hh / 2 - 8, 16)}`;
  const leds = dot(w - 18, hh / 2, 2.5, led) + dot(w - 11, hh / 2, 2.5, "#1f6feb");
  const plate = rect(1, 1, w - 2, hh - 2, "url(#p)", 'rx="4" stroke="#b9bec5"') + strip
    + dot(w - 4.5, 5, 1.1, "#8a939e") + dot(w - 4.5, hh - 5, 1.1, "#8a939e");
  let body;
  if (n.type === "gateway") {
    body = plate + rect(32, 11, 24, 16, "url(#l)", 'rx="1.5" stroke="#1d2229"') + portArt(n.ports, 61, 6, w - 86, hh - 12, c) + leds;
  } else if (n.type === "nas") {
    body = plate + [0, 1, 2, 3].map((i) => rect(32 + i * 28, 8, 25, hh - 16, "#d9dde2", 'rx="1.5" stroke="#a5abb3"')
      + [0, 1, 2, 3].map((k) => rect(35 + i * 28, 12 + k * 4.2, 19, 1.3, "#a5abb3")).join("")).join("") + leds;
  } else if (n.type === "ups") {
    const holes = Array.from({ length: 60 }, (_, i) => dot(76 + (i % 12) * 5.8, 15 + Math.floor(i / 12) * 6, 1.2, "#9aa0a8")).join("");
    body = plate + rect(32, 14, 34, 26, "url(#l)", 'rx="2" stroke="#1d2229"') + rect(39, 22, 17, 10, "none", 'rx="1.5" stroke="#a5d6ff"')
      + rect(41, 24, 10, 6, c.green) + rect(57, 25, 2, 4, "#a5d6ff") + holes + leds;
  } else if (n.type === "ap") {
    body = dot(27, 27, 26, "url(#p)") + `<circle cx="27" cy="27" r="18" fill="none" stroke="${tag}" stroke-width="3"/>` + sym(18.5, 16, 17, "#1d2229") + dot(27, 38.5, 2.2, led);
  } else if (n.type === "pc") {                       // a small CRT, because of course
    body = rect(5, 1, 56, 43, "#d8d2c0", 'rx="5" stroke="#f1ecdc"') + rect(10, 6, 46, 30, "#07130b", 'rx="5" stroke="#8f8a7b"')
      + `<path d="m17 15 5 4-5 4" fill="none" stroke="${c.green}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>` + rect(25, 22, 9, 2.6, c.green)
      + [10, 14, 18, 22, 26, 30].map((y) => rect(11, y, 44, .7, "rgba(126,231,135,.16)")).join("")
      + rect(10, 39, 14, 2.4, tag) + dot(53, 40, 1.8, led) + rect(24, 44, 18, 4, "#b8b2a0") + rect(15, 48, 36, 5, "#d8d2c0", 'rx="2"');
  } else if (n.type === "switch" || n.type === "device") {
    body = plate + portArt(n.ports, 32, 6, w - 56, hh - 12, c) + leds;
  } else {
    body = rect(1, 1, w - 2, hh - 2, "url(#d)", 'rx="5" stroke="#4b5563"') + strip
      + [0, 1, 2, 3, 4].map((i) => rect(34, 10 + i * 5.6, w - 43, 2, "#454c56")).join("") + dot(36.5, hh - 9, 2.6, led) + dot(45, hh - 9, 2.6, "#1f6feb");
  }
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${w * 3}" height="${hh * 3}" viewBox="0 0 ${w} ${hh}">${defs}${body}</svg>`;
  return `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`;
}

export function createTopology({ h, dur, ago, ipText, pill, onSignedOut, openDevice }) {
  let cy = null, data = null, signature = "", busy = false, network = null, query = "", failed = "";
  const expanded = new Set();

  /* ---------------------------------------------------------- page skeleton (kept between refreshes) */
  const canvas = h("div", { class: "topo-canvas", role: "img", "aria-label": "Network topology map" });
  const panel = h("aside", { class: "topo-panel hidden", "aria-label": "Details" });
  const message = h("div", { class: "topo-msg", text: "Loading the map…" });
  const problems = h("div", { class: "topo-problems" });
  const notes = h("div", { class: "topo-notes" });
  const legend = h("div", { class: "topo-legend" });
  const counts = h("span", { class: "topo-counts" });
  const chips = h("div", { class: "topo-chips", role: "group", "aria-label": "Show one network" });
  const search = h("input", { id: "search-topology", type: "search", placeholder: "Find a device or client…", autocomplete: "off" });
  search.addEventListener("input", () => { query = search.value.trim().toLowerCase(); applyFade(true); });
  const btn = (label, title, fn) => h("button", { type: "button", class: "btn small ghost", title, "aria-label": title, onclick: fn }, label);
  const zoomBy = (f) => cy?.animate({ zoom: { level: cy.zoom() * f, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } }, duration: 120 });
  const root = h("div", { class: "topo" },
    h("div", { class: "topo-title" }, h("span", { class: "topo-dots" }, h("i"), h("i"), h("i")),
      h("span", { class: "topo-cmd" }, h("b", { text: "lab" }), ":~$ ./topology --live", h("i", { class: "topo-cursor" })), counts),
    h("div", { class: "topo-bar" }, h("label", { class: "search" }, icon("search"), search), chips),
    problems,
    h("div", { class: "topo-wrap" }, canvas, message,
      h("div", { class: "topo-zoom" }, btn("+", "Zoom in", () => zoomBy(1.3)), btn("−", "Zoom out", () => zoomBy(1 / 1.3)),
        btn("fit", "Show the whole map", () => cy?.animate({ fit: { padding: 24 }, duration: 200 }))),
      panel),
    notes, legend);
  const css = (name) => getComputedStyle(root).getPropertyValue(name).trim();

  /* ---------------------------------------------------------- look */
  const colourOf = (i) => (i === null || i === undefined ? css("--off") : css(`--topo-v${i}`));
  const ledOf = (x) => css({ ok: "--ok", warn: "--warn", crit: "--crit" }[x] || "--off");
  const lineOf = (e) => css({ slow: "--warn", blocked: "--crit", down: "--crit" }[e.data("status")] || "--topo-wire");

  function styles() {
    const text = css("--text"), bg = css("--topo-bg"), line = css("--border");
    return [
      { selector: "node", style: { "font-family": FONT, color: text, "min-zoomed-font-size": 5, "overlay-opacity": 0 } },
      { selector: "node.device", style: {
        width: "data(w)", height: "data(h)", shape: (n) => (n.data("type") === "ap" ? "ellipse" : "round-rectangle"), "corner-radius": 5,
        "background-opacity": 0, "background-image": "data(art)", "background-width": "100%", "background-height": "100%",
        label: "data(label)", "font-size": 11.5, "font-weight": 700, "text-valign": "bottom", "text-margin-y": 9,
        "text-wrap": "wrap", "text-max-width": BOX - 6, "line-height": 1.2,
        "text-background-color": bg, "text-background-opacity": .92, "text-background-padding": 2 } },
      { selector: "node.device[health != 'ok']", style: {
        "outline-width": 2.5, "outline-offset": 4, "outline-style": "dashed", "outline-color": (n) => ledOf(n.data("health")) } },
      { selector: "node.pill", style: {
        shape: "round-rectangle", width: PILL_W, height: PILL_H, "corner-radius": 4,
        "background-color": css("--topo-bar"), "border-width": 1.5, "border-color": (n) => colourOf(n.data("colour")),
        label: "data(label)", "font-size": 10.5, "font-weight": 400, "text-valign": "center", "z-index": 5 } },
      { selector: "node.pill.group", style: {
        "background-fill": "linear-gradient", "background-gradient-direction": "to-right",
        "background-gradient-stop-colors": (n) => `${colourOf(n.data("colour"))} ${colourOf(n.data("colour"))} ${css("--topo-bar")} ${css("--topo-bar")}`,
        "background-gradient-stop-positions": "0% 5% 5% 100%" } },
      { selector: "node.box", style: {
        shape: "round-rectangle", "background-color": bg, "background-opacity": 1, padding: 8, "corner-radius": 6,
        "border-width": 1.5, "border-color": (n) => colourOf(n.data("colour")), "z-compound-depth": "top", label: "" } },
      { selector: "node.client", style: { "z-compound-depth": "top", "border-width": 1 } },
      { selector: "edge", style: {
        "font-family": FONT, "font-size": 9.5, color: css("--text-2"), width: (e) => (e.data("speed") >= 10000 ? 4 : e.data("speed") >= 2500 ? 3 : 2),
        "line-color": lineOf, "line-style": (e) => (e.data("status") === "blocked" || e.data("status") === "down" ? "dashed" : e.data("kind") === "wired" ? "solid" : "dotted"),
        "overlay-opacity": 0,
        "min-zoomed-font-size": 5 } },
      { selector: "edge.link", style: {
        "curve-style": "round-taxi", "taxi-radius": 9, "taxi-direction": "downward", "taxi-turn": "data(turn)", "taxi-turn-min-distance": 4,
        "target-label": "data(label)", "target-text-offset": "data(gap)", "text-wrap": "wrap", "line-height": 1.15,
        "text-background-color": bg, "text-background-opacity": 1, "text-background-padding": 3, "text-background-shape": "round-rectangle",
        "text-border-width": 1, "text-border-color": line, "text-border-opacity": 1,
        "underlay-color": lineOf, "underlay-opacity": .13, "underlay-padding": 4 } },
      { selector: "edge.extra", style: {
        "curve-style": "unbundled-bezier", "control-point-distances": 70, "control-point-weights": .5,
        "target-label": "", label: "data(label)" } },
      { selector: "edge.link[status = 'slow'], edge.link[status = 'blocked'], edge.link[status = 'down']", style: {
        color: lineOf, "font-weight": 700, width: 4 } },
      // Siblings share the first part of the line: keep it grey, colour only the branch with the problem.
      { selector: "edge.link", style: { "z-index": 2 } },
      { selector: "edge.link[status = 'slow'], edge.link[status = 'down']", style: { "z-index": 1, width: 3 } },
      { selector: "edge.stem", style: { "curve-style": "straight", width: 1.5, "line-style": "solid", "line-color": css("--off"), opacity: .7 } },
      { selector: ".faded", style: { opacity: .14 } },
      { selector: "node.hit", style: { "underlay-color": css("--ok"), "underlay-opacity": .35, "underlay-padding": 9 } },
      { selector: ".picked", style: { "underlay-color": css("--ok"), "underlay-opacity": .22, "underlay-padding": 7 } },
    ];
  }

  /* ---------------------------------------------------------- graph elements */
  const byId = (id) => data.nodes.find((n) => n.id === id);
  const groupById = (id) => data.groups.find((g) => g.id === id);
  const portText = (p) => (p ? `P${p}` : "");
  const plain = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
  // The model is left out when the name already says it.
  const deviceLabel = (n) => `${short(n.name, 40)}${n.model && !plain(n.name).includes(plain(n.model)) ? `\n${short(n.model, 20)}` : ""}`;
  const labelHeight = (n) => 17 + 14 * deviceLabel(n).split("\n").reduce((s, line) => s + Math.ceil(line.length / 23), 0);
  const groupLabel = (g) => `${short(g.kind === "guests" ? "VMs & CTs" : g.label, 17)} ×${g.count}`;
  function linkLabel(e) {
    const ports = e.source_port && e.target_port ? `P${e.source_port} → P${e.target_port}` : portText(e.source_port || e.target_port);
    const bits = [speed(e.speed), e.poe_w ? `${e.poe_w} W` : "", e.kind === "wireless" ? "mesh" : ""].filter(Boolean).join(" · ");
    const state = { blocked: "BLOCKED (STP)", down: "DOWN" }[e.status];
    return [ports, state || bits].filter(Boolean).join("\n");
  }
  const inks = (n) => ({ green: css("--ok"), amber: css("--warn"), red: css("--crit"), type: css(`--topo-${n.type}`) });
  const nodeData = (n) => ({ id: n.id, type: n.type, health: n.health, label: deviceLabel(n), w: sizeOf(n)[0], h: sizeOf(n)[1], art: art(n, inks(n)) });
  const groupData = (g) => ({ id: g.id, colour: g.colour, label: groupLabel(g) });
  const edgeData = (e) => ({ id: e.id, source: e.source, target: e.target, speed: e.speed || 0, status: e.status, kind: e.kind, label: linkLabel(e),
    ...((low) => ({ turn: `${-74 - low}px`, gap: 34 + low }))((NODE - sizeOf(byId(e.target))[1]) / 2) });   // low devices sit lower: keep trunks and labels in line

  // Every device plus its client badges is one dagre box: badges go under a leaf, beside a device with children.
  function positions() {
    const g = new window.dagre.graphlib.Graph();
    g.setGraph({ rankdir: "TB", nodesep: 12, ranksep: 92, marginx: 20, marginy: 20 });
    g.setDefaultEdgeLabel(() => ({}));
    const kids = new Set(data.nodes.map((n) => n.parent).filter(Boolean));
    const depth = (n) => (n.parent && byId(n.parent) ? 1 + depth(byId(n.parent)) : 0);
    const tall = {}, info = {};
    for (const n of data.nodes) {
      const mine = data.groups.filter((x) => x.parent === n.id);
      const beside = kids.has(n.id) && mine.length > 0;
      const stack = mine.length * (PILL_H + PILL_GAP);
      const height = beside ? Math.max(NODE + labelHeight(n), stack) : NODE + labelHeight(n) + stack;
      const width = beside ? BOX + PILL_W + 24 : BOX;
      const d = depth(n);
      tall[d] = Math.max(tall[d] || 0, height);
      info[n.id] = { mine, beside, d };
      g.setNode(n.id, { width, height });
    }
    // Children from left to right in port order. A tree has no crossings to avoid, so dagre may keep that order.
    const portOf = (n) => data.edges.find((e) => e.target === n.id && e.source === n.parent)?.source_port ?? 999;
    for (const n of data.nodes.filter((x) => x.parent && byId(x.parent)).sort((a, b) => portOf(a) - portOf(b))) g.setEdge(n.parent, n.id);
    window.dagre.layout(g, { disableOptimalOrderHeuristic: true });
    const pos = {};
    for (const n of data.nodes) {
      const { mine, beside, d } = info[n.id], b = g.node(n.id);
      const left = b.x - b.width / 2, top = b.y - tall[d] / 2;       // one line per level, whatever the badge count
      const x = left + BOX / 2;
      pos[n.id] = { x, y: top + NODE / 2 };
      mine.forEach((gr, i) => {
        const y = (beside ? top : top + NODE + labelHeight(n)) + i * (PILL_H + PILL_GAP) + PILL_H / 2;
        pos[gr.id] = { x: beside ? left + BOX + 14 + PILL_W / 2 : x, y };
      });
    }
    return pos;
  }

  function elements() {
    const pos = positions(), els = [];
    for (const n of data.nodes) els.push({ data: nodeData(n), position: pos[n.id], classes: "device" });
    for (const g of data.groups) {
      els.push({ data: groupData(g), position: pos[g.id], classes: "pill group" });
      els.push({ data: { id: `stem:${g.id}`, source: g.parent, target: g.id }, classes: "stem" });
    }
    for (const e of data.edges) els.push({ data: edgeData(e), classes: `link${e.extra ? " extra" : ""}` });
    return els;
  }

  // An expanded badge opens in place, on top of the map: nothing else moves.
  function drawExpanded(id) {
    cy.remove(cy.getElementById(`box:${id}`).union(cy.getElementById(`box:${id}`).children()));
    const g = groupById(id);
    if (!g || !expanded.has(id)) { expanded.delete(id); return; }
    const at = cy.getElementById(id).position(), cols = g.count > 20 ? 3 : g.count > 8 ? 2 : 1;
    const rows = Math.ceil(g.count / cols), step = PILL_H + 4;
    cy.add([{ data: { id: `box:${id}`, colour: g.colour }, classes: "box", selectable: false },
      ...g.clients.map((c, i) => ({
        data: { id: `cl:${id}:${i}`, parent: `box:${id}`, group: id, label: short(c.name, 21), colour: colourFor(c.network) },
        classes: "pill client",
        position: { x: at.x + (Math.floor(i / rows) - (cols - 1) / 2) * (PILL_W + 6), y: at.y + PILL_H + 14 + (i % rows) * step } }))]);
  }
  const colourFor = (net) => data.legend.networks?.find((n) => n.name === net)?.colour ?? null;

  function draw() {
    const sig = JSON.stringify([data.nodes.map((n) => [n.id, n.parent]), data.groups.map((g) => g.id), data.edges.map((e) => e.id)]);
    if (!cy) {
      cy = window.cytoscape({ container: canvas, style: styles(), autoungrabify: true, boxSelectionEnabled: false, minZoom: .15, maxZoom: 2.5 });
      cy.on("tap", (ev) => {
        if (ev.target === cy) { closePanel(); return; }
        const el = ev.target;
        if (el.hasClass("device")) pick("node", el.id());
        else if (el.hasClass("group")) toggleGroup(el.id());
        else if (el.hasClass("client")) pick("group", el.data("group"));
        else if (el.hasClass("link")) pick("edge", el.id());
      });
      cy.on("mouseover", "node.device, node.group, node.client, edge.link", () => canvas.classList.add("over"));
      cy.on("mouseout", () => canvas.classList.remove("over"));
    }
    if (sig !== signature) {
      const first = !signature;
      signature = sig;
      cy.batch(() => { cy.elements().remove(); cy.add(elements()); });
      if (first) firstView();
    } else {
      cy.batch(() => {
        for (const n of data.nodes) cy.getElementById(n.id).data(nodeData(n));
        for (const g of data.groups) cy.getElementById(g.id).data(groupData(g));
        for (const e of data.edges) {
          const { source, target, ...rest } = edgeData(e);     // the ends of an edge can't change
          cy.getElementById(e.id).data(rest);
        }
      });
    }
    [...expanded].forEach(drawExpanded);
    applyFade(false);
  }

  // The whole map when it is readable that way; on a phone, the gateway and what's right below it.
  function firstView() {
    cy.resize();
    cy.fit(undefined, 24);
    if (cy.zoom() > 1.15) { cy.zoom(1.15); cy.center(); }
    if (cy.zoom() < .5) {
      const top = data.nodes.find((n) => !n.parent);
      const p = top && cy.getElementById(top.id).position();
      cy.zoom(.7);
      if (p) cy.pan({ x: cy.width() / 2 - p.x * .7, y: 50 - (p.y - NODE / 2) * .7 });
    }
  }

  /* ---------------------------------------------------------- network filter + search */
  function applyFade(move) {
    if (!cy || !data) return;
    const keep = new Set(), hits = new Set();
    const keepUp = (id) => { for (let n = byId(id); n && !keep.has(n.id); n = byId(n.parent)) keep.add(n.id); };
    if (network) {
      for (const g of data.groups) if (g.networks.includes(network)) { keep.add(g.id); keepUp(g.parent); }
      for (const n of data.nodes) if (n.network === network) keepUp(n.id);
    }
    if (query) {
      const has = (...w) => w.some((x) => x && String(x).toLowerCase().includes(query));
      for (const n of data.nodes) if (has(n.name, n.model, n.ip)) hits.add(n.id);
      for (const g of data.groups) if (has(g.label) || g.clients.some((c) => has(c.name, c.ip))) hits.add(g.id);
    }
    cy.batch(() => {
      cy.elements().removeClass("faded hit");
      if (network) {
        cy.elements(".device, .group").forEach((el) => { if (!keep.has(el.id())) el.addClass("faded"); });
        cy.edges().forEach((el) => { if (!keep.has(el.data("source")) || !keep.has(el.data("target"))) el.addClass("faded"); });
        cy.elements(".client").forEach((el) => {
          const c = groupById(el.data("group"))?.clients[+el.id().split(":").pop()];
          if (c?.network !== network) el.addClass("faded");
        });
      }
      hits.forEach((id) => cy.getElementById(id).removeClass("faded").addClass("hit"));
    });
    if (move && hits.size) {
      const el = cy.collection([...hits].map((id) => cy.getElementById(id)[0]).filter(Boolean));
      cy.animate(hits.size === 1 ? { center: { eles: el }, zoom: Math.max(cy.zoom(), .9), duration: 250 } : { center: { eles: el }, duration: 250 });
    }
    search.classList.toggle("nohit", Boolean(query) && !hits.size);
  }

  /* ---------------------------------------------------------- side panel (a bottom sheet on phones) */
  let picked = null;
  function closePanel() { picked = null; panel.classList.add("hidden"); cy?.elements().removeClass("picked"); }
  function pick(kind, id) { picked = { kind, id }; renderPanel(true); }
  function toggleGroup(id) {
    if (expanded.has(id)) { expanded.delete(id); drawExpanded(id); closePanel(); return; }
    [...expanded].forEach((x) => { expanded.delete(x); drawExpanded(x); });   // one at a time keeps the map readable
    expanded.add(id);
    drawExpanded(id);
    applyFade(false);
    pick("group", id);
    const box = cy.getElementById(`box:${id}`).renderedBoundingBox();     // bring the opened list into view
    const over = Math.min(box.y2 - cy.height() + 16, box.y1 - 40);
    if (over > 0) cy.animate({ panBy: { x: 0, y: -over }, duration: 200 });
  }
  const kv = (k, v) => (v === null || v === undefined || v === "" ? null
    : h("div", { class: "kv" }, h("span", { text: k }), v instanceof Node ? v : h("b", { text: String(v) })));
  const pct = (v) => (typeof v === "number" ? `${Math.round(v)}%` : null);
  const netChip = (name) => (name ? h("span", { class: "chip" }, swatch(colourFor(name)), name) : null);
  const swatch = (c) => h("i", { class: "topo-dot", style: { background: c === null || c === undefined ? "var(--off)" : `var(--topo-v${c})` } });
  const goTo = (id, text) => h("button", { type: "button", class: "topo-link", onclick: () => {
    const el = cy.getElementById(id);
    if (el.length) cy.animate({ center: { eles: el }, duration: 200 });
    pick(groupById(id) ? "group" : "node", id);
  } }, text);

  function clientRows(list) {
    return h("ul", { class: "topo-clients" }, list.map((c) => h("li", {}, swatch(colourFor(c.network)),
      h("div", {}, h("b", { text: c.name }), h("small", {}, [c.network && (c.vlan ? `${c.network} (VLAN ${c.vlan})` : c.network),
        typeof c.signal === "number" ? `${c.signal} dBm` : c.port ? `port ${c.port}` : null].filter(Boolean).join(" · "))),
      c.ip ? ipText(c.ip) : null)));
  }

  function portRows(n) {
    if (!n.ports.length) return null;
    const bad = (p) => STP_BAD.includes(p.stp);
    return h("div", { class: "topo-ports" }, h("div", { class: "meter-label" }, h("span", { text: "Ports" }),
      h("b", { text: `${n.ports.filter((p) => p.up).length} / ${n.ports.length} up` })),
    h("table", {}, h("tbody", {}, n.ports.map((p) => h("tr", { class: bad(p) ? "crit" : p.up ? "" : "off" },
      h("td", { class: "num", text: p.idx }), h("td", { text: p.up ? speed(p.speed) || "up" : "down" }),
      h("td", { text: bad(p) ? "STP blocked" : p.poe_w ? `${p.poe_w} W` : "" }), h("td", { text: p.to || (p.name !== `Port ${p.idx}` ? p.name : "") }))))));
  }

  function nodePanel(n) {
    const label = data.legend.types.find((t) => t.id === n.type)?.label || "Device";
    const parent = n.parent && byId(n.parent);
    return [n.name, label, [
      h("div", { class: "row" }, pill(n.state, { ok: "ok", warn: "warn", crit: "crit" }[n.health]), n.network ? netChip(n.network) : null,
        n.update ? pill("firmware update", "warn") : null),
      kv("Model", n.model), n.ip ? kv("IP", ipText(n.ip)) : null, kv("Firmware", n.firmware),
      kv("Uptime", n.uptime ? dur(n.uptime) : null), kv("CPU", pct(n.cpu)), kv("Memory", pct(n.mem)),
      parent ? kv("Connected to", goTo(parent.id, parent.name)) : null,
      ...data.edges.filter((e) => e.target === n.id || (e.extra && e.source === n.id)).map((e) => kv("Link", h("button", { type: "button",
        class: `topo-link ${e.status}`, onclick: () => pick("edge", e.id) }, linkLabel(e).replaceAll("\n", " · ") || "wired"))),
      ...data.groups.filter((g) => g.parent === n.id).map((g) => kv(g.label, goTo(g.id, `${g.count} client${g.count === 1 ? "" : "s"}`))),
      portRows(n),
      n.unifi ? h("button", { type: "button", class: "btn small", onclick: () => openDevice(n.name) }, "Open in UniFi Network") : null]];
  }

  function edgePanel(e) {
    const a = byId(e.source), b = byId(e.target);
    return [`${a.name} ↔ ${b.name}`, e.extra ? "Extra link" : "Link", [
      h("div", { class: "row" }, pill(LINK_TEXT[e.status], { ok: "ok", slow: "warn" }[e.status] || "crit")),
      kv("From", goTo(a.id, `${a.name}${e.source_port ? ` · port ${e.source_port}` : ""}`)),
      kv("To", goTo(b.id, `${b.name}${e.target_port ? ` · port ${e.target_port}` : ""}`)),
      kv("Speed", speed(e.speed)), kv("Could do", e.max ? speed(e.max) : null), kv("PoE", e.poe_w ? `${e.poe_w} W` : null),
      kv("Type", { wired: "Cable", wireless: "Wireless mesh", virtual: "Virtual (runs on this node)" }[e.kind]),
      e.status === "blocked" ? h("p", { class: "tiny muted", text: "Spanning tree keeps this port closed because another path exists. Normal for a spare cable; if you didn't plan one, look for a loop." }) : null,
      e.status === "slow" ? h("p", { class: "tiny muted", text: "Both ports can go faster. Usually a damaged or old cable, a bad connector, or a fixed speed setting." }) : null]];
  }

  const slug = (t) => short(t.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, ""), 26);
  function renderPanel(fresh) {
    if (!picked || !cy) return;
    const { kind, id } = picked;
    const x = kind === "node" ? byId(id) : kind === "group" ? groupById(id) : data.edges.find((e) => e.id === id);
    if (!x) { closePanel(); return; }
    const [title, sub, body] = kind === "node" ? nodePanel(x) : kind === "edge" ? edgePanel(x)
      : [x.label, `${x.count} client${x.count === 1 ? "" : "s"} · ${byId(x.parent)?.name || ""}`, [clientRows(x.clients)]];
    const scroll = fresh ? 0 : panel.scrollTop;
    panel.replaceChildren(h("div", { class: "topo-panel-head" }, h("div", {}, h("small", { class: "topo-prompt", text: `$ inspect ${slug(title)}` }), h("b", { text: title }), h("small", { text: sub })),
      h("button", { type: "button", class: "icon-btn", title: "Close", "aria-label": "Close", onclick: closePanel }, icon("x"))),
    h("div", { class: "stack" }, body.filter(Boolean)));
    panel.classList.remove("hidden");
    panel.scrollTop = scroll;
    cy.elements().removeClass("picked");
    cy.getElementById(id).addClass("picked");
  }

  /* ---------------------------------------------------------- chips, problems, legend */
  function renderAround() {
    const nets = data.legend.networks || [];
    if (network && !nets.some((n) => n.name === network)) network = null;
    chips.replaceChildren(...nets.map((n) => h("button", { type: "button", class: `chip${network === n.name ? " on" : ""}`,
      "aria-pressed": network === n.name ? "true" : "false", title: `Show only ${n.name}`,
      onclick: () => { network = network === n.name ? null : n.name; renderAround(); applyFade(false); } },
    swatch(n.colour), n.vlan ? `${n.name} · ${n.vlan}` : n.name)));
    problems.replaceChildren(...data.problems.map((p) => h("button", { type: "button", class: `topo-problem ${p.level}`, onclick: () => {
      const el = cy?.getElementById(p.edge || p.node);
      if (el?.length) cy.animate({ center: { eles: el }, zoom: Math.max(cy.zoom(), .8), duration: 250 });
      pick(p.edge ? "edge" : "node", p.edge || p.node);
    } }, h("b", { text: p.level === "crit" ? "[FAIL]" : "[WARN]" }), h("span", { text: p.text }))));
    const lines = [...data.notes];
    if (failed) lines.unshift(failed);
    else if (!data.ok && data.error) lines.unshift(`UniFi: ${data.error}. Showing data from ${ago(data.fetched)}.`);
    notes.replaceChildren(...lines.map((t) => h("div", { class: "tiny muted", text: t })));
    const block = (title, ...kids) => h("div", {}, h("h3", { text: title }), h("div", { class: "row" }, kids));
    const line = (cls, text) => h("span", { class: "topo-key" }, h("i", { class: `topo-line ${cls}` }), text);
    const led = (cls, text) => h("span", { class: "topo-key" }, h("i", { class: `topo-led ${cls}` }), text);
    const clients = data.groups.reduce((n, g) => n + g.count, 0);
    counts.textContent = `${data.nodes.length} devices · ${clients} clients`;
    legend.replaceChildren(
      block("# devices", ...(data.legend.types || []).map((t) => h("span", { class: "topo-key" },
        h("i", { class: "topo-type", style: { background: `var(--topo-${t.id})` } }, icon(ICONS[t.id] || ICONS.device)), t.label))),
      block("# networks (VLAN)", ...nets.map((n) => h("span", { class: "topo-key" }, swatch(n.colour), n.vlan ? `${n.name} · ${n.vlan}` : n.name))),
      (data.legend.wifi || []).length ? block("# wi-fi", ...data.legend.wifi.map((w) => h("span", { class: "topo-key" }, swatch(w.colour), w.name))) : "",
      block("# status", led("ok", "OK, port up"), led("warn", "Warning"), led("crit", "Critical, offline, port blocked"), led("off", "Port down")),
      block("# links", line("ok", "Cable (thicker = faster)"), line("slow", "Slower than both ports can do"), line("blocked", "Blocked (STP) or down"), line("mesh", "Wireless or virtual")));
  }

  /* ---------------------------------------------------------- refresh */
  async function refresh() {
    if (busy) return;
    busy = true;
    try {
      const r = await fetch("/api/topology", { credentials: "same-origin" });
      if (r.status === 401) { onSignedOut(); return; }
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const next = await r.json();
      await loadLibs();
      // The canvas can only draw a font that is already there.
      await Promise.all([400, 700].map((w) => document.fonts.load(`${w} 12px "JetBrains Mono"`))).catch(() => {});
      data = next;
      failed = "";
      if (!canvas.isConnected) return;                 // left the page meanwhile; drawn on the next visit
      message.classList.toggle("hidden", data.nodes.length > 0);
      message.textContent = data.error ? `UniFi: ${data.error}` : "No UniFi devices found.";
      renderAround();
      draw();
      renderPanel(false);
    } catch (e) {
      failed = "Could not refresh the map, trying again.";
      if (data) renderAround(); else message.textContent = failed;
    } finally {
      busy = false;
    }
  }

  return { root, refresh, mounted: () => root.isConnected };
}
