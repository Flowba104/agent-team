// node dashboard/test_render.js  (DOM이 필요 없는 부분만 확인한다)
const assert = require("assert");
const { toHTML, preview, chartConfig } = require("./render.js");
const has = (src, part) => assert(toHTML(src).includes(part), `${src}\n=> ${toHTML(src)}`);
const not = (src, part) => assert(!toHTML(src).includes(part), `${src}\n=> ${toHTML(src)}`);

has("| a | b |\n| --- | --- |\n| 1 | 2 |", "<table>");
has("```python\nx = 1\n```", 'class="language-python"');
has("첫 줄\n둘째 줄", "<br>");

has("넓이는 $x^2$이다", '<span class="math">$x^2$</span>');
has("설명\n$$\na_1 + b_2\n$$\n끝", '<p class="math">$$\na_1 + b_2\n$$</p>');
has("\\(x\\) 그리고 \\[y\\]", '<span class="math">\\(x\\)</span>');
for (const s of ["$5에서 $10 사이", "$HOME/bin:$PATH", "`$x$`", "```\n$x$\n```"]) not(s, "math");

has("<img src=x onerror=alert(1)>", "&lt;img");
has("List<String> 과 <name>", "&lt;name&gt;");
has("![로고](https://example.com/a.png)", "![로고]");
not("![로고](https://example.com/a.png)", "<img");
has("[결과]: 통과", "[결과]: 통과");
not("1~3단계, 4~5단계", "<del>");
has("~~취소~~", "<del>");
has("**4.1%에서 0.8%**로, 값은**`x`**이다", "<strong>4.1%에서 0.8%</strong>로, 값은<strong><code>x</code></strong>이다");
has("***둘 다*** 2 ** 3 ** 4", "<em><strong>둘 다</strong></em> 2 ** 3 ** 4");
not("`**x**` \\*\\*y\\*\\*", "<strong>");

for (const [src, want] of [
  ["## 정상: mermaid와 chart\n\n```mermaid\nflowchart LR\n```", "정상: mermaid와 chart"],
  ["```mermaid\nA --> B\n```\n\n**결과**는 `ok`\n둘째 줄", "결과는 ok"],
  ["- [x] [문서](https://example.com) 확인", "문서 확인"],
  ["| 항목 | 값 |\n| --- | --- |\n| a | 1 |", "항목 값"],
  ["List<String> & \"a\" <b>", 'List<String> & "a" <b>'],
  ["```\n<pre>\n```", "(코드 블록)"], ["", ""],
]) assert.strictEqual(preview(src), want);

const chart = o => chartConfig(JSON.stringify({ type: "bar", labels: ["a", "b"], series: [{ name: "n", data: [1, null] }], ...o }));
assert.deepStrictEqual(chart({}).data.datasets[0].data, [1, null]);
assert.strictEqual(chart({ options: { onClick: "x" } }).options.onClick, undefined);
for (const bad of [{ type: "radar" }, { labels: ["a"] }, { labels: [] }, { series: [] }, { series: [{ name: "n", data: ["1", 2] }] },
  { series: [{ data: [1, 2] }] }, { series: [null] }, { type: "pie", series: [{ name: "n", data: [-1, 2] }] }])
  assert.throws(() => chart(bad), JSON.stringify(bad));
assert.throws(() => chartConfig("not json"));
assert.throws(() => chartConfig("null"));
console.log("ok");
