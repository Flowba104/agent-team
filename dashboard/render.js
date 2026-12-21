"use strict";
// 메일 본문 렌더링. 본문은 신뢰하지 않는다: Markdown -> sanitize -> DOM 순서로 넣고,
// 수식, 코드 강조, 그림은 그 뒤에 라이브러리가 만든 결과만 끼워 넣는다. 어디서 실패하든 원문 텍스트가 남는다.

const Rich = (() => {
  const node = typeof module !== "undefined";
  const lib = node ? require("./vendor/marked.umd.js") : window.marked;
  const esc = s => s.replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  const BLOCK_MATH = /^ {0,3}(?:\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\])[ \t]*(?:\n+|$)/;
  // $...$ 는 셸 변수나 금액($HOME, $5)과 헷갈리지 않게 안쪽 공백과 뒤따르는 글자를 막는다
  const INLINE_MATH = /^(?:\$\$[^$]+?\$\$|\\\([\s\S]+?\\\)|\\\[[\s\S]+?\\\]|\$(?!\s)(?:\\[\s\S]|[^$\\\n])+?(?<!\s)\$(?![\w$]))/;
  // 구분자를 포함한 원문을 그대로 담아 둔다. 수식 변환이 실패하면 이 텍스트가 보인다.
  const math = (name, level, re, start) => ({
    name, level, start,
    tokenizer(src) { const m = re.exec(src); return m ? { type: name, raw: m[0] } : undefined; },
    renderer: t => level === "block" ? `<p class="math">${esc(t.raw.trim())}</p>` : `<span class="math">${esc(t.raw)}</span>`,
  });

  // "**0.8%**로"처럼 기호 뒤에 바로 한글이 붙으면 표준 규칙으로는 굵게 되지 않고 **가 그대로 보인다
  const STRONG = /^\*\*(?=\S)([^*\n]+)(?<=\S)\*\*/;
  const strong = {
    name: "strongKo", level: "inline",
    start(src) { const i = src.indexOf("**"); return i < 0 ? undefined : i; },
    tokenizer(src) { const m = STRONG.exec(src); return m ? { type: "strongKo", raw: m[0], tokens: this.lexer.inlineTokens(m[1]) } : undefined; },
    renderer(t) { return `<strong>${this.parser.parseInline(t.tokens)}</strong>`; },
  };

  let md;
  function toHTML(text) {
    md ??= new lib.Marked({
      breaks: true,
      extensions: [
        strong,
        math("mathBlock", "block", BLOCK_MATH, src => { const m = /\n {0,3}(?:\$\$|\\\[)/.exec(src); return m ? m.index + 1 : undefined; }),
        math("mathInline", "inline", INLINE_MATH, src => { const i = src.search(/(?<![\w\\$])\$/); return i < 0 ? undefined : i; }),
      ],
      tokenizer: {
        html() {}, tag() {},                     // <name> 같은 글자가 태그로 사라지지 않게 글자 그대로 둔다
        def() {},                                // "[결과]: 통과" 줄이 링크 정의로 사라지지 않게
        del: src => src.startsWith("~~") ? false : undefined,   // "1~3, 4~5"는 취소선이 아니다
      },
      renderer: { image: t => esc(t.raw) },      // 외부 이미지는 불러오지 않는다
    });
    return md.parse(text);
  }

  // 목록용 평문 첫 줄. toHTML은 본문의 <, >를 모두 이스케이프하므로 남는 태그는 marked가 만든 것뿐이다.
  const CHARS = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'" };
  function preview(text) {
    const plain = toHTML(text).replace(/<pre>[\s\S]*?<\/pre>/g, "\n").replace(/<br>/g, "\n").replace(/<\/t[hd]>\n/g, " ")
      .replace(/<[^>]+>/g, "").replace(/&(?:amp|lt|gt|quot|#39);/g, c => CHARS[c]);
    return plain.split("\n").map(l => l.trim()).find(Boolean) || (text.trim() ? "(코드 블록)" : "");
  }

  const SAFE = {
    ALLOWED_TAGS: ["p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "em", "del", "code", "pre", "blockquote",
      "ul", "ol", "li", "a", "table", "thead", "tbody", "tr", "th", "td", "span", "input"],
    ALLOWED_ATTR: ["href", "title", "class", "align", "start", "type", "checked", "disabled"],
    ALLOW_DATA_ATTR: false, ALLOW_ARIA_ATTR: false,
  };

  function drawMath(el) {
    const raw = el.textContent;
    const n = /^(\$\$|\\\(|\\\[)/.test(raw) ? 2 : 1;
    try {
      el.innerHTML = katex.renderToString(raw.slice(n, -n), { displayMode: n === 2 && !raw.startsWith("\\("), throwOnError: true, trust: false, strict: "ignore" });
    } catch (e) {
      el.title = `수식을 그리지 못해 원문을 표시합니다: ${e.message}`;
    }
  }

  function drawCode(code) {
    const lang = /(?:^| )language-(\S+)/.exec(code.className)?.[1].toLowerCase();
    if (lang === "mermaid") return void figure(code, "mermaid-box", drawMermaid);
    if (lang === "chart") return void figure(code, "chart-box", drawChart);
    if (!lang || !hljs.getLanguage(lang)) return;
    try {
      code.innerHTML = hljs.highlight(code.textContent, { language: lang }).value;
    } catch { /* 강조 없이 원문 그대로 */ }
  }

  // ── ```mermaid, ```chart ──

  // 큰 라이브러리는 처음 쓸 때만 받는다
  const loading = {};
  const load = file => loading[file] ??= new Promise((ok, fail) => {
    const s = document.createElement("script");
    s.src = `/vendor/${file}`;
    s.onload = ok;
    s.onerror = () => { delete loading[file]; s.remove(); fail(new Error(`${file}을 불러오지 못했습니다`)); };
    document.head.append(s);
  });

  // 그림 자리를 원문 위에 두고, 성공하면 원문은 접는다. 실패하면 원문을 그대로 두고 이유만 적는다.
  async function figure(code, cls, draw) {
    const pre = code.parentElement, box = document.createElement("div");
    box.className = `figure ${cls}`;
    pre.before(box);
    const done = () => {
      const d = document.createElement("details"), s = document.createElement("summary");
      s.textContent = "원문";
      pre.before(d);
      d.append(s, pre);
    };
    try {
      await draw(code.textContent, box);
      done();
    } catch (e) {
      box.className = "figure-error";
      box.textContent = `그리지 못해 원문을 표시합니다: ${String(e?.message || e).split("\n")[0]}`;
    }
  }

  const svgs = new Map();   // 원문 -> svg. 패널을 다시 그릴 때 깜빡이지 않게
  let svgId = 0;
  async function drawMermaid(src, box) {
    if (!svgs.has(src)) {
      await load("mermaid.min.js");
      // stricter: 링크를 만들지 않는다. 다이어그램 안의 설정(%%{init}%%)으로는 바꿀 수 없다.
      mermaid.initialize({ startOnLoad: false, securityLevel: "stricter", suppressErrorRendering: true, theme: "dark", fontFamily: getComputedStyle(document.body).fontFamily });
      const { svg } = await mermaid.render(`mermaid-${++svgId}`, src);
      svgs.set(src, DOMPurify.sanitize(svg, { USE_PROFILES: { svg: true, svgFilters: true }, FORBID_TAGS: ["a", "image"] }));
    }
    box.innerHTML = svgs.get(src);
    if (!box.querySelector("svg")) throw new Error("빈 그림");
  }

  // 어두운 배경용으로 검증된 순서. 순서를 바꾸거나 돌려 쓰지 않는다 (그래서 계열은 8개까지).
  const SERIES = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"];
  const INK = "#a6b3ce", GRID = "#303b50", SURFACE = "#10121d";

  // 에이전트가 쓴 JSON -> Chart.js 설정. 정해진 세 필드만 읽고 나머지는 버린다.
  function chartConfig(src) {
    const { type, labels, series } = JSON.parse(src);
    const need = (ok, why) => { if (!ok) throw new Error(why); };
    need(["bar", "line", "pie"].includes(type), "type은 bar, line, pie 중 하나여야 합니다");
    need(Array.isArray(labels) && labels.length && labels.length <= 500 && labels.every(l => ["string", "number"].includes(typeof l)), "labels는 글자나 숫자 1~500개의 배열이어야 합니다");
    need(Array.isArray(series) && series.length && series.length <= 8, "series는 1~8개의 배열이어야 합니다");
    for (const s of series) {
      need(typeof s?.name === "string" && Array.isArray(s.data), 'series 항목은 {"name", "data"}여야 합니다');
      need(s.data.length === labels.length, `"${s.name}"의 data 개수가 labels와 다릅니다`);
      need(s.data.every(v => v === null || Number.isFinite(v)), `"${s.name}"의 data에 숫자가 아닌 값이 있습니다`);
    }
    const pie = type === "pie";
    need(!pie || (series.length === 1 && labels.length <= 8 && series[0].data.every(v => v >= 0)), "pie는 series 1개, labels 8개 이하, 0 이상의 값이어야 합니다");
    const axis = { grid: { color: GRID }, border: { color: GRID }, ticks: { color: INK } };
    return {
      type,
      data: {
        labels: labels.map(String),
        datasets: series.map((s, i) => ({
          label: s.name, data: s.data,
          backgroundColor: pie ? SERIES.slice(0, labels.length) : SERIES[i],
          ...(pie ? { borderColor: SURFACE, borderWidth: 2 }
            : type === "bar" ? { maxBarThickness: 28, borderRadius: 4 }
            : { borderColor: SERIES[i], borderWidth: 2, pointRadius: labels.length > 40 ? 0 : 4, pointHitRadius: 12 }),
        })),
      },
      options: {
        animation: false, responsive: true, maintainAspectRatio: false,
        interaction: pie ? {} : { mode: "index", intersect: false },
        plugins: {
          legend: { display: pie || series.length > 1, labels: { color: "#f6f7fb", boxWidth: 12 } },
          title: { display: series.length === 1 && !!series[0].name, text: series[0].name, color: "#f6f7fb", align: "start" },
        },
        scales: pie ? {} : { x: { ...axis, grid: { display: false } }, y: { ...axis, beginAtZero: type === "bar" } },
      },
    };
  }

  let charts = [];
  async function drawChart(src, box) {
    const config = chartConfig(src);
    await load("chart.umd.min.js");
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
    if (!box.isConnected) return;   // 기다리는 사이 패널이 바뀌었다
    const canvas = document.createElement("canvas");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", `${config.type} 차트: ${config.data.datasets.map(s => s.label).join(", ")}. 값은 아래 원문에 있습니다.`);
    box.append(canvas);
    charts.push(new Chart(canvas, config));
  }

  // el 에는 이미 원문 텍스트가 들어 있다
  function render(el, text) {
    let frag;
    try {
      frag = DOMPurify.sanitize(toHTML(text), { ...SAFE, RETURN_DOM_FRAGMENT: true });
    } catch (e) {
      console.warn("본문 렌더링 실패, 원문을 표시합니다", e);
      return;
    }
    for (const a of frag.querySelectorAll("a")) {
      // 파일 경로 같은 상대 링크는 대시보드 안에서 열 수 없다
      if (!/^(https?:|mailto:)/i.test(a.getAttribute("href") || "")) { a.removeAttribute("href"); continue; }
      a.target = "_blank";
      a.rel = "noopener noreferrer";
    }
    frag.querySelectorAll(".math").forEach(drawMath);
    el.replaceChildren(frag);
    el.classList.add("md");
    charts = charts.filter(c => c.canvas?.isConnected || c.destroy());   // 화면에서 사라진 차트 정리
    el.querySelectorAll("pre > code").forEach(drawCode);
  }

  return { render, toHTML, preview, chartConfig, load };
})();

if (typeof module !== "undefined") module.exports = Rich;
