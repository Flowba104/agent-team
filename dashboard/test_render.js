// node dashboard/test_render.js  (DOM이 필요 없는 부분만 확인한다)
const assert = require("assert");
const { toHTML } = require("./render.js");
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
console.log("ok");
