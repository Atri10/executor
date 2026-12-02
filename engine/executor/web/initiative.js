/* The initiative explorer. It renders from the embedded model only: no network
   and no clock. Selection lives in the URL hash, so a link reopens the same
   section with the same item selected. */
(() => {
  "use strict";
  const { render } = preact;
  const { html, useState, useEffect, useMemo, useRef, Icon, Glyph, GlyphShapes, stateOf, labelOf,
    Pill, Chips, SearchField, DataTable, Kpi, Empty, Palette, ThemeSwitch, StoreBanner,
    parseHash, useRoute, routeTo, storedTheme, applyTheme, useTheme, filterByText, groupBy,
    countBy, fmtUtc, fmtDay, fmtDur, pct, truncate } = window.EX;

  const M = JSON.parse(document.getElementById("executor-model").textContent);
  const SECTIONS = [
    { id: "overview", label: "Overview", icon: "layers" },
    { id: "statement-graph", label: "Statement Graph", icon: "branch" },
    { id: "graph", label: "Graph", icon: "branch" },
    { id: "docs", label: "Living Docs", icon: "file" },
    { id: "matrix", label: "Coverage", icon: "target" },
    { id: "checks", label: "Checks", icon: "list" },
    { id: "tasks", label: "Tasks", icon: "list" },
    { id: "dispatches", label: "Dispatches", icon: "arrow-up-right" },
    { id: "evidence", label: "Evidence", icon: "target" },
    { id: "decisions", label: "Decisions", icon: "file" },
    { id: "artifacts", label: "Artifacts", icon: "file" },
    { id: "timeline", label: "Timeline", icon: "clock" },
  ];
  const KIND_META = {
    fact: { label: "Fact", tone: "ok" },
    assumption: { label: "Assumption", tone: "warn" },
    argument: { label: "Argument", tone: "accent" },
    decision: { label: "Decision", tone: "accent" },
    requirement: { label: "Requirement", tone: "accent" },
    constraint: { label: "Constraint", tone: "bad" },
    risk: { label: "Risk", tone: "bad" },
    criterion: { label: "Criterion", tone: "ok" },
    task: { label: "Task", tone: "neutral" },
  };
  const REL_LABEL = {
    based_on: "based on", supports: "supports", assumes: "assumes", contradicts: "contradicts",
    resolves: "resolves", satisfies: "satisfies", implements: "implements", verifies: "verifies",
    supersedes: "supersedes",
  };
  const BLAST_RELS = new Set(["based_on", "supports", "assumes", "satisfies", "implements", "verifies"]);
  const KIND_LABEL = {
    task: "Task", artifact: "Artifact", entity: "Entity", dispatch: "Dispatch",
    evidence: "Evidence", change: "Change", ruling: "Decision", statement: "Statement",
  };
  const SECTION_OF = {
    task: "tasks", artifact: "artifacts", entity: "graph", dispatch: "dispatches",
    evidence: "evidence", change: "decisions", ruling: "decisions",
    statement: "statement-graph",
  };

  // One lookup for every addressable id. Tasks and artifacts win over the entity that repeats them.
  const byId = new Map();
  const put = (id, kind, item) => { if (id && !byId.has(id)) byId.set(id, { kind, item }); };
  M.tasks.forEach((t) => put(t.id, "task", t));
  M.artifacts.forEach((a) => put(a.id, "artifact", a));
  M.statements.forEach((s) => put(s.id, "statement", s));
  M.entities.forEach((e) => put(e.id, "entity", e));
  M.dispatches.forEach((d) => put(d.id, "dispatch", d));
  M.evidence.forEach((e) => put(e.id, "evidence", e));
  M.changes.forEach((c) => put(c.id, "change", c));
  M.rulings.forEach((r) => put(r.id, "ruling", r));
  const entityById = new Map(M.entities.map((e) => [e.id, e]));

  function labelFor(kind, item) {
    switch (kind) {
      case "dispatch": return `${item.role} dispatch`;
      case "evidence": return item.criterion || item.id;
      case "statement": return item.text || item.id;
      case "ruling": return item.decision;
      default: return item.title || item.id;
    }
  }

  const navHref = (id, selectedId) => `#${id}${selectedId ? `/${encodeURIComponent(selectedId)}` : ""}`;

  function openItem(id) {
    const hit = byId.get(id);
    if (hit) routeTo(SECTION_OF[hit.kind], id);
    else routeTo(parseHash(location.hash).section || "overview", "");
  }

  // ------------------------------------------------------------ statement graph

  const stmtById = new Map(M.statements.map((s) => [s.id, s]));
  const outEdges = new Map(M.statements.map((s) => [s.id, []]));
  const inEdges = new Map(M.statements.map((s) => [s.id, []]));
  M.statement_edges.forEach((e) => {
    if (outEdges.has(e.from) && inEdges.has(e.to)) {
      outEdges.get(e.from).push(e);
      inEdges.get(e.to).push(e);
    }
  });
  // An edge runs from the dependent statement to what it rests on. UP_RELS are the
  // edges a statement is built on; BLAST_RELS (above) carry a change to its dependents.
  const UP_RELS = new Set(["based_on", "assumes", "satisfies", "implements", "verifies", "resolves"]);
  const resolvedIds = new Set(M.statement_edges.filter((e) => e.rel === "resolves").map((e) => e.to));
  const ZERO = { dx: 0, dy: 0 };

  const shortId = (id) => {
    const text = String(id || "");
    const at = text.indexOf("#");
    return at < 0 ? text : text.slice(at + 1);
  };
  const artifactTag = (id) => String(id || "").replace(/^INIT-\d+-/, "");
  const metaOf = (s) => KIND_META[s.kind] || { label: s.kind || "Statement", tone: "neutral" };
  const nodeLabel = (s) => `${shortId(s.id)}, ${metaOf(s).label}: ${truncate(s.text, 140)}`;
  const toggled = (set, id) => {
    const next = new Set(set);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    return next;
  };

  // Breadth-first reach from one statement. `limit` caps the hop count, so the
  // direct-neighbour view and the full chain share one traversal.
  function walk(seedId, direction, limit = Infinity) {
    const hops = new Map();
    if (!stmtById.has(seedId)) return hops;
    const up = direction === "up";
    const adjacency = up ? outEdges : inEdges;
    const rels = up ? UP_RELS : BLAST_RELS;
    hops.set(seedId, { depth: 0 });
    const queue = [seedId];
    for (let head = 0; head < queue.length; head++) {
      const cur = queue[head];
      const depth = hops.get(cur).depth;
      if (depth >= limit) continue;
      for (const e of adjacency.get(cur) || []) {
        if (!rels.has(e.rel)) continue;
        const next = up ? e.to : e.from;
        if (!hops.has(next) && stmtById.has(next)) {
          hops.set(next, { depth: depth + 1 });
          queue.push(next);
        }
      }
    }
    return hops;
  }
  const blastRadius = (seedId) => walk(seedId, "down");

  // A statement's layer is the longest chain it rests on, so foundations sit in
  // layer 0 and the River reads left to right toward what is built on them.
  const layerById = new Map();
  function layerOf(id, path = new Set()) {
    if (layerById.has(id)) return layerById.get(id);
    if (path.has(id)) return 0;
    path.add(id);
    let layer = 0;
    for (const e of outEdges.get(id) || []) {
      if (UP_RELS.has(e.rel) && stmtById.has(e.to)) layer = Math.max(layer, layerOf(e.to, path) + 1);
    }
    path.delete(id);
    layerById.set(id, layer);
    return layer;
  }
  M.statements.forEach((s) => layerOf(s.id));
  const maxLayer = Math.max(0, ...layerById.values());

  // Lints over the folded graph, mirroring statements.check_graph_integrity. Repo
  // drift against git HEAD needs the CLI (`executor check --verify-facts`); here a
  // fact is stale only when the fold has marked it so.
  function runChecks() {
    const out = [];
    for (const s of M.statements) {
      if (s.status === "superseded" || s.status === "retracted") continue;
      const meta = s.meta || {};
      const assumedBy = (inEdges.get(s.id) || []).filter((e) => e.rel === "assumes").map((e) => e.from);
      if (s.kind === "fact" && s.status === "stale") {
        out.push({ id: `stale_fact:${s.id}`, severity: "P0", category: "Stale fact", nodeId: s.id,
          headline: `${shortId(s.id)} rests on a source that changed`,
          detail: s.source && s.source.path
            ? `${s.source.path} changed since ${s.source.commit || "the recorded commit"}.`
            : "The cited source changed.",
          fix: "Re-verify the fact against HEAD, or supersede it." });
      }
      if (s.kind === "assumption" && s.status === "unverified" && assumedBy.length) {
        out.push({ id: `unverified_assumption:${s.id}`, severity: "P1", category: "Unverified assumption", nodeId: s.id,
          headline: `${shortId(s.id)} is assumed by ${assumedBy.map(shortId).join(", ")}`,
          detail: `Verify by ${meta.verify_by || "its declared phase or criterion"}.`,
          fix: "Run the verifying criterion and mark the assumption verified." });
      }
      if (s.kind === "requirement" && meta.priority === "must" && s.section !== "_legacy"
        && !(inEdges.get(s.id) || []).some((e) => e.rel === "verifies")) {
        out.push({ id: `unverified_requirement:${s.id}`, severity: "P1", category: "Missing criterion", nodeId: s.id,
          headline: `${shortId(s.id)} (MUST) has no verification criterion`,
          detail: "No statement cites it with rel 'verifies'.",
          fix: "Add a criterion that proves the observable condition." });
      }
    }
    M.statement_edges.forEach((e) => {
      if (e.rel !== "contradicts" || resolvedIds.has(e.from) || resolvedIds.has(e.to)) return;
      out.push({ id: `unresolved_contradiction:${e.from}>${e.to}`, severity: "P0", category: "Contradiction",
        nodeId: e.from, headline: `${shortId(e.from)} contradicts ${shortId(e.to)}`,
        detail: "No decision or ruling resolves this pair.",
        fix: "Record a decision that resolves the contradiction." });
    });
    return out;
  }

  function statementTone(s) {
    if (s.status === "stale" || s.status === "retracted") return "bad";
    if (s.status === "proven" || s.status === "verified") return "ok";
    if (s.status === "unverified" || s.status === "unanswered") return "warn";
    return metaOf(s).tone;
  }

  function SourceLine({ s }) {
    const src = s.source;
    if (!src) return null;
    const where = src.type === "repo"
      ? `${src.path}${src.lines ? `:${src.lines.join("-")}` : ""} @ ${src.commit || "HEAD"}`
      : src.type === "command" ? src.cmd : src.ref || src.url || "";
    return html`<p class="doc-source mono">source(${src.type}): <span>${where}</span>${
      s.status === "stale" ? html` <strong class="tone-bad">STALE</strong>` : null}</p>`;
  }

  // Popover ids come from the citing statement, relation, and target, so each open
  // popover is unique in the document and aria-describedby can point at it.
  const citeKey = (s, r) => `${s.id}|${r.rel}|${r.to}`;
  const citePopId = (key) => `cite-pop-${key.replace(/[^A-Za-z0-9_-]/g, "_")}`;

  // `setCite` enables the popover; without it (the inspector) the citations are plain buttons.
  function StatementRefs({ s, ctx, notes, cite, setCite }) {
    const refs = s.refs || [];
    if (!refs.length) return null;
    const hover = Boolean(setCite);
    return html`<ul class="doc-cites" aria-label="Cites">${refs.map((r) => {
      const key = citeKey(s, r);
      const open = hover && cite === key;
      const target = stmtById.get(r.to);
      return html`<li key=${key} class="cite-item">
        <button type="button" class="cite-link" onClick=${() => ctx.select(r.to)}
          aria-describedby=${open ? citePopId(key) : undefined}
          onMouseEnter=${hover ? () => setCite(key) : undefined}
          onMouseLeave=${hover ? (e) => { if (e.currentTarget !== document.activeElement) setCite(""); } : undefined}
          onFocus=${hover ? () => setCite(key) : undefined}
          onBlur=${hover ? () => setCite("") : undefined}
          onKeyDown=${hover ? (e) => {
            if (e.key === "Escape" && open) {
              e.stopPropagation();
              setCite("");
            }
          } : undefined}>
          <span class="muted">${labelOf(r.rel)}</span> <span class="mono">${shortId(r.to)}</span>${
            notes && notes.has(r.to) ? html`<sup class="cite-mark">${notes.get(r.to)}</sup>` : null}
        </button>
        ${open ? html`<div id=${citePopId(key)} role="tooltip" class="cite-pop">
          <span class="cite-pop-id mono">${shortId(r.to)} · ${target ? metaOf(target).label : "Unknown"}</span>
          <span class="cite-pop-text">${target ? target.text : "This statement is not in the initiative's graph."}</span>
        </div>` : null}
      </li>`;
    })}</ul>`;
  }

  // ------------------------------------------------------------ graph layout

  const NODE_W = 236;
  const NODE_H = 72;
  const CARD_CHARS = 32;
  const CLICK_SLOP = 4;
  const MINI_W = 184;
  const MINI_H = 96;
  const GRAPH_GROUPS = [
    { id: "all", label: "All" },
    { id: "attention", label: "Attention" },
    { id: "facts", label: "Facts" },
    { id: "contracts", label: "Contracts" },
    { id: "tasks", label: "Tasks" },
  ];
  const ATTENTION_STATUSES = new Set(["stale", "unverified", "unanswered", "retracted"]);

  function inGroup(s, group) {
    if (group === "attention") return ATTENTION_STATUSES.has(s.status);
    if (group === "facts") return s.kind === "fact" || s.kind === "assumption";
    if (group === "contracts") return s.kind === "requirement" || s.kind === "constraint";
    if (group === "tasks") return s.kind === "task" || s.kind === "criterion";
    return true;
  }

  // Colours are read from the tokens so SVG presentation attributes stay literal
  // hex; `var()` is not valid in an attribute such as `fill`.
  function graphColors() {
    const style = getComputedStyle(document.documentElement);
    const read = (name) => style.getPropertyValue(name).trim() || "#808080";
    return {
      surface: read("--surface"), line2: read("--line-2"), ink: read("--fg"), ink2: read("--fg-2"),
      ink3: read("--fg-3"), accent: read("--accent"), warn: read("--warn"), bad: read("--bad"), ok: read("--ok"),
    };
  }

  const toneColor = (colors, tone) => ({
    ok: colors.ok, warn: colors.warn, bad: colors.bad, accent: colors.accent, neutral: colors.ink3,
  })[tone] || colors.ink3;

  function edgeLook(rel, colors) {
    if (rel === "assumes") return { color: colors.warn, dash: "5 3", key: "warn" };
    if (rel === "contradicts") return { color: colors.bad, dash: "2 3", key: "bad" };
    if (rel === "verifies") return { color: colors.ok, dash: null, key: "ok" };
    return { color: colors.line2, dash: null, key: "muted" };
  }

  function addMarkers(svg, colors) {
    const defs = svg.append("defs");
    const palette = { muted: colors.line2, accent: colors.accent, warn: colors.warn, bad: colors.bad, ok: colors.ok };
    Object.entries(palette).forEach(([key, color]) => {
      defs.append("marker").attr("id", `stmt-arrow-${key}`).attr("viewBox", "0 -4 8 8")
        .attr("refX", 7).attr("refY", 0).attr("markerWidth", 6).attr("markerHeight", 6)
        .attr("markerUnits", "userSpaceOnUse").attr("orient", "auto")
        .append("path").attr("d", "M0,-3.5L7.5,0L0,3.5").attr("fill", color);
    });
  }

  // The statements a selection reaches: the seed plus its direct neighbours, or the
  // whole chain when Full chain is on. Null when nothing is selected.
  function focusSet(seed, fullChain) {
    if (!seed) return null;
    const limit = fullChain ? Infinity : 1;
    return new Set([seed, ...walk(seed, "up", limit).keys(), ...walk(seed, "down", limit).keys()]);
  }

  function linkState(link, view) {
    if (view.blast) return view.blast.has(link.a) && view.blast.has(link.b) ? "blast" : "dim";
    const touchesSeed = link.a === view.seed || link.b === view.seed;
    const chained = view.fullChain && view.focusIds && view.focusIds.has(link.a) && view.focusIds.has(link.b);
    if (view.focusIds && (touchesSeed || chained)) return "hot";
    return view.focusIds ? "dim" : "normal";
  }

  function nodeOpacity(id, view) {
    if (view.blast) return view.blast.has(id) ? 1 : 0.2;
    if (view.focusIds) return view.focusIds.has(id) ? 1 : 0.32;
    return 1;
  }

  function cardLook(s, view, colors) {
    const reach = view.blast && view.blast.get(s.id);
    if (s.id === view.seed) return { stroke: colors.accent, width: 2, flag: null };
    if (reach) return { stroke: colors.warn, width: 1.6, flag: { text: `+${reach.depth}`, color: colors.warn } };
    if (s.status === "stale") return { stroke: colors.line2, width: 1, flag: { text: "STALE", color: colors.bad } };
    if (s.status === "unverified") return { stroke: colors.line2, width: 1, flag: { text: "UNVERIFIED", color: colors.warn } };
    return { stroke: colors.line2, width: 1, flag: null };
  }

  // A tiny sheet of layout facts: where each card sits and where each group header sits.
  function boundsOf(pos, headers) {
    let x0 = Infinity;
    let y0 = Infinity;
    let x1 = -Infinity;
    let y1 = -Infinity;
    pos.forEach((p) => {
      x0 = Math.min(x0, p.x); y0 = Math.min(y0, p.y);
      x1 = Math.max(x1, p.x + NODE_W); y1 = Math.max(y1, p.y + NODE_H);
    });
    headers.forEach((h) => {
      x0 = Math.min(x0, h.x); y0 = Math.min(y0, h.y);
      x1 = Math.max(x1, h.x + NODE_W); y1 = Math.max(y1, h.y + 24);
    });
    if (x0 === Infinity) return { x: 0, y: 0, w: NODE_W, h: NODE_H };
    return { x: x0 - 24, y: y0 - 24, w: x1 - x0 + 48, h: y1 - y0 + 48 };
  }

  // River: one column per layer; inside a column, one group per artifact. Drags
  // are stored as offsets so they survive re-renders until Reset layout.
  function layoutRiver(view) {
    const COL = NODE_W + 80;
    const TOP = 96;
    const GROUP_HEAD = 30;
    const pos = new Map();
    const headers = [];
    const artifactOrder = [...new Set([...M.artifacts.map((a) => a.id), ...M.statements.map((s) => s.artifact)])];
    for (let layer = 0; layer <= maxLayer; layer++) {
      const colX = 40 + layer * COL;
      let y = TOP;
      for (const artifact of artifactOrder) {
        const list = M.statements.filter((s) => s.artifact === artifact && layerById.get(s.id) === layer
          && inGroup(s, view.group));
        if (!list.length) continue;
        const key = `hdr:${artifact}:${layer}`;
        const hOff = view.offsets.get(key) || ZERO;
        const collapsed = view.collapsed.has(artifact);
        headers.push({ key, artifact, collapsed, count: list.length, ids: list.map((s) => s.id),
          x: colX + hOff.dx, y: y + hOff.dy });
        y += GROUP_HEAD;
        if (!collapsed) {
          for (const s of list) {
            const off = view.offsets.get(s.id) || ZERO;
            pos.set(s.id, { x: colX + off.dx, y: y + off.dy });
            y += NODE_H + 12;
          }
        }
        y += 16;
      }
    }
    return { pos, headers, bounds: boundsOf(pos, headers) };
  }

  // Lineage: the focused statement in the middle, what it rests on to the left,
  // what rests on it to the right, one column per hop distance.
  function layoutLineage(view) {
    const limit = view.fullChain ? Infinity : 1;
    const up = walk(view.seed, "up", limit);
    const down = walk(view.seed, "down", limit);
    const columns = new Map();
    const place = (depth, id) => {
      if (!columns.has(depth)) columns.set(depth, []);
      columns.get(depth).push(id);
    };
    up.forEach((info, id) => { if (info.depth > 0) place(-info.depth, id); });
    place(0, view.seed);
    down.forEach((info, id) => { if (info.depth > 0) place(info.depth, id); });
    const depths = [...columns.keys()].sort((a, b) => a - b);
    const ROW = NODE_H + 18;
    const TOP = 84;
    const rows = Math.max(...[...columns.values()].map((ids) => ids.length));
    const span = rows * ROW - 18;
    const COL = NODE_W + 92;
    const pos = new Map();
    const headers = depths.map((depth) => ({
      key: `col:${depth}`, label: depth === 0 ? "Focused" : depth < 0 ? `Rests on, ${-depth}` : `Rests on it, ${depth}`,
      x: 40 + (depth - depths[0]) * COL, y: 40,
    }));
    for (const depth of depths) {
      const ids = columns.get(depth);
      const colSpan = ids.length * NODE_H + (ids.length - 1) * 18;
      const top = TOP + (span - colSpan) / 2;
      ids.forEach((id, row) => {
        const off = view.offsets.get(id) || ZERO;
        pos.set(id, { x: 40 + (depth - depths[0]) * COL + off.dx, y: top + row * ROW + off.dy });
      });
    }
    return { pos, headers, bounds: boundsOf(pos, headers) };
  }

  // Which side of each card an edge leaves from. Cards in different columns face
  // each other; cards in one column both use their right side so the loop is clear.
  function endpointSides(a, b) {
    if (Math.abs(a.x - b.x) < 4) return ["right", "right"];
    return a.x < b.x ? ["right", "left"] : ["left", "right"];
  }

  // Edges that meet the same side of one card are spread along it, so they do not
  // all converge on a single point.
  function portPlan(links, pos) {
    const groups = new Map();
    links.forEach((link, i) => {
      const a = pos.get(link.a);
      const b = pos.get(link.b);
      const [sa, sb] = endpointSides(a, b);
      const add = (key, slot, owner, other) => {
        if (!groups.has(key)) groups.set(key, { owner, entries: [] });
        groups.get(key).entries.push({ slot, otherY: other.y });
      };
      add(`${link.a}|${sa}`, `${i}:a`, a, b);
      add(`${link.b}|${sb}`, `${i}:b`, b, a);
    });
    const ports = new Map();
    for (const { owner, entries } of groups.values()) {
      entries.sort((p, q) => p.otherY - q.otherY);
      entries.forEach((entry, k) => {
        ports.set(entry.slot, owner.y + (NODE_H * (k + 1)) / (entries.length + 1));
      });
    }
    return ports;
  }

  // Each link is one cubic curve from the left card to the right card, arrow at the
  // right: the River and the Lineage Tree both read as "rests on" flowing rightward.
  function drawLinks(edgeG, labelG, links, pos, view, colors) {
    edgeG.selectAll("*").remove();
    labelG.selectAll("*").remove();
    const ports = portPlan(links, pos);
    const labels = [];
    links.forEach((link, i) => {
      const a = pos.get(link.a);
      const b = pos.get(link.b);
      const flip = a.x > b.x + 4;
      const [s, e] = flip ? [b, a] : [a, b];
      const [ss, se] = endpointSides(s, e);
      const x1 = ss === "right" ? s.x + NODE_W : s.x;
      const y1 = ports.get(`${i}:${flip ? "b" : "a"}`);
      const x2 = se === "right" ? e.x + NODE_W : e.x;
      const y2 = ports.get(`${i}:${flip ? "a" : "b"}`);
      const bow = Math.max(56, Math.abs(x2 - x1) / 2);
      const c1 = ss === "right" ? x1 + bow : x1 - bow;
      const c2 = se === "right" ? x2 + bow : x2 - bow;
      const state = linkState(link, view);
      const look = edgeLook(link.rel, colors);
      const stroke = state === "hot" ? colors.accent : state === "blast" ? colors.warn : look.color;
      const key = state === "hot" ? "accent" : state === "blast" ? "warn" : look.key;
      edgeG.append("path").attr("class", `stmt-edge is-${state}`)
        .attr("d", `M${x1},${y1} C${c1},${y1} ${c2},${y2} ${x2},${y2}`)
        .attr("fill", "none").attr("stroke", stroke)
        .attr("stroke-width", state === "normal" ? 1.2 : 1.9)
        .attr("stroke-dasharray", look.dash)
        .attr("opacity", state === "dim" ? 0.1 : state === "normal" ? 0.7 : 1)
        .attr("marker-end", `url(#stmt-arrow-${key})`);
      if (state === "hot" || state === "blast") {
        labels.push({ x: (x1 + x2) / 2, y: (y1 + y2) / 2 - 6, text: REL_LABEL[link.rel] || link.rel, color: stroke });
      }
    });
    labels.forEach((l) => {
      const w = l.text.length * 5.8 + 12;
      labelG.append("rect").attr("x", l.x - w / 2).attr("y", l.y - 9).attr("width", w).attr("height", 16)
        .attr("rx", 4).attr("fill", colors.surface).attr("stroke", l.color).attr("stroke-width", 0.8);
      labelG.append("text").attr("class", "edge-label").attr("x", l.x).attr("y", l.y + 3)
        .attr("text-anchor", "middle").attr("fill", l.color).text(l.text);
    });
  }

  function linksFor(view, pos) {
    return M.statement_edges
      .filter((e) => pos.has(e.from) && pos.has(e.to) && (view.edgeRel === "all" || e.rel === view.edgeRel))
      .map((e) => ({ a: e.from, b: e.to, rel: e.rel }));
  }

  // Pan and zoom run on the svg; the world group carries the transform. d3 keeps
  // the transform on the element, so a redraw keeps the current view.
  function attachZoom(svgEl, world, onTransform) {
    const zoom = d3.zoom().scaleExtent([0.25, 2.5]).on("zoom", (event) => {
      world.attr("transform", event.transform);
      onTransform(event.transform);
    });
    d3.select(svgEl).call(zoom).on("dblclick.zoom", null);
    world.attr("transform", d3.zoomTransform(svgEl));
    return zoom;
  }

  function fitTransform(svgEl, box) {
    const rect = svgEl.getBoundingClientRect();
    if (!rect.width || !rect.height) return d3.zoomIdentity;
    const pad = 28;
    const k = Math.min(1.1, (rect.width - pad * 2) / box.w, (rect.height - pad * 2) / box.h);
    return d3.zoomIdentity
      .translate((rect.width - box.w * k) / 2 - box.x * k, (rect.height - box.h * k) / 2 - box.y * k)
      .scale(k);
  }

  // Moves one card (or the stored offset of a card that is currently hidden).
  function moveBy(pos, offsets, id, dx, dy) {
    const o = offsets.get(id) || ZERO;
    offsets.set(id, { dx: o.dx + dx, dy: o.dy + dy });
    const p = pos.get(id);
    if (p) {
      p.x += dx;
      p.y += dy;
    }
  }

  // A drag reports travel; a press that barely moves is a selection, not a drag.
  function onGesture(selection, handlers) {
    let travel = 0;
    selection.call(d3.drag()
      .on("start", (event) => {
        travel = 0;
        if (handlers.start) handlers.start(event);
      })
      .on("drag", (event) => {
        travel += Math.abs(event.dx) + Math.abs(event.dy);
        handlers.drag(event);
      })
      .on("end", () => handlers.end(travel)));
  }

  function bindCard(g, s, view) {
    g.attr("data-stmt", s.id).attr("tabindex", 0).attr("role", "button").attr("aria-label", nodeLabel(s))
      .on("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          view.select(s.id);
        }
      });
  }

  function drawCard(g, s, colors, look) {
    const id = shortId(s.id);
    g.append("rect").attr("class", "stmt-box").attr("width", NODE_W).attr("height", NODE_H).attr("rx", 7)
      .attr("fill", colors.surface).attr("stroke", look.stroke).attr("stroke-width", look.width);
    g.append("circle").attr("cx", 14).attr("cy", 16).attr("r", 3.5)
      .attr("fill", toneColor(colors, statementTone(s)));
    g.append("text").attr("class", "stmt-id").attr("x", 24).attr("y", 20).attr("fill", colors.ink).text(id);
    g.append("text").attr("class", "stmt-kind").attr("x", 24 + id.length * 7.2 + 8).attr("y", 20)
      .attr("fill", colors.ink3).text(metaOf(s).label);
    if (look.flag) {
      g.append("text").attr("class", "stmt-flag").attr("x", NODE_W - 12).attr("y", 20).attr("text-anchor", "end")
        .attr("fill", look.flag.color).text(look.flag.text);
    }
    wrapStatement(s.text, CARD_CHARS, 2).forEach((line, i) => {
      g.append("text").attr("class", "stmt-text").attr("x", 14).attr("y", 42 + i * 15)
        .attr("fill", colors.ink2).text(line);
    });
  }

  function wrapStatement(text, width, maxLines) {
    const lines = [];
    let line = "";
    for (let word of String(text || "").split(/\s+/).filter(Boolean)) {
      if (word.length > width) word = `${word.slice(0, width - 1)}…`;
      const next = line ? `${line} ${word}` : word;
      if (next.length <= width) line = next;
      else {
        lines.push(line);
        line = word;
      }
    }
    if (line) lines.push(line);
    if (lines.length > maxLines) {
      lines.length = maxLines;
      lines[maxLines - 1] = `${lines[maxLines - 1].slice(0, width - 1).trimEnd()}…`;
    }
    return lines;
  }

  // Scaled overview of the River. The rectangle is the visible window; a press or a
  // drag on the overview pans the main view. Returns the function that updates the
  // rectangle when the transform changes.
  function drawMinimap(miniEl, layout, zoom, svgEl, colors, seed) {
    const mini = d3.select(miniEl);
    mini.selectAll("*").remove();
    mini.attr("viewBox", `0 0 ${MINI_W} ${MINI_H}`);
    const box = layout.bounds;
    const pad = 6;
    const s = Math.min((MINI_W - pad * 2) / box.w, (MINI_H - pad * 2) / box.h);
    const ox = (MINI_W - box.w * s) / 2 - box.x * s;
    const oy = (MINI_H - box.h * s) / 2 - box.y * s;
    layout.pos.forEach((p, id) => {
      mini.append("rect").attr("x", ox + p.x * s).attr("y", oy + p.y * s)
        .attr("width", NODE_W * s).attr("height", NODE_H * s).attr("rx", 2)
        .attr("fill", id === seed ? colors.accent : colors.line2);
    });
    const viewport = mini.append("rect").attr("class", "minimap-viewport");
    const show = (t) => {
      const rect = svgEl.getBoundingClientRect();
      viewport.attr("x", ox + (-t.x / t.k) * s).attr("y", oy + (-t.y / t.k) * s)
        .attr("width", (rect.width / t.k) * s).attr("height", (rect.height / t.k) * s);
    };
    const pan = (event) => {
      const [mx, my] = d3.pointer(event, miniEl);
      const rect = svgEl.getBoundingClientRect();
      const t = d3.zoomTransform(svgEl);
      const wx = (mx - ox) / s;
      const wy = (my - oy) / s;
      d3.select(svgEl).call(zoom.transform,
        d3.zoomIdentity.translate(rect.width / 2 - wx * t.k, rect.height / 2 - wy * t.k).scale(t.k));
    };
    mini.on("pointerdown", pan).on("pointermove", (event) => { if (event.buttons) pan(event); });
    show(d3.zoomTransform(svgEl));
    return show;
  }

  function emptyNote(svg, text) {
    svg.append("text").attr("class", "stmt-empty").attr("x", 28).attr("y", 48).text(text);
  }

  // ------------------------------------------------------------ graph renderers

  function drawRiver(svgEl, view) {
    const svg = d3.select(svgEl);
    svg.selectAll("*").remove();
    const colors = graphColors();
    addMarkers(svg, colors);
    const layout = layoutRiver(view);
    const world = svg.append("g");
    const edgeG = world.append("g");
    const labelG = world.append("g");
    const headerG = world.append("g");
    const nodeG = world.append("g");
    let showMini = () => {};
    const zoom = attachZoom(svgEl, world, (t) => showMini(t));
    const redrawLinks = () => drawLinks(edgeG, labelG, linksFor(view, layout.pos), layout.pos, view, colors);

    for (let layer = 0; layer <= maxLayer; layer++) {
      world.append("text").attr("class", "stmt-column").attr("x", 40 + layer * (NODE_W + 80)).attr("y", 72)
        .text(layer === 0 ? "FOUNDATIONS" : `LAYER ${layer}`);
    }

    const cards = new Map();
    layout.pos.forEach((p, id) => {
      const s = stmtById.get(id);
      const g = nodeG.append("g").attr("class", "stmt-node").attr("opacity", nodeOpacity(id, view))
        .attr("transform", `translate(${p.x},${p.y})`);
      drawCard(g, s, colors, cardLook(s, view, colors));
      bindCard(g, s, view);
      cards.set(id, g);
      onGesture(g, {
        start: () => g.raise(),
        drag: (event) => {
          moveBy(layout.pos, view.offsets, id, event.dx, event.dy);
          g.attr("transform", `translate(${p.x},${p.y})`);
          redrawLinks();
        },
        end: (travel) => {
          if (travel < CLICK_SLOP) view.select(id);
          else {
            view.markMoved();
            view.redraw();
          }
        },
      });
    });

    for (const header of layout.headers) {
      const hg = headerG.append("g").attr("class", "stmt-group").attr("tabindex", 0).attr("role", "button")
        .attr("aria-expanded", String(!header.collapsed))
        .attr("aria-label", `${artifactTag(header.artifact)}, ${header.count} statements. Enter to ${header.collapsed ? "expand" : "collapse"}.`)
        .attr("transform", `translate(${header.x},${header.y})`)
        .on("keydown", (event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            view.toggleArtifact(header.artifact);
          }
        });
      hg.append("rect").attr("width", NODE_W).attr("height", 22).attr("rx", 4).attr("fill", "transparent");
      hg.append("text").attr("class", "stmt-group-label").attr("x", 4).attr("y", 15).attr("fill", colors.ink2)
        .text(`${header.collapsed ? "▸" : "▾"} ${artifactTag(header.artifact)} · ${header.count}`);
      onGesture(hg, {
        drag: (event) => {
          for (const id of header.ids) moveBy(layout.pos, view.offsets, id, event.dx, event.dy);
          header.x += event.dx;
          header.y += event.dy;
          const o = view.offsets.get(header.key) || ZERO;
          view.offsets.set(header.key, { dx: o.dx + event.dx, dy: o.dy + event.dy });
          hg.attr("transform", `translate(${header.x},${header.y})`);
          for (const id of header.ids) {
            const p = layout.pos.get(id);
            if (p && cards.has(id)) cards.get(id).attr("transform", `translate(${p.x},${p.y})`);
          }
          redrawLinks();
        },
        end: (travel) => {
          if (travel < CLICK_SLOP) view.toggleArtifact(header.artifact);
          else {
            view.markMoved();
            view.redraw();
          }
        },
      });
    }

    redrawLinks();
    if (!layout.pos.size) emptyNote(svg, "No statements match this filter.");
    view.control.current = {
      zoomBy: (k) => d3.select(svgEl).transition().duration(160).call(zoom.scaleBy, k),
      fit: () => d3.select(svgEl).call(zoom.transform, fitTransform(svgEl, layout.bounds)),
    };
    if (!view.fitted.river) {
      view.fitted.river = true;
      view.control.current.fit();
    }
    if (view.miniEl) showMini = drawMinimap(view.miniEl, layout, zoom, svgEl, colors, view.seed);
    showMini(d3.zoomTransform(svgEl));
  }

  function drawLineage(svgEl, view) {
    const svg = d3.select(svgEl);
    svg.selectAll("*").remove();
    view.control.current = null;
    if (!view.seed) {
      emptyNote(svg, "Select a statement to trace its lineage.");
      return;
    }
    const colors = graphColors();
    addMarkers(svg, colors);
    const layout = layoutLineage(view);
    const world = svg.append("g");
    const edgeG = world.append("g");
    const labelG = world.append("g");
    const headerG = world.append("g");
    const nodeG = world.append("g");
    const zoom = attachZoom(svgEl, world, () => {});
    const redrawLinks = () => drawLinks(edgeG, labelG, linksFor(view, layout.pos), layout.pos, view, colors);

    for (const h of layout.headers) {
      headerG.append("text").attr("class", "stmt-column").attr("x", h.x).attr("y", h.y).text(h.label);
    }
    layout.pos.forEach((p, id) => {
      const s = stmtById.get(id);
      const g = nodeG.append("g").attr("class", "stmt-node").attr("opacity", nodeOpacity(id, view))
        .attr("transform", `translate(${p.x},${p.y})`);
      drawCard(g, s, colors, cardLook(s, view, colors));
      bindCard(g, s, view);
      onGesture(g, {
        start: () => g.raise(),
        drag: (event) => {
          moveBy(layout.pos, view.offsets, id, event.dx, event.dy);
          g.attr("transform", `translate(${p.x},${p.y})`);
          redrawLinks();
        },
        end: (travel) => {
          if (travel < CLICK_SLOP) view.select(id);
          else {
            view.markMoved();
            view.redraw();
          }
        },
      });
    });

    redrawLinks();
    view.control.current = {
      zoomBy: (k) => d3.select(svgEl).transition().duration(160).call(zoom.scaleBy, k),
      fit: () => d3.select(svgEl).call(zoom.transform, fitTransform(svgEl, layout.bounds)),
    };
    if (!view.fitted.tree) {
      view.fitted.tree = true;
      view.control.current.fit();
    }
  }

  function drawConstellation(svgEl, view) {
    const svg = d3.select(svgEl);
    svg.selectAll("*").remove();
    const colors = graphColors();
    addMarkers(svg, colors);
    const rect = svgEl.getBoundingClientRect();
    const width = rect.width || 960;
    const height = rect.height || 560;
    const world = svg.append("g");
    const zoom = attachZoom(svgEl, world, () => {});
    const columnX = (layer) => (maxLayer ? 90 + (layer / maxLayer) * (width - 180) : width / 2);

    const guides = world.append("g");
    for (let layer = 0; layer <= maxLayer; layer++) {
      const x = columnX(layer);
      guides.append("line").attr("x1", x).attr("x2", x).attr("y1", 40).attr("y2", height - 40)
        .attr("stroke", colors.line2).attr("stroke-dasharray", "2 6").attr("opacity", 0.6);
      guides.append("text").attr("class", "stmt-column").attr("x", x).attr("y", 28).attr("text-anchor", "middle")
        .text(layer === 0 ? "FOUNDATIONS" : `LAYER ${layer}`);
    }

    const visible = M.statements.filter((s) => inGroup(s, view.group));
    const ids = new Set(visible.map((s) => s.id));
    const nodes = visible.map((s) => {
      const node = { id: s.id, layer: layerById.get(s.id) || 0 };
      const pin = view.pins.get(s.id);
      if (pin) Object.assign(node, { x: pin.x, y: pin.y, fx: pin.x, fy: pin.y });
      return node;
    });
    const links = M.statement_edges
      .filter((e) => ids.has(e.from) && ids.has(e.to) && (view.edgeRel === "all" || e.rel === view.edgeRel))
      .map((e) => ({ source: e.to, target: e.from, a: e.from, b: e.to, rel: e.rel }));

    const sim = d3.forceSimulation(nodes)
      .force("link", d3.forceLink(links).id((d) => d.id).distance(120).strength(0.2))
      .force("charge", d3.forceManyBody().strength(-380))
      .force("collide", d3.forceCollide(34))
      .force("x", d3.forceX((d) => columnX(d.layer)).strength(0.55))
      .force("y", d3.forceY(height / 2).strength(0.05))
      .stop();
    view.keepSim(sim);

    const linkSel = world.append("g").selectAll("path").data(links).join("path")
      .attr("class", "stmt-edge").attr("fill", "none");
    const paintLinks = () => linkSel
      .attr("stroke", (d) => {
        const st = linkState(d, view);
        return st === "hot" ? colors.accent : st === "blast" ? colors.warn : edgeLook(d.rel, colors).color;
      })
      .attr("stroke-width", (d) => (linkState(d, view) === "normal" ? 1.2 : 1.9))
      .attr("stroke-dasharray", (d) => edgeLook(d.rel, colors).dash)
      .attr("opacity", (d) => {
        const st = linkState(d, view);
        return st === "dim" ? 0.1 : st === "normal" ? 0.7 : 1;
      })
      .attr("marker-end", (d) => {
        const st = linkState(d, view);
        return `url(#stmt-arrow-${st === "hot" ? "accent" : st === "blast" ? "warn" : edgeLook(d.rel, colors).key})`;
      });
    paintLinks();
    const labelSel = world.append("g").selectAll("text")
      .data(links.filter((d) => ["hot", "blast"].includes(linkState(d, view)))).join("text")
      .attr("class", "edge-label").attr("text-anchor", "middle").attr("fill", colors.accent)
      .text((d) => REL_LABEL[d.rel] || d.rel);

    const orbs = nodes.map((n) => {
      const s = stmtById.get(n.id);
      const g = world.append("g").attr("class", "stmt-orb").attr("opacity", nodeOpacity(n.id, view));
      const look = cardLook(s, view, colors);
      const stroke = look.stroke !== colors.line2 ? look.stroke : toneColor(colors, statementTone(s));
      g.append("circle").attr("r", n.id === view.seed ? 19 : 16).attr("fill", colors.surface)
        .attr("stroke", stroke).attr("stroke-width", look.width + 0.4);
      g.append("text").attr("class", "stmt-id").attr("text-anchor", "middle").attr("dy", "0.35em")
        .attr("fill", colors.ink).text(shortId(n.id));
      g.append("text").attr("class", "stmt-kind").attr("text-anchor", "middle").attr("y", 30)
        .attr("fill", colors.ink3).text(artifactTag(s.artifact));
      bindCard(g, s, view);
      onGesture(g, {
        start: (event) => {
          if (!event.active) sim.alphaTarget(0.3).restart();
          n.fx = n.x;
          n.fy = n.y;
        },
        drag: (event) => {
          n.fx = event.x;
          n.fy = event.y;
        },
        end: (travel) => {
          sim.alphaTarget(0);
          if (travel < CLICK_SLOP) {
            n.fx = null;
            n.fy = null;
            view.select(n.id);
          } else {
            view.pins.set(n.id, { x: n.fx, y: n.fy });
            view.markMoved();
          }
        },
      });
      return g;
    });

    const paint = () => {
      linkSel.attr("d", (d) => {
        const dx = d.target.x - d.source.x;
        const dy = d.target.y - d.source.y;
        const len = Math.hypot(dx, dy) || 1;
        const tx = d.target.x - (dx / len) * 22;
        const ty = d.target.y - (dy / len) * 22;
        return `M${d.source.x},${d.source.y}L${tx},${ty}`;
      });
      labelSel.attr("x", (d) => (d.source.x + d.target.x) / 2).attr("y", (d) => (d.source.y + d.target.y) / 2 - 6);
      orbs.forEach((g, i) => g.attr("transform", `translate(${nodes[i].x},${nodes[i].y})`));
    };
    sim.on("tick", paint);
    sim.tick(150);
    paint();

    view.control.current = {
      zoomBy: (k) => d3.select(svgEl).transition().duration(160).call(zoom.scaleBy, k),
      fit: () => d3.select(svgEl).call(zoom.transform, d3.zoomIdentity),
    };
    if (!visible.length) emptyNote(svg, "No statements match this filter.");
  }

  // ------------------------------------------------------------ graph views

  function GraphToolbar({ mode, setMode, group, setGroup, edgeRel, setEdgeRel, fullChain, setFullChain,
    collapsed, toggleCollapse, seed, blastSeed, startBlast, stopBlast, moved, resetLayout, control }) {
    const zoom = (k) => control.current && control.current.zoomBy(k);
    const fit = () => control.current && control.current.fit();
    return html`<div class="stmt-toolbar">
      <div class="seg" role="group" aria-label="Graph mode">
        ${[["river", "River"], ["tree", "Lineage Tree"], ["constellation", "Constellation"]].map(([id, label]) =>
          html`<button key=${id} type="button" class="seg-btn" aria-pressed=${String(mode === id)}
            onClick=${() => setMode(id)}>${label}</button>`)}
      </div>
      ${mode === "tree" ? null : html`<div class="chips" role="group" aria-label="Show statements">
        ${GRAPH_GROUPS.map((g) => html`<button key=${g.id} type="button" class="chip"
          aria-pressed=${String(group === g.id)} onClick=${() => setGroup(g.id)}>${g.label}</button>`)}
      </div>`}
      <label class="stmt-select">Edge type
        <select value=${edgeRel} onChange=${(e) => setEdgeRel(e.currentTarget.value)}>
          <option value="all">All</option>
          ${Object.keys(REL_LABEL).map((r) => html`<option key=${r} value=${r}>${REL_LABEL[r]}</option>`)}
        </select>
      </label>
      <div class="stmt-actions">
        <button type="button" class="btn" aria-pressed=${String(fullChain)} onClick=${() => setFullChain(!fullChain)}
          title="Show the whole chain of statements, not only direct neighbours">Full chain</button>
        ${mode === "river" ? html`<button type="button" class="btn" onClick=${toggleCollapse}>
          ${collapsed ? "Expand all" : "Collapse all"}</button>` : null}
        ${moved ? html`<button type="button" class="btn" onClick=${resetLayout}>Reset layout</button>` : null}
        <button type="button" class="btn" disabled=${!blastSeed && !seed}
          onClick=${blastSeed ? stopBlast : startBlast}>${blastSeed ? "Exit simulation" : "Simulate blast radius"}</button>
        <button type="button" class="btn icon" aria-label="Zoom in" title="Zoom in" onClick=${() => zoom(1.25)}><${Icon} name="zoom-in" size=${14} /></button>
        <button type="button" class="btn icon" aria-label="Zoom out" title="Zoom out" onClick=${() => zoom(0.8)}><${Icon} name="zoom-out" size=${14} /></button>
        <button type="button" class="btn icon" aria-label="Fit to view" title="Fit to view" onClick=${fit}><${Icon} name="fit" size=${14} /></button>
      </div>
    </div>`;
  }

  function BlastBanner({ seed, radius, setMode, clear }) {
    if (!seed || !radius) return null;
    const downstream = [...radius.keys()].filter((id) => id !== seed);
    const documents = new Set(downstream.map((id) => stmtById.get(id).artifact));
    return html`<div class="banner tone-warn blast-banner" role="status">
      <div>
        <p class="banner-title">Blast radius simulation</p>
        <p>Changing <span class="mono">${shortId(seed)}</span> would invalidate <strong>${downstream.length}</strong>
          statement${downstream.length === 1 ? "" : "s"} across <strong>${documents.size}</strong>
          document${documents.size === 1 ? "" : "s"}.</p>
      </div>
      <div class="blast-actions">
        <button type="button" class="btn" onClick=${() => setMode("tree")}>Show as Lineage Tree</button>
        <button type="button" class="btn" onClick=${clear}>Exit simulation</button>
      </div>
    </div>`;
  }

  function GraphLegend() {
    const items = [["line", "based on or supports"], ["line line-assumes", "assumes"],
      ["line line-contradicts", "contradicts"], ["line line-verifies", "verifies"]];
    return html`<ul class="legend stmt-legend" aria-label="Edge legend">
      ${items.map(([cls, label]) => html`<li key=${label}><span class=${cls} aria-hidden="true"></span>${label}</li>`)}
      <li>Arrows point from a statement to the one that rests on it.</li>
    </ul>`;
  }

  function StatementGraphView({ ctx }) {
    const [mode, setMode] = useState("river");
    const [group, setGroup] = useState("all");
    const [edgeRel, setEdgeRel] = useState("all");
    const [fullChain, setFullChain] = useState(false);
    const [collapsed, setCollapsed] = useState(() => new Set());
    const [moved, setMoved] = useState(false);
    const [layoutVersion, setLayoutVersion] = useState(0);
    const svgRef = useRef(null);
    const miniRef = useRef(null);
    const control = useRef(null);
    const store = useRef({ river: new Map(), tree: new Map(), pins: new Map(), fitted: {}, sim: null, focus: "" });
    const seed = stmtById.has(ctx.selectedId) ? ctx.selectedId : "";
    const blastSeed = stmtById.has(ctx.blastSeed) ? ctx.blastSeed : "";
    const blast = blastSeed ? blastRadius(blastSeed) : null;

    useEffect(() => {
      const onMode = (event) => setMode(event.detail);
      window.addEventListener("executor:graph-mode", onMode);
      return () => window.removeEventListener("executor:graph-mode", onMode);
    }, []);

    useEffect(() => {
      const svgEl = svgRef.current;
      if (!svgEl) return undefined;
      const st = store.current;
      const draw = mode === "river" ? drawRiver : mode === "tree" ? drawLineage : drawConstellation;
      const view = {
        mode, group, edgeRel, fullChain, seed, blast, blastSeed, collapsed,
        focusIds: focusSet(seed, fullChain),
        offsets: mode === "tree" ? st.tree : st.river,
        pins: st.pins,
        fitted: st.fitted,
        control,
        miniEl: mode === "river" ? miniRef.current : null,
        select: (id) => {
          st.focus = id;
          ctx.select(id);
        },
        toggleArtifact: (id) => setCollapsed((prev) => toggled(prev, id)),
        markMoved: () => setMoved(true),
        redraw: () => draw(svgEl, view),
        keepSim: (sim) => {
          if (st.sim) st.sim.stop();
          st.sim = sim;
        },
      };
      draw(svgEl, view);
      const focusId = st.focus;
      st.focus = "";
      if (focusId) {
        const el = [...svgEl.querySelectorAll("[data-stmt]")].find((n) => n.getAttribute("data-stmt") === focusId);
        if (el) el.focus({ preventScroll: true });
      }
      return () => {
        if (st.sim) {
          st.sim.stop();
          st.sim = null;
        }
      };
    }, [mode, group, edgeRel, fullChain, collapsed, seed, blastSeed, layoutVersion]);

    const resetLayout = () => {
      store.current.river.clear();
      store.current.tree.clear();
      store.current.pins.clear();
      setMoved(false);
      setLayoutVersion((v) => v + 1);
    };

    return html`<div class="stack">
      <${PageHead} title="Statement Graph"
        sub=${`${M.statements.length} statements and ${M.statement_edges.length} typed edges`} />
      <${GraphToolbar} mode=${mode} setMode=${setMode} group=${group} setGroup=${setGroup}
        edgeRel=${edgeRel} setEdgeRel=${setEdgeRel} fullChain=${fullChain} setFullChain=${setFullChain}
        collapsed=${collapsed.size > 0}
        toggleCollapse=${() => setCollapsed(collapsed.size ? new Set() : new Set(M.artifacts.map((a) => a.id)))}
        seed=${seed} blastSeed=${blastSeed}
        startBlast=${() => ctx.setBlast(seed)} stopBlast=${() => ctx.setBlast("")}
        moved=${moved} resetLayout=${resetLayout} control=${control} />
      <${BlastBanner} seed=${blastSeed} radius=${blast} setMode=${setMode} clear=${() => ctx.setBlast("")} />
      <div class="stmt-stage">
        <svg ref=${svgRef} class="graph" role="group"
          aria-label=${`Statement graph, ${mode} view. Drag to rearrange. Tab to a statement and press Enter to inspect it.`}></svg>
        ${mode === "river" ? html`<div class="minimap">
          <svg ref=${miniRef} role="img" aria-label="Minimap. Press or drag to pan the graph."></svg></div>` : null}
      </div>
      <${GraphLegend} />
    </div>`;
  }

  const sectionTitle = (section) => (section === "_legacy" ? "Projected from earlier versions" : section);

  function LivingDocsView({ ctx }) {
    const docs = M.artifacts.filter((a) => M.statements.some((s) => s.artifact === a.id));
    const focused = stmtById.get(ctx.selectedId);
    const [picked, setPicked] = useState(docs[0] ? docs[0].id : "");
    const [cite, setCite] = useState("");
    useEffect(() => { if (focused) setPicked(focused.artifact); }, [ctx.selectedId]);
    const doc = docs.find((a) => a.id === picked) || docs[0];
    useEffect(() => {
      if (!focused || !doc || focused.artifact !== doc.id) return;
      const el = document.getElementById(`doc-${focused.id}`);
      if (el && el.scrollIntoView) el.scrollIntoView({ block: "center" });
    }, [ctx.selectedId, doc ? doc.id : ""]);

    if (!doc) {
      return html`<div class="stack"><${PageHead} title="Living Docs" sub="No documents yet" />
        <${Empty} title="No statements yet" body="Documents appear once artifacts carry statement atoms." /></div>`;
    }
    const statements = M.statements.filter((s) => s.artifact === doc.id);
    const sections = [...new Set(statements.map((s) => s.section || "statements"))];
    const notes = new Map();
    for (const s of statements) {
      for (const r of s.refs || []) {
        if (!notes.has(r.to)) notes.set(r.to, notes.size + 1);
      }
    }
    return html`<div class="stack">
      <${PageHead} title="Living Docs" sub=${`${docs.length} documents rendered from their statements`} />
      <div class="docs-layout">
        <nav class="docs-nav" aria-label="Documents">
          <ul>${docs.map((a) => html`<li key=${a.id}>
            <button type="button" class="doc-nav-btn" aria-pressed=${String(a.id === doc.id)} onClick=${() => setPicked(a.id)}>
              <span class="mono">${artifactTag(a.id)}</span>
              <span class="doc-nav-title">${a.title}</span>
              <span class="count">${M.statements.filter((s) => s.artifact === a.id).length}</span>
            </button></li>`)}</ul>
        </nav>
        <article class="doc-page" aria-labelledby="doc-title">
          <label class="doc-mobile">Document
            <select value=${doc.id} onChange=${(e) => setPicked(e.currentTarget.value)}>
              ${docs.map((a) => html`<option key=${a.id} value=${a.id}>${artifactTag(a.id)} · ${a.title}</option>`)}
            </select>
          </label>
          <p class="meta mono">${doc.id} · ${labelOf(doc.kind) || "artifact"} · ${labelOf(doc.status) || "draft"}</p>
          <h2 id="doc-title" class="doc-title">${doc.title}</h2>
          ${doc.summary ? html`<p class="doc-summary">${doc.summary}</p>` : null}
          ${sections.map((section) => html`<section key=${section} class="doc-section" aria-label=${sectionTitle(section)}>
            <h3><span class="mono muted">§${section}</span> ${sectionTitle(section)}</h3>
            ${statements.filter((s) => (s.section || "statements") === section).map((s) => html`<article key=${s.id}
                id=${`doc-${s.id}`} class=${`doc-statement${ctx.selectedId === s.id ? " is-on" : ""}`}>
              <div class="doc-gutter">
                <button type="button" class="doc-id mono" aria-label=${`Inspect ${shortId(s.id)}`}
                  onClick=${() => ctx.select(s.id)}>#${shortId(s.id)}</button>
                <span class="meta">${metaOf(s).label}</span>
              </div>
              <div class="doc-body">
                <p class="doc-text">${s.text}</p>
                <${SourceLine} s=${s} />
                ${s.observable ? html`<p class="doc-observable"><strong>Observable:</strong> ${s.observable}</p>` : null}
                <${StatementRefs} s=${s} ctx=${ctx} notes=${notes} cite=${cite} setCite=${setCite} />
              </div>
            </article>`)}
          </section>`)}
          ${notes.size ? html`<section class="doc-notes" aria-label="Citations">
            <h3>Citations</h3>
            <ol>${[...notes.keys()].map((id) => html`<li key=${id}>
              <button type="button" class="link-btn mono" onClick=${() => ctx.select(id)}>${shortId(id)}</button>
              <span class="muted"> ${truncate(stmtById.has(id) ? stmtById.get(id).text : "", 120)}</span>
            </li>`)}</ol>
          </section>` : null}
        </article>
      </div>
    </div>`;
  }

  function CoverageView({ ctx }) {
    const contracts = M.statements.filter((s) => (s.kind === "requirement" || s.kind === "constraint")
      && s.status !== "superseded" && s.status !== "retracted");
    return html`<div class="stack">
      <${PageHead} title="Coverage Matrix"
        sub=${`${contracts.length} requirements and constraints traced to decisions, tasks, and criteria`} />
      ${contracts.length === 0
        ? html`<${Empty} title="No contracts recorded" body="Requirements and constraints appear here once statements exist." />`
        : html`<div class="table-wrap"><table class="table matrix">
          <caption class="sr-only">Traceability for requirements and constraints</caption>
          <thead><tr><th scope="col">Contract</th><th scope="col">Decisions</th><th scope="col">Tasks</th>
            <th scope="col">Criteria</th><th scope="col">Status</th></tr></thead>
          <tbody>${contracts.map((c) => {
            const incoming = inEdges.get(c.id) || [];
            const linked = (rel) => incoming.filter((e) => e.rel === rel).map((e) => e.from);
            const columns = [linked("satisfies"), linked("implements"), linked("verifies")];
            const touching = [...incoming, ...(outEdges.get(c.id) || [])];
            const conflict = touching.some((e) => e.rel === "contradicts" && !resolvedIds.has(e.from) && !resolvedIds.has(e.to));
            const proven = columns[2].some((id) => (stmtById.get(id) || {}).status === "proven");
            const verdict = conflict ? ["Conflict", "bad"]
              : !columns[2].length ? ["Uncovered", "warn"]
              : proven ? ["Proven", "ok"] : ["Pending", "neutral"];
            return html`<tr key=${c.id} class=${ctx.selectedId === c.id ? "is-on" : ""}>
              <td><button type="button" class="link-btn mono" onClick=${() => ctx.select(c.id)}>${shortId(c.id)}</button>
                <p class="matrix-text">${c.text}</p></td>
              ${columns.map((ids, i) => html`<td key=${i}>${ids.length
                ? ids.map((id) => html`<button key=${id} type="button" class="link-btn mono matrix-link"
                    onClick=${() => ctx.select(id)}>${shortId(id)}</button>`)
                : html`<span class="muted">none</span>`}</td>`)}
              <td><${Pill} tone=${verdict[1]} label=${verdict[0]} /></td>
            </tr>`;
          })}</tbody></table></div>`}
    </div>`;
  }

  function ChecksView({ ctx }) {
    const items = runChecks();
    return html`<div class="stack">
      <${PageHead} title="Integrity Checks"
        sub=${`${items.length} finding${items.length === 1 ? "" : "s"} from deterministic lints over the statement graph`} />
      ${items.length === 0
        ? html`<${Empty} title="All checks pass" body="No stale facts, unresolved contradictions, or unverified assumptions." />`
        : html`<ol class="checks">${items.map((item) => html`<li key=${item.id} class="check">
            <div class="check-head"><${Pill} tone=${item.severity === "P0" ? "bad" : "warn"} label=${item.severity} />
              <span class="meta">${item.category}</span><span class="mono muted">${shortId(item.nodeId)}</span></div>
            <h3>${item.headline}</h3>
            <p class="prose">${item.detail}</p>
            <p class="check-fix"><strong>Resolution:</strong> ${item.fix}</p>
            <div class="check-actions">
              <button type="button" class="btn primary" onClick=${() => {
                ctx.setBlast(item.nodeId);
                routeTo("statement-graph", item.nodeId);
              }}>Simulate blast radius</button>
              <button type="button" class="btn" onClick=${() => routeTo("docs", item.nodeId)}>Open in document</button>
            </div>
          </li>`)}</ol>`}
    </div>`;
  }

  function PageHead({ title, sub, tools }) {
    return html`<header class="page-head"><div><h1>${title}</h1>${sub ? html`<p class="sub">${sub}</p>` : null}</div>${tools || null}</header>`;
  }

  // ---------------------------------------------------------------- overview

  function OverviewView({ ctx }) {
    const init = M.init;
    const k = M.kpis;
    const recent = M.timeline.slice(-8).reverse();
    return html`<div class="stack">
      <header class="hero">
        <div>
          <h1>${init.title || init.id}</h1>
          <p class="hero-id mono">${init.id}</p>
        </div>
        <div class="hero-status">
          <${Pill} state=${init.phase_state} label=${`phase: ${labelOf(init.phase)}`} />
          ${init.done ? html`<${Pill} state="complete" label="run done" />` : null}
          <span class="meta">Last event <span class="mono">${fmtDay(init.last_ts)} ${fmtUtc(init.last_ts)} UTC</span> · ${init.events} events</span>
        </div>
      </header>

      <section class="block" aria-labelledby="track-h">
        <h2 id="track-h">Phase track</h2>
        <ol class="track">${M.phases.map((p) => html`<li class="track-step" aria-current=${p.current ? "step" : undefined}>
          <span class="track-name"><${Glyph} kind=${stateOf(p.state)[0]} />${labelOf(p.name)}</span>
          <span class="track-dur mono">${p.seconds != null ? fmtDur(p.seconds) : p.entered ? "" : "not reached"}</span>
        </li>`)}</ol>
      </section>

      <section class="kpis" aria-label="Summary">
        <${Kpi} label="Tasks complete" value=${`${k.tasks.complete} / ${k.tasks.total}`} ratio=${pct(k.tasks.complete, k.tasks.total)} />
        <${Kpi} label="Evidence proven" value=${`${k.evidence.proven} / ${k.evidence.criteria}`}
          sub=${k.evidence.unproven ? `${k.evidence.unproven} unproven` : "all proven"} ratio=${pct(k.evidence.proven, k.evidence.criteria)} />
        <${Kpi} label="Dispatches answered" value=${`${k.dispatches.answered} / ${k.dispatches.total}`}
          sub=${`${k.dispatches.open} open · ${k.dispatches.abandoned} abandoned`} />
        <${Kpi} label="Changes pending" value=${k.changes.pending} sub=${`${k.changes.total} recorded`} />
      </section>

      <section class="block" aria-labelledby="att-h">
        <h2 id="att-h">Needs attention <span class="count">${M.attention.length}</span></h2>
        ${M.attention.length === 0
          ? html`<${Empty} title="Nothing is blocked or unproven" body="Every task, criterion, and change in this run is settled." />`
          : html`<ul class="attention">${M.attention.map((a) => html`<li><button type="button" class="att-btn" onClick=${() => openItem(a.ref)}>
              <${Pill} state=${a.severity === "bad" ? "blocked" : a.severity === "warn" ? "needs_context" : "pending"} label=${labelOf(a.kind)} />
              <span>${a.label}</span></button></li>`)}</ul>`}
      </section>

      <section class="block" aria-labelledby="feed-h">
        <h2 id="feed-h">Recent activity</h2>
        <ol class="feed">${recent.map((e) => html`<li class="feed-row">
          <span class="mono muted">${fmtUtc(e.ts)}</span>
          <span class="event-kind">${labelOf(e.kind)}</span>
          ${byId.has(e.entity) ? html`<button type="button" class="link-btn mono" onClick=${() => openItem(e.entity)}>${e.entity}</button>`
            : html`<span class="mono muted">${e.entity}</span>`}
        </li>`)}</ol>
        <p><a class="link" href="#timeline">Open the full timeline</a></p>
      </section>

      <details class="policy"><summary>Run policy</summary>${Object.keys(M.policy).length
        ? html`<dl class="kv">${Object.entries(M.policy).map(([key, value]) => html`<div><dt class="mono">${key}</dt><dd class="mono">${JSON.stringify(value)}</dd></div>`)}</dl>`
        : html`<p class="muted">No policy recorded.</p>`}</details>
    </div>`;
  }

  // ---------------------------------------------------------------- graph

  const tierFor = (k) => (k < 0.5 ? "far" : k < 0.8 ? "mid" : "near");
  const MIN_READABLE = 0.7; // below this the graph opens at this scale and pans, rather than shrinking
  const TITLE_CHARS = 26;

  // Word-wrapped title lines. A line that still overflows the last slot ends in an ellipsis.
  function wrapTitle(text, width, maxLines) {
    const lines = [];
    let line = "";
    for (let word of String(text || "").split(/\s+/).filter(Boolean)) {
      if (word.length > width) word = `${word.slice(0, width - 1)}…`;
      const next = line ? `${line} ${word}` : word;
      if (next.length <= width) line = next;
      else {
        if (line) lines.push(line);
        line = word;
      }
    }
    if (line) lines.push(line);
    if (lines.length > maxLines) {
      lines.length = maxLines;
      lines[maxLines - 1] = `${lines[maxLines - 1].slice(0, width - 1).trimEnd()}…`;
    }
    return lines;
  }
  const EDGE_CLASS = { "": "edge-dep", contains: "edge-contains", cites: "edge-cites" };

  function GraphView({ ctx }) {
    const [mode, setMode] = useState("deps");
    const [focus, setFocus] = useState(false);
    const control = useRef(null);
    const layout = mode === "deps" ? M.dag : M.entity_graph;
    const hasSelection = ctx.selectedId !== "" && layout.nodes.some((n) => n.id === ctx.selectedId);
    useEffect(() => { if (!hasSelection && focus) setFocus(false); }, [hasSelection]);
    const summary = mode === "deps"
      ? `${M.tasks.length} tasks and ${M.dag.edges.length} dependency edges`
      : `${M.entities.length} entities and ${M.entity_edges.length} containment and citation edges`;
    const tools = html`<div class="graph-tools">
      <div class="seg" role="group" aria-label="Graph mode">
        <button type="button" class="seg-btn" aria-pressed=${String(mode === "deps")} onClick=${() => setMode("deps")}>Dependencies</button>
        <button type="button" class="seg-btn" aria-pressed=${String(mode === "lanes")} onClick=${() => setMode("lanes")}>Entities</button>
      </div>
      <button type="button" class="btn icon" aria-label="Zoom in" title="Zoom in" onClick=${() => control.current && control.current.zoomBy(1.25)}><${Icon} name="zoom-in" size=${15} /></button>
      <button type="button" class="btn icon" aria-label="Zoom out" title="Zoom out" onClick=${() => control.current && control.current.zoomBy(0.8)}><${Icon} name="zoom-out" size=${15} /></button>
      <button type="button" class="btn icon" aria-label="Fit to view" title="Fit to view" onClick=${() => control.current && control.current.fit(true)}><${Icon} name="fit" size=${15} /></button>
      <button type="button" class="btn" aria-pressed=${String(focus)} disabled=${!hasSelection} onClick=${() => setFocus(!focus)}><${Icon} name="target" size=${14} /><span>Focus selection</span></button>
    </div>`;
    return html`<div class="stack">
      <${PageHead} title="Graph" sub=${summary} tools=${tools} />
      ${layout.nodes.length === 0
        ? html`<${Empty} title="No graph yet" body=${mode === "deps" ? "No task dependencies were planned." : "No entities were recorded."} />`
        : html`<${GraphStage} key=${mode} layout=${layout} mode=${mode} ctx=${ctx} focus=${focus} control=${control} />`}
      <${Legend} mode=${mode} />
    </div>`;
  }

  function GraphStage({ layout, mode, ctx, focus, control }) {
    const svgRef = useRef(null);
    const worldRef = useRef(null);
    const box = layout.box;
    const selectedId = ctx.selectedId;
    const neighbours = useMemo(() => {
      const node = layout.nodes.find((n) => n.id === selectedId);
      return new Set(node ? node.neighbours : []);
    }, [layout, selectedId]);

    useEffect(() => {
      const svg = d3.select(svgRef.current);
      const world = worldRef.current;
      const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      const zoom = d3.zoom().scaleExtent([0.2, 2.5]).on("zoom", (event) => {
        world.setAttribute("transform", event.transform.toString());
        world.dataset.tier = tierFor(event.transform.k);
      });
      svg.call(zoom).on("dblclick.zoom", null);
      // Fit when the whole graph reads at a usable size. Otherwise open at the
      // readable scale from the top-left, so the reader pans rather than squints.
      const frame = (animate) => {
        const { width, height } = svgRef.current.getBoundingClientRect();
        const pad = 36;
        const fitK = Math.min((width - pad * 2) / layout.width, (height - pad * 2) / layout.height, 1.25);
        const readable = fitK >= MIN_READABLE;
        const k = readable ? fitK : MIN_READABLE;
        const t = readable
          ? d3.zoomIdentity.translate((width - layout.width * k) / 2, (height - layout.height * k) / 2).scale(k)
          : d3.zoomIdentity.translate(pad, pad).scale(k);
        (animate && !reduce ? svg.transition().duration(240) : svg).call(zoom.transform, t);
      };
      control.current = {
        fit: frame,
        zoomBy: (factor) => svg.transition().duration(reduce ? 0 : 160).call(zoom.scaleBy, factor),
      };
      frame(false);
      return () => { svg.on(".zoom", null); control.current = null; };
    }, [layout]);

    const stepFocus = (from, dir) => {
      const cx = (n) => n.x + box.w / 2;
      const cy = (n) => n.y + box.h / 2;
      let best = null;
      let bestScore = Infinity;
      layout.nodes.forEach((n) => {
        if (n.id === from.id) return;
        const dx = cx(n) - cx(from);
        const dy = cy(n) - cy(from);
        const along = { right: dx, left: -dx, down: dy, up: -dy }[dir];
        if (along <= 0) return;
        const across = dir === "left" || dir === "right" ? Math.abs(dy) : Math.abs(dx);
        const score = along + across * 2;
        if (score < bestScore) { best = n; bestScore = score; }
      });
      if (best) {
        const el = svgRef.current.querySelector(`[data-id="${CSS.escape(best.id)}"]`);
        if (el) el.focus();
      }
    };

    const edgeClass = (e) => {
      const hot = selectedId && (e.from === selectedId || e.to === selectedId);
      const dim = focus && selectedId && !hot;
      return ["edge", EDGE_CLASS[e.kind] || "edge-dep", hot ? "is-hot" : "", dim ? "is-dim" : ""].join(" ").trim();
    };

    return html`<div class="stage">
      <svg ref=${svgRef} class="graph" role="group" aria-label=${mode === "deps" ? "Task dependency graph" : "Entity graph"}
        onClick=${(e) => { if (e.target === svgRef.current) ctx.select(""); }}>
        <defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path class="arrow" d="M0 0 10 5 0 10z" /></marker></defs>
        <g ref=${worldRef} class="world" data-tier="near">
          ${mode === "lanes" ? layout.lanes.map((l) => html`<text key=${l.name} class="lane-label" x=${l.x} y=${l.y}>${l.name.toUpperCase()}</text>`) : null}
          ${layout.edges.map((e) => html`<path key=${`${e.from}>${e.to}:${e.kind}`} class=${edgeClass(e)} d=${e.d}
            marker-end=${mode === "deps" ? "url(#arrow)" : undefined} />`)}
          ${layout.nodes.map((n) => html`<${NodeView} key=${n.id} node=${n} box=${box}
            selected=${n.id === selectedId}
            dimmed=${Boolean(focus && selectedId && n.id !== selectedId && !neighbours.has(n.id))}
            onSelect=${ctx.select} onStep=${stepFocus} />`)}
        </g>
      </svg>
      <p class="stage-hint">Drag to pan. Scroll or pinch to zoom. Arrow keys move between nodes; Enter selects.</p>
    </div>`;
  }

  function NodeView({ node, box, selected, dimmed, onSelect, onStep }) {
    const ent = entityById.get(node.id);
    const hit = byId.get(node.id);
    const title = ent ? ent.title : node.id;
    const state = hit && hit.kind === "task" ? hit.item.state
      : hit && hit.kind === "artifact" ? (hit.item.status || "") : "";
    const sub = hit && hit.kind === "task" ? `${hit.item.short} · ${labelOf(hit.item.state)}`
      : ent ? `${labelOf(ent.type)}${ent.sub ? ` · ${ent.sub}` : ""}` : "";
    const [glyph, tone] = stateOf(state);
    const cls = ["node", selected ? "is-selected" : "", dimmed ? "is-dim" : "", tone === "bad" ? "is-bad" : ""].join(" ").trim();
    const arrows = { ArrowRight: "right", ArrowLeft: "left", ArrowDown: "down", ArrowUp: "up" };
    const onKey = (e) => {
      if (arrows[e.key]) { e.preventDefault(); onStep(node, arrows[e.key]); }
      else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onSelect(node.id); }
    };
    const lines = wrapTitle(title, TITLE_CHARS, 2);
    return html`<g class=${cls} data-id=${node.id} transform=${`translate(${node.x} ${node.y})`} tabindex="0" role="button"
        aria-pressed=${String(selected)} aria-label=${`${title}. ${labelOf(state) || labelOf(ent ? ent.type : "")}`}
        onClick=${(e) => { e.stopPropagation(); onSelect(node.id); }} onKeyDown=${onKey}>
      <title>${title}</title>
      <rect class="node-box" width=${box.w} height=${box.h} rx="10" />
      <g class=${`node-glyph tone-${tone}`} transform="translate(18 16)"><${GlyphShapes} kind=${glyph} /></g>
      <text class="node-title">${lines.map((line, i) => html`<tspan key=${i} x="36" y=${22 + i * 17}>${line}</tspan>`)}</text>
      <text class="node-sub" x="36" y=${box.h - 12}>${truncate(sub, 36)}</text>
    </g>`;
  }

  function Legend({ mode }) {
    const shapes = [["complete", "complete"], ["active", "in progress"], ["pending", "pending"],
      ["warn", "needs attention"], ["bad", "blocked or failed"]];
    return html`<ul class="legend" aria-label="Legend">
      ${shapes.map(([kind, label]) => html`<li><svg class="glyph" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><${GlyphShapes} kind=${kind} /></svg>${label}</li>`)}
      ${mode === "lanes"
        ? html`<li><span class="line" aria-hidden="true"></span>contains</li><li><span class="line line-dash" aria-hidden="true"></span>cites</li>`
        : html`<li><span class="line" aria-hidden="true"></span>depends on (the arrow points to the dependent task)</li>`}
    </ul>`;
  }

  // ---------------------------------------------------------------- tables

  function TasksView({ ctx }) {
    const [query, setQuery] = useState("");
    const [state, setState] = useState("all");
    const rows = useMemo(() => filterByText(
      M.tasks.filter((t) => state === "all" || t.state === state), query, (t) => t.id,
      ["id", "title", "goal", "plan"]), [query, state]);
    const options = [{ value: "all", label: "All", count: M.tasks.length }].concat(
      [...new Set(M.tasks.map((t) => t.state))].map((s) => ({
        value: s, label: labelOf(s), count: M.tasks.filter((t) => t.state === s).length })));
    const columns = [
      { key: "short", label: "Task", render: (t) => html`<span class="mono">${t.short}</span>` },
      { key: "title", label: "Title" },
      { key: "state", label: "State", value: (t) => labelOf(t.state), render: (t) => html`<${Pill} state=${t.state} />` },
      { key: "depends", label: "Depends", num: true, value: (t) => t.depends_on.length, render: (t) => t.depends_on.length },
      { key: "dependents", label: "Required by", num: true, value: (t) => t.dependents.length, render: (t) => t.dependents.length },
      { key: "dispatches", label: "Dispatches", num: true, render: (t) => t.dispatches },
      { key: "fix", label: "Fix rounds", num: true, value: (t) => t.fix_rounds, render: (t) => t.fix_rounds },
    ];
    return html`<div class="stack">
      <${PageHead} title="Tasks" sub=${`${M.tasks.length} tasks in ${M.init.id}`} />
      <div class="toolbar">
        <${Chips} label="Filter tasks by state" options=${options} value=${state} onChange=${setState} />
        <${SearchField} label="Search tasks" value=${query} onInput=${setQuery} />
      </div>
      <${DataTable} caption="Tasks" columns=${columns} rows=${rows} rowId=${(t) => t.id}
        selected=${ctx.selectedId} onSelect=${ctx.select} empty="No task matches this filter." />
    </div>`;
  }

  function DispatchesView({ ctx }) {
    const [role, setRole] = useState("all");
    const [outcome, setOutcome] = useState("all");
    const outcomes = ["answered", "open", "abandoned", "spawn_error"];
    const rows = M.dispatches.filter((d) => (role === "all" || d.role === role) && (outcome === "all" || d.outcome === outcome));
    const roleOptions = [{ value: "all", label: "All roles", count: M.dispatches.length }].concat(
      [...new Set(M.dispatches.map((d) => d.role))].sort().map((r) => ({
        value: r, label: r, count: M.dispatches.filter((d) => d.role === r).length })));
    const outcomeOptions = [{ value: "all", label: "Any outcome", count: M.dispatches.length }].concat(
      outcomes.map((o) => ({ value: o, label: labelOf(o), count: M.dispatches.filter((d) => d.outcome === o).length })));
    const columns = [
      { key: "id", label: "Dispatch", render: (d) => html`<span class="mono">${d.id}</span>` },
      { key: "at", label: "Sent (UTC)", render: (d) => html`<span class="mono">${fmtUtc(d.at)}</span>` },
      { key: "role", label: "Role" },
      { key: "entity", label: "Entity", render: (d) => html`<button type="button" class="link-btn mono"
        onClick=${(e) => { e.stopPropagation(); openItem(d.entity); }}>${d.entity}</button>` },
      { key: "outcome", label: "Outcome", value: (d) => labelOf(d.outcome), render: (d) => html`<${Pill} state=${d.outcome} />` },
    ];
    return html`<div class="stack">
      <${PageHead} title="Dispatches" sub=${`${M.dispatches.length} dispatches; ${M.kpis.dispatches.open} still open`} />
      <div class="toolbar">
        <${Chips} label="Filter by role" options=${roleOptions} value=${role} onChange=${setRole} />
        <${Chips} label="Filter by outcome" options=${outcomeOptions} value=${outcome} onChange=${setOutcome} />
      </div>
      <${DataTable} caption="Dispatches" columns=${columns} rows=${rows} rowId=${(d) => d.id}
        selected=${ctx.selectedId} onSelect=${ctx.select} empty="No dispatch matches these filters." />
    </div>`;
  }

  function EvidenceView({ ctx }) {
    const [verdict, setVerdict] = useState("all");
    const counts = countBy(M.evidence, (e) => e.verdict);
    const total = M.evidence.length || 1;
    const rows = M.evidence.filter((e) => verdict === "all" || e.verdict === verdict);
    const options = [{ value: "all", label: "All", count: M.evidence.length }].concat(
      Object.keys(counts).sort().map((v) => ({ value: v, label: labelOf(v), count: counts[v] })));
    const spread = Object.entries(counts).map(([v, n]) => `${n} ${labelOf(v)}`).join(", ") || "none";
    const columns = [
      { key: "id", label: "Criterion", render: (e) => html`<span class="mono">${e.id}</span>` },
      { key: "criterion", label: "Check", render: (e) => e.criterion || "—" },
      { key: "verdict", label: "Verdict", value: (e) => labelOf(e.verdict), render: (e) => html`<${Pill} state=${e.verdict} />` },
      { key: "runs", label: "Runs", num: true, render: (e) => e.runs },
      { key: "commit", label: "Commit", render: (e) => html`<span class="mono">${e.commit || "—"}</span>` },
      { key: "cites", label: "Cites", num: true, value: (e) => e.cites.length, render: (e) => e.cites.length },
    ];
    return html`<div class="stack">
      <${PageHead} title="Evidence" sub=${`${M.evidence.length} criteria; ${M.kpis.evidence.proven} proven`} />
      <div class="stack-bar" role="img" aria-label=${`Verdicts: ${spread}`}>${Object.entries(counts).map(([v, n]) =>
        html`<span class=${`seg-fill tone-${stateOf(v)[1]}`} style=${{ width: `${(n / total) * 100}%` }}></span>`)}</div>
      <div class="toolbar">
        <${Chips} label="Filter by verdict" options=${options} value=${verdict} onChange=${setVerdict} />
      </div>
      <${DataTable} caption="Evidence criteria" columns=${columns} rows=${rows} rowId=${(e) => e.id}
        selected=${ctx.selectedId} onSelect=${ctx.select} empty="No criterion has this verdict." />
    </div>`;
  }

  function DecisionsView({ ctx }) {
    const columns = [
      { key: "id", label: "Change", render: (c) => html`<span class="mono">${c.id}</span>` },
      { key: "title", label: "Title" },
      { key: "state", label: "State", value: (c) => labelOf(c.state), render: (c) => html`<${Pill} state=${c.state || "pending"} label=${labelOf(c.state) || "open"} />` },
      { key: "radius", label: "Touches", render: (c) => `${c.radius.artifacts} artifacts · ${c.radius.tasks} tasks · ${c.radius.plans} plans` },
    ];
    return html`<div class="stack">
      <${PageHead} title="Decisions" sub=${`${M.rulings.length} rulings and ${M.changes.length} change requests`} />
      <section class="block" aria-labelledby="rul-h">
        <h2 id="rul-h">Rulings</h2>
        ${M.rulings.length === 0 ? html`<${Empty} title="No rulings yet" />`
          : html`<ol class="rulings">${M.rulings.map((r) => html`<li class=${`ruling ${ctx.selectedId === r.id ? "is-on" : ""}`}>
              <div class="ruling-head"><span class="mono muted">${r.id}</span>
                <button type="button" class="link-btn" onClick=${() => ctx.select(r.id)}>Inspect</button></div>
              <p class="ruling-decision">${r.decision}</p>
              <dl class="kv"><div><dt>Why</dt><dd>${r.why || "—"}</dd></div><div><dt>If wrong</dt><dd>${r.cost_if_wrong || "—"}</dd></div></dl>
            </li>`)}</ol>`}
      </section>
      <section class="block" aria-labelledby="chg-h">
        <h2 id="chg-h">Change requests</h2>
        <${DataTable} caption="Change requests" columns=${columns} rows=${M.changes} rowId=${(c) => c.id}
          selected=${ctx.selectedId} onSelect=${ctx.select} empty="No change request has been recorded." />
      </section>
    </div>`;
  }

  function ArtifactsView({ ctx }) {
    const [kind, setKind] = useState("all");
    const [query, setQuery] = useState("");
    const rows = useMemo(() => filterByText(
      M.artifacts.filter((a) => kind === "all" || a.kind === kind), query, (a) => a.id,
      ["title", "summary", "kind", "id"]), [kind, query]);
    const options = [{ value: "all", label: "All", count: M.artifacts.length }].concat(
      [...new Set(M.artifacts.map((a) => a.kind))].sort().map((k) => ({
        value: k, label: k, count: M.artifacts.filter((a) => a.kind === k).length })));
    return html`<div class="stack">
      <${PageHead} title="Artifacts" sub=${`${M.artifacts.length} artifacts`} />
      <div class="toolbar">
        <${Chips} label="Filter by kind" options=${options} value=${kind} onChange=${setKind} />
        <${SearchField} label="Search artifacts" value=${query} onInput=${setQuery} />
      </div>
      ${rows.length === 0
        ? html`<${Empty} title="No artifact matches" body="Clear the search or pick another kind." />`
        : html`<ul class="cards">${rows.map((a) => html`<li><button type="button"
            class=${`card-btn ${ctx.selectedId === a.id ? "is-on" : ""}`} aria-pressed=${String(ctx.selectedId === a.id)}
            onClick=${() => ctx.select(a.id)}>
            <span class="card-kind mono">${a.kind}</span>
            <span class="card-title">${a.title}</span>
            ${a.summary ? html`<span class="card-summary">${a.summary}</span>` : null}
            <span class="card-meta"><${Pill} state=${a.status || "pending"} label=${labelOf(a.status) || "no status"} />
              ${a.cites.length ? html`<span class="meta">cites ${a.cites.length}</span>` : null}
              ${a.cited_by.length ? html`<span class="meta">cited by ${a.cited_by.length}</span>` : null}</span>
          </button></li>`)}</ul>`}
    </div>`;
  }

  // ---------------------------------------------------------------- timeline

  function DailyChart({ timeline }) {
    const ref = useRef(null);
    useEffect(() => {
      const days = d3.rollups(timeline, (v) => v.length, (e) => e.day).sort((a, b) => (a[0] < b[0] ? -1 : 1));
      const width = 640;
      const height = 96;
      const margin = { top: 8, right: 8, bottom: 20, left: 8 };
      const x = d3.scaleBand().domain(days.map((d) => d[0])).range([margin.left, width - margin.right]).padding(0.25);
      const y = d3.scaleLinear().domain([0, d3.max(days, (d) => d[1]) || 1]).nice().range([height - margin.bottom, margin.top]);
      const svg = d3.select(ref.current);
      svg.selectAll("*").remove();
      svg.attr("viewBox", `0 0 ${width} ${height}`);
      svg.append("g").attr("class", "bars").selectAll("rect").data(days).join("rect")
        .attr("x", (d) => x(d[0])).attr("y", (d) => y(d[1])).attr("width", x.bandwidth())
        .attr("height", (d) => y(0) - y(d[1])).attr("rx", 2)
        .append("title").text((d) => `${d[0]}: ${d[1]} events`);
      if (days.length) {
        svg.append("text").attr("class", "chart-label").attr("x", margin.left).attr("y", height - 4).text(days[0][0]);
        svg.append("text").attr("class", "chart-label").attr("x", width - margin.right).attr("y", height - 4)
          .attr("text-anchor", "end").text(days[days.length - 1][0]);
      }
    }, [timeline]);
    return html`<figure class="chart"><figcaption>Events per day (UTC)</figcaption>
      <svg ref=${ref} class="chart-svg" role="img" aria-label=${`${timeline.length} journal events across ${new Set(timeline.map((e) => e.day)).size} days`}
        preserveAspectRatio="none"></svg></figure>`;
  }

  function TimelineView({ ctx }) {
    const [kind, setKind] = useState("all");
    const [query, setQuery] = useState("");
    const counts = countBy(M.timeline, (e) => e.kind);
    const rows = useMemo(() => {
      const q = query.trim().toLowerCase();
      return M.timeline.filter((e) => (kind === "all" || e.kind === kind)
        && (!q || [e.kind, e.entity, e.actor, e.dispatch, e.ts].join(" ").toLowerCase().includes(q)));
    }, [kind, query]);
    const days = useMemo(() => groupBy(rows, (e) => e.day), [rows]);
    const options = [{ value: "all", label: "All", count: M.timeline.length }].concat(
      Object.keys(counts).sort().map((k) => ({ value: k, label: labelOf(k), count: counts[k] })));
    return html`<div class="stack">
      <${PageHead} title="Timeline" sub=${`${M.timeline.length} journal events`} />
      <${DailyChart} timeline=${M.timeline} />
      <div class="toolbar">
        <${Chips} label="Filter by event kind" options=${options} value=${kind} onChange=${setKind} />
        <${SearchField} label="Search events" value=${query} onInput=${setQuery} />
      </div>
      ${rows.length === 0
        ? html`<${Empty} title="No event matches" body="Clear the search or pick another kind." />`
        : html`<div class="days">${[...days].map(([day, list]) => html`<section class="day" aria-label=${day}>
            <h2 class="day-head"><span class="mono">${day}</span><span class="count">${list.length} events</span></h2>
            <ol class="events">${list.map((e) => html`<li class="event">
              <span class="mono muted">${fmtUtc(e.ts)}</span>
              <span class="mono muted">#${e.seq}</span>
              <span class="event-kind">${labelOf(e.kind)}</span>
              ${byId.has(e.entity) ? html`<button type="button" class="link-btn mono" onClick=${() => openItem(e.entity)}>${e.entity}</button>`
                : e.entity ? html`<span class="mono muted">${e.entity}</span>` : null}
              ${e.dispatch ? html`<span class="mono muted">${e.dispatch}</span>` : null}
            </li>`)}</ol></section>`)}</div>`}
    </div>`;
  }

  // ---------------------------------------------------------------- inspector

  function RefList({ title, ids, ctx }) {
    if (!ids.length) return html`<div class="ref-block"><h3>${title}</h3><p class="muted">None.</p></div>`;
    return html`<div class="ref-block"><h3>${title} <span class="count">${ids.length}</span></h3><ul class="refs">${ids.map((id) => {
      const hit = byId.get(id);
      const label = hit ? labelFor(hit.kind, hit.item) : id;
      return html`<li><button type="button" class="ref-btn" onClick=${() => ctx.select(id)}>
        <span class="ref-label">${truncate(label, 80)}</span><span class="mono">${id}</span></button></li>`;
    })}</ul></div>`;
  }

  function Tags({ title, items, mono }) {
    return html`<div class="ref-block"><h3>${title} <span class="count">${items.length}</span></h3><ul class="tags">${items.map((x) =>
      html`<li class=${mono ? "mono" : ""}>${x}</li>`)}</ul></div>`;
  }

  function StatementDetail({ item: s, ctx }) {
    const radius = blastRadius(s.id);
    const upstream = walk(s.id, "up");
    const verifyBy = (s.meta || {}).verify_by;
    return html`<div class="inspector-section">
      <dl class="kv">
        <div><dt>Kind</dt><dd>${metaOf(s).label}</dd></div>
        <div><dt>Status</dt><dd><${Pill} tone=${statementTone(s)} label=${labelOf(s.status) || "active"} /></dd></div>
        <div><dt>Document</dt><dd class="mono">${artifactTag(s.artifact)}</dd></div>
        <div><dt>Section</dt><dd class="mono">${s.section || "-"}</dd></div>
      </dl>
      <p class="prose">${s.text}</p>
      <${SourceLine} s=${s} />
      ${s.observable ? html`<p class="prose"><span class="strong">Observable.</span> ${s.observable}</p>` : null}
      ${verifyBy ? html`<p class="prose"><span class="strong">Verify by.</span> ${verifyBy}</p>` : null}
      <div class="inspector-actions">
        <button type="button" class="btn" onClick=${() => { ctx.setBlast(s.id); routeTo("statement-graph", s.id); }}>Simulate blast radius</button>
        <button type="button" class="btn" onClick=${() => routeTo("docs", s.id)}>Show in document</button>
      </div>
      <${StatementRefs} s=${s} ctx=${ctx} />
      <${RefList} title=${`Blast radius (${radius.size - 1})`}
        ids=${[...radius.keys()].filter((id) => id !== s.id)} ctx=${ctx} />
      <${RefList} title=${`Upstream (${upstream.size - 1})`}
        ids=${[...upstream.keys()].filter((id) => id !== s.id)} ctx=${ctx} />
    </div>`;
  }

  function TaskDetail({ item: t, ctx }) {
    return html`<div class="inspector-section">
      <dl class="kv">
        <div><dt>State</dt><dd><${Pill} state=${t.state} /></dd></div>
        <div><dt>Plan</dt><dd class="mono">${t.plan}</dd></div>
        <div><dt>Dispatches</dt><dd class="num">${t.dispatches}</dd></div>
        <div><dt>Fix rounds</dt><dd class="num">${t.fix_rounds}</dd></div>
      </dl>
      ${t.goal ? html`<p class="prose">${t.goal}</p>` : null}
      <${RefList} title="Depends on" ids=${t.depends_on} ctx=${ctx} />
      <${RefList} title="Required by" ids=${t.dependents} ctx=${ctx} />
      ${t.unresolved.length ? html`<p class="warn-line">Unresolved references: <span class="mono">${t.unresolved.join(", ")}</span></p>` : null}
      ${t.provides.length ? html`<${Tags} title="Provides" items=${t.provides} />` : null}
      ${t.consumes.length ? html`<${Tags} title="Consumes" items=${t.consumes} />` : null}
      ${t.files.length ? html`<${Tags} title="Files" items=${t.files} mono=${true} />` : null}
    </div>`;
  }

  function EntityDetail({ item: e, ctx }) {
    const out = M.entity_edges.filter((x) => x.from === e.id);
    const incoming = M.entity_edges.filter((x) => x.to === e.id);
    const ids = (list, kind, field) => list.filter((x) => x.kind === kind).map((x) => x[field]);
    return html`<div class="inspector-section">
      <dl class="kv"><div><dt>Type</dt><dd>${labelOf(e.type)}</dd></div>${e.sub
        ? html`<div><dt>Artifact kind</dt><dd>${e.sub}</dd></div>` : null}</dl>
      <${RefList} title="Contains" ids=${ids(out, "contains", "to")} ctx=${ctx} />
      <${RefList} title="Contained by" ids=${ids(incoming, "contains", "from")} ctx=${ctx} />
      <${RefList} title="Cites" ids=${ids(out, "cites", "to")} ctx=${ctx} />
      <${RefList} title="Cited by" ids=${ids(incoming, "cites", "from")} ctx=${ctx} />
    </div>`;
  }

  function ArtifactDetail({ item: a, ctx }) {
    return html`<div class="inspector-section">
      <dl class="kv">
        <div><dt>Kind</dt><dd class="mono">${a.kind}</dd></div>
        <div><dt>Status</dt><dd><${Pill} state=${a.status || "pending"} label=${labelOf(a.status) || "no status"} /></dd></div>
        <div><dt>Round</dt><dd class="num">${a.round}</dd></div>
      </dl>
      ${a.summary ? html`<p class="prose">${a.summary}</p>` : null}
      <${RefList} title="Cites" ids=${a.cites} ctx=${ctx} />
      <${RefList} title="Cited by" ids=${a.cited_by} ctx=${ctx} />
    </div>`;
  }

  function DispatchDetail({ item: d, ctx }) {
    return html`<div class="inspector-section"><dl class="kv">
      <div><dt>Role</dt><dd>${d.role}</dd></div>
      <div><dt>Entity</dt><dd><button type="button" class="link-btn mono" onClick=${() => ctx.select(d.entity)}>${d.entity}</button></dd></div>
      <div><dt>Sent (UTC)</dt><dd class="mono">${fmtDay(d.at)} ${fmtUtc(d.at)}</dd></div>
      <div><dt>Outcome</dt><dd><${Pill} state=${d.outcome} /></dd></div>
    </dl></div>`;
  }

  function EvidenceDetail({ item: e, ctx }) {
    return html`<div class="inspector-section">
      ${e.criterion ? html`<p class="prose">${e.criterion}</p>` : null}
      <dl class="kv">
        <div><dt>Verdict</dt><dd><${Pill} state=${e.verdict} /></dd></div>
        <div><dt>Runs</dt><dd class="num">${e.runs}</dd></div>
        <div><dt>Commit</dt><dd class="mono">${e.commit || "—"}</dd></div>
      </dl>
      <${RefList} title="Cites" ids=${e.cites} ctx=${ctx} />
    </div>`;
  }

  function ChangeDetail({ item: c }) {
    const r = c.radius;
    return html`<div class="inspector-section">
      <dl class="kv">
        <div><dt>State</dt><dd><${Pill} state=${c.state || "pending"} label=${labelOf(c.state) || "open"} /></dd></div>
        <div><dt>Touches</dt><dd class="num">${r.artifacts} artifacts · ${r.tasks} tasks · ${r.plans} plans</dd></div>
      </dl>
      ${c.reason ? html`<p class="prose"><span class="strong">Reason.</span> ${c.reason}</p>` : null}
      ${c.why ? html`<p class="prose">${c.why}</p>` : null}
    </div>`;
  }

  function RulingDetail({ item: r }) {
    return html`<div class="inspector-section">
      <p class="prose strong">${r.decision}</p>
      <dl class="kv"><div><dt>Why</dt><dd>${r.why || "—"}</dd></div><div><dt>If wrong</dt><dd>${r.cost_if_wrong || "—"}</dd></div></dl>
    </div>`;
  }

  const DETAIL = {
    task: TaskDetail, entity: EntityDetail, artifact: ArtifactDetail, dispatch: DispatchDetail,
    evidence: EvidenceDetail, change: ChangeDetail, ruling: RulingDetail, statement: StatementDetail,
  };

  function QuickFacts() {
    const blocked = M.tasks.filter((t) => t.state === "blocked").length;
    return html`<dl class="kv">
      <div><dt>Blocked tasks</dt><dd class="num">${blocked}</dd></div>
      <div><dt>Unproven criteria</dt><dd class="num">${M.kpis.evidence.unproven}</dd></div>
      <div><dt>Open dispatches</dt><dd class="num">${M.kpis.dispatches.open}</dd></div>
      <div><dt>Pending changes</dt><dd class="num">${M.kpis.changes.pending}</dd></div>
    </dl>`;
  }

  function Splitter({ width, onResize }) {
    const dragging = useRef(false);
    const clamp = (w) => Math.min(640, Math.max(260, w));
    return html`<div class="splitter" role="separator" tabindex="0" aria-orientation="vertical"
      aria-label="Resize inspector" aria-valuemin="260" aria-valuemax="640" aria-valuenow=${width}
      onPointerDown=${(e) => {
        dragging.current = true;
        if (e.currentTarget.setPointerCapture) e.currentTarget.setPointerCapture(e.pointerId);
      }}
      onPointerMove=${(e) => { if (dragging.current) onResize(clamp(window.innerWidth - e.clientX)); }}
      onPointerUp=${() => { dragging.current = false; }}
      onPointerCancel=${() => { dragging.current = false; }}
      onKeyDown=${(e) => {
        if (e.key === "ArrowLeft") { e.preventDefault(); onResize(clamp(width + 24)); }
        else if (e.key === "ArrowRight") { e.preventDefault(); onResize(clamp(width - 24)); }
        else if (e.key === "Home") { e.preventDefault(); onResize(340); }
      }}></div>`;
  }

  function Inspector({ ctx }) {
    const sel = ctx.selection;
    if (!sel) {
      return html`<div class="inspector-body">
        <h2>Nothing selected</h2>
        <p class="muted">Select a node, row, or card to read it here. Press <kbd>/</kbd> to find anything.</p>
        <${QuickFacts} />
      </div>`;
    }
    return html`<div class="inspector-body">
      <div class="inspector-head">
        <div>
          <p class="meta">${KIND_LABEL[sel.kind]}</p>
          <h2 class="inspector-title">${labelFor(sel.kind, sel.item)}</h2>
          <p class="mono muted">${sel.id}</p>
        </div>
        <button type="button" class="btn icon" aria-label="Clear selection" title="Clear selection" onClick=${() => ctx.select("")}><${Icon} name="x" size=${14} /></button>
      </div>
      <${DETAIL[sel.kind]} item=${sel.item} ctx=${ctx} />
    </div>`;
  }

  // ---------------------------------------------------------------- shell

  function buildPalette() {
    const items = [];
    SECTIONS.forEach((s) => items.push({ key: `section:${s.id}`, kind: "Section", label: s.label, sub: "", go: () => routeTo(s.id, "") }));
    M.tasks.forEach((t) => items.push({ key: `task:${t.id}`, kind: "Task", label: t.title, sub: `${t.short} · ${labelOf(t.state)}`, go: () => routeTo("tasks", t.id) }));
    M.artifacts.forEach((a) => items.push({ key: `artifact:${a.id}`, kind: "Artifact", label: a.title, sub: a.kind, go: () => routeTo("artifacts", a.id) }));
    M.evidence.forEach((e) => items.push({ key: `evidence:${e.id}`, kind: "Evidence", label: e.criterion || e.id, sub: `${e.id} · ${labelOf(e.verdict)}`, go: () => routeTo("evidence", e.id) }));
    M.dispatches.forEach((d) => items.push({ key: `dispatch:${d.id}`, kind: "Dispatch", label: `${d.role} → ${d.entity}`, sub: `${d.id} · ${labelOf(d.outcome)}`, go: () => routeTo("dispatches", d.id) }));
    M.changes.forEach((c) => items.push({ key: `change:${c.id}`, kind: "Change", label: c.title, sub: `${c.id} · ${labelOf(c.state)}`, go: () => routeTo("decisions", c.id) }));
    M.rulings.forEach((r) => items.push({ key: `ruling:${r.id}`, kind: "Decision", label: r.decision, sub: r.id, go: () => routeTo("decisions", r.id) }));
    M.statements.forEach((s) => items.push({ key: `statement:${s.id}`, kind: "Statement",
      label: s.text || s.id, sub: `${shortId(s.id)} · ${metaOf(s).label}`,
      go: () => routeTo("statement-graph", s.id) }));
    return items;
  }

  const VIEWS = {
    overview: OverviewView, "statement-graph": StatementGraphView, docs: LivingDocsView,
    matrix: CoverageView, checks: ChecksView, graph: GraphView, tasks: TasksView,
    dispatches: DispatchesView, evidence: EvidenceView, decisions: DecisionsView,
    artifacts: ArtifactsView, timeline: TimelineView,
  };

  function HelpDialog({ open, onClose }) {
    const ref = useRef(null);
    useEffect(() => {
      const dialog = ref.current;
      if (!dialog) return;
      if (open && !dialog.open) dialog.showModal();
      if (!open && dialog.open) dialog.close();
    }, [open]);
    return html`<dialog class="help" ref=${ref} aria-labelledby="help-title" onClose=${onClose}>
      <div class="help-body">
        <h2 id="help-title">Keyboard</h2>
        <dl class="kv keys">
          <div><dt><kbd>/</kbd> or <kbd>Ctrl</kbd> <kbd>K</kbd></dt><dd>Find a statement or section</dd></div>
          <div><dt><kbd>?</kbd></dt><dd>Show this list</dd></div>
          <div><dt><kbd>Esc</kbd></dt><dd>Close an overlay or clear the selection</dd></div>
          <div><dt><kbd>R</kbd> <kbd>T</kbd> <kbd>C</kbd></dt><dd>River, Lineage Tree, Constellation</dd></div>
          <div><dt><kbd>Enter</kbd> <kbd>Space</kbd></dt><dd>Select the focused statement</dd></div>
        </dl>
        <div class="help-foot"><button type="button" class="btn" onClick=${onClose}>Close</button></div>
      </div>
    </dialog>`;
  }

  function App() {
    const route = useRoute();
    const [theme, setTheme] = useTheme();
    const [finding, setFinding] = useState(false);
    const [helping, setHelping] = useState(false);
    const [insp, setInsp] = useState({ open: true, width: 340 });
    const [blastSeed, setBlast] = useState("");
    const section = SECTIONS.some((s) => s.id === route.section) ? route.section : "overview";
    const hit = route.id ? byId.get(route.id) : undefined;
    const selection = hit ? { id: route.id, kind: hit.kind, item: hit.item } : null;
    const ctx = {
      section,
      selection,
      selectedId: selection ? selection.id : "",
      select: (id) => routeTo(section, id),
      openItem,
      blastSeed,
      setBlast,
    };
    const paletteItems = useMemo(buildPalette, []);
    const live = useRef({});
    live.current = { section, selected: Boolean(selection), blast: Boolean(blastSeed), overlay: finding || helping };

    useEffect(() => {
      const onKey = (e) => {
        if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setFinding(true); return; }
        const tag = e.target && e.target.tagName ? e.target.tagName : "";
        if (live.current.overlay || /^(INPUT|TEXTAREA|SELECT)$/.test(tag) || (e.target && e.target.isContentEditable)) return;
        if (e.key === "/") { e.preventDefault(); setFinding(true); }
        else if (e.key === "?") setHelping(true);
        else if (e.key === "Escape") {
          if (live.current.blast) setBlast("");
          else if (live.current.selected) routeTo(live.current.section, "");
        } else if (live.current.section === "statement-graph") {
          const mode = { r: "river", t: "tree", c: "constellation" }[e.key.toLowerCase()];
          if (mode) window.dispatchEvent(new CustomEvent("executor:graph-mode", { detail: mode }));
        }
      };
      document.addEventListener("keydown", onKey);
      return () => document.removeEventListener("keydown", onKey);
    }, []);

    const checkCount = useMemo(() => runChecks().length, []);
    const counts = {
      overview: M.kpis.attention.total,
      "statement-graph": M.statements.length,
      docs: new Set(M.statements.map((s) => s.artifact)).size,
      matrix: M.statements.filter((s) => s.kind === "requirement" || s.kind === "constraint").length,
      checks: checkCount,
      graph: M.tasks.length,
      evidence: M.evidence.length,
      decisions: M.rulings.length + M.changes.length,
      artifacts: M.artifacts.length,
      timeline: M.timeline.length,
    };
    const View = VIEWS[section];

    const wide = section === "graph" || section === "statement-graph";
    return html`<div class=${`app${wide ? " is-wide" : ""}${selection ? " has-selection" : ""}${insp.open ? "" : " inspector-off"}`}
      style=${`--inspector-w:${insp.width}px`}>
      <a class="skip" href="#main">Skip to content</a>
      <header class="topbar">
        <nav class="crumbs" aria-label="Breadcrumb">
          <a class="crumb" href=${M.init.parent_href}>All initiatives</a>
          <span class="crumb-sep" aria-hidden="true">/</span>
          <span class="crumb-current mono">${M.init.id}</span>
        </nav>
        <div class="top-actions">
          <button type="button" class="btn" onClick=${() => setFinding(true)}><${Icon} name="search" size=${14} /><span>Find</span><kbd>/</kbd></button>
          <button type="button" class="btn" aria-pressed=${String(insp.open)}
            title="Show or hide the details inspector" onClick=${() => setInsp((p) => ({ ...p, open: !p.open }))}><${Icon} name="layers" size=${14} /><span>Inspector</span></button>
          <button type="button" class="btn icon" aria-label="Keyboard shortcuts" title="Keyboard shortcuts" onClick=${() => setHelping(true)}><${Icon} name="keyboard" size=${14} /></button>
          <${ThemeSwitch} theme=${theme} onChange=${setTheme} />
        </div>
      </header>

      <nav class="rail" aria-label="Sections">
        <p class="rail-title">${M.init.title || M.init.id}</p>
        <ul class="rail-list">${SECTIONS.map((s) => html`<li key=${s.id}><a class="nav-item" href=${navHref(s.id, ctx.selectedId)}
            aria-current=${section === s.id ? "page" : undefined}><${Icon} name=${s.icon} size=${15} /><span>${s.label}</span>
            <span class="nav-count num">${counts[s.id]}</span></a></li>`)}</ul>
        <div class="rail-foot">
          <div class="rail-phase"><span class="meta">Phase</span><${Pill} state=${M.init.phase_state} label=${labelOf(M.init.phase)} /></div>
        </div>
      </nav>

      <main id="main" class="main" tabindex="-1">
        <${StoreBanner} store=${M.store} />
        <${View} ctx=${ctx} />
      </main>

      <aside class="inspector" aria-label="Details">
        <${Splitter} width=${insp.width} onResize=${(w) => setInsp((p) => ({ ...p, width: w }))} />
        <${Inspector} ctx=${ctx} />
      </aside>
      <${Palette} open=${finding} items=${paletteItems} onClose=${() => setFinding(false)} />
      <${HelpDialog} open=${helping} onClose=${() => setHelping(false)} />
    </div>`;
  }

  applyTheme(storedTheme());
  render(html`<${App} />`, document.getElementById("app"));
})();
