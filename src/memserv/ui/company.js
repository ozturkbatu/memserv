"use strict";
/* Company memory view: the confirmed ontology in the middle, the company's folders as coloured areas, every note
   labelled, links between notes drawn. Read-only; it shows what is in the memory, nothing else. */
(() => {
  const $ = (id) => document.getElementById(id);
  const NS = "http://www.w3.org/2000/svg";
  const PALETTE = ["#6fb1fc", "#f2a65a", "#7fd6a4", "#e87fa0", "#b79cf0", "#e8cf8f", "#5fd0d6", "#d98f6a", "#9bc46b", "#c27fd6"];
  const frag = new URLSearchParams(location.hash.slice(1));
  if (frag.get("t")) { sessionStorage.setItem("memserv_token", frag.get("t")); history.replaceState(null, "", location.pathname + location.search); }
  let token = sessionStorage.getItem("memserv_token") || "";

  const enc = (p) => p.split("/").map(encodeURIComponent).join("/");
  async function getJSON(path) {
    const r = await fetch(path, { headers: token ? { Authorization: "Bearer " + token } : {} });   // the browser session cookie is sent too
    if (r.status === 401) { sessionStorage.removeItem("memserv_token"); token = ""; throw new Error("unauthorized"); }
    if (!r.ok) throw new Error("HTTP " + r.status);
    return r.json();
  }
  const el = (tag, attrs = {}, parent) => {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  };
  const nice = (s) => String(s).replace(/^\d+[_\s-]*/, "").replace(/[_]+/g, " ").trim() || String(s);
  const short = (s, n) => (s.length > n ? s.slice(0, n - 1) + "…" : s);

  let seed = 7; const rnd = () => { seed = (seed * 1664525 + 1013904223) % 4294967296; return seed / 4294967296; };  // same picture on every load
  let nodes = [], links = [], byId = new Map(), view = { x: 0, y: 0, k: 1 }, sim = null, selected = null;
  let gLinks, gNodes, root;

  function build(graph) {
    const notes = graph.nodes;
    const ont = notes.find((n) => n.type === "ontology" && n.status === "confirmed") || notes.find((n) => n.type === "ontology");
    const business = (ont && ont.business) || (notes.find((n) => n !== ont) || {}).business || "company";
    // This is one company's map: leave out notes filed under other businesses (for example a shared
    // session-log folder), so a handful of cross-business notes can't collapse every real folder into one.
    const rest = notes.filter((n) => n !== ont && n.business === business);
    // The company's own folder is the first path segment most notes share (e.g. "Nordlicht/"). Areas are the next
    // level. A stray note filed outside it (a shared session log, say) must not get to invent its own "area": segs()
    // reports it as having no subfolder, same as a note with no subfolder at all, so it lands next to the root instead.
    const topCounts = new Map();
    rest.forEach((n) => { const t = n.path.split("/")[0]; topCounts.set(t, (topCounts.get(t) || 0) + 1); });
    let lead = null, leadCount = -1;
    topCounts.forEach((c, t) => { if (c > leadCount) { lead = t; leadCount = c; } });
    const segs = (n) => { const s = n.path.split("/"); if (s[0] !== lead) return []; s.shift(); s.pop(); return s; };
    nodes = []; links = []; byId = new Map();
    const add = (n) => { nodes.push(n); byId.set(n.id, n); return n; };
    root = add({ id: "root", kind: "root", title: ont ? ont.title : business, note: ont, r: 20, color: "#e8cf8f", label: ont ? ont.title : business });
    const areas = new Map(), subs = new Map();
    const colorOf = (a) => PALETTE[[...areas.keys()].indexOf(a) % PALETTE.length];
    rest.forEach((n) => {
      const s = segs(n);
      if (s.length === 0) {  // no subfolder (e.g. a navigation hub): belongs to no area, stays close to the root itself
        add({ id: n.id, parent: "root", kind: "note", title: n.title, path: n.path, note: n,
              r: 5 + Math.min(4, (n.degree || 0) * 0.7), color: root.color, area: "",
              label: short(n.title.replace(/\.(md|pdf|docx|xlsx|pptx|csv|html)$/i, ""), 30) });
        links.push({ s: "root", t: n.id, kind: "area", len: 130 });
        return;
      }
      const a = s[0];
      if (!areas.has(a)) {
        areas.set(a, add({ id: "a:" + a, parent: "root", kind: "area", title: nice(a), r: 13, label: nice(a) }));
        areas.get(a).color = colorOf(a);
        links.push({ s: "root", t: "a:" + a, kind: "area", len: 220 });
      }
      let parent = areas.get(a);
      if (s.length > 1) {  // a sub-folder (for example one folder per customer project) becomes its own small hub
        const key = a + "/" + s[1];
        if (!subs.has(key)) {
          subs.set(key, add({ id: "s:" + key, parent: parent.id, kind: "sub", title: s[1], r: 9, color: parent.color, label: s[1] }));
          links.push({ s: parent.id, t: "s:" + key, kind: "area", len: 125 });
        }
        parent = subs.get(key);
      }
      add({ id: n.id, parent: parent.id, kind: "note", title: n.title, path: n.path, note: n, r: 5 + Math.min(4, (n.degree || 0) * 0.7), color: parent.color, area: nice(a), label: short(n.title.replace(/\.(md|pdf|docx|xlsx|pptx|csv|html)$/i, ""), 30) });
      links.push({ s: parent.id, t: n.id, kind: "area", len: 90 });
    });
    graph.edges.forEach((e) => { if (byId.has(e.source) && byId.has(e.target) && e.source !== ont?.id && e.target !== ont?.id) links.push({ s: e.source, t: e.target, kind: "link", len: 170 }); });
    // the ontology links to many notes; draw those as part of the structure, not as extra strands
    const areaList = nodes.filter((n) => n.kind === "area");
    nodes.forEach((n) => {  // deterministic start: each area on its own bearing, its notes scattered close by
      const j = () => (rnd() - 0.5) * 60;
      if (n.kind === "area") { const a = (areaList.indexOf(n) / areaList.length) * 6.283 - 1.2; n.x = Math.cos(a) * 220; n.y = Math.sin(a) * 220; }
      else if (n.kind === "root") { n.x = n.y = 0; }
    });
    nodes.filter((n) => n.kind === "sub").forEach((n) => { const p = byId.get(n.parent); n.x = p.x * 1.4 + (rnd() - 0.5) * 40; n.y = p.y * 1.4 + (rnd() - 0.5) * 40; });
    nodes.filter((n) => n.kind === "note").forEach((n) => { const p = byId.get(n.parent); const a = rnd() * 6.283; n.x = p.x * 1.25 + Math.cos(a) * 60; n.y = p.y * 1.25 + Math.sin(a) * 60; });
    nodes.forEach((n) => { n.vx = n.vy = 0; });
    root.x = root.y = 0; root.fixed = true;
    return { ont, areas };
  }

  function simulate() {
    let alpha = 1;
    const L = links.map((l) => ({ a: byId.get(l.s), b: byId.get(l.t), len: l.len, kind: l.kind }));
    // a note referenced from many others (a navigation hub, say) would otherwise be pulled by every one of those
    // links at full strength and dragged into the middle of everything; split its pull across its reference count
    const linkDeg = new Map();
    L.forEach((l) => { if (l.kind === "link") { linkDeg.set(l.a, (linkDeg.get(l.a) || 0) + 1); linkDeg.set(l.b, (linkDeg.get(l.b) || 0) + 1); } });
    function tick() {
      alpha *= 0.985;
      for (let i = 0; i < nodes.length; i++) {
        const a = nodes[i];
        for (let j = i + 1; j < nodes.length; j++) {
          const b = nodes[j]; let dx = b.x - a.x, dy = b.y - a.y, d2 = dx * dx + dy * dy + 0.01;
          if (d2 > 250000) continue;
          const f = (6500 / d2) * alpha, d = Math.sqrt(d2); dx /= d; dy /= d;
          a.vx -= dx * f; a.vy -= dy * f; b.vx += dx * f; b.vy += dy * f;
        }
      }
      L.forEach((l) => {
        const dx = l.b.x - l.a.x, dy = l.b.y - l.a.y, d = Math.hypot(dx, dy) || 1;
        let k = (l.kind === "link" ? 0.012 : 0.09) * alpha * (d - l.len) / d;
        if (l.kind === "link") k /= Math.sqrt(Math.max(linkDeg.get(l.a) || 1, linkDeg.get(l.b) || 1));
        l.a.vx += dx * k; l.a.vy += dy * k; l.b.vx -= dx * k; l.b.vy -= dy * k;
      });
      nodes.forEach((n) => {
        if (n.fixed || n.drag) { n.vx = n.vy = 0; return; }
        n.vx -= n.x * 0.002 * alpha; n.vy -= n.y * 0.002 * alpha;
        n.x += n.vx; n.y += n.vy; n.vx *= 0.82; n.vy *= 0.82;
      });
      paint();
      if (alpha > 0.02 || nodes.some((n) => n.drag)) sim = requestAnimationFrame(tick); else sim = null;
    }
    for (let i = 0; i < 220; i++) { alpha *= 0.985; } alpha = 1;
    if (sim) cancelAnimationFrame(sim);
    tick();
    return () => { alpha = Math.max(alpha, 0.35); if (!sim) tick(); };
  }

  let nodeEls = new Map(), linkEls = [], labelEls = new Map(), wake = () => {};
  function paint() {
    linkEls.forEach(([l, e]) => { const a = byId.get(l.s), b = byId.get(l.t); e.setAttribute("x1", a.x); e.setAttribute("y1", a.y); e.setAttribute("x2", b.x); e.setAttribute("y2", b.y); });
    nodes.forEach((n) => {
      const c = nodeEls.get(n.id); c.setAttribute("cx", n.x); c.setAttribute("cy", n.y);
      const t = labelEls.get(n.id);
      if (n.kind === "root") { t.setAttribute("text-anchor", "middle"); t.setAttribute("x", n.x); t.setAttribute("y", n.y - n.r - 8); }
      else { t.setAttribute("x", n.x + n.r + 5); t.setAttribute("y", n.y + 4); }
    });
  }
  function transform() { $("world").setAttribute("transform", `translate(${view.x} ${view.y}) scale(${view.k})`); }

  // a note the owner has marked as a hub (it legitimately refers to almost everything, e.g. a navigation
  // page) would otherwise paint a line to most of the map; keep those lines out of the way until clicked
  function isHubEdge(l) { if (l.kind !== "link") return false; const a = byId.get(l.s), b = byId.get(l.t); return !!((a.note && a.note.hub) || (b.note && b.note.hub)); }
  function baseOpacity(l) { return isHubEdge(l) ? 0.05 : 0.55; }

  function draw() {
    const svg = $("map"); svg.innerHTML = "";
    const world = el("g", { id: "world" }, svg);
    gLinks = el("g", {}, world); gNodes = el("g", {}, world); const gText = el("g", {}, world);
    nodeEls = new Map(); labelEls = new Map(); linkEls = [];
    links.forEach((l) => linkEls.push([l, el("line", l.kind === "link" ? { stroke: "#8fb4e8", "stroke-opacity": baseOpacity(l), "stroke-width": 1.4, "stroke-dasharray": "5 4" } : { stroke: "#5b6b80", "stroke-opacity": 0.55, "stroke-width": 1 }, gLinks)]));
    nodes.forEach((n) => {
      const c = el("circle", { r: n.r, fill: n.color, stroke: n.kind === "root" ? "#fff4d6" : "#0b0f14", "stroke-width": n.kind === "root" ? 3 : 1.5 }, gNodes);
      c.addEventListener("click", (e) => { e.stopPropagation(); select(n); });
      c.addEventListener("mouseenter", (e) => tip(n, e)); c.addEventListener("mousemove", (e) => tip(n, e)); c.addEventListener("mouseleave", () => $("tip").classList.add("hidden"));
      c.addEventListener("pointerdown", (e) => dragStart(n, e));
      nodeEls.set(n.id, c);
      const t = el("text", { class: n.kind === "root" ? "root" : n.kind === "area" ? "area" : "" }, gText); t.textContent = n.label; labelEls.set(n.id, t);
    });
    wake = simulate();
  }

  function tip(n, e) {
    const t = $("tip"); const hub = n.note && n.note.hub ? "  ·  hub, click to show its links" : "";
    t.textContent = (n.kind === "note" ? (n.area ? `${n.title}  ·  ${n.area}` : n.title) : n.title) + hub; t.classList.remove("hidden");
    t.style.left = e.clientX + 12 + "px"; t.style.top = e.clientY + 12 + "px";
  }

  function dragStart(n, e) {
    e.stopPropagation(); const svg = $("map"); n.drag = true; let moved = false;
    const move = (ev) => { moved = true; n.x = (ev.clientX - view.x) / view.k; n.y = (ev.clientY - view.y) / view.k; wake(); };
    const up = () => { n.drag = false; window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); if (moved) wake(); };
    window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
  }

  function select(n) {
    selected = n;
    const near = new Set([n.id]);
    links.forEach((l) => { if (l.s === n.id) near.add(l.t); if (l.t === n.id) near.add(l.s); });
    nodes.forEach((m) => { nodeEls.get(m.id).classList.toggle("dim", !near.has(m.id)); labelEls.get(m.id).classList.toggle("dim", !near.has(m.id)); });
    linkEls.forEach(([l, e]) => e.setAttribute("stroke-opacity", near.has(l.s) && near.has(l.t) && (l.s === n.id || l.t === n.id) ? 0.95 : 0.12));
    panel(n);
    const px = n.x * view.k + view.x, room = innerWidth - Math.min(440, innerWidth * 0.92) - 60;
    if (px > room) { view.x -= px - room; transform(); }   // keep the chosen node visible beside the panel
  }
  function clearSel() {
    selected = null; $("panel").classList.add("hidden");
    nodes.forEach((m) => { nodeEls.get(m.id).classList.remove("dim"); labelEls.get(m.id).classList.remove("dim"); });
    linkEls.forEach(([l, e]) => e.setAttribute("stroke-opacity", baseOpacity(l)));
  }

  async function panel(n) {
    $("panel").classList.remove("hidden"); $("p-title").textContent = n.title;
    const meta = n.kind === "note" ? (n.area ? `${n.area} · ${n.path}` : n.path) : n.kind === "root" ? "The company structure agreed with the owner" : n.kind === "area" ? "Area (a folder of the company's drive)" : "Sub-area";
    $("p-meta").textContent = meta; const txt = $("p-text"); txt.textContent = "";
    if (n.kind === "area" || n.kind === "sub") {
      const kids = nodes.filter((m) => links.some((l) => l.s === n.id && l.t === m.id && m.kind === "note"));
      txt.innerHTML = "<p>" + kids.length + " notes in this area:</p>";
      const ul = document.createElement("ul");
      kids.forEach((k) => { const li = document.createElement("li"); const a = document.createElement("a"); a.href = "#"; a.textContent = k.title; a.onclick = (e) => { e.preventDefault(); select(k); }; li.appendChild(a); ul.appendChild(li); });
      txt.appendChild(ul); return;
    }
    if (!n.note) { txt.textContent = "No ontology has been proposed yet."; return; }
    try {
      const r = await getJSON("/v1/notes/" + enc(n.note.path) + "?max_chars=60000");
      if (selected !== n) return;
      const m = /^---\n([\s\S]*?)\n---\n?/.exec(r.content), body = m ? r.content.slice(m[0].length) : r.content;
      const get = (k) => { const x = m && new RegExp("^" + k + ":\\s*(.+)$", "m").exec(m[1]); return x ? x[1].replace(/^['\"]|['\"]$/g, "") : ""; };
      const src = get("source_path"), lab = get("source_label"), mod = get("source_modified");
      if (src) $("p-meta").textContent = `Source: ${src}${lab ? " · " + lab : ""}${mod ? " · file dated " + mod.slice(0, 10) : ""}`;
      txt.innerHTML = window.mdRender(body);
    } catch (e) { txt.textContent = "(could not load: " + e.message + ")"; }
  }

  function proof(ctx, noteCount, areaCount, linkCount) {
    const p = $("proof"); p.textContent = "";
    const parts = [`${noteCount} notes`, `${areaCount} areas`, `${linkCount} links between notes`];
    p.appendChild(document.createTextNode(parts.join(" · ") + " · "));
    const s = document.createElement("span");
    if (ctx.ont && ctx.ont.status === "confirmed") { s.className = "ok"; s.textContent = "structure confirmed by the owner"; ctx.ont.__badge = s; }
    else if (ctx.ont) { s.className = "warn"; s.textContent = "structure proposed, not yet confirmed"; }
    else { s.className = "warn"; s.textContent = "no structure proposed yet"; }
    p.appendChild(s);
    if (ctx.ont) getJSON("/v1/notes/" + enc(ctx.ont.path) + "?max_chars=4000").then((r) => {
      const by = /confirmed_by:\s*"?([^"\n]+)"?/.exec(r.content), at = /confirmed_at:\s*"?([^"\n]+)"?/.exec(r.content);
      if (by && ctx.ont.status === "confirmed") s.textContent = `structure confirmed by ${by[1]}${at ? " on " + at[1].slice(0, 10) : ""}`;
    }).catch(() => {});
  }

  function legend(ctx) {
    const lg = $("legend"); lg.innerHTML = "";
    nodes.filter((n) => n.kind === "area").forEach((a) => {
      const s = document.createElement("span"); const sw = document.createElement("span"); sw.className = "sw"; sw.style.background = a.color;
      s.appendChild(sw); s.appendChild(document.createTextNode(a.title)); lg.appendChild(s);
    });
    const d = document.createElement("span"); d.textContent = "· dashed line = one note refers to another"; lg.appendChild(d);
    lg.classList.remove("hidden");
  }

  function search(q) {
    q = q.trim().toLowerCase();
    nodes.forEach((n) => { const hit = !q || n.title.toLowerCase().includes(q) || (n.path || "").toLowerCase().includes(q); nodeEls.get(n.id).classList.toggle("dim", !hit); labelEls.get(n.id).classList.toggle("dim", !hit); });
  }

  let fromLogin = false;
  async function open() {
    $("err").textContent = "";
    try {
      const graph = await getJSON("/v1/graph?include_retired=false");
      const ctx = build(graph);
      $("login").classList.add("hidden"); ["bar", "map"].forEach((i) => $(i).classList.remove("hidden"));
      const biz = (ctx.ont && ctx.ont.business) || (graph.nodes[0] && graph.nodes[0].business) || "company";
      $("co").textContent = biz.charAt(0).toUpperCase() + biz.slice(1) + " · company memory";
      draw(); view = { x: innerWidth / 2, y: innerHeight / 2 + 20, k: Math.min(1, Math.min(innerWidth, innerHeight) / 760) }; transform();
      proof(ctx, nodes.filter((n) => n.kind === "note").length, nodes.filter((n) => n.kind === "area").length,
            links.filter((l) => l.kind === "link").length); legend(ctx);
      getJSON("/v1/me").then((m) => {
        const w = $("who"); w.textContent = "Signed in as " + m.name + " · ";
        const a = document.createElement("a"); a.href = "#"; a.textContent = "Sign out";
        a.onclick = async (e) => { e.preventDefault(); await fetch("/v1/logout", { method: "POST" }); sessionStorage.removeItem("memserv_token"); location.reload(); };
        w.appendChild(a);
      }).catch(() => {});
    } catch (e) { $("login").classList.remove("hidden"); if (e.message !== "unauthorized" || fromLogin) $("err").textContent = e.message === "unauthorized" ? "That email or passphrase was not recognised." : "Could not load: " + e.message; }
  }

  // pan and zoom
  const svg = $("map");
  svg.addEventListener("pointerdown", (e) => {
    if (e.target !== svg) return; svg.classList.add("drag"); const sx = e.clientX - view.x, sy = e.clientY - view.y; let moved = false;
    const mv = (ev) => { moved = true; view.x = ev.clientX - sx; view.y = ev.clientY - sy; transform(); };
    const up = () => { svg.classList.remove("drag"); window.removeEventListener("pointermove", mv); window.removeEventListener("pointerup", up); if (!moved) clearSel(); };
    window.addEventListener("pointermove", mv); window.addEventListener("pointerup", up);
  });
  svg.addEventListener("wheel", (e) => {
    e.preventDefault(); const f = Math.exp(-e.deltaY * 0.0015), k = Math.max(0.25, Math.min(4, view.k * f));
    view.x = e.clientX - (e.clientX - view.x) * (k / view.k); view.y = e.clientY - (e.clientY - view.y) * (k / view.k); view.k = k; transform();
  }, { passive: false });
  $("pclose").onclick = clearSel; $("q").addEventListener("input", (e) => search(e.target.value));
  $("go").onclick = async () => {
    const phrase = $("tok").value, em = $("em").value.trim(); if (!phrase.trim() || !em) { $("err").textContent = "Enter your email and passphrase first."; return; }
    $("err").textContent = "";
    const r = await fetch("/v1/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email: em, passphrase: phrase }) });
    $("tok").value = "";
    if (!r.ok) { const d = await r.json().catch(() => ({})); $("err").textContent = d.error || "Could not sign in."; return; }
    fromLogin = true; open();
  };
  [$("tok"), $("em")].forEach((f) => f.addEventListener("keydown", (e) => { if (e.key === "Enter") $("go").click(); }));
  open();
})();
