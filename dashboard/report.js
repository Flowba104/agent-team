"use strict";
// 대화 흐름 보고서 (design-ref/REPORT_DESIGN.md 3·4·7·8장). 블록은 GPT가 쓴 것이라 신뢰하지 않는다:
// prepare()가 정해진 필드만 골라 새 객체를 만들고, draw()는 그 객체로만 DOM을 만든다. innerHTML은 쓰지 않는다.

const Report = (() => {
  const node = typeof module !== "undefined";
  const Md = node ? require("./render.js") : Rich;   // render.js의 Rich

  const MSG = /^MSG-\d{4,6}$/;
  const own = (o, k) => o && typeof o === "object" && Object.hasOwn(o, k) ? o[k] : undefined;
  const arr = v => Array.isArray(v) ? v : [];
  const str = (v, n) => (typeof v === "string" ? v : typeof v === "number" ? String(v) : "").slice(0, n);
  const pick = (v, ok, dflt) => ok.includes(v) ? v : dflt;
  // 브리핑(ctx.sources)은 메일 말고도 이슈, 커밋, 파일, 프로젝트를 근거로 쓴다. 팀 보고서는 메일만
  const SOURCE = /^(?:MSG-\d{4,6}|issue:#\d{1,8}|commit:[0-9a-fA-F]{7,40}|file:.{1,300}|project:[\w-]{1,40})$/;
  let refRe = MSG;
  const mailRef = r => typeof r === "string" && r.startsWith("mail:") ? r.slice(5) : r;
  const refsOf = v => [...new Set(arr(v).map(mailRef).filter(r => typeof r === "string" && refRe.test(r)))].slice(0, 20);
  // 근거 칩에 마우스를 올리면 보이는 인용. 대조는 3단계 검증기가 한다
  const quotes = v => Object.fromEntries(arr(v).map(e => ({ ...e, ref: mailRef(e?.ref) }))
    .filter(e => refRe.test(e?.ref) && typeof e.quote === "string").map(e => [e.ref, e.quote.slice(0, 120)]));

  const TYPES = ["text", "summary", "table", "bar_chart", "line_chart", "timeline", "task_list", "alert", "dependency_graph", "diagram"];
  const TONES = ["neutral", "info", "ok", "warn", "bad"];
  const LAYOUTS = ["lr", "tb", "radial", "grid"];
  const SHAPES = ["rect", "round", "pill", "circle", "diamond"];
  const EVENTS = ["delegate", "reply", "fail", "attn", "commit", "issue_open", "issue_close"];
  const STATUS = ["todo", "doing", "blocked", "done"];
  const NODE_KEYS = ["id", "label", "shape", "tone", "group", "refs", "evidence"];
  const EDGE_KEYS = ["from", "to", "label", "style", "tone", "refs", "evidence"];
  const LIMIT = { nodes: 40, edges: 80, groups: 8, top: 20 };

  // 태그는 지운다 (script, style은 안의 글자까지). marked도 태그를 글자로 두지만 GPT 문장에 태그가 남을 이유가 없다
  const untag = s => s.replace(/<(script|style)\b[\s\S]*?(?:<\/\1\s*>|$)/gi, "").replace(/<\/?[a-z][^>]*>/gi, "");

  function dataset(ctx, name, kind) {
    const d = typeof name === "string" ? own(ctx.datasets, name) : undefined;
    if (own(d, "kind") !== kind) throw new Error(`없는 data_ref: ${str(name, 40) || "(없음)"}`);
    return d;
  }

  // {{m:key_metrics.x}} -> "395분". 그 값의 근거 메일은 블록 refs에 붙인다
  const fill = (s, ctx, refs, warn) => s.replace(/\{\{m:([\w.]+)\}\}/g, (_, k) => {
    const [set, key, extra] = k.split(".");
    const d = own(ctx.datasets, set), v = extra === undefined && own(d, "kind") === "metrics" ? own(d.values, key) : undefined;
    if (!v || !Number.isFinite(v.value)) { warn(`없는 수치: ${k}`); return "(값 없음)"; }
    refs.push(...refsOf(v.refs));
    return `${v.value}${str(v.unit, 10)}`;
  });

  function actorFilter(v, ctx, warn) {
    if (v === undefined) return null;
    if (ctx.agents.includes(v)) return v;
    warn(`모르는 actor 필터 무시: ${str(v, 40)}`);
    return null;
  }

  function diagramOf(b, warn, trusted) {
    const layout = pick(b.layout, LAYOUTS, "lr");
    if (b.layout !== undefined && b.layout !== layout) warn(`모르는 layout ${str(b.layout, 20)} 대신 lr`);
    const ignored = new Set();
    const note = (o, keys) => trusted || Object.keys(o).filter(k => !keys.includes(k)).forEach(k => ignored.add(k));
    const groups = arr(b.groups).filter(g => str(g?.id, 40)).slice(0, LIMIT.groups).map(g => ({ id: str(g.id, 40), label: str(g.label, 40) }));
    if (arr(b.groups).length > LIMIT.groups) warn(`그룹 ${arr(b.groups).length}개 중 ${LIMIT.groups}개만 그림`);
    const gids = new Set(groups.map(g => g.id));
    const nodes = [], ids = new Set();
    for (const n of arr(b.nodes)) {
      if (nodes.length === LIMIT.nodes) { warn(`노드 ${arr(b.nodes).length}개 중 ${LIMIT.nodes}개만 그림`); break; }
      const id = str(n?.id, 40);
      if (!id || ids.has(id)) { warn(`id가 없거나 겹치는 노드 버림`); continue; }
      note(n, NODE_KEYS);
      const shape = pick(n.shape, SHAPES, "rect");
      if (n.shape !== undefined && n.shape !== shape) warn(`모르는 shape ${str(n.shape, 20)} 대신 rect`);
      ids.add(id);
      nodes.push({ id, label: str(n.label, 40) || id, shape, tone: pick(n.tone, TONES, "neutral"), group: gids.has(n.group) ? n.group : null,
                   refs: refsOf(n.refs), quotes: quotes(n.evidence), strong: !!n.strong && trusted });
    }
    const edges = [];
    for (const e of arr(b.edges)) {
      if (edges.length === LIMIT.edges) { warn(`연결선 ${arr(b.edges).length}개 중 ${LIMIT.edges}개만 그림`); break; }
      if (!ids.has(e?.from) || !ids.has(e?.to) || e.from === e.to) { warn(`없는 노드로 가는 연결선 버림: ${str(e?.from, 40)} → ${str(e?.to, 40)}`); continue; }
      note(e, EDGE_KEYS);
      edges.push({ from: e.from, to: e.to, label: str(e.label, 20), dashed: e.style === "dashed", tone: pick(e.tone, TONES, "neutral"),
                   refs: refsOf(e.refs), quotes: quotes(e.evidence) });
    }
    if (ignored.size) warn(`무시한 속성: ${[...ignored].slice(0, 8).map(k => str(k, 20)).join(", ")}`);
    if (!nodes.length) throw new Error("노드가 없음");
    return { layout, groups, nodes, edges, trusted };
  }

  // 블록 하나 -> 그리기용 새 객체. 못 그리면 이유를 담아 throw, 고친 것은 warn으로 남긴다
  function prepare(raw, ctx, warnAll = () => {}) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw new Error("블록이 객체가 아님");
    refRe = ctx.sources ? SOURCE : MSG;
    const type = raw.type, id = str(raw.id, 40) || "(id 없음)";
    const warn = msg => warnAll(id, msg);
    if (!TYPES.includes(type)) throw new Error(`모르는 type: ${str(type, 30) || "(없음)"}`);
    const refs = refsOf(raw.refs), q = quotes(raw.evidence);
    const text = (v, n) => fill(untag(str(v, n)), ctx, refs, warn);
    const caption = str(raw.caption, 120);
    const b = { type, id, refs, quotes: q, caption };

    if (type === "text") b.md = text(raw.md, 1500);
    else if (type === "summary") {
      b.lead = text(raw.lead, 300);
      b.points = arr(raw.points).slice(0, 10).map(p => ({ text: text(p?.text, 300), refs: refsOf(p?.refs), quotes: quotes(p?.evidence) })).filter(p => p.text);
    } else if (type === "alert") {
      b.level = pick(raw.level, ["info", "warn", "bad"], "info");
      b.text = text(raw.text, 400);
    } else if (type === "task_list") {
      b.items = arr(raw.items).slice(0, 20).map(t => ({ text: text(t?.text, 200), owner: str(t?.owner, 40), status: pick(t?.status, STATUS, "todo"),
                                                       refs: refsOf(t?.refs), quotes: quotes(t?.evidence) })).filter(t => t.text);
    } else if (type === "table") {
      const d = dataset(ctx, raw.data_ref, "table"), actor = actorFilter(own(raw.filter, "actor"), ctx, warn);
      const keys = arr(raw.columns).filter(k => arr(d.columns).some(c => c.key === k));
      b.columns = arr(d.columns).filter(c => !keys.length || keys.includes(c.key)).map(c => ({ key: str(c.key, 40), label: str(c.label, 40), unit: str(c.unit, 10) }));
      let rows = arr(d.rows).map((r, i) => ({ r, refs: refsOf(arr(d.row_refs)[i]) }));
      if (actor) rows = rows.filter(x => Object.values(x.r).includes(actor));
      let top = LIMIT.top;
      if (raw.top !== undefined) {
        top = Number.isInteger(raw.top) ? Math.min(Math.max(raw.top, 1), LIMIT.top) : LIMIT.top;
        if (top !== raw.top) warn(`top은 1~${LIMIT.top}만 허용, ${top}으로 제한`);
      }
      b.rows = rows.slice(0, top).map(x => ({ cells: b.columns.map(c => str(own(x.r, c.key), 200)), refs: x.refs }));
    } else if (type === "bar_chart" || type === "line_chart") {
      const d = dataset(ctx, raw.data_ref, "series");
      let series = arr(d.series);
      if (Array.isArray(raw.series)) {
        const want = series.filter(s => raw.series.includes(s.name));
        if (want.length) series = want; else warn("모르는 series 이름이라 전체를 그림");
      }
      b.labels = arr(d.labels).map(l => str(l, 40));
      b.series = series.map(s => ({ name: str(s.name, 40), unit: str(s.unit, 10), data: arr(s.data) }));
      const hl = new Set(arr(raw.highlight).filter(l => b.labels.includes(l)));
      // 검증은 메일 본문의 ```chart와 같은 것을 쓴다 (숫자 배열, 개수, 계열 8개 이하)
      b.config = Md.chartConfig(JSON.stringify({ type: type === "bar_chart" ? "bar" : "line", labels: b.labels,
        series: b.series.map(s => ({ name: s.unit ? `${s.name} (${s.unit})` : s.name, data: s.data })) }));
      if (hl.size && type === "bar_chart")
        for (const ds of b.config.data.datasets) ds.backgroundColor = b.labels.map(l => hl.has(l) ? ds.backgroundColor : ds.backgroundColor + "59");
    } else if (type === "timeline") {
      const d = dataset(ctx, raw.data_ref, "events"), f = own(raw, "filter") || {};
      const actor = actorFilter(own(f, "actor"), ctx, warn);
      const kind = own(f, "type") === undefined ? null : pick(f.type, EVENTS, null);
      if (own(f, "type") !== undefined && !kind) warn(`모르는 type 필터 무시: ${str(f.type, 20)}`);
      const since = /^\d{4}-\d\d-\d\dT\d\d:\d\d/.test(own(f, "since")) ? f.since : null;
      const events = arr(d.items).filter(e => (!actor || e.actor === actor || e.target === actor) && (!kind || e.type === kind) && (!since || str(e.ts, 30) >= since));
      if (events.length > 60) b.caption = `${b.caption ? `${b.caption} · ` : ""}전체 ${events.length}건 중 최근 60건`;   // 오래된 것부터 온다
      b.items = events.slice(-60).map(e => ({ ts: str(e.ts, 30), actor: str(e.actor, 40), target: str(e.target, 40), type: pick(e.type, EVENTS, "reply"),
                                  label: str(e.label, 80), refs: refsOf([e.ref]) }));
    } else if (type === "dependency_graph") {
      // 서버 데이터를 그대로 그리고, GPT는 강조할 노드만 고른다
      const d = dataset(ctx, raw.data_ref, "graph"), hl = arr(raw.highlight);
      const refsTo = id => arr(d.edges).filter(e => e.from === id || e.to === id).flatMap(e => arr(e.refs));
      b.diagram = diagramOf({ layout: "lr", nodes: arr(d.nodes).map(n => ({ id: n.id, label: n.label, shape: "round", tone: n.tone, refs: refsTo(n.id), strong: hl.includes(n.id) })),
                              edges: arr(d.edges).map(e => ({ from: e.from, to: e.to, label: e.label, tone: hl.includes(e.from) ? "info" : "neutral", refs: e.refs })) }, warn, true);
    } else b.diagram = diagramOf(raw, warn, false);
    b.refs = [...new Set(refs)];
    return b;
  }

  // ── diagram 배치 (외부 라이브러리 없이) ──

  const wide = c => /[\u1100-\u11ff\u2e80-\u9fff\uac00-\ud7af\uff00-\uffef]/.test(c) ? 1 : c.trim() ? 1 : .35;
  // 비공백 문자는 1em 상한, 공백은 0.35em으로 폭을 잡는다. 세 줄을 넘으면 말줄임
  function wrap(s, max) {
    const out = [""];
    let w = 0;
    for (const word of s.split(/(?<=\s)/)) {
      const ww = [...word.trimEnd()].reduce((a, c) => a + wide(c), 0);
      if (w && w + ww > max) { out.push(""); w = 0; }
      if (ww > max && /[A-Za-z]/.test(word)) {
        out[out.length - 1] += word;
        w += [...word].reduce((a, c) => a + wide(c), 0);
        continue;
      }
      for (const c of word) {
        if (w + wide(c) > max && c.trim()) { out.push(""); w = 0; }
        out[out.length - 1] += c;
        w += wide(c);
      }
    }
    const lines = out.map(l => l.trim()).filter(Boolean);
    if (lines.length <= 3) return lines;
    const last = lines[2];
    return [...lines.slice(0, 2), /[A-Za-z]/.test(last) ? `${last}…` : `${last.slice(0, -1)}…`];
  }

  const FONT = 13, LINE = 17, PAD = 16;
  function size(n, trusted) {
    const baseW = n.shape === "diamond" ? 156 : n.shape === "circle" ? 100 : 124;
    const maxLine = n.shape === "circle" ? 7 : (baseW - 2 * PAD) / FONT;
    const lines = wrap(n.label, maxLine);
    const textW = Math.max(0, ...lines.map(line => [...line].reduce((a, c) => a + wide(c), 0))) * FONT + 2 * PAD;
    const extra = !trusted && !n.refs.length ? 1 : 0;   // "근거 없음" 줄
    let w = Math.max(baseW, textW), h = 22 + (lines.length + extra) * LINE;
    if (n.shape === "diamond") h += 26;
    if (n.shape === "circle") w = h = Math.max(100, w, h + 24);
    return { n, lines, extra, w, h, x: 0, y: 0 };
  }

  const mid = (a, c1, c2, b) => [(a[0] + 3 * c1[0] + 3 * c2[0] + b[0]) / 8, (a[1] + 3 * c1[1] + 3 * c2[1] + b[1]) / 8];
  const cubic = (a, c1, c2, b) => ({ d: `M${a} C${c1} ${c2} ${b}`, at: mid(a, c1, c2, b) });
  // 상자 가운데에서 (tx, ty) 쪽으로 나가는 선이 상자 테두리와 만나는 점
  function rim(s, tx, ty) {
    const cx = s.x + s.w / 2, cy = s.y + s.h / 2, dx = tx - cx, dy = ty - cy;
    const k = Math.min(Math.abs(s.w / 2 / dx) || Infinity, Math.abs(s.h / 2 / dy) || Infinity);
    return [cx + dx * k, cy + dy * k];
  }

  // lr, tb: 순환을 끊고(되돌아가는 선) 위상 정렬로 단계를 나눈 뒤, 이웃 평균 위치로 두 번 정렬한다
  function layered(S, idx, edges, dir, hasGroups) {
    const n = S.length, out = S.map(() => []), color = new Array(n).fill(0), back = new Set();
    edges.forEach(e => out[idx.get(e.from)].push(e));
    const visit = i => {
      color[i] = 1;
      for (const e of out[i]) {
        const j = idx.get(e.to);
        if (color[j] === 1) back.add(e); else if (!color[j]) visit(j);
      }
      color[i] = 2;
    };
    S.forEach((_, i) => color[i] || visit(i));
    const fwd = edges.filter(e => !back.has(e)), rank = new Array(n).fill(0), indeg = new Array(n).fill(0);
    const preds = S.map(() => []), succs = S.map(() => []);
    for (const e of fwd) { const a = idx.get(e.from), b = idx.get(e.to); indeg[b]++; preds[b].push(a); succs[a].push(b); }
    const queue = S.map((_, i) => i).filter(i => !indeg[i]);
    while (queue.length) {
      const i = queue.shift();
      for (const j of succs[i]) { rank[j] = Math.max(rank[j], rank[i] + 1); if (!--indeg[j]) queue.push(j); }
    }
    const layers = [];
    S.forEach((_, i) => (layers[rank[i]] ??= []).push(i));
    const pos = new Map(), index = L => L.forEach((i, k) => pos.set(i, k - (L.length - 1) / 2));
    layers.forEach(index);
    const sweep = (L, nb) => {
      const key = new Map(L.map(i => [i, nb[i].length ? nb[i].reduce((s, j) => s + pos.get(j), 0) / nb[i].length : pos.get(i)]));
      L.sort((a, b) => key.get(a) - key.get(b));
      // 같은 그룹은 붙여 둔다 (그룹 상자가 다른 노드를 덮지 않게)
      const first = new Map(), g = i => S[i].n.group ?? `\0${i}`;
      L.forEach((i, k) => first.has(g(i)) || first.set(g(i), k));
      L.sort((a, b) => first.get(g(a)) - first.get(g(b)));
      index(L);
    };
    for (let r = 1; r < layers.length; r++) sweep(layers[r], preds);
    for (let r = layers.length - 2; r >= 0; r--) sweep(layers[r], succs);

    const lr = dir === "lr", main = lr ? "w" : "h", cross = lr ? "h" : "w";
    const GAP_MAIN = lr ? 68 : 56, GAP = lr ? (hasGroups ? 44 : 28) : 24;
    const step = layers.map(L => Math.max(...L.map(i => S[i][main])));
    const total = L => L.reduce((s, i) => s + S[i][cross], 0) + GAP * (L.length - 1);
    const span = Math.max(...layers.map(total));
    let at = 0;
    layers.forEach((L, r) => {
      let c = (span - total(L)) / 2;
      for (const i of L) {
        const s = S[i], m = at + (step[r] - s[main]) / 2;
        Object.assign(s, lr ? { x: m, y: c } : { x: c, y: m });
        c += s[cross] + GAP;
      }
      at += step[r] + GAP_MAIN;
    });
    return back;
  }

  function place(d, dir = d.layout, avail = Infinity) {
    const S = d.nodes.map(n => size(n, d.trusted)), idx = new Map(d.nodes.map((n, i) => [n.id, i]));
    let back = new Set();
    if (dir === "lr" || dir === "tb") back = layered(S, idx, d.edges, dir, d.groups.length > 0);
    else if (dir === "radial") {
      // 연결이 가장 많은 노드를 가운데, 나머지는 원 위에
      const deg = S.map(s => d.edges.filter(e => e.from === s.n.id || e.to === s.n.id).length);
      const c = deg.indexOf(Math.max(...deg)), rest = S.filter((_, i) => i !== c);
      let R = Math.max(170, rest.length * 190 / (2 * Math.PI));
      const center = S[c], gap = 8;
      Object.assign(center, { x: -center.w / 2, y: -center.h / 2 });
      const placeRest = () => rest.forEach((s, k) => {
        const a = -Math.PI / 2 + 2 * Math.PI * k / rest.length;
        Object.assign(s, { x: R * Math.cos(a) - s.w / 2, y: R * .72 * Math.sin(a) - s.h / 2 });
      });
      const overlapsCenter = s => center.x - gap < s.x + s.w && center.x + center.w + gap > s.x &&
        center.y - gap < s.y + s.h && center.y + center.h + gap > s.y;
      placeRest();
      while (rest.some(overlapsCenter)) { R += 24; placeRest(); }
    } else if (dir === "grid" && d.groups.length) {
      const nodeGap = 14, blockGap = 28, blocks = [], grouped = new Set();
      for (const g of d.groups) {
        const members = S.filter(s => s.n.group === g.id);
        if (!members.length) continue;
        members.forEach(s => grouped.add(s));
        let cols = Math.min(members.length, Math.ceil(Math.sqrt(members.length)));
        const innerLimit = Number.isFinite(avail) ? Math.max(0, avail - 2 * PAD - 28) : Infinity;
        const widthsFor = count => {
          const widths = Array(count).fill(0);
          members.forEach((s, i) => { widths[i % count] = Math.max(widths[i % count], s.w); });
          return widths;
        };
        while (cols > 1) {
          const widths = widthsFor(cols);
          if (widths.reduce((sum, width) => sum + width, 0) + nodeGap * (cols - 1) <= innerLimit) break;
          cols--;
        }
        const colWidths = widthsFor(cols), rowCount = Math.ceil(members.length / cols);
        const rowHeights = Array(rowCount).fill(0);
        members.forEach((s, i) => { const row = Math.floor(i / cols); rowHeights[row] = Math.max(rowHeights[row], s.h); });
        const colOffsets = [], rowOffsets = [];
        for (let i = 0, at = 0; i < cols; i++) { colOffsets.push(at); at += colWidths[i] + nodeGap; }
        for (let i = 0, at = 0; i < rowCount; i++) { rowOffsets.push(at); at += rowHeights[i] + nodeGap; }
        const contentW = colWidths.reduce((sum, width) => sum + width, 0) + nodeGap * (cols - 1);
        const contentH = rowHeights.reduce((sum, height) => sum + height, 0) + nodeGap * (rowCount - 1);
        blocks.push({ w: contentW + 28, h: contentH + 54, put(x, y) {
          members.forEach((s, i) => {
            const col = i % cols, row = Math.floor(i / cols);
            s.x = x + 14 + colOffsets[col] + (colWidths[col] - s.w) / 2;
            s.y = y + 40 + rowOffsets[row] + (rowHeights[row] - s.h) / 2;
          });
        } });
      }
      for (const s of S) if (!grouped.has(s)) blocks.push({ w: s.w, h: s.h, put(x, y) { s.x = x; s.y = y; } });

      const maxW = Math.max(...blocks.map(b => b.w));
      const targetCols = Math.ceil(Math.sqrt(blocks.length));
      const limit = Number.isFinite(avail) ? Math.max(maxW, avail - 2 * PAD) : maxW * targetCols + blockGap * (targetCols - 1);
      const rows = [[]];
      let rowW = 0;
      for (const b of blocks) {
        if (rows.at(-1).length && rowW + blockGap + b.w > limit) { rows.push([]); rowW = 0; }
        if (rows.at(-1).length) rowW += blockGap;
        rows.at(-1).push(b);
        rowW += b.w;
      }
      let y = PAD;
      for (const row of rows) {
        const rowH = Math.max(...row.map(b => b.h));
        let x = PAD;
        for (const b of row) { b.put(x, y); x += b.w + blockGap; }
        y += rowH + blockGap;
      }
    } else {
      const cw = Math.max(...S.map(s => s.w)) + 28, cols = Math.max(1, Math.min(Math.ceil(Math.sqrt(S.length)), Math.floor((avail - 2 * PAD) / cw))), ch = Math.max(...S.map(s => s.h)) + 48;
      S.forEach((s, i) => Object.assign(s, { x: (i % cols) * cw + (cw - s.w) / 2, y: Math.floor(i / cols) * ch + (ch - s.h) / 2 }));
    }
    const groups = d.groups.map(g => {
      const m = S.filter(s => s.n.group === g.id);
      if (!m.length) return null;
      const x = Math.min(...m.map(s => s.x)) - 14, y = Math.min(...m.map(s => s.y)) - 26;
      return { label: g.label, x, y, w: Math.max(...m.map(s => s.x + s.w)) + 14 - x, h: Math.max(...m.map(s => s.y + s.h)) + 14 - y };
    }).filter(Boolean);
    // 왼쪽 위를 PAD로 맞춘다
    const boxes = [...S, ...groups], dx = PAD - Math.min(...boxes.map(b => b.x)), dy = PAD - Math.min(...boxes.map(b => b.y));
    boxes.forEach(b => { b.x += dx; b.y += dy; });
    let W = Math.max(...boxes.map(b => b.x + b.w)) + PAD, H = Math.max(...boxes.map(b => b.y + b.h)) + PAD;

    let bent = 0;
    const bottom = Math.max(...S.map(b => b.y + b.h)), right = Math.max(...S.map(b => b.x + b.w));
    const edges = d.edges.map(e => {
      const s = S[idx.get(e.from)], t = S[idx.get(e.to)], lr = dir === "lr";
      let p;
      if (back.has(e)) {
        // 되돌아가는 선은 나가는 쪽에서 나와 모든 노드 바깥(lr은 아래, tb는 오른쪽)을 돌아 들어오는 쪽으로 간다
        const off = 40 + 16 * bent++;
        if (lr) {
          const a = [s.x + s.w, s.y + s.h / 2], b = [t.x, t.y + t.h / 2], low = bottom + off;
          p = cubic(a, [a[0] + 40, low], [b[0] - 40, low], b);
          H = Math.max(H, low + PAD);
          W = Math.max(W, a[0] + 40 + PAD);
        } else {
          const a = [s.x + s.w / 2, s.y + s.h], b = [t.x + t.w / 2, t.y], far = right + off;
          p = cubic(a, [far, a[1] + 40], [far, b[1] - 40], b);
          W = Math.max(W, far + PAD);
          H = Math.max(H, a[1] + 40 + PAD);
        }
      } else if (dir === "lr" || dir === "tb") {
        const a = lr ? [s.x + s.w, s.y + s.h / 2] : [s.x + s.w / 2, s.y + s.h], b = lr ? [t.x, t.y + t.h / 2] : [t.x + t.w / 2, t.y];
        const k = lr ? (b[0] - a[0]) / 2 : (b[1] - a[1]) / 2;
        p = cubic(a, lr ? [a[0] + k, a[1]] : [a[0], a[1] + k], lr ? [b[0] - k, b[1]] : [b[0], b[1] - k], b);
      } else {
        const a = rim(s, t.x + t.w / 2, t.y + t.h / 2), b = rim(t, s.x + s.w / 2, s.y + s.h / 2);
        p = { d: `M${a} L${b}`, at: [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2] };
      }
      return { e, d: p.d.replace(/(\d\.\d)\d+/g, "$1"), lx: p.at[0], ly: p.at[1], back: back.has(e) };
    });
    return { w: Math.ceil(W), h: Math.ceil(H), nodes: S, edges, groups, dir };
  }

  const FAKE_BANNER = "가짜 데이터 · 화면 확인용 샘플이며 실제 프로젝트 기록이 아닙니다";

  if (node) return { prepare, place, wrap, LIMIT, FAKE_BANNER };

  // ── 브라우저: DOM 그리기 ──

  const h = (tag, cls, text) => {
    const x = document.createElement(tag);
    if (cls) x.className = cls;
    if (text !== undefined) x.textContent = text;
    return x;
  };
  // 한 줄 글에 쓴 `코드`만 코드로 보인다. 나머지는 글자 그대로
  const inline = (el, text) => {
    text.split(/`([^`]+)`/).forEach((part, i) => part && el.append(i % 2 ? h("code", null, part) : part));
    return el;
  };
  const NS = "http://www.w3.org/2000/svg";
  const s = (tag, attrs, parent) => {
    const x = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) x.setAttribute(k, v);
    parent?.append(x);
    return x;
  };

  // 근거의 화면 이름. 브리핑 복사본(briefing.py ref_text)과 같다
  const refName = r => r.replace(/^commit:(.{7}).*/, "커밋 $1").replace(/^issue:/, "이슈 ").replace(/^file:/, "");

  // 근거 칩. 누르면 app.js가 오른쪽 패널에 그 메일을 연다
  function chips(refs, q = {}) {
    const box = h("span", "chips");
    for (const r of refs) {
      const c = h("button", "chip", refName(r));
      c.type = "button";
      c.dataset.act = "mail";
      c.dataset.id = r;
      c.title = q[r] ? `“${q[r]}”` : `${refName(r)} 열기`;
      box.append(" ", c);
    }
    return box;
  }
  const withChips = (el, refs, q) => { if (refs.length) el.append(chips(refs, q)); return el; };
  const figure = (cls, b) => {
    const f = h("figure", `rb ${cls}`);
    f.caption = () => b.caption && f.append(h("figcaption", null, b.caption));
    return f;
  };

  const charts = [];
  async function drawChart(box, b) {
    await Md.load("chart.umd.min.js");
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
    if (!box.isConnected) return;
    const canvas = document.createElement("canvas");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", `${b.caption || "차트"}. ` + b.series.map(x => `${x.name}: ${b.labels.map((l, i) => `${l} ${x.data[i] ?? "없음"}${x.unit}`).join(", ")}`).join(". "));
    box.append(canvas);
    charts.push(new Chart(canvas, b.config));
  }

  const TL = { delegate: "위임", reply: "답장", fail: "실패", attn: "확인 필요", commit: "커밋", issue_open: "이슈 열림", issue_close: "이슈 닫힘" };
  const TASK = { todo: "할 일", doing: "진행 중", blocked: "막힘", done: "완료" };
  const hm = ts => /T(\d\d:\d\d)/.exec(ts)?.[1] || ts;

  const DRAW = {
    text(b) {
      const el = h("div", "rb rb-text");
      el.textContent = b.md;
      Md.render(el, b.md);
      if (b.refs.length) {
        const last = el.lastElementChild?.tagName === "P" ? el.lastElementChild : el.appendChild(h("p"));
        last.append(chips(b.refs, b.quotes));
      }
      return el;
    },
    summary(b) {
      const el = h("div", "rb rb-summary");
      el.append(inline(h("p", "lead"), b.lead));
      const ul = h("ul");
      for (const p of b.points) ul.append(withChips(inline(h("li"), p.text), p.refs, p.quotes));
      if (b.points.length) el.append(ul);
      return el;
    },
    alert(b) {
      const el = withChips(inline(h("div", `rb rb-alert l-${b.level}`), b.text), b.refs, b.quotes);
      el.setAttribute("role", "note");
      return el;
    },
    task_list(b) {
      const ul = h("ul", "rb rb-tasks");
      for (const t of b.items) {
        const li = h("li", `s-${t.status}`), box = h("span", "box");
        box.setAttribute("role", "img");
        box.setAttribute("aria-label", TASK[t.status]);
        const body = inline(h("span"), t.text);
        if (t.owner) body.append(" ", h("small", null, t.owner));
        if (t.status === "blocked") body.append(" ", h("small", "tag", "막힘"));
        li.append(box, withChips(body, t.refs, t.quotes));
        ul.append(li);
      }
      return ul;
    },
    table(b) {
      const f = figure("rb-table", b), wrapEl = h("div", "scroll"), table = h("table"), head = h("tr");
      const refsCol = b.rows.some(r => r.refs.length);
      for (const c of b.columns) head.append(h("th", null, c.label));
      if (refsCol) head.append(h("th", null, "근거"));
      table.append(h("thead"), h("tbody"));
      table.tHead.append(head);
      for (const r of b.rows) {
        const tr = h("tr");
        r.cells.forEach((v, i) => tr.append(h("td", b.columns[i].unit ? "num" : null, v && b.columns[i].unit ? `${v}${b.columns[i].unit}` : v)));
        if (refsCol) tr.append(withChips(h("td"), r.refs));
        table.tBodies[0].append(tr);
      }
      if (!b.rows.length) table.tBodies[0].append(h("tr", null)), table.tBodies[0].lastChild.append(Object.assign(h("td", "muted", "해당하는 행이 없습니다"), { colSpan: b.columns.length + refsCol }));
      wrapEl.append(table);
      f.append(wrapEl);
      f.caption();
      return f;
    },
    bar_chart(b) {
      const f = figure("rb-chart", b), box = h("div", "chart");
      f.append(box);
      f.caption();
      f.draw = () => drawChart(box, b).catch(e => { box.className = "figure-error"; box.textContent = `차트를 그리지 못했습니다: ${e.message}`; });
      return f;
    },
    timeline(b) {
      const f = figure("rb-timeline", b), ol = h("ol");
      const days = new Set(b.items.map(e => e.ts.slice(0, 10)));
      for (const e of b.items) {
        const li = h("li", `ty-${e.type}`), when = h("time", null, days.size > 1 ? e.ts.replace("T", " ").slice(5, 16) : hm(e.ts));
        when.dateTime = e.ts;
        const who = h("b", null, e.target ? `${e.actor} → ${e.target}` : e.actor);
        const body = h("span", "what");
        body.append(who, " ", h("small", "kind", TL[e.type]), " ", document.createTextNode(e.label));
        li.append(when, withChips(body, e.refs));
        ol.append(li);
      }
      if (!b.items.length) ol.append(h("li", "muted", "해당하는 이벤트가 없습니다"));
      f.append(ol);
      f.caption();
      return f;
    },
    diagram(b) {
      const f = figure("rb-diagram", b), box = h("div", "dg");
      f.append(box);
      f.caption();
      f.draw = () => {
        try {
          box.replaceChildren(svgOf(b.diagram, box.clientWidth || 720));
        } catch (e) {
          // 그리지 못하면 노드와 연결선을 목록으로
          console.warn("diagram 그리기 실패", e);
          const ul = h("ul", "dg-list");
          for (const n of b.diagram.nodes) ul.append(withChips(h("li", null, n.label), n.refs, n.quotes));
          const label = id => b.diagram.nodes.find(n => n.id === id).label;
          for (const x of b.diagram.edges) ul.append(withChips(h("li", null, `${label(x.from)} → ${label(x.to)}${x.label ? ` (${x.label})` : ""}`), x.refs, x.quotes));
          box.replaceChildren(ul);
        }
      };
      diagrams.add(f);
      return f;
    },
  };
  DRAW.line_chart = DRAW.bar_chart;
  DRAW.dependency_graph = DRAW.diagram;

  // 폭이 바뀌면 다시 그린다 (lr이 너무 줄어들면 tb로)
  const diagrams = new Set();
  let resizing = 0;
  addEventListener("resize", () => {
    cancelAnimationFrame(resizing);
    resizing = requestAnimationFrame(() => diagrams.forEach(f => f.isConnected ? f.draw() : diagrams.delete(f)));
  });

  let uid = 0;
  // lr이 본문 폭에 넣으면 80%보다 작아질 때는 tb가 더 좁으면 tb로 그린다
  // 연결이 거의 없어 한 줄로 길게 늘어지면 grid로 둔다
  function fit(d, avail) {
    let L = place(d, d.layout, avail);
    if (d.layout === "lr" && L.w * .8 > avail) {
      const T = place(d, "tb");
      if (T.w < L.w) L = T;
    }
    return d.nodes.length > 6 && (L.h > 3 * L.w || L.w > 3 * Math.max(L.h, avail)) ? place(d, "grid", avail) : L;
  }

  function svgOf(d, avail) {
    const L = fit(d, avail), id = `dg${++uid}`;
    const svg = s("svg", { viewBox: `0 0 ${L.w} ${L.h}`, class: `dg-svg dir-${L.dir}`, role: "img", "aria-label": `구조도: 노드 ${d.nodes.length}개, 연결선 ${d.edges.length}개` });
    svg.style.maxWidth = `${L.w}px`;
    const defs = s("defs", null, svg);
    for (const t of TONES) {
      const m = s("marker", { id: `${id}-${t}`, viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse", class: `t-${t}` }, defs);
      s("path", { d: "M0 0L10 5L0 10z" }, m);
    }
    const link = (g, refs, label) => {
      s("title", null, g).textContent = refs.length ? `${label} · ${refs.map(refName).join(", ")}` : label;
      if (!refs.length) return;
      g.dataset.act = "mail";
      g.dataset.id = refs[0];
      g.setAttribute("tabindex", "0");
      g.setAttribute("role", "button");
      g.setAttribute("aria-label", `${label}, 근거 ${refName(refs[0])} 열기`);
      g.classList.add("hit");
    };
    for (const g of L.groups) {
      const el = s("g", { class: "grp" }, svg);
      s("rect", { x: g.x, y: g.y, width: g.w, height: g.h, rx: 12 }, el);
      s("text", { x: g.x + 12, y: g.y + 17 }, el).textContent = g.label;
    }
    const labels = [];
    for (const e of L.edges) {
      const g = s("g", { class: `edge t-${e.e.tone}${e.e.dashed ? " dashed" : ""}${e.back ? " back" : ""}` }, svg);
      s("path", { d: e.d, "marker-end": `url(#${id}-${e.e.tone})` }, g);
      const from = d.nodes.find(n => n.id === e.e.from).label, to = d.nodes.find(n => n.id === e.e.to).label;
      link(g, e.e.refs, `${from} → ${to}${e.e.label ? `: ${e.e.label}` : ""}`);
      if (e.e.label) labels.push([e, g]);
    }
    for (const n of L.nodes) {
      const x = n.n, unsupported = !d.trusted && !x.refs.length;
      const g = s("g", { class: `node t-${x.tone} sh-${x.shape}${unsupported ? " no-ref" : ""}${x.strong ? " strong" : ""}` }, svg);
      const cx = n.x + n.w / 2, cy = n.y + n.h / 2;
      if (x.shape === "diamond") s("polygon", { points: `${cx},${n.y} ${n.x + n.w},${cy} ${cx},${n.y + n.h} ${n.x},${cy}` }, g);
      else if (x.shape === "circle") s("circle", { cx, cy, r: n.w / 2 }, g);
      else s("rect", { x: n.x, y: n.y, width: n.w, height: n.h, rx: { rect: 6, round: 14, pill: n.h / 2 }[x.shape] }, g);
      const rows = n.lines.length + n.extra, top = cy - (rows - 1) * LINE / 2;
      const t = s("text", { x: cx, y: top, "text-anchor": "middle", "dominant-baseline": "central" }, g);
      n.lines.forEach((line, i) => { s("tspan", { x: cx, y: top + i * LINE }, t).textContent = line; });
      if (n.extra) s("tspan", { x: cx, y: top + n.lines.length * LINE, class: "sub" }, t).textContent = "근거 없음";
      link(g, x.refs, unsupported ? `${x.label} (근거 없음)` : x.label);
    }
    // 연결선 글자는 노드 위에 그려야 가려지지 않는다
    for (const [e] of labels) {
      const w = [...e.e.label].reduce((a, c) => a + wide(c), 0) * 12 + 12;
      const lg = s("g", { class: "elabel" }, svg);
      s("rect", { x: e.lx - w / 2, y: e.ly - 10, width: w, height: 20, rx: 6 }, lg);
      s("text", { x: e.lx, y: e.ly, "text-anchor": "middle", "dominant-baseline": "central", class: `t-${e.e.tone}` }, lg).textContent = e.e.label;
    }
    return svg;
  }

  // ── 스트리밍 (8장). 샘플 검수 모드만 ──

  const SAMPLES = { progress: "진행 상황", bottleneck: "병목 분석", invalid: "걸러야 하는 블록",
    healthy: "정상 진행", stalled: "병목·지연", parallel: "병렬 작업" };
  let es = null, request = null, generation = 0, ctx = { datasets: {}, mails: {}, agents: [] }, current = null, root = null, rootTeam = null;

  function stop() {
    generation++;
    es?.close();
    es = null;
    request?.abort();
    request = null;
    charts.splice(0).forEach(c => c.destroy());
    diagrams.clear();
  }

  function reset() {
    stop();
    root?.replaceChildren();
    root = null;
    rootTeam = null;
    current = null;
    ctx = { datasets: {}, mails: {}, agents: [] };
  }

  function mount(el, team) {
    if (root === el && rootTeam === team) return;
    if (root) reset();
    root = el;
    rootTeam = team;
    const pick = h("div", "rb-pick");
    pick.setAttribute("role", "group");
    pick.setAttribute("aria-label", "실제 팀 보고서와 샘플 보고서");
    const live = h("button", null, "실제 팀 보고서");
    live.dataset.act = "actual-report";
    live.setAttribute("aria-pressed", "false");
    pick.append(live, h("small", null, "샘플"));
    for (const [k, n] of Object.entries(SAMPLES)) {
      const b = h("button", null, n);
      b.dataset.act = "sample";
      b.dataset.id = k;
      pick.append(b);
    }
    el.replaceChildren(pick, h("article", "report"));
    start("progress");
  }

  function start(name) {
    if (!Object.hasOwn(SAMPLES, name)) return;
    stop();
    current = name;
    for (const b of root.querySelectorAll(".rb-pick button")) b.setAttribute("aria-pressed", String(b.dataset.id === name));
    const art = root.querySelector(".report"), title = h("h1"), status = h("p", "rb-status"), foot = h("div", "rb-foot");
    status.setAttribute("role", "status");
    status.textContent = "연결 중…";
    art.replaceChildren(h("p", "rb-fake", FAKE_BANNER), title, status, foot);   // startLive는 배너 없이 다시 그린다
    const slots = [], types = [], warnings = [], dropped = [];
    const warn = (id, msg) => warnings.push(`${id}: ${msg}`);
    const slot = i => {
      while (slots.length <= i) { const p = h("div", "rb-wait"); p.setAttribute("aria-hidden", "true"); status.before(p); slots.push(p); }
      return slots[i];
    };
    const on = (ev, f) => es.addEventListener(ev, e => { try { f(e.data ? JSON.parse(e.data) : null); } catch (err) { console.warn(ev, err); } });
    const mine = es = new EventSource(`/api/report/stream?sample=${encodeURIComponent(name)}&delay=400`);
    on("sample", v => {
      ctx = { datasets: own(v, "datasets") || {}, mails: own(v, "mails") || {}, agents: arr(own(v, "agents")) };
      title.textContent = str(own(v, "title"), 120);
      if (own(v, "question")) title.after(h("p", "rb-q", `질문: ${str(v.question, 300)}`));
    });
    on("status", v => { status.textContent = `${str(own(v, "detail"), 120) || "작성 중"}… (블록 ${types.length + dropped.length}개 받음)`; });
    on("block", v => {
      const i = v.index, el = slot(Number.isInteger(i) && i >= 0 && i < 100 ? i : slots.length);
      let b, out;
      try {
        b = prepare(v.block, ctx, warn);
        out = DRAW[b.type](b);
      } catch (e) {
        dropped.push(`${str(v.block?.id, 40) || `#${i}`}: ${b ? "그리기 실패: " : ""}${e.message}`);
        el.remove();
        return;
      }
      out.dataset.block = b.id;
      el.replaceWith(out);
      slots[i] = out;
      types[i] = b.type;
      out.draw?.();
      status.textContent = `샘플 블록 받는 중… (${types.filter(Boolean).length + dropped.length}개 받음)`;
    });
    on("warning", v => warn(str(own(v, "block_id"), 40), str(own(v, "reason"), 120)));
    const finish = (msg) => {
      mine.close();
      slots.filter(x => x.classList.contains("rb-wait")).forEach(x => x.remove());
      const seq = types.filter(Boolean);
      seq.forEach((t, i) => i >= 2 && t === seq[i - 1] && t === seq[i - 2] && warn("(배치)", `${t}가 세 번 연속`));
      status.textContent = msg || `블록 ${seq.length}개 표시 · 버린 블록 ${dropped.length}개 · 렌더러 경고 ${warnings.length}건 · 근거 대조는 아직 하지 않음 (샘플)`;
      status.classList.toggle("bad", !!msg);
      if (dropped.length + warnings.length) {
        const d = h("details"), ul = h("ul");
        d.append(h("summary", null, "버린 블록과 경고 보기"), ul);
        for (const x of dropped) ul.append(h("li", "bad", `버림 ${x}`));
        for (const x of warnings) ul.append(h("li", null, x));
        foot.replaceChildren(d);
      }
    };
    on("done", () => finish());
    mine.addEventListener("error", e => {
      if (mine !== es || mine.readyState === EventSource.CLOSED && !e.data) return;
      let msg = "서버 연결이 끊겼습니다";
      try { if (e.data) msg = `오류: ${str(JSON.parse(e.data).message, 200)}`; } catch { /* 연결 오류 */ }
      finish(msg);
    });
  }

  function startLive(team) {
    if (!root || !team) return;
    stop();
    const mine = generation, controller = request = new AbortController();
    current = "live";
    for (const b of root.querySelectorAll(".rb-pick button")) b.setAttribute("aria-pressed", String(b.dataset.act === "actual-report"));
    const art = root.querySelector(".report"), title = h("h1"), status = h("p", "rb-status"), foot = h("div", "rb-foot");
    status.setAttribute("role", "status");
    status.textContent = "현재 팀 메일과 저장소 데이터 계산 중…";
    art.replaceChildren(title, status, foot);
    title.textContent = `실제 팀 보고서 · ${team}`;
    fetch(`/api/analysis?team=${encodeURIComponent(team)}`, { cache: "no-store", signal: controller.signal })
      .then(async response => {
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || "분석을 불러오지 못했습니다");
        return data;
      }).then(data => {
        if (mine !== generation || current !== "live" || team !== rootTeam) return;
        ctx = { datasets: own(data, "datasets") || {}, mails: {}, agents: arr(data.agents) };
        const availability = data.availability || {};
        if (!availability.mail?.count) {
          status.textContent = "이 팀 메일함이 비어 있습니다.";
          return;
        }
        const allowed = new Set(["bar_chart", "line_chart", "table", "timeline", "dependency_graph", "diagram"]);
        const rendered = [], failures = [];
        for (const raw of arr(data.blocks)) {
          if (!allowed.has(raw?.type)) { failures.push(`${str(raw?.id, 40) || "(id 없음)"}: 계산 시각화가 아닌 블록`); continue; }
          try {
            const block = prepare(raw, ctx);
            const figure = DRAW[block.type](block);
            figure.dataset.block = block.id;
            status.before(figure);
            figure.draw?.();
            rendered.push(block.type);
          } catch (error) {
            failures.push(`${str(raw?.id, 40) || "(id 없음)"}: ${str(error.message, 120)}`);
          }
        }
        const missing = [availability.commits?.state === "unavailable" ? "저장소 기록 조회 불가" : "",
          availability.issues?.state === "unavailable" ? "GitHub 이슈 조회 불가" : ""].filter(Boolean);
        status.textContent = rendered.length
          ? `계산 블록 ${rendered.length}개 표시${missing.length ? ` · ${missing.join(" · ")}` : ""}`
          : "표시할 계산 데이터가 없습니다.";
        if (failures.length || Object.keys(data.rejected || {}).length || Object.keys(data.warnings || {}).length) {
          const details = h("details"), list = h("ul");
          details.append(h("summary", null, "검증 요약"), list);
          for (const [id, reasons] of Object.entries(data.rejected || {})) for (const reason of reasons) list.append(h("li", "bad", `버림 ${id}: ${reason}`));
          for (const [id, reasons] of Object.entries(data.warnings || {})) for (const reason of reasons) list.append(h("li", null, `${id}: ${reason}`));
          failures.forEach(reason => list.append(h("li", "bad", reason)));
          foot.replaceChildren(details);
        }
      }).catch(error => {
        if (error.name === "AbortError" || mine !== generation || team !== rootTeam) return;
        status.textContent = `실제 팀 분석을 불러오지 못했습니다: ${str(error.message, 160)}`;
        status.classList.add("bad");
      });
  }

  /** 블록 하나를 그린다. 붙인 뒤 el.draw?.()를 불러야 차트와 구조도가 나온다 */
  function block(raw, context, warn) {
    const b = prepare(raw, context, warn), el = DRAW[b.type](b);
    el.dataset.block = b.id;
    return { el, block: b };
  }

  return { prepare, block, place, mount, start, startLive, reset, current: () => current, mail: id => own(ctx.mails, id) };
})();

if (typeof module !== "undefined") module.exports = Report;
