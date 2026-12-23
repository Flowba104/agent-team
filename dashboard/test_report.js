// node dashboard/test_report.js  (DOM이 필요 없는 prepare, place만 확인한다)
const assert = require("assert");
const fs = require("fs");
const { prepare, place, FAKE_BANNER } = require("./report.js");
const dir = `${__dirname}/design-ref/report-samples`;
const load = f => JSON.parse(fs.readFileSync(`${dir}/${f}`, "utf8"));
const datasets = load("datasets.json");
const ctx = { datasets, agents: datasets.msg_counts_by_agent.labels };

const typedRef = prepare({ type: "text", id: "typed-ref", md: "근거 문장", refs: ["mail:MSG-0034"],
  evidence: [{ ref: "mail:MSG-0034", quote: "결정 전까지 단어장 저장은 멈춘다" }] }, ctx);
assert.deepStrictEqual(typedRef.refs, ["MSG-0034"]);
assert.strictEqual(typedRef.quotes["MSG-0034"], "결정 전까지 단어장 저장은 멈춘다");

// 브리핑(sources)만 이슈·커밋·파일·프로젝트 근거를 받는다. 팀 보고서는 전처럼 메일만
const sources = ["issue:#12", "commit:0123456789abcdef", "file:dashboard/server.py", "project:abc123"];
const sourced = { type: "summary", id: "s", lead: "첫 줄", refs: [...sources, "javascript:alert(1)", "MSG-0001"],
  points: [{ text: "요점", refs: ["file:a b.md"], evidence: [{ ref: "file:a b.md", quote: "원문 그대로" }] }] };
const briefed = prepare(sourced, { datasets: {}, agents: [], sources: true });
assert.deepStrictEqual(briefed.refs, [...sources, "MSG-0001"]);
assert.deepStrictEqual([briefed.points[0].refs, briefed.points[0].quotes], [["file:a b.md"], { "file:a b.md": "원문 그대로" }]);
assert.deepStrictEqual(prepare(sourced, ctx).refs, ["MSG-0001"]);

// 모든 블록을 돌려서 {id: 결과 | 버린 이유}, 경고는 id별로
function run(report) {
  const out = {}, warns = {};
  for (const raw of report.blocks) {
    try { out[raw.id] = prepare(raw, ctx, (id, m) => (warns[id] ??= []).push(m)); } catch (e) { out[raw.id] = e.message; }
  }
  return [out, warns];
}

// 정상 샘플은 하나도 버리지 않고 경고도 없다. 수치는 값과 단위로 바뀌고 근거가 붙는다
for (const f of ["report-progress.json", "report-bottleneck.json"]) {
  const [out, warns] = run(load(f));
  for (const [id, b] of Object.entries(out)) assert.strictEqual(typeof b, "object", `${f} ${id}: ${b}`);
  assert.deepStrictEqual(warns, {}, f);
  if (f.includes("bottleneck")) {
    assert.match(out.t1.md, /395분째/);
    assert.deepStrictEqual(out.t1.refs, ["MSG-0034"]);
    // lr: 조사·메모 -> 결정 -> 단어장 -> 플래시카드 순서로 단계가 나뉜다
    const L = place(out.d1.diagram), x = id => L.nodes.find(n => n.n.id === id).x;
    assert(x("research") === x("memo") && x("memo") < x("decision") && x("decision") < x("deck") && x("deck") < x("flash"));
    assert.strictEqual(L.groups.length, 2);
    // 위임 그래프의 code1 -> main-claude 는 순환이라 뒤로 휘는 선 하나
    const G = place(out.g1.diagram);
    assert.deepStrictEqual(G.edges.filter(e => e.back).map(e => [e.e.from, e.e.to]), [["code1", "main-claude"]]);
    for (const dir of ["tb", "radial", "grid"]) {
      const P = place(out.d1.diagram, dir);
      assert(P.nodes.every(n => n.x >= 0 && n.y >= 0 && n.x + n.w <= P.w && n.y + n.h <= P.h), dir);
    }
  } else assert.match(out.t1.md, /이슈 3개가/);
}

// 이벤트가 많으면 오래된 것이 아니라 최근 60건을 보이고, 잘렸다고 적는다
const crowded = { timeline_events: { kind: "events", items: Array.from({ length: 70 }, (_, i) => ({ ts: `2026-01-01T01:${String(i % 60).padStart(2, "0")}+09:00`, type: "commit", label: `일 ${i}` })) } };
const line = prepare({ type: "timeline", id: "t", data_ref: "timeline_events", caption: "이벤트" }, { ...ctx, datasets: crowded });
assert.deepStrictEqual([line.items.length, line.items[0].label, line.items[59].label, line.caption], [60, "일 10", "일 69", "이벤트 · 전체 70건 중 최근 60건"]);

// grouped grid keeps every group in its own block, including at narrow widths
const parallel = load("report-parallel.json");
const parallelRaw = parallel.blocks.find(b => b.id === "d1");
const parallelDiagram = prepare(parallelRaw, ctx).diagram;
const parallelGrid = place(parallelDiagram, "grid", 1440);
const groupLabels = parallelDiagram.groups.map(g => g.label);
assert.deepStrictEqual(parallelGrid.groups.map(g => g.label), groupLabels);
assert(parallelGrid.groups.some(g => g.label === "서버"));
const overlaps = (a, b) => a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
const assertGroupBlocks = (layout, diagram) => {
  for (let i = 0; i < layout.groups.length; i++) {
    for (let j = i + 1; j < layout.groups.length; j++) assert(!overlaps(layout.groups[i], layout.groups[j]));
  }
  for (const n of layout.nodes.filter(n => n.n.group)) {
    const label = diagram.groups.find(g => g.id === n.n.group).label;
    const box = layout.groups.find(g => g.label === label);
    assert(box && n.x >= box.x && n.y >= box.y && n.x + n.w <= box.x + box.w && n.y + n.h <= box.y + box.h, n.n.id);
  }
};
assertGroupBlocks(parallelGrid, parallelDiagram);
assertGroupBlocks(place(parallelDiagram, "grid", 390), parallelDiagram);

const mixed = prepare({ type: "diagram", layout: "grid", groups: [{ id: "a", label: "A" }, { id: "b", label: "B" }],
  nodes: [{ id: "a1", label: "alpha", group: "a" }, { id: "a2", label: "beta", group: "a" },
    { id: "b1", label: "gamma", group: "b" }, { id: "free", label: "standalone" }], edges: [] }, ctx).diagram;
const mixedGrid = place(mixed, "grid", 220);
assert.strictEqual(mixedGrid.groups.length, 2);
assert(mixedGrid.w <= 220, `narrow grid width: ${mixedGrid.w}`);
assertGroupBlocks(mixedGrid, mixed);
for (let i = 0; i < mixedGrid.nodes.length; i++) {
  for (let j = i + 1; j < mixedGrid.nodes.length; j++) assert(!overlaps(mixedGrid.nodes[i], mixedGrid.nodes[j]));
}
assert(mixedGrid.nodes.every(n => n.x >= 0 && n.y >= 0 && n.x + n.w <= mixedGrid.w && n.y + n.h <= mixedGrid.h));

const longWord = "averylongenglishidentifier";
const longDiagram = prepare({ type: "diagram", layout: "grid", nodes: [{ id: "long", label: longWord }], edges: [] }, ctx).diagram;
const longNode = place(longDiagram, "grid").nodes[0];
assert(longNode.lines.some(line => line.includes(longWord)));
assert(longNode.w >= [...longWord].length * .58 * 13 + 32);

const stalled = load("report-stalled.json");
const stalledRaw = stalled.blocks.find(b => b.id === "d1");
const stalledDiagram = prepare(stalledRaw, ctx).diagram;
const central = place(stalledDiagram).nodes.find(n => n.n.id === "mc");
assert(central.lines.some(line => line.includes("main-claude")));
assert(central.lines.join(" ").includes("대기 3건)"));
assert.strictEqual(central.w, central.h);
assert(central.w >= Math.max(...central.lines.map(line => [...line].reduce((sum, c) => sum + (/[\u1100-\u11ff\u2e80-\u9fff\uac00-\ud7af\uff00-\uffef]/.test(c) ? 1 : .58), 0))) * 13 + 32);
const wideLabel = "W".repeat(24);
const wideCircle = prepare({ type: "diagram", layout: "radial", nodes: [{ id: "wide", label: wideLabel, shape: "circle" }], edges: [] }, ctx).diagram;
const wideNode = place(wideCircle).nodes[0];
assert(wideNode.lines.some(line => line.includes(wideLabel)));
assert(wideNode.w >= wideLabel.length * 13 + 32);
assert.strictEqual(wideNode.w, wideNode.h);
const wideO = "O".repeat(40);
const wideODiagram = prepare({ type: "diagram", layout: "radial", nodes: [{ id: "wide", label: wideO, shape: "circle" }], edges: [] }, ctx).diagram;
const wideONode = place(wideODiagram).nodes[0];
assert(wideONode.w >= wideO.length * 13 + 32);
const crowdedRadial = prepare({ type: "diagram", layout: "radial", nodes: [
  { id: "mc", label: wideLabel, shape: "circle" }, { id: "q1", label: "main-claude: save format decision" },
  { id: "q2", label: "main-gpt: reply still pending" }
], edges: [] }, ctx).diagram;
const crowdedLayout = place(crowdedRadial), crowdedCenter = crowdedLayout.nodes.find(n => n.n.id === "mc");
assert(crowdedLayout.nodes.filter(n => n.n.id !== "mc").every(n => !overlaps(crowdedCenter, n)));
const stalledDataset = load("datasets-stalled.json");
const stalledCtx = { datasets: stalledDataset, agents: stalledDataset.msg_counts_by_agent.labels };
const stalledChart = prepare(stalled.blocks.find(b => b.id === "c2"), stalledCtx);
assert.deepStrictEqual(stalledChart.series.map(s => s.name), ["최장 대기"]);

// report-invalid.json의 expected 중 렌더러가 맡는 것. x4~x7(경로·토큰 제거, 숫자 경고, 인용·상태 대조, 없는 메일)은 3단계 검증기
const invalid = load("report-invalid.json");
const [out, warns] = run(invalid);
assert.strictEqual(out.ok1.md, invalid.blocks[0].md);
assert.strictEqual(out.x1, "모르는 type: iframe");
assert.strictEqual(out.x2, "없는 data_ref: no_such_dataset");
assert.strictEqual(out.x3.md.trim(), "**굵게만 남아야 한다**");

const x8 = out.x8.diagram;
assert.strictEqual(x8.layout, "lr");
assert.deepStrictEqual(x8.nodes.map(n => [n.id, n.label, n.shape]), [["a", "좌표 직접 지정", "rect"], ["b", "<b>태그</b>", "rect"]]);
assert.deepStrictEqual(Object.keys(x8.nodes[0]).sort(), ["group", "id", "label", "quotes", "refs", "shape", "strong", "tone"]);
assert.deepStrictEqual(x8.edges.map(e => [e.from, e.to]), [["a", "b"]]);
assert(!("path" in x8.edges[0]));
const L8 = place(x8);
assert(L8.nodes[0].x !== 10 && L8.nodes[0].x < L8.nodes[1].x);   // 좌표는 렌더러가 정한다
assert.match(warns.x8.join("\n"), /layout manual 대신 lr[\s\S]*shape star 대신 rect[\s\S]*없는 노드로 가는 연결선 버림: a → zzz[\s\S]*무시한 속성: x, y, style, href, path/);

assert.strictEqual(out.x9.diagram.nodes.length, 40);
assert.deepStrictEqual(warns.x9, ["노드 60개 중 40개만 그림"]);

assert.strictEqual(out.x10.rows.length, datasets.waiting_pairs.rows.length);   // actor 필터를 무시해서 전부
assert.deepStrictEqual(warns.x10, ["모르는 actor 필터 무시: ; rm -rf /", "top은 1~20만 허용, 20으로 제한"]);
const many = { kind: "table", columns: [{ key: "a", label: "A" }], rows: Array.from({ length: 30 }, (_, i) => ({ a: i })) };
const t = prepare({ type: "table", id: "t", data_ref: "many", top: 500 }, { ...ctx, datasets: { ...datasets, many } });
assert.strictEqual(t.rows.length, 20);
assert.strictEqual(prepare({ type: "table", id: "t", data_ref: "waiting_pairs", filter: { actor: "code2" } }, ctx).rows.length, 1);

// 그 밖의 방어
assert.throws(() => prepare({ type: "bar_chart", data_ref: "__proto__" }, ctx), /없는 data_ref/);
assert.throws(() => prepare({ type: "bar_chart", data_ref: "waiting_pairs" }, ctx), /없는 data_ref/);   // 종류가 다르다
assert.throws(() => prepare(["text"], ctx), /객체가 아님/);
assert.match(prepare({ type: "text", md: "{{m:key_metrics.nope}} {{m:__proto__.x}}" }, ctx).md, /^\(값 없음\) \(값 없음\)$/);
assert.deepStrictEqual(prepare({ type: "alert", text: "x", refs: ["MSG-0034", "../etc", "MSG-0034"] }, ctx).refs, ["MSG-0034"]);
assert.strictEqual(prepare({ type: "alert", level: "danger", text: "x" }, ctx).level, "info");

// 샘플에는 실제 프로젝트 이름이 없다
for (const f of fs.readdirSync(dir).filter(f => f.endsWith(".json")))
  assert.doesNotMatch(fs.readFileSync(`${dir}/${f}`, "utf8"), /hack[-_ ](app|memo|english)|agent[-_ ](dashboard|team)|flowba|seer3232|dashboard\//i, f);

// 가짜 데이터 배너는 샘플(start)에만 붙고 실제 보고서(startLive)에는 없다. DOM 없이 소스 구간으로 확인
const source = fs.readFileSync(`${__dirname}/report.js`, "utf8");
const body = (from, to) => source.slice(source.indexOf(from), source.indexOf(to));
assert.match(FAKE_BANNER, /^가짜 데이터/);
assert.match(body("function start(name)", "function startLive("), /FAKE_BANNER/);
assert.doesNotMatch(body("function startLive(", "function block("), /FAKE_BANNER|rb-fake/);

// report.js는 HTML 문자열을 DOM에 넣지 않는다
assert.doesNotMatch(fs.readFileSync(`${__dirname}/report.js`, "utf8").replace(/^\s*\/\/.*$/gm, ""), /innerHTML|outerHTML|insertAdjacentHTML|document\.write/);
console.log("ok");
