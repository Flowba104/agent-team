"use strict";
(() => {
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function projectHref(team, params = {}) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) if (value != null && value !== "") query.set(key, value);
  return `#/p/${encodeURIComponent(team)}${query.size ? `?${query}` : ""}`;
}

function linkFor(item) {
  if (item.kind === "thread") return projectHref(item.team, { view: "mail", thread: item.id });
  if (item.kind === "attention" && item.id) return projectHref(item.team, { view: "mail", thread: item.thread || item.id });
  if (item.kind === "agent") return projectHref(item.team, { view: "graph", agent: item.id });
  return projectHref(item.team);
}

function issueRows(issueData) {
  const repositories = issueData?.repositories || [];
  const issues = repositories.flatMap(r => r.issues.map(issue => ({ kind: "issue", ...issue, team: r.teams[0], teams: r.teams, repo: r.repo })));
  const errors = repositories.filter(r => r.error).map(r => ({ kind: "error", repo: r.repo, teams: r.teams, error: r.error }));
  return [...issues, ...errors];
}

function reconcile(list, items, keyOf, htmlOf, emptyText) {
  if (!items.length && !emptyText) { list.replaceChildren(); return; }
  const active = document.activeElement;
  const activeRow = active?.closest("li[data-key]");
  const focusedKey = activeRow?.parentElement === list ? activeRow.dataset.key : null;
  const old = new Map([...list.children].filter(node => node.dataset.key).map(node => [node.dataset.key, node]));
  const wanted = [];
  for (const item of items) {
    const key = String(keyOf(item));
    let row = old.get(key);
    if (!row) row = document.createElement("li");
    row.dataset.key = key;
    const html = htmlOf(item);
    if (row.dataset.html !== html) {
      row.innerHTML = html;
      row.dataset.html = html;
    }
    wanted.push(row);
    old.delete(key);
  }
  if (!wanted.length) {
    let row = old.get("__empty");
    if (!row) row = document.createElement("li");
    row.dataset.key = "__empty";
    row.className = "overview-empty";
    if (row.dataset.html !== emptyText) {   // 링크와 버튼이 있다. 호출부는 정해진 문구만 넘긴다
      row.innerHTML = emptyText;
      row.dataset.html = emptyText;
    }
    wanted.push(row);
    old.delete("__empty");
  }
  for (const row of old.values()) row.remove();
  wanted.forEach((row, i) => {
    if (list.children[i] !== row) list.insertBefore(row, list.children[i] || null);
  });
  if (focusedKey) [...list.children].find(row => row.dataset.key === focusedKey)?.querySelector("a, button")?.focus({ preventScroll: true });
}

const teamAPI = () => typeof module !== "undefined" ? require("./agent-team.js") : globalThis.AgentTeamView;
const toMs = v => typeof v === "number" ? v * 1000 : Date.parse(String(v ?? "").replace(" ", "T"));

function waited(time, now) {
  const min = Math.floor((now - toMs(time)) / 60000);
  if (!(min >= 0)) return "";
  return min < 60 ? `${min}분 대기` : min < 1440 ? `${Math.floor(min / 60)}시간 대기` : `${Math.floor(min / 1440)}일 대기`;
}

/** 읽은 뒤 내용이 바뀌었는지 비교할 짧은 값. 메일 내용을 등록 파일에 옮겨 적지 않으려고 줄인다. */
function digest(text) {
  let a = 0xdeadbeef, b = 0x41c6ce57;
  for (const c of text) {
    a = Math.imul(a ^ c.codePointAt(0), 2654435761);
    b = Math.imul(b ^ c.codePointAt(0), 1597334677);
  }
  return (a >>> 0).toString(16).padStart(8, "0") + (b >>> 0).toString(16).padStart(8, "0");
}

/** "직접 확인"을 목록에서 빼는 버튼. 옛 서버는 key를 주지 않으므로 버튼도 없다. */
const checkButton = (key, cls, label) => key ? `<button type="button" class="${cls}" data-do="check" data-id="${esc(key)}" aria-label="${esc(`${label} 확인함`)}">확인함</button>` : "";

// 사람의 확인이 필요한 것만 요청당 한 행. 답장 대기 스레드(data.threads)는 제목·시각을 빌려 오는 데만 쓴다.
function attentionRows(data, issueData) {
  const rows = new Map();
  for (const x of data?.attention || []) {
    const thread = (data.threads || []).find(t => t.team === x.team && t.id === (x.thread || x.id));
    // threads는 답장 대기만 온다. 거기 없는 원 요청의 알림은 답장이 끝난 것. 답장 자체의 전달 실패·보류는 남긴다
    if (x.thread && x.id === x.thread && !thread && !(data.teams || []).some(t => t.team === x.team && t.error)) continue;
    const key = `${x.team}:${x.thread || x.id || digest(x.text)}`;
    const reason = teamAPI().reasonText(String(x.text).replace(/^MSG-\d+:\s*/, ""));
    const row = rows.get(key), version = digest(`${x.time || ""} ${x.text}`);   // 메일함을 비우면 MSG 번호가 다시 쓰여 시각도 본다
    if (row) { row.version = digest(row.version + version); if (!row.reasons.includes(reason)) row.reasons.push(reason); continue; }
    rows.set(key, { key, version, project: x.team, who: "", type: "메일 확인", title: thread?.display_title || thread?.subject || "", reasons: [reason],
      time: thread?.time, href: linkFor({ ...x, kind: "attention" }), action: "검토하기" });
  }
  // 막힘은 답장이 끝난 업무에도 남는다. 같은 스레드의 알림과는 한 행이고, 새 막힘 답장은 다시 안 읽음이다
  for (const x of data?.blocked || []) {
    const key = `${x.team}:${x.thread}`, row = rows.get(key), version = digest(`${x.time} ${x.reply}`);
    if (row) { row.type = "업무 막힘"; row.title ||= x.title; row.version = digest(row.version + version); continue; }
    rows.set(key, { key, version, project: x.team, who: x.owner, type: "업무 막힘", title: x.title, reasons: [],
      time: x.time, href: linkFor({ kind: "attention", team: x.team, id: x.thread, thread: x.thread }), action: "검토하기" });
  }
  // 에이전트가 사용자에게 직접 보라고 한 것. 요청마다 한 행이고 같은 스레드의 다른 행과 합치지 않는다
  for (const x of data?.checks || []) {
    const key = `${x.team}:check:${x.id}:${digest(x.text)}`;
    rows.set(key, { key, version: digest(`${x.time} ${x.text}`), project: x.team, who: x.from, type: "직접 확인", title: x.text, reasons: [], check: x.key,
      time: x.time, href: linkFor({ kind: "attention", team: x.team, id: x.id, thread: x.thread }), action: "검토하기" });
  }
  // 입력 대기는 매번 같은 문구라 새 대기를 구분할 수 없다. 읽음으로 숨지 않게 version을 두지 않는다
  for (const a of data?.agents || []) {
    const key = `${a.team}:agent:${a.name}`;
    rows.set(key, { key, project: a.team, who: `${a.name} · ${a.cli}`, type: "입력 대기", title: a.label, reasons: a.session ? [`SSH로 확인 · tmux 세션 ${a.session}`] : [],
      href: linkFor({ kind: "agent", team: a.team, id: a.name }), action: "확인하기" });
  }
  for (const x of issueRows(issueData)) {
    if (x.kind !== "issue") continue;
    const key = `${x.repo}#${x.number}`;
    rows.set(key, { key, version: digest(`${x.updated_at || ""} ${x.title}`), project: x.teams.join(", "), who: `#${x.number}`, type: "결정 이슈", title: x.title, reasons: [],
      href: x.url, external: true, action: "검토하기" });
  }
  return [...rows.values()];
}

function pickProjects(registry) {
  const active = (registry?.projects || []).filter(p => !p.archived_at);
  return { active, favorites: active.filter(p => p.favorite),
    recent: active.filter(p => p.last_opened_at).sort((a, b) => toMs(b.last_opened_at) - toMs(a.last_opened_at)).slice(0, 5) };
}

const registeredHref = id => `#/projects/${encodeURIComponent(id)}`;
const mark = p => globalThis.ProjectsView?.markHTML?.(p) ?? `<span class="project-mark" aria-hidden="true">${esc([...String(p.display_name)].slice(0, 2).join(""))}</span>`;

const ADD = '<button type="button" class="ui-action" data-do="suggest-add" data-key="empty-add">프로젝트 추가</button>';

/** 확인 필요가 0건인 이유. 볼 것이 없어서인지 정말 할 일이 없는지 나눈다. */
function noAttention(data, registry) {
  if (registry?.projects && !registry.projects.length) {
    return `확인할 항목이 없습니다. ${data.teams?.length ? "등록한 프로젝트가 없습니다." : "등록한 프로젝트와 연결된 팀이 없어 아직 볼 것이 없습니다."} ${ADD}`;
  }
  if (!registry?.projects || data.teams?.length) return "확인할 항목이 없습니다. 지금 할 일은 없습니다.";
  return '확인할 항목이 없습니다. 연결된 팀이 없어 메일에서 올 항목이 없습니다. <a href="#/projects">프로젝트 보기</a>';
}

/** 즐겨찾기·최근 목록이 빈 이유와 다음 행동. */
function noPicks(registry, none, todo) {
  const all = registry.projects;
  if (!all.length) return `등록한 프로젝트가 없어 ${none} ${ADD}`;
  if (all.every(p => p.archived_at)) return `${none} 등록한 프로젝트가 모두 보관함에 있습니다. <a href="#/archive">보관함 열기</a>`;
  return `${none} <a href="#/projects">${todo}</a>`;
}

function render(data, issueData, registry, conn) {
  const now = data?.now ? data.now * 1000 : Date.now();
  const status = (conn.state === "loading" ? "불러오는 중" : conn.state === "ok" ? `${new Date(now).toLocaleTimeString("ko-KR", { hour12: false })} 갱신` : conn.state === "lost" ? "서버 연결 끊김 · 다시 연결 중" : `서버 오류 · ${conn.msg || "응답 없음"}`);
  document.getElementById("overview-status").textContent = status;

  // 읽지 못한 원본은 해결로 보지 않고 경고로 남긴다
  const warnings = [
    ...(data?.scan_errors || []).map(path => ({ name: path, error: "탐색 폴더를 읽지 못했습니다. 이 폴더의 팀이 빠져 있을 수 있습니다" })),
    ...(data?.teams || []).filter(t => t.error).map(t => ({ name: t.team, error: t.error })),
    ...issueRows(issueData).filter(x => x.kind === "error").map(x => ({ name: x.teams.join(", ") || x.repo, error: `GitHub 조회 실패 · ${x.error}` })),
  ];
  reconcile(document.getElementById("overview-warnings"), warnings, x => `${x.name}:${x.error}`,
    x => `<span><b>${esc(x.name)}</b> · ${esc(x.error)}</span>`, "");

  // 읽음은 표시만 바꾼다. 목록에서 빠지는 것은 원본이 해결됐을 때뿐이다
  const all = attentionRows(data, issueData), isSeen = x => !!x.version && registry?.seen_requests?.[x.key] === x.version;
  const rows = [...all.filter(x => !isSeen(x)), ...all.filter(isSeen)];
  const unseen = all.filter(x => !isSeen(x)).length;
  document.getElementById("count-attention").textContent = unseen < all.length ? `${all.length} · 안 읽음 ${unseen}` : all.length;
  const list = document.getElementById("home-attention");
  list.onclick = e => {
    const key = e.target.closest("a") && e.target.closest("li")?.dataset.key, row = rows.find(x => x.key === key);
    if (row?.version && !isSeen(row)) globalThis.ProjectsView?.markSeen(row.key, row.version);
  };
  reconcile(list, rows, x => x.key,
    x => `<div class="request-row"><div><div class="muted"><b>${esc(x.project)}</b> ${esc(x.who)} <span class="request-type">${x.type}</span> ${waited(x.time, now)}${isSeen(x) ? " · 읽음" : ""}</div>
      <p${isSeen(x) ? ' style="font-weight:400"' : ""}>${esc(x.title || x.reasons[0])}</p>${x.title ? `<small>${esc(x.reasons.join(" · "))}</small>` : ""}</div>
      <div class="request-actions"><a class="ui-action" href="${esc(x.href)}"${x.external ? ' target="_blank" rel="noopener noreferrer"' : ""} aria-label="${esc(`${x.project} ${x.title || x.reasons[0]} ${x.action}`)}">${x.action}</a>${checkButton(x.check, "ui-action", `${x.project} ${x.title}`)}</div></div>`,
    !data ? (conn.state === "loading" ? "불러오는 중" : "확인 목록을 읽지 못했습니다.") : !issueData ? "GitHub 확인 중" : warnings.length ? "일부 원본을 읽지 못해 남은 항목이 있는지 알 수 없습니다." : noAttention(data, registry));

  // 처리한 확인 요청은 목록에서 빠져도 무엇이 왜 빠졌는지 볼 수 있게 남긴다
  const done = [...(data?.checks_done || [])].sort((a, b) => toMs(b.time) - toMs(a.time));
  document.getElementById("home-checked").hidden = !done.length;
  document.getElementById("count-checked").textContent = done.length;
  reconcile(document.getElementById("home-checked-list"), done, x => `${x.team}:${x.key}`,
    x => `<a class="sent-row" href="${esc(projectHref(x.team, { view: "mail", thread: x.thread }))}"><b>${esc(x.text)}</b><small>${esc(x.team)} · ${esc(x.from)} · ${esc(x.time)} · <span class="check-state">${esc(x.state)}</span></small></a>`, "");

  const sent = data?.sent || [];
  document.getElementById("home-sent-section").hidden = !sent.length;
  reconcile(document.getElementById("home-sent"), sent, x => `${x.team}:${x.id}`,
    x => `<a class="sent-row" href="${esc(projectHref(x.team, { view: "mail", thread: x.thread }))}"><b>${esc(x.title)}</b><small>${esc(x.team)} · ${esc(x.to.join(", "))}에게</small>${teamAPI().stagesHTML(x, data.now)}</a>`, "");

  const { favorites, recent } = pickProjects(registry);
  const unread = !registry ? "불러오는 중" : registry.error ? "등록 목록을 읽지 못했습니다." : "";
  reconcile(document.getElementById("home-favorites"), favorites, p => p.id,
    p => `<a class="tile" href="${esc(registeredHref(p.id))}">${mark(p)}<span><b>${esc(p.display_name)}</b><small>${p.exists === false ? "폴더 없음" : p.teams?.length ? "에이전트 연결됨" : "로컬 프로젝트"}</small></span><span aria-label="즐겨찾기">★</span></a>`,
    unread || noPicks(registry, "즐겨찾기한 프로젝트가 없습니다.", "목록에서 ☆ 누르기"));
  reconcile(document.getElementById("home-recent"), recent, p => p.id,
    p => `<a class="pick-row" href="${esc(registeredHref(p.id))}">${mark(p)}<span><b>${esc(p.display_name)}</b>${p.favorite ? ' <span aria-label="즐겨찾기">★</span>' : ""}</span><small>${esc(new Date(toMs(p.last_opened_at)).toLocaleString("ko-KR", { month: "long", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }))}</small></a>`,
    unread || noPicks(registry, "최근에 연 프로젝트가 없습니다.", "프로젝트 열기"));
}

const OverviewView = { checkButton, projectHref, linkFor, issueRows, attentionRows, pickProjects, registeredHref, render };
if (typeof module !== "undefined") module.exports = OverviewView;
else globalThis.OverviewView = OverviewView;
})();
