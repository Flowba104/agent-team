"use strict";
// 설명하기: 요청 창과 문서형 브리핑. 주소를 열거나 새로 고치는 것만으로는 POST하지 않는다.
// 글자는 모두 textContent로 넣고, 블록은 report.js가 그린다.
(() => {
const TYPES = [["progress", "현재 진행 상황"], ["program", "프로그램 설명"], ["architecture", "기술 구조"],
  ["changes", "변경 사항"], ["next", "다음 작업"]];
const STATES = { fresh: "최신", stale: "오래됨", unknown: "확인하지 못함", missing: "아직 없음" };
const label = type => (TYPES.find(t => t[0] === type) || TYPES[0])[1];
const href = (id, type, report) => `#/briefing/${encodeURIComponent(id)}?type=${type}${report ? `&report=${encodeURIComponent(report)}` : ""}`;
const timeText = ts => ts ? new Date(ts * 1000).toLocaleString("ko-KR", { dateStyle: "medium", timeStyle: "short" }) : "아직 없음";

function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...children.filter(c => c != null && c !== false));
  return el;
}

async function getJSON(url, options) {
  let response, data;
  try {
    response = await fetch(url, { cache: "no-store", ...options });
    if (response.status === 401) globalThis.toLogin?.();
    data = await response.json();
  } catch { throw new Error("서버에 연결하지 못했습니다."); }
  if (!response.ok) throw Object.assign(new Error(data.error || "요청을 처리하지 못했습니다."), { data });
  return data;
}

async function post(body) {
  const registry = await getJSON("/api/registry");
  if (!registry.token) throw new Error(registry.error || "화면을 새로 고친 뒤 다시 시도하세요.");
  return getJSON("/api/briefing", { method: "POST", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-Control-Token": registry.token } });
}

const freshText = reasons => `바뀐 것이 없어 AI를 부르지 않았습니다.${reasons?.length ? ` ${reasons.join(" · ")}` : ""}`;

// ── 문서 화면 ────────────────────────────────────────────────────────────

let box = null, route = null, shown = "", doc = null, turn = 0, timer = null, pending = false;
let copyTimer = null;
let closedSections = new Set(), notice = null, actionError = "";

function show(container, next) {
  box = container;
  const key = href(next.id, next.type, next.report);
  if (key === shown) return;   // 3초 갱신은 문서를 건드리지 않는다
  shown = key;
  route = next;
  doc = null;
  closedSections = new Set();
  actionError = "";
  box.replaceChildren(h("p", { class: "overview-empty", role: "status", text: "불러오는 중" }));
  load();
}

function leave() {
  if (!shown) return;
  shown = "";
  turn++;
  clearTimeout(timer);
  proof?.close();
}

async function load() {
  clearTimeout(timer);
  const mine = ++turn;
  const query = new URLSearchParams({ project: route.id, type: route.type, ...(route.report ? { report: route.report } : {}) });
  let data;
  try { data = await getJSON(`/api/briefing?${query}`); }
  catch (e) {
    if (mine !== turn) return;
    box.replaceChildren(h("p", { class: "form-error", role: "alert", text: e.message }),
      h("button", { type: "button", class: "ui-action", text: "다시 시도", onclick: load }));
    return;
  }
  if (mine !== turn) return;
  doc = data;
  if (proof?.open) pending = true; else paint();
  if (doc.job.running) timer = setTimeout(poll, 2000);
}

async function poll() {
  const mine = turn;
  let job = null;
  try { job = await getJSON("/api/briefing/job"); } catch { /* 다음 차례에 다시 본다 */ }
  if (mine !== turn) return;
  if (job && !job.running) return load();
  if (job) { doc.job = job; progress(); }
  timer = setTimeout(poll, 2000);
}

function progress() {
  const el = box.querySelector(".brief-job"), job = doc.job;
  if (!el || !job.running) return;
  const mine = job.project === route.id && job.type === route.type;
  el.textContent = `${mine ? "설명을 만드는 중" : "다른 설명을 만드는 중"} · ${Math.max(0, Math.round(Date.now() / 1000 - job.started_at))}초 경과`;
}

async function analyze(full) {
  if (full && !confirm("모든 섹션을 처음부터 다시 분석합니다. AI를 한 번 부릅니다. 계속할까요?")) return;
  actionError = "";
  notice = null;
  try {
    const out = await post({ project: route.id, type: route.type, full });
    if (out.status === "fresh") notice = { key: shown, text: freshText(out.reasons) };
  } catch (e) { actionError = e.message; }
  load();
}

function values(block) {
  return h("details", { class: "brief-values" }, h("summary", { text: "값을 표로 보기" }),
    h("div", { class: "rb rb-table" }, h("div", { class: "scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", { text: "항목" }), ...block.series.map(s => h("th", { text: s.unit ? `${s.name} (${s.unit})` : s.name })))),
      h("tbody", {}, ...block.labels.map((name, i) => h("tr", {}, h("td", { text: name }),
        ...block.series.map(s => h("td", { class: "num", text: s.data[i] ?? "확인 불가" })))))))));
}

// 원격 접속은 http라 navigator.clipboard가 없을 수 있다
function copyByHand(text) {
  const area = h("textarea", { readonly: true, "aria-hidden": "true" }), back = document.activeElement;
  area.value = text;
  area.style.cssText = "position:fixed;top:0;opacity:0";
  document.body.append(area);
  area.select();
  const ok = document.execCommand("copy");
  area.remove();
  back?.focus({ preventScroll: true });
  if (!ok) throw new Error("이 브라우저가 클립보드 쓰기를 허용하지 않습니다. Markdown 내보내기를 쓰세요.");
}

async function copyBrief(url) {
  const say = (text, bad) => {
    // 성공은 본문을 밀지 않게 버튼 줄에, 길 수 있는 실패 이유는 그 아래에
    const done = box.querySelector(".brief-copy"), fail = box.querySelector(".brief-copy-fail");
    if (!done) return;
    clearTimeout(copyTimer);
    done.textContent = bad ? "" : text;
    fail.textContent = bad ? text : "";
    if (!bad) copyTimer = setTimeout(() => { done.textContent = ""; }, 4000);
  };
  const text = fetch(url, { cache: "no-store" }).then(async r => {
    if (r.status === 401) globalThis.toLogin?.();
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || "브리핑을 받아 오지 못했습니다.");
    return r.text();
  }, () => { throw new Error("서버에 연결하지 못했습니다."); });
  try {
    try {
      // Safari는 누른 뒤에 받아 오면 막으므로, 받기 전에 Promise째 넘긴다
      await navigator.clipboard.write([new ClipboardItem({ "text/plain": text.then(t => new Blob([t], { type: "text/plain" })) })]);
    } catch {
      const value = await text;
      try { await navigator.clipboard.writeText(value); } catch { copyByHand(value); }
    }
    say("복사했습니다");
  } catch (e) { say(`복사하지 못했습니다. ${e.message}`, true); }
}

function sectionEl(section, draws) {
  const dropped = section.rejected.length;
  const el = h("details", { class: `sec ${section.state}`, id: `sec-${section.id}`, "data-id": section.id, open: !closedSections.has(section.id) },
    h("summary", {}, h("h2", { text: section.title }), h("span", { class: "state" }, STATES[section.state] || section.state,
      dropped ? h("b", { class: "dropped", text: `버린 블록 ${dropped}개` }) : null)));
  el.addEventListener("toggle", () => { el.open ? closedSections.delete(section.id) : closedSections.add(section.id); });
  if (section.reasons.length) el.append(h("p", { class: "notice", text: `${section.reasons.join(" · ")}${section.blocks.length ? " · 아래 내용은 이전 분석입니다." : ""}` }));
  const body = h("div", { class: "report" });
  const ctx = { datasets: section.datasets, agents: doc.agents, mails: {}, sources: true };
  const failed = [];
  for (const raw of section.blocks) {
    try {
      const { el: out, block } = Report.block(raw, ctx);
      // 프로젝트 id는 알아볼 수 없어 이름으로 보인다
      for (const chip of out?.querySelectorAll('.chip[data-id^="project:"]') || [])
        chip.textContent = section.evidence.find(e => e.ref === chip.dataset.id)?.title || chip.textContent;
      body.append(out);
      if (out.draw) draws.push(out);
      if (block.series) body.append(values(block));
    } catch (e) { failed.push(`${raw.id}: ${e.message}`); }
  }
  if (!section.blocks.length) body.append(h("p", { class: "muted", text: "아직 설명이 없습니다." }));
  el.append(body);
  for (const text of section.notes) el.append(h("p", { class: "muted brief-note", text }));
  const problems = [...section.rejected.map(r => `버림 ${r.id}: ${r.reasons.join(", ")}`), ...failed.map(x => `그리지 못함 ${x}`),
    ...Object.entries(section.warnings).map(([id, list]) => `${id}: ${list.join(", ")}`)];
  if (problems.length) el.append(h("details", { class: "brief-values" }, h("summary", { text: `버린 블록과 경고 ${problems.length}건` }),
    h("ul", {}, ...problems.map(text => h("li", { text })))));
  return el;
}

function paint() {
  pending = false;
  const scroll = window.scrollY, focused = box.contains(document.activeElement) ? document.activeElement.dataset.key : null;
  Report.reset();   // 지난 차트를 정리한다
  const old = !!route.report, job = doc.job, mine = job.project === route.id && job.type === route.type;
  const head = doc.basis.head ? `분석 기준 ${doc.basis.head.slice(0, 7)} (${doc.basis.branch || "브랜치 없음"})` : "분석 기준 커밋 없음";
  const action = (text, key, fn, cls = "") => h("button", { type: "button", class: `ui-action ${cls}`, "data-key": key, text, onclick: fn, disabled: job.running });
  const query = new URLSearchParams({ project: route.id, type: route.type, ...(old ? { report: route.report } : {}) });
  const openAll = open => () => box.querySelectorAll(".sec").forEach(s => { s.open = open; });
  const empty = job.running && mine && !doc.sections.some(s => s.blocks.length);   // 펼치거나 내보낼 것이 아직 없다
  const workspace = doc.project.id === "workspace";
  const header = h("header", { class: "brief-head" },
    h("a", { class: "crumb", href: workspace ? "#/home" : `#/projects/${encodeURIComponent(doc.project.id)}` },
      h("i", { class: "icon i-left", "aria-hidden": "true" }), workspace ? "홈" : doc.project.name),
    h("h1", { tabindex: "-1", text: `${doc.project.name} · 브리핑` }),
    h("p", { class: "brief-meta" }, h("span", { text: `설명 유형: ${label(route.type)}` }), h("span", { text: `마지막 갱신: ${timeText(doc.updated_at)}` }), h("span", { text: head })),
    old ? h("p", { class: "notice" }, "이전 브리핑을 보고 있습니다. 지금 상태와 다를 수 있습니다. ", h("a", { href: href(route.id, route.type), text: "최신 브리핑 보기" })) : null,
    h("div", { class: "row-actions" },
      old ? null : action("바뀐 부분만 다시 분석", "partial", () => analyze(false), doc.sections.some(s => ["stale", "missing"].includes(s.state)) ? "primary" : ""),
      old ? null : action("전체 재분석", "full", () => analyze(true), "brief-full"),
      empty ? null : h("button", { type: "button", class: "ui-action", text: "모두 펼치기", onclick: openAll(true) }),
      empty ? null : h("button", { type: "button", class: "ui-action", text: "모두 접기", onclick: openAll(false) }),
      empty ? null : h("a", { class: "ui-action", href: `/api/briefing/markdown?${query}`, download: "", text: "Markdown 내보내기" }),
      empty ? null : h("button", { type: "button", class: "ui-action", "data-key": "copy", text: "복사하기", onclick: () => copyBrief(`/api/briefing/markdown?${query}&form=copy`) }),
      h("span", { class: "brief-copy", role: "status" })),
    h("p", { class: "brief-copy-fail form-error", role: "status" }),
    h("p", { class: "brief-job", role: "status" }),
    notice?.key === shown ? h("p", { class: "notice", role: "status", text: notice.text }) : null,
    actionError ? h("p", { class: "form-error", role: "alert", text: actionError }) : null,
    !old && !job.running && mine && job.error ? h("p", { class: "form-error", role: "alert", text: `분석하지 못했습니다. ${job.error}` }) : null,
    !old && !job.running && mine && job.warnings.length ? h("ul", { class: "brief-warnings" }, ...job.warnings.map(text => h("li", { text }))) : null);

  const draws = [];
  const main = h("div", { class: "brief-doc" }, ...doc.sections.map(s => sectionEl(s, draws)));
  const toc = h("nav", { "aria-label": "목차" }, h("ol", {}, ...doc.sections.map(s => h("li", {},
    h("button", { type: "button", "data-toc": `sec-${s.id}`, "data-key": `toc:${s.id}`, text: s.state === "stale" ? `${s.title} (오래됨)` : s.title, onclick: () => {
      const target = document.getElementById(`sec-${s.id}`);
      target.open = true;
      target.scrollIntoView({ block: "start" });
      target.querySelector("summary").focus({ preventScroll: true });
      spy(s.id);
    } })))));
  const past = h("details", { class: "brief-values" }, h("summary", { text: `이전 브리핑 ${doc.reports.length}개` }),
    h("ul", { class: "brief-past" }, ...doc.reports.map(r => h("li", {}, h("a", { href: href(route.id, r.type, r.id),
      "aria-current": r.id === route.report ? "page" : null, text: `${timeText(r.created_at)} · ${label(r.type)}` })))));
  box.replaceChildren(header, h("div", { class: "brief-wrap" }, h("aside", { class: "brief-side" }, toc, past), main));
  draws.forEach(f => f.draw());
  progress();
  spy();
  if (focused) box.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
  window.scrollTo(0, scroll);
}

/** 목차의 현재 위치 */
function spy(chosen) {
  if (!shown || !box) return;
  const sections = [...box.querySelectorAll(".sec")];
  if (!sections.length) return;
  const bottom = scrollY > 0 && innerHeight + scrollY >= document.documentElement.scrollHeight - 2;
  const now = chosen ? `sec-${chosen}` : (bottom ? sections.at(-1) : sections.filter(s => s.getBoundingClientRect().top <= 140).at(-1) || sections[0]).id;
  for (const b of box.querySelectorAll("[data-toc]")) {
    if (b.dataset.toc === now) b.setAttribute("aria-current", "location"); else b.removeAttribute("aria-current");
  }
}

// ── 근거 창 ──────────────────────────────────────────────────────────────

let proof = null, opener = null;

function marked(text, quote) {
  const pre = h("pre");
  const words = quote.split(/\s+/).filter(Boolean).map(w => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const found = words.length && new RegExp(words.join("\\s+")).exec(text);
  if (found) pre.append(text.slice(0, found.index), h("mark", { text: found[0] }), text.slice(found.index + found[0].length));
  else pre.textContent = text;
  return pre;
}

function openProof(el) {
  const section = doc.sections.find(s => s.id === el.closest(".sec")?.dataset.id);
  if (!section) return;
  const ref = el.dataset.id, items = section.evidence.filter(e => e.ref === ref);
  if (!proof) {
    proof = h("dialog", { class: "proof", "aria-labelledby": "proof-title" });
    proof.addEventListener("close", () => {
      if (pending && shown) paint();
      else if (opener?.isConnected) opener.focus();
    });
    document.body.append(proof);
  }
  opener = el;
  const link = items.find(e => /^https:\/\/github\.com\//.test(e.url || ""))?.url;
  proof.replaceChildren(...[h("form", { method: "dialog" }, h("button", { class: "ui-action", text: "닫기" })),
    h("h2", { id: "proof-title", text: items[0]?.title || ref }), h("p", { class: "muted", text: ref }),
    link ? h("p", {}, h("a", { href: link, target: "_blank", rel: "noopener noreferrer", text: "GitHub에서 열기" })) : null,
    ...(items.length ? items.flatMap(e => [h("blockquote", { text: e.quote }), marked(e.excerpt, e.quote)])
      : [h("p", { class: "muted", text: "이 근거에 저장된 인용이 없습니다." })])].filter(Boolean));
  proof.showModal();
}

// ── 요청 창 ──────────────────────────────────────────────────────────────

let ask = null, asker = null, form = null;

// 왜 설명할 수 없는지에 따른 다음 행동. 나머지 이유는 서버 문구가 할 일까지 말한다
function nextStep(reason) {
  if (reason === "no_projects") return h("button", { type: "button", class: "ui-action primary", text: "프로젝트 추가",
    onclick: () => { ask.close(); globalThis.ProjectsView?.suggestAdd(asker); } });
  if (reason === "all_archived") return h("a", { class: "ui-action", href: "#/archive", text: "보관함 열기", onclick: () => ask.close() });
  return null;
}

// 팀이 없어도 설명은 만든다. 끈 것과 없는 것은 다른 말로 알린다
function teamNote(p) {
  if (!p) return "";
  if (p.modules?.agent_team === false) return "Agent Team 모듈을 꺼 두어 메일 없이 설명합니다.";
  return p.teams?.length ? "" : "연결된 팀이 없어 메일 없이 설명합니다.";
}

/** total: 보관한 것까지 센 등록 수. 등록 목록을 읽지 못했으면 undefined */
function openAsk(from, target, projects, total) {
  asker = from;
  if (!ask) {
    ask = h("dialog", { class: "add-dialog", "aria-labelledby": "ask-title" });
    ask.addEventListener("keydown", e => { if (e.key === "Escape") e.stopPropagation(); });
    ask.addEventListener("close", () => { form = null; if (document.activeElement === document.body) asker?.focus(); });
    document.body.append(ask);
  }
  ask.classList.remove("short");
  const top = h("div", { class: "add-top" }, h("h2", { id: "ask-title", tabindex: "-1", text: "설명하기" }),
    h("button", { type: "button", class: "ui-action icon-action", "aria-label": "설명하기 창 닫기", text: "✕", onclick: () => ask.close() }));
  // 고를 것이 없으면 눌러 보기 전에 알린다
  if (!projects.length && total !== undefined && (target === "workspace" || target === null)) {
    form = null;
    const reason = total ? "all_archived" : "no_projects";
    const next = nextStep(reason);
    ask.classList.add("short");
    ask.replaceChildren(top, h("p", { text: total ? "등록한 프로젝트가 모두 보관함에 있습니다. 보관함에서 꺼내면 설명할 수 있습니다."
      : "설명할 프로젝트가 없습니다. 프로젝트를 먼저 등록하세요." }), h("div", { class: "add-footer" }, next));
    if (!ask.open) ask.showModal();
    next.focus();
    return;
  }
  const mine = form = { type: route && shown ? route.type : "progress", error: "", providers: null, busy: false };
  const targets = [["workspace", "작업 공간 전체"], ...projects.map(p => [p.id, p.display_name])];
  mine.target = h("select", { "data-ask": "target" }, ...targets.map(([id, name]) => h("option", { value: id, text: name })));
  mine.target.value = targets.some(t => t[0] === target) ? target : "workspace";
  mine.provider = h("select", { "data-ask": "provider", disabled: true }, h("option", { value: "claude", text: "Claude Code" }));
  mine.limit = h("p", { class: "muted", role: "status" });
  mine.provider.addEventListener("change", () => {
    mine.picked = true;   // 직접 고른 뒤에는 대상을 바꿔도 그대로 둔다
    mine.start.disabled = !mine.provider.value;
    mine.status.textContent = "";
    showLimit(mine);
  });
  mine.note = h("p", { class: "muted", "data-ask": "team" });
  const note = () => {
    mine.note.textContent = teamNote(projects.find(p => p.id === mine.target.value));
    mine.note.hidden = !mine.note.textContent;
  };
  note();
  mine.target.addEventListener("change", () => { note(); mine.next.replaceChildren(); if (!mine.picked) providers(mine); });
  mine.next = h("div", { class: "row-actions" });
  mine.status = h("p", { class: "form-error", role: "alert" });
  if (target === null) mine.status.textContent = "이 팀의 프로젝트는 등록되지 않아 대상을 작업 공간 전체로 두었습니다. 이 프로젝트만 보려면 먼저 등록하세요.";
  mine.start = h("button", { type: "submit", class: "ui-action primary", text: "시작" });
  const types = TYPES.map(([id, name]) => h("button", { type: "button", "data-type": id, "aria-pressed": String(mine.type === id), text: name, onclick: e => {
    mine.type = id;
    for (const b of ask.querySelectorAll("[data-type]")) b.setAttribute("aria-pressed", String(b === e.currentTarget));
  } }));
  ask.replaceChildren(top,
    h("form", { onsubmit: e => { e.preventDefault(); submit(mine); } },
      h("label", { class: "field" }, h("span", { text: "대상" }), mine.target),
      mine.note,
      h("p", { class: "brief-label", text: "설명 유형" }),
      h("ul", { class: "add-options", "aria-label": "설명 유형" }, ...types.map(b => h("li", {}, b))),
      h("label", { class: "field" }, h("span", { text: "AI 도구" }), mine.provider),
      mine.limit,
      h("p", { class: "muted", text: "AI를 최대 한 번 부릅니다. 바뀐 것이 없으면 부르지 않습니다." }),
      mine.status, mine.next, h("div", { class: "add-footer" }, mine.start)));
  if (!ask.open) ask.showModal();
  types.find(b => b.getAttribute("aria-pressed") === "true")?.focus();
  providers(mine);
}

// 우리 쪽에서 끌 수 없는 동작이라 고르기 전에 알린다
function showLimit(mine) {
  mine.limit.textContent = mine.provider.value === "codex"
    ? "Codex는 연결이 끊기면 스스로 여러 번 다시 연결합니다. 그만큼 한도를 더 쓸 수 있습니다." : "";
}

async function providers(mine) {
  const target = mine.target.value;
  const late = () => form !== mine || mine.target.value !== target || mine.picked;
  mine.start.disabled = true;   // 이 대상의 기본값을 알기 전에는 보내지 않는다
  try {
    const data = await getJSON(`/api/briefing?project=${encodeURIComponent(target)}&type=${mine.type}`);
    if (late()) return;
    mine.provider.replaceChildren(...data.providers.map(p => h("option", { value: p.id, disabled: !p.available,
      text: `${p.label}${p.id === "codex" ? " · 주간 한도를 함께 씀" : ""}${p.available ? "" : " · 사용할 수 없음"}` })));
    const usual = data.providers.find(p => p.default && p.available);
    const none = !data.providers.some(p => p.available);
    if (!usual) mine.provider.prepend(h("option", { value: "", text: "AI 도구를 고르세요" }));
    mine.provider.value = usual?.id || "";
    mine.provider.disabled = false;
    mine.start.disabled = !usual;
    mine.status.textContent = usual ? "" : none ? "사용할 수 있는 AI 도구가 없습니다." : "기본 AI 도구를 쓸 수 없습니다. 다른 AI 도구를 고르세요.";
    showLimit(mine);
  } catch (e) {
    if (late()) return;
    mine.status.textContent = e.message;
    mine.start.disabled = false;   // provider 없이 보내면 서버가 기본값을 쓴다
  }
}

async function submit(mine) {
  if (mine.busy) return;
  mine.busy = mine.start.disabled = true;
  mine.status.textContent = "";
  mine.next.replaceChildren();
  const id = mine.target.value, key = href(id, mine.type);
  try {
    const out = await post({ project: id, type: mine.type, full: false, ...(mine.provider.disabled ? {} : { provider: mine.provider.value }) });
    if (form !== mine) return;
    notice = out.status === "fresh" ? { key, text: freshText(out.reasons) } : null;
    ask.close();
    if (location.hash === key) { actionError = ""; load(); } else location.hash = key;
  } catch (e) {
    mine.status.textContent = e.message;
    const next = nextStep(e.data?.reason);
    if (next) mine.next.replaceChildren(next);
    mine.busy = mine.start.disabled = false;
  }
}

addEventListener("scroll", () => spy(), { passive: true });
document.addEventListener("click", e => {
  const el = e.target.closest('[data-act="mail"]');
  if (el && shown && box.contains(el)) openProof(el);
});
document.addEventListener("keydown", e => {   // 구조도의 SVG 노드는 버튼이 아니라서 Enter/Space를 직접 잇는다
  if (shown && (e.key === "Enter" || e.key === " ") && e.target instanceof SVGElement && e.target.dataset.act) {
    e.preventDefault();
    e.target.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  }
});

globalThis.BriefingView = { show, leave, openAsk };
})();
