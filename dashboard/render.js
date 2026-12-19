"use strict";
// 메일 본문 렌더링. 본문은 신뢰하지 않는다: Markdown -> sanitize -> DOM 순서로 넣고,
// 수식과 코드 강조는 그 뒤에 라이브러리가 만든 결과만 끼워 넣는다. 어디서 실패하든 원문 텍스트가 남는다.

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

  let md;
  function toHTML(text) {
    md ??= new lib.Marked({
      breaks: true,
      extensions: [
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
    if (!lang || !hljs.getLanguage(lang)) return;
    try {
      code.innerHTML = hljs.highlight(code.textContent, { language: lang }).value;
    } catch { /* 강조 없이 원문 그대로 */ }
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
    frag.querySelectorAll("pre > code").forEach(drawCode);
    el.replaceChildren(frag);
    el.classList.add("md");
  }

  return { render, toHTML };
})();

if (typeof module !== "undefined") module.exports = Rich;
