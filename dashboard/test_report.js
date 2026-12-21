// node dashboard/test_report.js  (DOM이 필요 없는 prepare, place만 확인한다)
const assert = require("assert");
const fs = require("fs");
const { prepare, place } = require("./report.js");
const dir = `${__dirname}/design-ref/report-samples`;
const load = f => JSON.parse(fs.readFileSync(`${dir}/${f}`, "utf8"));
const datasets = load("datasets.json");
const ctx = { datasets, agents: datasets.msg_counts_by_agent.labels };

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

// report.js는 HTML 문자열을 DOM에 넣지 않는다
assert.doesNotMatch(fs.readFileSync(`${__dirname}/report.js`, "utf8").replace(/^\s*\/\/.*$/gm, ""), /innerHTML|outerHTML|insertAdjacentHTML|document\.write/);
console.log("ok");
