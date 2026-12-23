"use strict";
const $ = (id) => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) k in node ? (node[k] = v) : node.setAttribute(k, v);
  node.append(...children);
  return node;
}
function svg(tag, attrs = {}) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}
async function api(name, params = {}) {
  const res = await fetch(`/api/${name}?${new URLSearchParams(params)}`);
  const data = await res.json();
  if (!res.ok) throw Object.assign(new Error(data.error), { status: res.status });
  return data;
}
// Only the newest call of each kind may touch the page; slower, older replies are dropped.
const latest = {};
function newest(kind) {
  const ticket = (latest[kind] = (latest[kind] || 0) + 1);
  return () => ticket === latest[kind];
}

const href = (path, line) => "#" + encodeURIComponent(path) + (line ? ":" + line : "");
function route() {
  const m = /^#([^:]*)(?::(\d+))?$/.exec(location.hash);
  try { return m && m[1] ? { path: decodeURIComponent(m[1]), line: +m[2] || 0 } : null; } catch { return null; }
}
let current = null; // { path, line }

/* ---------- search ---------- */

function snippet(text) {
  const out = document.createDocumentFragment();
  text.split("\x02").forEach((part, i) => {
    const [hit, rest] = i ? part.split("\x03") : ["", part];
    if (hit) out.append(el("mark", {}, hit));
    out.append(rest || "");
  });
  return out;
}

async function runSearch() {
  const fresh = newest("search");
  const summary = $("summary");
  try {
    const found = await api("search", { q: $("q").value, limit: 100 });
    if (!fresh()) return;
    summary.className = "";
    const n = found.results.length;
    summary.textContent = `${found.total} file${found.total === 1 ? "" : "s"}` +
      (n < found.total ? `, first ${n} shown` : "") + ` in ${found.ms} ms`;
    $("results").replaceChildren(...found.results.map((r) => {
      const a = el("a", { href: href(r.path) }, el("strong", {}, r.title), el("small", {}, r.path));
      a.dataset.path = r.path;
      if (r.snippet) a.append(el("small", {}, snippet(r.snippet)));
      return el("li", {}, a);
    }));
    markCurrent();
  } catch (e) {
    if (!fresh()) return;
    summary.className = "error"; // keep the last good results while a query is being typed
    summary.textContent = e.message;
  }
}
function searchFor(q) {
  $("q").value = q;
  runSearch();
}
function markCurrent() {
  for (const a of $("results").querySelectorAll("a")) {
    a.toggleAttribute("aria-current", current && a.dataset.path === current.path);
  }
}

/* ---------- detail ---------- */

const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function sourceLines(d) {
  const targets = new Map(d.outlinks.filter((l) => l.path).map((l) => [`${l.line}|${l.target}`, l.path]));
  const lines = d.body.split("\n");
  const shown = lines.slice(0, 3000).map((text, i) => {
    const code = el("code");
    let at = 0;
    for (const m of text.matchAll(/\[\[([^\[\]|#]*)[^\[\]]*\]\]/g)) {
      const path = targets.get(`${i + 1}|${m[1].replace(/\\$/, "").trim()}`);
      if (!path) continue;
      code.append(text.slice(at, m.index), el("a", { href: href(path) }, m[0]));
      at = m.index + m[0].length;
    }
    code.append(text.slice(at) || (at ? "" : "\u200b"));
    return el("li", { "data-n": i + 1 }, code);
  });
  if (lines.length > shown.length) shown.push(el("li", { "data-n": "…" }, el("code", {}, `${lines.length - shown.length} more lines`)));
  return el("ol", { id: "source" }, ...shown);
}

function section(title, items) {
  return items.length ? [el("h2", {}, title), el("ul", {}, ...items)] : [];
}

async function showDetail({ path, line }, keepScroll = false) {
  const fresh = newest("detail");
  const box = $("detail");
  let d;
  try {
    d = await api("file", { path });
  } catch (e) {
    if (fresh()) box.replaceChildren(el("p", { className: "warning" }, e.message));
    return;
  }
  if (!fresh()) return;
  document.title = `${d.title} · Trellis`;
  const meta = Object.entries(d.meta).filter(([k]) => !/^(tags?|title)$/i.test(k));
  const anchor = (l) => (l.anchor ? "#" + l.anchor : "");
  const sources = new Set(d.backlinks.map((b) => b.path)).size;
  box.replaceChildren(
    el("h1", {}, d.title),
    el("p", { className: "path" }, `${d.path} · ${d.lang} · ${plural(d.words, "word")}`),
    ...d.warnings.map((w) => el("p", { className: "warning" }, w)),
    ...(d.tags.length ? [el("div", { className: "tags" }, ...d.tags.map((t) =>
      el("button", { type: "button", onclick: () => searchFor(`tag:${t}`) }, "#" + t)))] : []),
    ...(meta.length ? [el("dl", {}, ...meta.flatMap(([k, v]) =>
      [el("dt", {}, k), el("dd", {}, typeof v === "string" ? v : JSON.stringify(v))]))] : []),
    ...section(`Backlinks from ${plural(sources, "file")}`, d.backlinks.map((b) =>
      el("li", {}, el("a", { href: href(b.path, b.line) }, b.title), el("small", {}, b.context)))),
    ...section("Links to", d.outlinks.map((l) => {
      if (l.status === "missing") return el("li", {}, l.target + anchor(l), el("small", { className: "bad" }, "No such file"));
      const name = l.kind === "asset" ? l.path : el("a", { href: href(l.path) }, l.title + anchor(l));
      const li = el("li", {}, name);
      if (l.status === "anchor") li.append(el("small", { className: "bad" }, "No such heading"));
      if (l.ambiguous) li.append(el("small", {}, `Several files are called “${l.target}”; this is the closest`));
      return li;
    })),
    ...section("Outline", d.symbols.map((s) => {
      const li = el("li", {}, ...(s.kind === "heading" ? [] : [el("span", { className: "kind" }, s.kind + " ")]),
        el("a", { href: href(d.path, s.line) }, s.name));
      li.style.paddingLeft = `${(s.level - 1) * 14}px`;
      return li;
    })),
    el("h2", {}, "Source"), sourceLines(d));
  const row = line && $("source").children[line - 1];
  if (row) {
    row.classList.add("hit-line");
    row.scrollIntoView({ block: "center" });
  } else if (!keepScroll) box.scrollTop = 0;
}

/* ---------- graph ---------- */

const G = { nodes: [], edges: [], byId: new Map(), alpha: 0, frame: 0, k: 1, x: 0, y: 0, touched: false };
const still = matchMedia("(prefers-reduced-motion: reduce)");

function shape(type, r) {
  if (type === "code") return svg("rect", { class: "shape", x: -r, y: -r, width: 2 * r, height: 2 * r, rx: 2 });
  if (type === "tag") return svg("path", { class: "shape", d: `M0 ${-r * 1.25}L${r * 1.25} 0 0 ${r * 1.25} ${-r * 1.25} 0z` });
  return svg("circle", { class: "shape", r });
}
const LEGEND = [["note", "Note"], ["code", "Code file"], ["tag", "Tag"], ["symbol", "Heading or symbol"], ["broken", "Missing file"]];
function drawLegend() {
  const present = new Set(G.nodes.map((n) => n.type));
  $("legend").replaceChildren(...LEGEND.filter(([t]) => present.has(t)).map(([t, label]) => {
    const icon = svg("svg", { viewBox: "-8 -8 16 16", class: t });
    icon.append(shape(t, 5));
    return el("span", {}, icon, label);
  }));
}

// `refresh` is a reload after a file changed: leave the reader's view and layout alone.
async function loadGraph(refresh = false) {
  const fresh = newest("graph");
  let data;
  try {
    data = await api("graph", {
      path: current.path, depth: $("depth").value,
      tags: +$("tags").checked, symbols: +$("symbols").checked, broken: +$("broken").checked,
    });
  } catch (e) {
    if (!fresh()) return;
    data = { nodes: [], edges: [], error: e.message };
  }
  if (!fresh()) return;
  const old = G.byId;
  // The new center moves to the origin; shifting everything keeps the surroundings in place.
  const origin = (!refresh && old.get(data.center)) || { x: 0, y: 0 };
  G.byId = new Map();
  G.nodes = data.nodes.sort((a, b) => a.distance - b.distance || (a.id < b.id ? -1 : 1)).map((n, i) => {
    const was = old.get(n.id);
    // New nodes start on a sunflower spiral: deterministic, and no two coincide.
    const angle = i * 2.39996, radius = 45 * Math.sqrt(i);
    const node = Object.assign(n, {
      x: was ? was.x - origin.x : radius * Math.cos(angle), y: was ? was.y - origin.y : radius * Math.sin(angle),
      vx: 0, vy: 0, near: new Set(), moved: refresh && was && was.moved,
      r: n.type === "symbol" || n.type === "broken" ? 5 : n.type === "tag" ? 6 : 6 + Math.min(10, 2 * Math.sqrt(n.backlinks)),
    });
    G.byId.set(n.id, node);
    return node;
  });
  G.edges = data.edges.map((e) => ({ type: e.type, a: G.byId.get(e.source), b: G.byId.get(e.target) }));
  for (const { a, b } of G.edges) { a.near.add(b); b.near.add(a); }
  drawGraph();
  $("graph-status").textContent = data.error || (data.truncated
    ? `Showing the closest ${G.nodes.length} nodes. Lower the depth to see a complete picture.`
    : G.nodes.length === 1 ? "Nothing links to or from this file yet." : "");
  if (!refresh) G.touched = false;
  start(refresh ? 0.3 : 1);
}

function drawGraph() {
  $("edges").replaceChildren(...G.edges.map((e) => (e.el = svg("line", { class: e.type }))));
  $("nodes").replaceChildren(...G.nodes.map((n) => {
    const g = (n.el = svg("g", {
      class: n.type + (n.distance ? "" : " center"), tabindex: 0, role: n.type === "broken" ? "img" : "link",
      "aria-label": describe(n).join(", "),
    }));
    const label = svg("text", { y: n.r + 14 });
    label.textContent = n.label.length > 30 ? n.label.slice(0, 29) + "…" : n.label;
    n.width = label.textContent.length * 6.4;
    g.append(svg("circle", { class: "hit", r: Math.max(14, n.r + 4) }), shape(n.type, n.r), label);
    g.addEventListener("pointerenter", (ev) => { focusNode(n); showTip(n, ev); });
    g.addEventListener("pointerleave", () => { if (!drag) focusNode(null); });
    g.addEventListener("focus", () => focusNode(n));
    g.addEventListener("blur", () => focusNode(null));
    g.addEventListener("keydown", (ev) => { if (ev.key === "Enter") activate(n); });
    return g;
  }));
  $("graph").classList.remove("focused");
  $("tip").hidden = true;
  drawLegend();
}

const isFile = (n) => n.type === "note" || n.type === "code";
function describe(n) {
  if (n.type === "tag") return [n.label, "Tag"];
  if (n.type === "broken") return [n.label, "No file with this name"];
  if (n.type === "symbol") return [n.label, n.symbol, `${n.path}:${n.line}`];
  return [n.label, n.path, plural(n.backlinks, "backlink")];
}
function activate(n) {
  if (n.type === "tag") searchFor("tag:" + n.id.slice(2));
  else if (n.type === "broken") $("graph-status").textContent = `No file is called “${n.label}” yet. Create it and this link will resolve.`;
  else location.hash = href(n.path, n.line);
}
function focusNode(n) {
  $("graph").classList.toggle("focused", !!n);
  if (!n) { $("tip").hidden = true; return; }
  for (const m of G.nodes) m.el.classList.toggle("near", m === n || n.near.has(m));
  for (const e of G.edges) e.el.classList.toggle("near", e.a === n || e.b === n);
}
function showTip(n, ev) {
  const [name, ...rest] = describe(n), tip = $("tip"), box = $("graph").parentElement.getBoundingClientRect();
  tip.replaceChildren(el("b", {}, name), ...rest.map((t) => el("div", {}, t)));
  tip.hidden = false;
  const x = ev.clientX - box.left + 14, y = ev.clientY - box.top + 14;
  tip.style.left = Math.max(4, Math.min(x, box.width - tip.offsetWidth - 8)) + "px";
  tip.style.top = Math.min(y, box.height - tip.offsetHeight - 8) + "px";
}

function tick() {
  const { nodes, edges } = G, a = G.alpha;
  for (let i = 0; i < nodes.length; i++) {
    const p = nodes[i];
    for (let j = i + 1; j < nodes.length; j++) {
      const q = nodes[j];
      let dx = q.x - p.x, dy = q.y - p.y, d2 = dx * dx + dy * dy;
      if (d2 > 640000) continue;
      if (d2 < 1) { dx = 1; dy = (i % 3) - 1; d2 = 1; }
      const f = (a * 7000) / Math.max(d2, 400);
      const d = Math.sqrt(d2);
      dx *= f / d; dy *= f / d;
      p.vx -= dx; p.vy -= dy; q.vx += dx; q.vy += dy;
    }
  }
  for (const { a: p, b: q, type } of edges) {
    const dx = q.x - p.x, dy = q.y - p.y, d = Math.hypot(dx, dy) || 1;
    // Links of well-connected nodes pull less, so hubs do not collapse their surroundings.
    const f = (a * 0.5 * (d - (type === "contains" ? 75 : 130))) / d / Math.sqrt(Math.min(p.near.size, q.near.size) || 1);
    p.vx += dx * f; p.vy += dy * f; q.vx -= dx * f; q.vy -= dy * f;
  }
  for (const n of nodes) {
    n.vx -= n.x * 0.03 * a; n.vy -= n.y * 0.045 * a;
    if (n.held || (!n.distance && !n.moved)) { if (!n.held) n.x = n.y = 0; n.vx = n.vy = 0; continue; }
    n.vx *= 0.6; n.vy *= 0.6;
    const v = Math.hypot(n.vx, n.vy), s = v > 40 ? 40 / v : 1;
    n.x += n.vx * s; n.y += n.vy * s;
  }
  G.alpha *= 0.975;
}

function start(alpha) {
  G.alpha = Math.max(G.alpha, alpha);
  if (still.matches) while (G.alpha > 0.01) tick();
  if (!G.frame) G.frame = requestAnimationFrame(frame);
}
function frame() {
  G.frame = 0;
  for (let i = 0; i < 2 && G.alpha > 0.01; i++) tick();
  if (!G.touched) fit();
  render();
  if (G.alpha > 0.01) G.frame = requestAnimationFrame(frame);
}

function fit() {
  if (!G.nodes.length) return;
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (const n of G.nodes) {
    const half = Math.max(n.r, n.width / 2);
    x0 = Math.min(x0, n.x - half); x1 = Math.max(x1, n.x + half);
    y0 = Math.min(y0, n.y - n.r); y1 = Math.max(y1, n.y + n.r + 20);
  }
  const { width, height } = $("graph").getBoundingClientRect(), pad = 24;
  G.k = Math.max(0.15, Math.min(1.4, (width - 2 * pad) / (x1 - x0), (height - 2 * pad) / (y1 - y0)));
  G.x = width / 2 - (G.k * (x0 + x1)) / 2;
  G.y = height / 2 - (G.k * (y0 + y1)) / 2;
}

function render() {
  $("view").setAttribute("transform", `translate(${G.x} ${G.y}) scale(${G.k})`);
  for (const { el: line, a, b } of G.edges) {
    const dx = b.x - a.x, dy = b.y - a.y, d = Math.hypot(dx, dy) || 1, gap = Math.min(d, b.r * (b.type === "code" ? 1.25 : 1) + 3);
    line.setAttribute("x1", a.x); line.setAttribute("y1", a.y);
    line.setAttribute("x2", b.x - (dx / d) * gap); line.setAttribute("y2", b.y - (dy / d) * gap);
  }
  // Labels keep their size on screen when zoomed out; those that would overlap are hidden,
  // files first, then by distance and backlinks.
  const s = 1 / Math.min(1, G.k), placed = [];
  const order = [...G.nodes].sort((p, q) => isFile(q) - isFile(p) || p.distance - q.distance || (q.backlinks || 0) - (p.backlinks || 0));
  for (const n of order) {
    n.el.setAttribute("transform", `translate(${n.x} ${n.y})`);
    const text = n.el.lastChild;
    text.setAttribute("transform", `translate(0 ${n.r}) scale(${s}) translate(0 ${-n.r})`);
    const w = (n.width * s) / 2, y = n.y + n.r + 2 * s, h = 15 * s;
    const clash = placed.some((b) => Math.abs(b.x - n.x) < b.w + w && b.y < y + h && y < b.y + b.h) ||
      (!isFile(n) || G.nodes.length > 40) && G.nodes.some((m) => m !== n && Math.abs(m.x - n.x) < w + m.r * 0.6 && m.y + m.r > y && m.y - m.r < y + h);
    n.el.classList.toggle("quiet", clash && n.distance > 0);
    if (!clash || !n.distance) placed.push({ x: n.x, y, w, h });
  }
}

/* pan, zoom and drag */
let drag = null;
const pointers = new Map();
const graph = $("graph");
const local = (ev) => { const b = graph.getBoundingClientRect(); return { x: ev.clientX - b.left, y: ev.clientY - b.top }; };
function zoom(at, factor) {
  const k = Math.max(0.15, Math.min(4, G.k * factor));
  G.x = at.x - ((at.x - G.x) * k) / G.k;
  G.y = at.y - ((at.y - G.y) * k) / G.k;
  G.k = k;
  G.touched = true;
  render();
}
graph.addEventListener("wheel", (ev) => {
  ev.preventDefault();
  zoom(local(ev), Math.exp(-ev.deltaY * (ev.deltaMode ? 0.05 : 0.0015)));
}, { passive: false });
graph.addEventListener("pointerdown", (ev) => {
  if (ev.button) return;
  pointers.set(ev.pointerId, local(ev));
  graph.setPointerCapture(ev.pointerId);
  const g = ev.target.closest("#nodes g");
  drag = pointers.size > 1 ? { pinch: true } : { node: g && G.nodes.find((n) => n.el === g), from: local(ev), moved: false };
});
graph.addEventListener("pointermove", (ev) => {
  const last = pointers.get(ev.pointerId);
  if (!drag || !last) return;
  const at = local(ev);
  if (drag.pinch) {
    const other = [...pointers].find(([id]) => id !== ev.pointerId);
    if (other) {
      const before = Math.hypot(last.x - other[1].x, last.y - other[1].y);
      zoom(other[1], Math.hypot(at.x - other[1].x, at.y - other[1].y) / (before || 1));
    }
  } else if (drag.moved || Math.hypot(at.x - drag.from.x, at.y - drag.from.y) > 4) {
    drag.moved = G.touched = true;
    $("tip").hidden = true;
    if (drag.node) {
      drag.node.held = drag.node.moved = true;
      drag.node.x = (at.x - G.x) / G.k; drag.node.y = (at.y - G.y) / G.k;
      start(0.3);
    } else {
      graph.classList.add("panning");
      G.x += at.x - last.x; G.y += at.y - last.y;
      render();
    }
  }
  pointers.set(ev.pointerId, at);
});
function release(ev) {
  pointers.delete(ev.pointerId);
  if (!drag) return;
  if (drag.node) {
    drag.node.held = false;
    if (!drag.moved && ev.type === "pointerup") activate(drag.node);
  }
  if (!pointers.size) { drag = null; focusNode(null); graph.classList.remove("panning"); }
}
graph.addEventListener("pointerup", release);
graph.addEventListener("pointercancel", release);
new ResizeObserver(() => { if (!G.touched && G.nodes.length) { fit(); render(); } }).observe(graph);

/* ---------- wiring ---------- */

let generation = -1;
async function loadStatus() {
  const s = await api("status");
  generation = s.generation;
  $("stats").textContent = [plural(s.stats.notes, "note"), plural(s.stats.code, "code file"), plural(s.stats.links, "link")].join(" · ");
  $("shortcuts").replaceChildren(...[["is:orphan", plural(s.stats.orphans, "orphan")],
    ["is:broken", plural(s.stats.broken, "broken link")], ["modified:7d", "Last 7 days"]].map(([q, label]) =>
    el("button", { type: "button", title: q, onclick: () => searchFor(q) }, label)));
  return s;
}
function navigate() {
  const next = route();
  if (!next) return;
  const moved = !current || current.path !== next.path;
  current = next;
  markCurrent();
  showDetail(next);
  if (moved) loadGraph();
}

let typing;
$("q").addEventListener("input", () => { clearTimeout(typing); typing = setTimeout(runSearch, 120); });
$("search").addEventListener("submit", (ev) => {
  ev.preventDefault();
  clearTimeout(typing);
  runSearch().then(() => $("results").querySelector("a")?.focus());
});
for (const id of ["tags", "symbols", "broken"]) $(id).addEventListener("change", () => current && loadGraph());
$("depth").addEventListener("input", () => { $("depth-value").value = $("depth").value; if (current) loadGraph(); });
$("fit").addEventListener("click", () => { G.touched = false; fit(); render(); });
addEventListener("hashchange", navigate);
addEventListener("keydown", (ev) => {
  if (ev.key === "/" && !ev.ctrlKey && !ev.metaKey && !/^(INPUT|TEXTAREA)$/.test(document.activeElement.tagName)) {
    ev.preventDefault();
    $("q").select();
  }
});

// Follow the watcher: refresh when the index generation moves.
async function poll() {
  try {
    if (!document.hidden && (await api("generation")).generation !== generation) {
      await loadStatus();
      runSearch();
      if (current) { showDetail({ path: current.path }, true); loadGraph(true); } else openStart();
    }
    if ($("stats").classList.replace("offline", "online")) await loadStatus();
  } catch {
    $("stats").className = "offline";
    $("stats").textContent = "Lost contact with trellis serve. Retrying.";
  }
  setTimeout(poll, 2000);
}
async function openStart() {
  const s = await loadStatus();
  if (route()) navigate();
  else if (s.start) { history.replaceState(null, "", href(s.start)); navigate(); }
  else $("detail").replaceChildren(el("h1", {}, "Nothing indexed yet"), el("p", {}, "Add a Markdown or source file to this folder and it will show up here."));
}
Promise.all([openStart(), runSearch()]).catch(() => {}).then(() => setTimeout(poll, 2000));
