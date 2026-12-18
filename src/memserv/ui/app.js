"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const STAR = 0xFFF4D6, GOLD = 0xE8CF8F;
  const LINK_FAINT = "rgba(150,190,255,0.20)", LINK_STRONG = "rgba(190,215,255,0.50)";
  const RETIRED = /supersed|retired|archiv|deprecat|obsolete|replaced/i;

  // A kiosk hands the token over in the URL fragment (#t=...). Fragments never reach the server or its logs;
  // it is moved into sessionStorage and removed from the address at once.
  const frag = new URLSearchParams(location.hash.slice(1));
  if (frag.get("t")) { sessionStorage.setItem("memserv_token", frag.get("t")); history.replaceState(null, "", location.pathname + location.search); }
  // lite = wall displays on weak hardware: no bloom, no link particles, no twinkle, 1x pixel ratio, fewer background stars
  const LITE = frag.get("lite") === "1";
  let token = sessionStorage.getItem("memserv_token") || "";
  let ALL = { nodes: [], edges: [] };
  let nodeById = new Map();
  let Graph = null;
  const state = { biz: null, type: new Set(), kind: new Set(), retired: false, labels: true,
    focus: null, depth: 2, starScale: 1, twinkle: true, selected: null, pathFrom: null, route: new Set(), routeLinks: new Set(), live: false };
  let anchors = {};
  const labelCache = new Map();

  async function api(path, opts = {}) {
    const r = await fetch(path, { ...opts, headers: { Authorization: "Bearer " + token, ...(opts.headers || {}) } });
    if (r.status === 401) { sessionStorage.removeItem("memserv_token"); throw new Error("unauthorized"); }
    if (!r.ok) throw new Error("HTTP " + r.status);
    return r;
  }
  const getJSON = async (p) => (await api(p)).json();
  const enc = (p) => p.split("/").map(encodeURIComponent).join("/");
  const isRetired = (n) => RETIRED.test(n.status || "");
  const bname = (n) => {
    // folder-style prefixes ("01 Name") and template placeholders fold into the plain business name
    const b = String(n.business || "").trim();
    if (!b || /[<%{}]/.test(b)) return "none";
    return b.replace(/^\d+\s+/, "").toLowerCase();
  };
  const tname = (n) => (/[<%{}]/.test(n.type || "") ? "none" : n.type || "none");

  function sphere(i, n, r) {  // evenly spread anchor points, one per business
    if (n === 1) return { x: 0, y: 0, z: 0 };
    const y = 1 - (i / (n - 1)) * 2, rad = Math.sqrt(1 - y * y), th = i * 2.399963;
    return { x: Math.cos(th) * rad * r, y: y * r, z: Math.sin(th) * rad * r };
  }

  function toggleChips(el, values, set) {  // type and edge filters stay show/hide toggles
    el.innerHTML = "";
    [...values].sort().forEach((v) => {
      const c = document.createElement("span");
      c.className = "chip" + (set.has(v) ? "" : " off");
      c.textContent = v;
      c.onclick = () => { set.has(v) ? set.delete(v) : set.add(v); c.classList.toggle("off"); apply(); };
      el.appendChild(c);
    });
  }

  function bizChips() {  // business chips are a focus mode: one at a time, or all
    const el = $("f-business"), counts = {};
    ALL.nodes.forEach((n) => { counts[bname(n)] = (counts[bname(n)] || 0) + 1; });
    el.innerHTML = "";
    const mk = (label, key, count) => {
      const c = document.createElement("span");
      c.className = "chip" + (state.biz === key ? " on" : "");
      c.textContent = `${label}  ${count}`;
      c.onclick = () => { state.biz = key; state.focus = null; state.fitted = false; bizChips(); apply(); };
      el.appendChild(c);
    };
    mk("all", null, ALL.nodes.length);
    Object.keys(counts).sort().forEach((k) => mk(k, k, counts[k]));
  }

  function neighborhood(center, depth) {
    const adj = new Map();
    ALL.edges.forEach((e) => {
      (adj.get(e.source) || adj.set(e.source, []).get(e.source)).push(e.target);
      (adj.get(e.target) || adj.set(e.target, []).get(e.target)).push(e.source);
    });
    const seen = new Set([center]); let frontier = [center];
    for (let i = 0; i < depth; i++) {
      const next = [];
      frontier.forEach((id) => (adj.get(id) || []).forEach((n) => { if (!seen.has(n)) { seen.add(n); next.push(n); } }));
      frontier = next;
    }
    return seen;
  }

  function visibleData() {
    let keep = state.focus ? neighborhood(state.focus, state.depth) : null;
    const nodes = ALL.nodes.filter((n) =>
      (!state.biz || bname(n) === state.biz) && state.type.has(tname(n)) && (state.retired || !isRetired(n)) &&
      (!keep || keep.has(n.id)));
    const ids = new Set(nodes.map((n) => n.id));
    const links = ALL.edges.filter((e) => state.kind.has(e.kind) && ids.has(e.source) && ids.has(e.target))
      .map((e) => ({ source: e.source, target: e.target, kind: e.kind }));
    return { nodes, links };
  }

  function apply() {
    const d = visibleData();
    const deg = new Map();
    d.links.forEach((l) => { deg.set(l.source, (deg.get(l.source) || 0) + 1); deg.set(l.target, (deg.get(l.target) || 0) + 1); });
    d.nodes.forEach((n) => { n.__iso = !deg.get(n.id); });
    stars.clear();
    Graph.graphData(d);
    $("count").textContent = `${d.nodes.length} notes · ${d.links.length} links`;
    nbUpdate();
  }

  function nodeLabel(n) {
    let s = labelCache.get(n.id);
    if (!s) {
      const c = document.createElement("canvas"), x = c.getContext("2d");
      x.font = "600 44px sans-serif";
      const w = Math.min(520, Math.ceil(x.measureText(n.title).width) + 20); c.width = w; c.height = 64;
      x.font = "600 44px sans-serif"; x.fillStyle = "#E0E4E8"; x.shadowColor = "#05070A"; x.shadowBlur = 8;
      x.fillText(n.title, 10, 48, 500);
      const tex = new THREE.CanvasTexture(c); tex.minFilter = THREE.LinearFilter;
      s = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false }));
      s.scale.set(w / 15, 64 / 15, 1); s.center.set(0.5, -0.6); labelCache.set(n.id, s);
    }
    return s;
  }

  function relOf(n) { return Math.cbrt(Math.max(1, n.degree || 1)) * 1.6 + 1.2; }

  // A real star is a tiny hard core with a tight falloff, not a soft blob. Bright ones get faint diffraction spikes.
  function starTexture(spikes) {
    const c = document.createElement("canvas"); c.width = c.height = 128;
    const x = c.getContext("2d"), g = x.createRadialGradient(64, 64, 0, 64, 64, 64);
    g.addColorStop(0, "rgba(255,255,255,1)"); g.addColorStop(0.07, "rgba(255,255,255,0.98)");
    g.addColorStop(0.13, "rgba(255,248,230,0.55)"); g.addColorStop(0.26, "rgba(255,240,215,0.14)");
    g.addColorStop(0.5, "rgba(255,240,215,0.03)"); g.addColorStop(1, "rgba(255,240,215,0)");
    x.fillStyle = g; x.fillRect(0, 0, 128, 128);
    if (spikes) {
      x.globalCompositeOperation = "lighter";
      for (const [dx, dy] of [[1, 0], [0, 1]]) {
        const l = x.createLinearGradient(64 - dx * 64, 64 - dy * 64, 64 + dx * 64, 64 + dy * 64);
        l.addColorStop(0, "rgba(255,248,230,0)"); l.addColorStop(0.5, "rgba(255,248,230,0.85)"); l.addColorStop(1, "rgba(255,248,230,0)");
        x.fillStyle = l;
        x.fillRect(dx ? 0 : 63, dy ? 0 : 63, dx ? 128 : 2, dy ? 128 : 2);
      }
    }
    const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
  }

  function gravity() {  // keeps the whole cloud together; unlinked notes drift to their business region
    let nodes = [];
    const f = (alpha) => {
      nodes.forEach((n) => {
        const a = n.__iso ? anchors[bname(n)] || { x: 0, y: 0, z: 0 } : { x: 0, y: 0, z: 0 }, k = (n.__iso ? 0.10 : 0.012) * alpha;
        n.vx += (a.x - n.x) * k; n.vy += (a.y - n.y) * k; n.vz += (a.z - n.z) * k;
      });
    };
    f.initialize = (ns) => { nodes = ns; };
    return f;
  }

  let MAT = null;
  const stars = new Map();  // id -> { sp, base, phase } for the twinkle loop
  const tierOf = (n) => ((n.degree || 0) >= 14 ? 2 : (n.degree || 0) >= 3 ? 1 : 0);
  function build() {
    const plain = starTexture(false), spiky = starTexture(true);
    const mk = (map, color, opacity) => new THREE.SpriteMaterial({ map, color, opacity, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending });
    MAT = {
      star: [mk(plain, STAR, 0.55), mk(plain, STAR, 0.8), mk(spiky, STAR, 1)],
      gold: mk(spiky, GOLD, 1), dim: mk(plain, STAR, 0.08), faint: mk(plain, STAR, 0.22),
    };
    const el = $("graph");
    Graph = ForceGraph3D()(el)
      .backgroundColor("#000000").showNavInfo(false)
      .nodeId("id").nodeRelSize(1).nodeVal((n) => relOf(n)).nodeLabel(() => "")
      .nodeThreeObjectExtend(false)
      .nodeThreeObject((n) => {
        const sel = n.id === state.selected, onRoute = state.route.has(n.id);
        let m = MAT.star[tierOf(n)];
        if (state.route.size) m = onRoute ? MAT.gold : MAT.dim;
        else if (sel) m = MAT.gold; else if (isRetired(n)) m = MAT.faint;
        const g = new THREE.Group(), sp = new THREE.Sprite(m);
        const base = (3.4 + Math.cbrt(Math.max(1, n.degree || 1)) * 2.4) * state.starScale * (sel ? 1.8 : 1);
        sp.scale.set(base, base, 1); g.add(sp);
        stars.set(n.id, { sp, base, phase: Math.random() * 6.28, speed: 0.6 + Math.random() * 1.4 });
        if (state.labels && ((n.degree || 0) >= 14 || sel || onRoute)) g.add(nodeLabel(n));
        return g;
      })
      .linkColor((l) => state.routeLinks.has(l) ? "#E8CF8F" : l.kind === "wikilink" ? LINK_FAINT : LINK_STRONG)
      .linkWidth((l) => state.routeLinks.has(l) ? 2.2 : l.kind === "wikilink" ? 0 : 0.5)
      .linkOpacity(0.6)
      .linkDirectionalParticles((l) => (state.routeLinks.has(l) ? 5 : l.kind === "wikilink" || LITE ? 0 : 1))
      .linkDirectionalParticleWidth((l) => (state.routeLinks.has(l) ? 2.4 : 1.1))
      .linkDirectionalParticleSpeed(0.004)
      .linkDirectionalParticleColor((l) => (state.routeLinks.has(l) ? "#FFF4D6" : "#BFD7FF"))
      .onNodeHover((n) => {
        document.body.style.cursor = n ? "pointer" : "";
        const tip = $("tip");
        if (!n) { tip.classList.add("hidden"); return; }
        tip.textContent = `${n.title}  ·  ${bname(n)} / ${tname(n)}${isRetired(n) ? " · archived" : ""}`;
        tip.classList.remove("hidden");
      })
      .onNodeClick(onNodeClick)
      .onBackgroundClick(() => clearSelection());

    Graph.width($("graph").clientWidth).height(innerHeight);  // match the real container, not the window
    Graph.d3Force("charge").strength(-24).distanceMax(240);
    Graph.d3Force("link").distance(24);
    Graph.d3Force("gravity", gravity());
    Graph.cooldownTime(6500).onEngineStop(() => { if (!state.fitted) { state.fitted = true; Graph.zoomToFit(700, 40); } });

    // stars in the background
    const N = LITE ? 700 : 2600, pos = new Float32Array(N * 3);
    for (let i = 0; i < N; i++) {
      const r = 1800 + Math.random() * 2600, th = Math.random() * 6.2832, ph = Math.acos(2 * Math.random() - 1);
      pos.set([r * Math.sin(ph) * Math.cos(th), r * Math.sin(ph) * Math.sin(th), r * Math.cos(ph)], i * 3);
    }
    const geo = new THREE.BufferGeometry(); geo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    Graph.scene().add(new THREE.Points(geo, new THREE.PointsMaterial({ color: 0x9fb4cc, size: 1.6, sizeAttenuation: false, transparent: true, opacity: 0.55 })));

    if (LITE) { Graph.renderer().setPixelRatio(1); $("twinkle").checked = false; state.twinkle = false; }
    else try {
      Graph.postProcessingComposer().addPass(new UnrealBloomPass(new THREE.Vector2($("graph").clientWidth, innerHeight), 0.3, 0.25, 0.7));
    } catch (e) { console.warn("bloom unavailable", e.message); }

    document.addEventListener("mousemove", (e) => {
      const t = $("tip"); t.style.left = e.clientX + 14 + "px"; t.style.top = e.clientY + 14 + "px";
    });
    window.addEventListener("resize", () => Graph.width($("graph").clientWidth).height(innerHeight));
    const tick = (t) => {  // faint, slow shimmer; stars never change colour
      if (state.twinkle) stars.forEach((o) => { const k = 1 + 0.07 * Math.sin(t * 0.001 * o.speed + o.phase); o.sp.scale.set(o.base * k, o.base * k, 1); });
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  function fly(n) {
    const dist = 90 + relOf(n) * 3, r = 1 + dist / Math.hypot(n.x || 1, n.y || 1, n.z || 1);
    Graph.cameraPosition({ x: (n.x || 0) * r, y: (n.y || 0) * r, z: (n.z || 0) * r }, n, 900);
  }

  async function onNodeClick(n) {
    if (state.pathFrom) { return finishPath(n); }
    select(n);
  }

  async function select(n) {
    state.selected = n.id; state.route.clear(); state.routeLinks.clear();
    refreshStyle(); fly(n); showDetail(n); nbUpdate();
  }

  function refreshStyle() { stars.clear(); Graph.nodeThreeObject(Graph.nodeThreeObject()).linkColor(Graph.linkColor()).linkWidth(Graph.linkWidth()).linkDirectionalParticles(Graph.linkDirectionalParticles()); }

  const wiki = { path: new Map(), base: new Map(), title: new Map() };
  function indexWiki() {
    wiki.path.clear(); wiki.base.clear(); wiki.title.clear();
    ALL.nodes.forEach((n) => {
      const p = n.path.replace(/\.md$/i, "").toLowerCase();
      if (!wiki.path.has(p)) wiki.path.set(p, n);
      const b = p.split("/").pop(); if (!wiki.base.has(b)) wiki.base.set(b, n);
      const t = (n.title || "").toLowerCase(); if (!wiki.title.has(t)) wiki.title.set(t, n);
    });
  }
  function resolveWiki(target) {
    const t = target.split("#")[0].trim().toLowerCase().replace(/\.md$/, "");
    return wiki.path.get(t) || wiki.base.get(t.split("/").pop()) || wiki.title.get(t) || null;
  }

  const note = { text: "", truncated: false };
  function paintNote() {
    const box = $("d-text"), raw = $("raw").checked;
    box.classList.toggle("raw", raw);
    if (raw) { box.textContent = note.text + (note.truncated ? "\n…" : ""); return; }
    box.innerHTML = mdRender(note.text) + (note.truncated ? '<p class="embed">…note continues</p>' : "");
    box.querySelectorAll("a.wl").forEach((a) => { if (!resolveWiki(a.dataset.t)) a.classList.add("dead"); });
  }

  function closeLinks() { $("linkspop").classList.remove("show"); $("d-links-btn").classList.remove("active"); }

  async function showDetail(n) {
    $("popup").classList.remove("hidden"); document.body.classList.add("popup-open");
    closeLinks();
    $("d-title").textContent = n.title;
    $("d-meta").textContent = `${n.path}\n${bname(n)} · ${tname(n)} · ${n.status || "no status"} · ${n.visibility}`;
    $("d-text").textContent = "loading…"; note.text = ""; note.truncated = false;
    const ul = $("d-links"); ul.innerHTML = "";
    const rel = [];
    ALL.edges.forEach((e) => {
      if (e.source === n.id && nodeById.get(e.target)) rel.push([nodeById.get(e.target), "→ " + e.kind]);
      else if (e.target === n.id && nodeById.get(e.source)) rel.push([nodeById.get(e.source), "← " + e.kind]);
    });
    $("links-title").textContent = `Links · ${rel.length}`;
    rel.forEach(([m, k]) => {
      const li = document.createElement("li"); li.textContent = m.title;
      const s = document.createElement("small"); s.textContent = k; li.appendChild(s);
      li.onclick = () => { closeLinks(); reveal(m); };
      ul.appendChild(li);
    });
    if (!rel.length) ul.innerHTML = '<li class="none">no links</li>';
    try {
      const r = await getJSON("/v1/notes/" + enc(n.path) + "?max_chars=60000");
      if (state.selected === n.id) { note.text = r.content; note.truncated = r.truncated; paintNote(); $("d-text").scrollTop = 0; }
    } catch (e) { if (state.selected === n.id) $("d-text").textContent = "(could not load: " + e.message + ")"; }
  }

  function nbUpdate() {  // the depth slider is only meaningful with a selected star or an active neighbourhood
    const on = !!(state.selected || state.focus), c = state.focus && nodeById.get(state.focus);
    $("depth").disabled = !on; $("nb-clear").classList.toggle("hidden", !state.focus);
    $("nb-hint").textContent = c ? `${Graph.graphData().nodes.length} notes within ${state.depth} link${state.depth > 1 ? "s" : ""} of "${c.title}"`
      : state.selected ? "Move the slider to see only what is near the selected star."
      : "Select a star to explore what is near it.";
  }

  function closePopup() { closeLinks(); $("popup").classList.add("hidden"); document.body.classList.remove("popup-open"); }
  function toast(text) { $("toast-text").textContent = text; $("toast").classList.remove("hidden"); }
  function clearToast() { $("toast").classList.add("hidden"); }
  function clearSelection() {
    closePopup(); state.selected = null; state.pathFrom = null; state.route.clear(); state.routeLinks.clear();
    clearToast(); nbUpdate(); if (Graph) refreshStyle();
  }


  async function finishPath(target) {
    const from = nodeById.get(state.pathFrom); state.pathFrom = null;
    if (!from || from.id === target.id) return;
    try {
      const r = await getJSON(`/v1/graph/path?a=${encodeURIComponent(from.path)}&b=${encodeURIComponent(target.path)}`);
      if (!r.path) { toast(r.error || "no connection"); return; }
      const byPath = new Map([...nodeById.values()].map((x) => [x.path, x.id]));
      const ids = new Set(r.path.map((p) => byPath.get(p.path)).filter(Boolean));
      state.route = ids; state.routeLinks = new Set();
      Graph.graphData().links.forEach((l) => {
        const s = l.source.id ?? l.source, t = l.target.id ?? l.target;
        if (ids.has(s) && ids.has(t)) state.routeLinks.add(l);
      });
      toast(r.path.map((p) => p.title).join("  →  "));
      refreshStyle();
    } catch (e) { toast("path failed: " + e.message); }
  }

  async function load(keepPositions) {
    const g = await getJSON("/v1/graph?max_nodes=20000");
    const old = nodeById;
    ALL = g; nodeById = new Map();
    ALL.nodes.forEach((n) => { const o = old.get(n.id); if (o && keepPositions) Object.assign(n, { x: o.x, y: o.y, z: o.z }); nodeById.set(n.id, n); });
    const kinds = new Set(ALL.edges.map((e) => e.kind));
    const names = [...new Set(ALL.nodes.map(bname))].sort();
    anchors = {}; names.forEach((k, i) => { anchors[k] = sphere(i, names.length, 120); });
    if (!keepPositions) {
      state.type = new Set(ALL.nodes.map(tname)); state.kind = new Set(kinds);
      toggleChips($("f-type"), state.type, state.type);
      toggleChips($("f-kind"), kinds, state.kind);
    } else {
      ALL.nodes.forEach((n) => state.type.add(tname(n)));
    }
    indexWiki();
    bizChips();
    apply();
  }

  function reveal(n) {  // make a hidden note visible again, then select it
    const here = () => Graph.graphData().nodes.find((x) => x.id === n.id);
    if (!here()) {
      state.biz = null; state.focus = null; state.fitted = true;
      if (isRetired(n)) { state.retired = true; $("retired").checked = true; }
      bizChips(); apply();
    }
    setTimeout(() => { const live = here(); if (live) select(live); }, here() ? 0 : 900);
  }

  let searchSeq = 0;
  async function search() {
    const q = $("q").value.trim(), box = $("hits"), seq = ++searchSeq;
    $("find").classList.toggle("open", !!q);  // full-height only while there is something to show
    if (!q) { box.innerHTML = ""; return; }
    try {
      const r = await getJSON("/v1/search?limit=12&include_retired=true&q=" + encodeURIComponent(q));
      if (seq !== searchSeq) return;  // a newer keystroke already replaced this query
      box.innerHTML = "";
      if (r.abstained || !r.results.length) { box.innerHTML = "<div><small>no match</small></div>"; return; }
      const byPath = new Map([...nodeById.values()].map((x) => [x.path, x]));
      r.results.forEach((h) => {
        const n = byPath.get(h.path); if (!n) return;
        const d = document.createElement("div"); d.textContent = n.title;
        const s = document.createElement("small"); s.textContent = n.path; d.appendChild(s);
        d.onclick = () => reveal(n);
        box.appendChild(d);
      });
    } catch (e) { if (seq === searchSeq) $("hits").innerHTML = "<div><small>" + e.message + "</small></div>"; }
  }
  let searchTimer = null;

  async function liveFeed() {
    for (;;) {
      try {
        const r = await api("/v1/changes"); const rd = r.body.getReader(), dec = new TextDecoder();
        let buf = "", first = true; state.live = true; $("live").classList.add("on");
        for (;;) {
          const { value, done } = await rd.read(); if (done) break;
          buf += dec.decode(value, { stream: true });
          let i; while ((i = buf.indexOf("\n\n")) >= 0) {
            const ev = buf.slice(0, i); buf = buf.slice(i + 2);
            if (ev.startsWith("event: change")) { if (first) { first = false; continue; } await load(true); }
          }
        }
      } catch (e) { if (e.message === "unauthorized") return; }
      state.live = false; $("live").classList.remove("on");
      await new Promise((r) => setTimeout(r, 3000));
    }
  }

  async function start() {
    $("login").classList.add("hidden");
    try {
      build(); await load(false);
      ["side", "find", "sidetoggle"].forEach((id) => $(id).classList.remove("hidden"));
      liveFeed();
    } catch (e) {
      $("login").classList.remove("hidden"); $("err").textContent = e.message === "unauthorized" ? "Token rejected." : e.message;
    }
  }

  $("go").onclick = () => { token = $("tok").value.trim(); if (token) { sessionStorage.setItem("memserv_token", token); $("tok").value = ""; start(); } };
  $("tok").onkeydown = (e) => { if (e.key === "Enter") $("go").click(); };
  $("q").oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(search, 180); };
  $("q").onkeydown = (e) => { if (e.key === "Enter") { clearTimeout(searchTimer); search(); } if (e.key === "Escape") { $("q").value = ""; search(); } };
  $("retired").onchange = (e) => { state.retired = e.target.checked; apply(); };
  $("labels").onchange = (e) => { state.labels = e.target.checked; refreshStyle(); };
  $("depth").oninput = (e) => {
    state.depth = +e.target.value; $("depthv").textContent = e.target.value;
    if (!state.focus && state.selected) { state.focus = state.selected; state.fitted = false; }
    if (state.focus) apply(); else nbUpdate();
  };
  $("nb-clear").onclick = () => { state.focus = null; state.fitted = false; apply(); };
  $("twinkle").onchange = (e) => { state.twinkle = e.target.checked; if (!state.twinkle) stars.forEach((o) => o.sp.scale.set(o.base, o.base, 1)); };
  $("reset").onclick = () => { state.focus = null; state.biz = null; state.fitted = false; bizChips(); apply(); };
  function centerView() { state.fitted = true; if (Graph) Graph.zoomToFit(800, 40); }
  function toggleBar(cls, btn, openChar, closedChar) {
    const closed = document.body.classList.toggle(cls);
    $(btn).textContent = closed ? closedChar : openChar;
    const t0 = performance.now();  // keep the canvas matched to its animated container, then recentre
    const step = (t) => { Graph.width($("graph").clientWidth).height(innerHeight); if (t - t0 < 340) requestAnimationFrame(step); else centerView(); };
    requestAnimationFrame(step);
  }
  const toggleSide = () => toggleBar("side-closed", "sidetoggle", "‹", "›");
  $("center").onclick = centerView;
  $("sidetoggle").onclick = toggleSide;
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && e.target.id !== "q") {
      if ($("linkspop").classList.contains("show")) closeLinks();
      else if (!$("popup").classList.contains("hidden")) closePopup();
      else if (state.pathFrom || state.route.size) { state.pathFrom = null; state.route.clear(); state.routeLinks.clear(); clearToast(); refreshStyle(); }
      return;
    }
    if (e.target.tagName === "INPUT" || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "c" || e.key === "C" || e.key === "Home") centerView();
  });
  $("close").onclick = closePopup;
  $("d-links-btn").onclick = () => { const on = !$("linkspop").classList.contains("show"); $("linkspop").classList.toggle("show", on); $("d-links-btn").classList.toggle("active", on); };
  $("links-close").onclick = closeLinks;
  $("linkspop").onclick = (e) => { if (e.target === $("linkspop")) closeLinks(); };
  $("raw").checked = sessionStorage.getItem("memserv_raw") === "1";
  $("raw").onchange = () => { sessionStorage.setItem("memserv_raw", $("raw").checked ? "1" : "0"); paintNote(); };
  $("d-text").onclick = (e) => {
    const a = e.target.closest && e.target.closest("a.wl"); if (!a) return;
    e.preventDefault(); const n = resolveWiki(a.dataset.t); if (n) reveal(n);
  };
  $("popup").onclick = (e) => { if (e.target === $("popup")) closePopup(); };
  $("toast-x").onclick = () => { state.pathFrom = null; state.route.clear(); state.routeLinks.clear(); clearToast(); refreshStyle(); };
  $("d-nb").onclick = () => { if (state.selected) { state.focus = state.selected; state.fitted = false; closePopup(); apply(); } };
  $("d-path").onclick = () => { if (state.selected) { state.pathFrom = state.selected; closePopup(); toast("Click the star to connect to  ·  Esc cancels"); } };
  window.__viewer = {
    center: centerView, toggleSide,
    nb: () => $("nb-hint").textContent, counts: () => ({ nodes: Graph.graphData().nodes.length, links: Graph.graphData().links.length, all: ALL.nodes.length }),
    select: (path) => { const n = Graph.graphData().nodes.find((x) => x.path === path); if (n) select(n); return !!n; },
    click: (path) => { const n = Graph.graphData().nodes.find((x) => x.path === path); if (n) onNodeClick(n); return !!n; },
    state };
  if (token) start();
})();
