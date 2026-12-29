"use strict";
// 등록 프로젝트의 목록·상세·보관함, 추가 창, 탐색 경로 편집기. 저장과 검증은 모두 서버(/api/registry)가 한다.
(() => {
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const ICONS = {
  folder: ["폴더", '<path d="M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v10H3Z"/>'],
  terminal: ["터미널", '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3m6 0h4"/>'],
  globe: ["웹", '<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/>'],
  flask: ["실험", '<path d="M9 3h6m-5 0v7l-6 9c-.7 1.1 0 2 1.3 2h13.4c1.3 0 2-.9 1.3-2l-6-9V3M7 15h10"/>'],
  blocks: ["블록", '<rect x="3" y="3" width="8" height="8" rx="1.5"/><rect x="13" y="3" width="8" height="8" rx="1.5"/><rect x="3" y="13" width="8" height="8" rx="1.5"/><path d="M17 13v8m-4-4h8"/>'],
  bot: ["에이전트", '<rect x="3" y="7" width="18" height="13" rx="4"/><path d="M12 7V3m-2 0h4M8 12h.01M16 12h.01M9 16h6M1 11v5m22-5v5"/>'],
};

const href = id => `#/projects/${encodeURIComponent(id)}`;
const markHTML = p => `<span class="project-mark"><svg class="glyph" viewBox="0 0 24 24" aria-hidden="true">${(ICONS[p.icon] || ICONS.folder)[1]}</svg></span>`;
const stateText = p => p.exists === false ? "폴더 없음" : p.teams?.length ? "에이전트 연결됨" : "로컬 프로젝트";
const timeText = ts => ts ? new Date(ts * 1000).toLocaleString("ko-KR", { dateStyle: "medium", timeStyle: "short" }) : "아직 없음";
// data-do는 동작, data-key는 다시 그린 뒤 초점을 돌려줄 자리
const button = (act, label, { id = "", cls = "ui-action", key = `${act}:${id}`, attrs = "" } = {}) =>
  `<button type="button" class="${cls}" data-do="${act}" data-id="${esc(id)}" data-key="${esc(key)}" ${attrs}>${label}</button>`;
const input = (field, label, attrs = "") =>
  `<label class="field"><span>${label}</span><input data-field="${field}" data-key="field:${field}" autocomplete="off" spellcheck="false" ${attrs}></label>`;
const starHTML = p => button("favorite", p.favorite ? "★" : "☆", { id: p.id, cls: "ui-action icon-action",
  attrs: `aria-pressed="${!!p.favorite}" aria-label="${esc(p.display_name)} 즐겨찾기"` });

const failHTML = error => `<p class="form-error" role="alert">${esc(error)}</p><div class="row-actions">${button("reload", "다시 시도")}</div>`;

// 빈 화면의 다음 행동. 누르면 추천 후보가 있는지 보고 추가 창을 연다
const addButton = (key = "empty-add") => button("suggest-add", "프로젝트 추가", { key });

/** 보관한 프로젝트의 팀 이름. 팀 목록에서 뺄 때 쓴다. 등록 목록을 읽지 못했으면 아무것도 빼지 않는다. */
const archivedTeams = registry => new Set((registry?.projects || []).filter(p => p.archived_at).flatMap(p => p.teams || []));

function listHTML(projects, archived, hasArchived) {
  if (!projects.length) return `<p class="overview-empty">${archived ? "보관한 프로젝트가 없습니다. 지금 할 일은 없습니다."
    : hasArchived ? '등록한 프로젝트가 없습니다. 모두 보관함에 있습니다. <a href="#/archive">보관함 열기</a>'
      : `등록한 프로젝트가 없습니다. 폴더를 등록하면 여기에 보입니다. ${addButton()}`}</p>`;
  return `<ul class="rows">${projects.map(p => `<li class="pick-row">${markHTML(p)}<span><a href="${href(p.id)}" data-key="open:${esc(p.id)}"><b>${esc(p.display_name)}</b></a><br><small>${stateText(p)}</small></span>
    <span class="row-actions">${archived ? button("restore", "꺼내기", { id: p.id, attrs: `aria-label="${esc(p.display_name)} 꺼내기"` })
      + button("remove", "제거", { id: p.id, attrs: `aria-label="${esc(p.display_name)} 등록 제거"` })
      : starHTML(p) + button("archive", "보관", { id: p.id, attrs: `aria-label="${esc(p.display_name)} 보관"` })}</span></li>`).join("")}</ul>`;
}

const PROVIDERS = { "": "지정 안 함 (Claude Code로 동작)", claude: "Claude Code", codex: "Codex", antigravity: "Antigravity" };
const MODULES = { agent_team: "Agent Team", repo: "Git·이슈" };
const external = (url, text, key) => url ? `<a href="${esc(url)}" data-key="${esc(key)}" target="_blank" rel="noopener noreferrer">${text}</a>` : text;
const facts = rows => `<span class="facts-list">${rows.map(([k, v]) => `<span>${k}</span><span>${v}</span>`).join("")}</span>`;
const unknown = why => `<span class="muted">확인 불가 · ${why}</span>`;
const rowsHTML = (rows, none) => rows.length ? `<ul class="rows">${rows.map(r => `<li class="pick-row"><span></span><span>${r}</span></li>`).join("")}</ul>` : `<p class="overview-empty">${none}</p>`;

function stateHTML(p, info) {
  const last = info.last_activity;
  const on = Object.entries(MODULES).filter(([k]) => p.modules?.[k] !== false).map(([, v]) => v);
  const extra = (p.enabled_modules || []).filter(m => !MODULES[m]);
  return facts([["폴더", info.exists ? "있음" : "없음"],
    ["마지막 활동", last ? `${timeText(last.time)} · ${esc(last.source)}` : unknown("읽을 수 있는 커밋이나 메일이 없습니다")],
    ["활성 모듈", esc([...on, ...extra.map(m => `${m} (확인 불가)`)].join(", ") || "없음")]]);
}

function attentionHTML(p, info) {
  const issues = info.attention.issues;
  const rows = globalThis.OverviewView.attentionRows(info.attention.data, issues).map((x, i) =>
    `<small>${esc(x.project)} ${esc(x.who)} · ${x.type}</small><br>${x.external ? external(x.href, esc(x.title), `attention:${x.key}`)
      : `<a href="${esc(x.href)}" data-key="attention:${esc(x.key)}">${esc(x.title || x.reasons[0])}</a>`}`);
  const failed = [...issues.repositories.filter(r => r.error).map(r => r.error), ...info.attention.data.teams.filter(t => t.error).map(t => t.error)];
  if (!p.exists) failed.push("폴더를 찾을 수 없습니다");
  return rowsHTML(rows, failed.length ? "일부를 확인하지 못했습니다." : "확인할 항목이 없습니다.") + failed.map(e => `<p>${unknown(esc(e))}</p>`).join("");
}

function briefingHTML(p, info) {
  const b = info.briefing;
  return `${facts([["마지막 갱신", b ? timeText(b.created_at) : "아직 없음"]])}<div class="row-actions">
    ${b ? `<a class="ui-action" data-key="briefing" href="#/briefing/${encodeURIComponent(p.id)}?type=${encodeURIComponent(b.type)}">열기</a>` : ""}
    ${p.archived_at ? "" : '<button type="button" class="ui-action" data-explain data-key="explain" aria-haspopup="dialog">설명하기</button>'}</div>`;
}

const GIT_WHY = { missing: "폴더가 없습니다", no_repo: "git 저장소가 아닙니다", error: "git 조회에 실패했습니다" };
function gitHTML(p, info) {
  const g = info.git;
  if (g.status !== "ok") return `<p>${unknown(GIT_WHY[g.status] || "알 수 없는 상태")}</p>`;
  return facts([["브랜치", g.branch ? esc(g.branch) : "브랜치 없음"], ["커밋 안 한 변경", `${g.changed}개`], ["원격", g.remote ? "있음" : "원격이 없습니다"]])
    + rowsHTML(g.commits.map(c => `<code>${esc(c.hash)}</code> ${esc(c.subject)}<br><small>${timeText(Date.parse(c.time) / 1000)}</small>`), "커밋이 없습니다.");
}

const ISSUE_WHY = { missing: "폴더가 없습니다", no_repo: "git 저장소가 아닙니다", no_remote: "원격이 없습니다", not_connected: "GitHub 원격이 없습니다" };
function issuesHTML(p, info) {
  const x = info.issues;
  const at = x.checked_at ? `<p class="muted">확인 ${timeText(x.checked_at)}</p>` : "";
  if (x.status !== "connected") return `<p>${unknown(esc(x.error || ISSUE_WHY[x.status] || "조회에 실패했습니다"))}</p>${at}`;
  return `<p>열린 이슈 ${x.open.length}개</p>${rowsHTML(x.open.map(i => external(i.url, `#${i.number} ${esc(i.title)}`, `issue:${i.number}`)), "열린 이슈가 없습니다.")}${at}`;
}

// 공통 구역 목록. 모듈이 있는 줄은 그 모듈을 끄면 빠진다
const SECTIONS = [["상태", null, stateHTML], ["확인 필요", null, attentionHTML], ["브리핑", null, briefingHTML],
  ["Git", "repo", gitHTML], ["이슈", "repo", issuesHTML]];

function commonHTML(p, info) {
  if (!info) return '<p class="overview-empty">불러오는 중</p>';
  if (info.error) return `<p>${unknown(esc(info.error))}</p>`;
  return `<div class="common">${SECTIONS.filter(([, module]) => !module || p.modules?.[module] !== false).map(([name, , html]) =>
    `<section class="home-section"><div class="section-title"><h2>${name}</h2></div>${html(p, info)}</section>`).join("")}</div>`;
}

function settingsHTML(registry, drafts, error) {
  const rows = registry.projects.filter(p => !p.archived_at).map(p => {
    const d = drafts[p.id] || {}, provider = d.default_provider ?? p.default_provider ?? "";
    const names = PROVIDERS[provider] === undefined ? { ...PROVIDERS, [provider]: `${provider} (확인 불가)` } : PROVIDERS;
    const extra = (p.enabled_modules || []).filter(m => !MODULES[m]);
    return `<li><form data-form="settings" data-id="${esc(p.id)}"><h3>${esc(p.display_name)}</h3>
      <label class="field"><span>기본 AI 도구</span><select data-setting="default_provider" data-key="provider:${esc(p.id)}">${Object.entries(names).map(([k, v]) =>
        `<option value="${esc(k)}"${k === provider ? " selected" : ""}>${esc(v)}</option>`).join("")}</select></label>
      <fieldset><legend>모듈</legend>${Object.entries(MODULES).map(([k, v]) =>
        `<label><input type="checkbox" data-setting="${k}" data-key="${k}:${esc(p.id)}"${(d[k] ?? p.modules?.[k] !== false) ? " checked" : ""}> ${v}</label>`).join("")}</fieldset>
      ${extra.length ? `<p class="muted">${esc(extra.join(", "))} · 확인 불가 (그대로 둡니다)</p>` : ""}
      <div class="row-actions"><button class="ui-action primary" data-key="save:${esc(p.id)}" aria-label="${esc(p.display_name)} 설정 저장">저장</button></div></form></li>`;
  }).join("");
  return `<section class="settings-section"><h2>프로젝트 설정</h2><p class="muted">모듈을 끄면 상세 화면과 홈의 확인 필요에서 빠지고 조회하지 않습니다. 팀이나 파일을 멈추거나 지우지 않습니다.</p>
    ${error ? `<p class="form-error" role="alert">${esc(error)}</p>` : ""}${rows ? `<ul class="settings-config">${rows}</ul>` : `<p class="overview-empty">설정할 프로젝트가 없습니다. ${registry.projects.length
      ? '<a href="#/archive">보관함 열기</a>' : addButton("settings-add")}</p>`}</section>`;
}

// 팀이 없어도 되는 프로젝트라 경고 색 없이 이유만 적는다
function teamHTML(p) {
  if (p.modules?.agent_team === false) return '<p class="overview-empty">Agent Team 모듈을 꺼 두었습니다. <a href="#/settings">설정에서 켜기</a></p>';
  if (p.teams?.length) return `<ul class="rows">${p.teams.map(t => `<li class="pick-row"><a href="#/p/${encodeURIComponent(t)}">${esc(t)} 팀 열기</a></li>`).join("")}</ul>`;
  if (p.exists === false) return '<p class="overview-empty">폴더가 없어 팀을 확인할 수 없습니다.</p>';
  return `<p class="overview-empty">${p.mailbox ? "메일함은 있지만 연결되지 않았습니다. 같은 이름의 팀이 이미 있거나 서버를 --scan 없이 켠 경우입니다."
    : "이 프로젝트에 연결된 팀이 없습니다. 이 폴더에서 <code>agt init</code>을 실행하면 자동으로 연결됩니다."}</p>`;
}

function detailHTML(p, info) {
  return `<a class="crumb" href="#/projects" data-key="crumb"><i class="icon i-left" aria-hidden="true"></i>프로젝트</a><header class="page-head"><h1 tabindex="-1">${esc(p.display_name)}</h1><small>${p.archived_at ? "보관됨" : stateText(p)}</small></header>
    <code class="path-preview">${esc(p.canonical_path)}</code>
    ${p.exists === false ? '<p class="form-error">폴더를 찾을 수 없습니다. 옮기거나 지웠는지 확인하세요. 등록 정보는 그대로 있습니다.</p>' : ""}
    <p class="muted">최근 사용 ${timeText(p.last_opened_at)}</p>
    ${commonHTML(p, info)}
    <section class="home-section"><div class="section-title"><h2>연결된 에이전트 팀</h2></div>${teamHTML(p)}</section>
    <section class="home-section"><div class="section-title"><h2>표시 설정</h2></div>
      <form data-form="save" data-id="${esc(p.id)}">${input("display_name", "이름", 'maxlength="80" required')}
        <label class="field"><span>아이콘</span><select data-field="icon" data-key="field:icon">${Object.entries(ICONS).map(([k, [name]]) => `<option value="${k}">${name}</option>`).join("")}</select></label>
        <div class="row-actions"><button class="ui-action primary" data-key="save">저장</button>${starHTML(p)}
        ${p.archived_at ? button("restore", "꺼내기", { id: p.id, key: "shelf" }) : button("archive", "보관", { id: p.id, key: "shelf" })}</div></form></section>`;
}

function rootsHTML(registry, error) {
  const rows = (registry?.scan_roots || []).map(r => `<li class="pick-row"><span></span><span><code>${esc(r.path)}</code><br><small>${!r.exists ? "폴더 없음" : r.confirmed ? "사용 중" : "서버 실행 옵션에서 가져옴 · 추천에만 사용"}</small></span>
    ${r.confirmed ? button("remove-root", "제거", { id: r.path, attrs: `aria-label="${esc(r.path)} 제거"` }) : button("add-root", "사용", { id: r.path, attrs: `aria-label="${esc(r.path)} 사용"` })}</li>`).join("");
  return `<p class="muted">이 경로 아래의 폴더만 고르거나 입력해서 등록할 수 있습니다. 제거해도 이미 등록한 프로젝트는 그대로입니다.</p>
    ${rows ? `<ul class="rows">${rows}</ul>` : '<p class="overview-empty">탐색 경로가 없습니다. 프로젝트를 모아 둔 폴더를 아래에 입력하세요.</p>'}
    <form data-form="root">${input("root", "추가할 폴더의 절대 경로", 'placeholder="~/projects" required')}
    ${error ? `<p class="form-error" role="alert">${esc(error)}</p>` : ""}
    <div class="add-footer"><button class="ui-action primary" data-key="root-submit">경로 추가</button></div></form>`;
}

const MODES = { folder: "기존 프로젝트 폴더 선택", create: "새 프로젝트 생성", recommend: "자동 발견된 미등록 프로젝트 추천", roots: "자동 탐색 경로 설정" };

function folderHTML(registry, add) {
  const roots = registry.scan_roots.filter(r => r.confirmed);
  if (!roots.length) {
    const found = registry.scan_roots.filter(r => r.exists);
    return `<p>폴더를 찾아볼 탐색 경로를 먼저 정해야 합니다.</p>${found.map(r => `<code class="path-preview">${esc(r.path)}</code><div class="add-footer">${button("add-root", "이 경로 사용", { id: r.path, cls: "ui-action primary" })}</div>`).join("")}
      <div class="add-footer">${button("mode", "다른 경로 추가", { id: "roots", key: "to-roots" })}</div>`;
  }
  const at = add.listing;
  if (!at && add.busy) return "";   // 읽는 중에 보였다가 교체되면 그 사이의 선택이 사라진다
  const rows = !at ? "" : at.folders.map(f => `<li style="display:flex">${button("pick", `${esc(f.name)}${f.project_id ? ` <small>${f.archived ? "보관됨" : "등록됨"}</small>` : ""}`, { id: f.path, cls: "", attrs: `aria-pressed="${add.values.path === f.path}"` })}
    ${button("enter", "안쪽 보기", { id: f.relative, cls: "", attrs: `style="width:auto;flex:none;white-space:nowrap" aria-label="${esc(f.name)} 안쪽 보기"` })}</li>`).join("");
  return `${roots.length > 1 ? `<label class="field"><span>탐색 경로</span><select data-field="at" data-key="field:at">${roots.map(r => `<option value="${esc(r.path)}">${esc(r.path)}</option>`).join("")}</select></label>` : ""}
    ${at ? `<code class="path-preview">${esc(at.path)}</code>${at.parent === null ? "" : `<div class="row-actions">${button("enter", "상위 폴더", { id: at.parent, key: "up" })}</div>`}
      ${rows ? `<ul class="folder-list">${rows}</ul>` : '<p class="overview-empty">이 안에 폴더가 없습니다.</p>'}${at.truncated ? '<p class="muted">폴더가 많아 일부만 보입니다. 나머지는 경로를 직접 입력하세요.</p>' : ""}` : ""}
    <form data-form="register">${input("path", "선택한 폴더 또는 절대 경로 직접 입력", "required")}
    <div class="add-footer">${button("close", add.done ? "닫기" : "취소")}<button class="ui-action primary" data-key="submit">폴더 등록</button></div></form>`;
}

function createHTML(registry, add) {
  if (add.preview) return `<p>${add.half ? "폴더는 이미 있고 등록만 남았습니다. 등록할 이름:" : "아래 위치에 빈 폴더 하나를 만들고 등록합니다. 등록할 이름:"} <b>${esc(add.preview.display_name)}</b></p><code class="path-preview">${esc(add.preview.path)}</code>
    <div class="add-footer">${button("back", "뒤로")}${button("create", add.half ? "등록 다시 시도" : "이 위치에 만들기", { cls: "ui-action primary" })}</div>`;
  return `<p class="muted"><code>${esc(registry.create_root)}</code> 바로 아래에 빈 폴더를 만듭니다.</p>
    <form data-form="preview">${input("name", "폴더 이름", 'maxlength="80" required')}${input("display_name", "표시 이름 (비우면 폴더 이름)", 'maxlength="80"')}
    <div class="add-footer">${button("close", add.done ? "닫기" : "취소")}<button class="ui-action primary" data-key="submit">최종 경로 확인</button></div></form>`;
}

function recommendHTML(add) {
  if (!add.candidates) return "";
  const missed = add.unreadable?.length ? `<p class="form-error">읽지 못한 탐색 경로: ${esc(add.unreadable.join(", "))}</p>` : "";
  if (!add.candidates.length) return `${missed}<p class="overview-empty">새로 찾은 프로젝트가 없습니다. 다른 폴더에 있다면 ${button("mode", "탐색 경로 추가", { id: "roots", key: "no-found" })}</p>`;
  return `${missed}<ul class="rows">${add.candidates.map(c => `<li class="pick-row"><span></span><span><b>${esc(c.name)}</b><br><small>${esc(c.path)}</small></span>${button("register-found", "등록", { id: c.path, attrs: `aria-label="${esc(c.name)} 등록"` })}</li>`).join("")}</ul>`;
}

function dialogHTML(registry, add) {
  const body = !registry ? "" : registry.error ? failHTML(registry.error)
    : add.mode === "folder" ? folderHTML(registry, add) : add.mode === "create" ? createHTML(registry, add)
      : add.mode === "recommend" ? recommendHTML(add) : rootsHTML(registry);
  return `<div class="add-top"><h2 id="add-title" tabindex="-1">프로젝트 추가</h2>${button("close", "✕", { cls: "ui-action icon-action", key: "x", attrs: 'aria-label="프로젝트 추가 창 닫기"' })}</div>
    <ul class="add-options">${Object.entries(MODES).map(([k, name]) => `<li>${button("mode", name, { id: k, cls: "", attrs: `aria-pressed="${add.mode === k}"` })}</li>`).join("")}</ul>
    <div role="status">${add.busy || !registry ? '<p class="muted">처리하는 중</p>' : ""}${add.done ? `<p>${esc(add.done.text)} <a href="${href(add.done.id)}" data-key="done">${esc(add.done.name)} 열기</a></p>` : ""}</div>
    ${add.error ? `<p class="form-error" role="alert">${esc(add.error)}</p>` : ""}${body}`;
}

// ── DOM ──────────────────────────────────────────────────────────────────

let latest = null, page = null, box = null, opened = null, drafts = {}, pageError = "";   // pageError: 다음 저장이나 이동까지 남는다
let rootsBox = null, rootsError = "", rootsValues = {};
let dialog = null, trigger = null, add = null;

/** 내용이 같으면 그대로 두고, 바뀌면 다시 그린 뒤 입력값과 초점을 돌려준다. */
function paint(container, html, values) {
  if (container.painted !== html) {
    const active = container.contains(document.activeElement) ? document.activeElement : null;
    const key = active?.dataset.key, caret = active?.selectionStart != null ? [active.selectionStart, active.selectionEnd] : null;
    container.innerHTML = html;
    container.painted = html;
    if (active) {
      const next = [...container.querySelectorAll("[data-key]")].find(el => el.dataset.key === key) || container.querySelector('[tabindex="-1"]');
      next?.focus({ preventScroll: true });
      fill(container, values);
      if (caret && next?.tagName === "INPUT") next.setSelectionRange(...caret);
      return;
    }
  }
  fill(container, values);
}

function fill(container, values) {
  for (const el of container.querySelectorAll("[data-field]")) {
    const value = values[el.dataset.field];
    if (value !== undefined && el.value !== value) el.value = value;
  }
}

async function get(path) {
  const response = await fetch(`/api/registry${path}`, { cache: "no-store" });
  if (response.status === 401) globalThis.toLogin?.();
  const data = await response.json();
  if (data.error) throw Object.assign(new Error(data.error), { data });
  return data;
}

async function load() {
  try { latest = await get(""); }
  catch (e) { latest = { error: e.data ? e.message : "서버에 연결하지 못했습니다." }; }
  return latest;
}

async function post(action, body) {
  if (!latest?.token) await load();
  let response, data;
  try {
    response = await fetch(`/api/registry/${action}`, { method: "POST", body: JSON.stringify(body),
      headers: { "Content-Type": "application/json", "X-Control-Token": latest.token || "" } });
    data = await response.json();
  } catch { throw new Error("서버에 연결하지 못했습니다. 다시 시도하세요."); }
  if (response.status === 401) globalThis.toLogin?.();
  if (response.status === 403) await load();   // 서버가 다시 시작돼 토큰이 바뀌었으면 다음 시도에서 맞는다
  if (!response.ok) throw Object.assign(new Error(data.error || "요청을 처리하지 못했습니다."), { data });
  return data;
}

const changed = () => { pageError = ""; document.dispatchEvent(new CustomEvent("registry:changed")); };

function render(container, state) {
  box = container;
  page = state;
  if (state.registry) latest = state.registry;
  paintPage();
}

function paintPage() {
  if (!box || !page) return;
  const { registry } = page;
  const head = title => `<header class="page-head"><h1 tabindex="-1">${title}</h1></header>`;
  const alert = pageError ? `<p class="form-error" role="alert">${esc(pageError)}</p>` : "";
  const title = page.page === "archive" ? "보관함" : "프로젝트";
  if (!registry) return paint(box, `${head(title)}<p class="overview-empty">불러오는 중</p>`, {});
  if (registry.error) return paint(box, `${head(title)}${failHTML(registry.error)}`, {});
  if (page.page !== "project") {
    const archived = page.page === "archive";
    return paint(box, head(title) + alert + listHTML(registry.projects.filter(p => !!p.archived_at === archived), archived, registry.projects.some(p => p.archived_at)), {});
  }
  const p = registry.projects.find(x => x.id === page.id);
  if (!p) return paint(box, `${head(title)}<p class="overview-empty">등록된 프로젝트를 찾을 수 없습니다. <a href="#/projects">목록으로</a></p>`, {});
  paint(box, alert + detailHTML(p, page.info), { display_name: p.display_name, icon: p.icon, ...drafts });
  if (opened !== p.id) {   // 주소로 들어온 한 번만. 재조회와 다시 그리기는 최근 사용이 아니다
    opened = p.id;
    if (!p.archived_at && p.exists !== false) post("opened", { id: p.id }).then(changed).catch(e => { if (page.id === p.id) { pageError = e.message; paintPage(); } });
  }
}

function renderRoots(container, registry) {
  rootsBox = container;
  if (registry) latest = registry;
  const body = !registry ? '<p class="overview-empty">불러오는 중</p>' : registry.error ? failHTML(registry.error) : rootsHTML(registry, rootsError);
  paint(container, `<section class="settings-section"><h2 tabindex="-1">${MODES.roots}</h2>${body}</section>`, rootsValues);
}

let settingsBox = null, settingsDrafts = {}, settingsError = "";
function renderSettings(container, registry) {
  settingsBox = container;
  if (registry) latest = registry;
  paint(container, registry?.projects ? settingsHTML(registry, settingsDrafts, settingsError) : "", {});
}

const markOpened = id => post("opened", { id }).then(changed, () => {});

function paintDialog() {
  if (dialog?.open) paint(dialog, dialogHTML(latest, add), add.values);
}

/** 창을 닫거나 다른 항목으로 옮긴 뒤 늦게 온 응답은 버린다. 쓰는 중에는 겹쳐 보내지 않고, 읽는 중이면 새 동작이 대신한다. */
async function run(work, reading = false) {
  if (add.busy && !add.reading) return;
  const mine = add = { ...add, values: { ...add.values }, busy: true, reading, error: "", done: null };
  paintDialog();
  try { await work(mine); }
  catch (e) {
    mine.error = e.message;
    if (e.data?.created_path) mine.half = true;
  }
  mine.busy = false;
  if (mine === add) paintDialog();
}

function setMode(mode, keep = false) {
  add = keep ? { ...add, error: "" } : { mode, values: {} };   // 다시 읽을 때는 입력값과 만들던 폴더를 잃지 않는다
  if (latest?.projects && (mode === "create" || mode === "roots")) return paintDialog();   // 더 읽을 것이 없으면 바로 입력을 받는다
  return run(async mine => {
    await load();
    if (latest.error) return;
    const root = latest.scan_roots.find(r => r.confirmed);
    if (mode === "folder" && root) await browse(mine, root.path, "");
    if (mode === "recommend") Object.assign(mine, await get("/candidates"));
  }, true);
}

async function browse(mine, root, relative) {
  mine.values.at = root;
  mine.listing = null;
  mine.listing = await get(`/folders?${new URLSearchParams({ root, path: relative })}`);
}

async function register(mine, path, candidate) {
  const { status, project } = await post("register", { path, candidate });
  const linked = project.teams?.length ? ` 팀 ${project.teams.join(", ")}을(를) 연결했습니다.` : "";
  mine.done = { id: project.id, name: project.display_name,
    text: { registered: "등록했습니다.", existing: "이미 등록된 폴더입니다.", archived: "보관함에 있는 폴더입니다. 열어서 꺼낼 수 있습니다." }[status] + linked };
  changed();
}

function openAdd(from, mode = "folder") {
  trigger = from;
  if (!dialog) {
    dialog = document.createElement("dialog");
    dialog.className = "add-dialog";
    dialog.setAttribute("aria-labelledby", "add-title");
    dialog.addEventListener("keydown", e => { if (e.key === "Escape") e.stopPropagation(); });   // 뒤에 열린 팀 상세 패널까지 닫지 않는다
    dialog.addEventListener("close", () => {
      add = { values: {} };
      if (document.activeElement === document.body) trigger?.focus();   // 보통은 브라우저가 돌려준다. 그새 옮긴 초점은 빼앗지 않는다
    });
    document.body.append(dialog);
  }
  if (!dialog.open) dialog.showModal();
  setMode(mode);
  dialog.querySelector(`[data-key="mode:${mode}"]`)?.focus();
}

/** 빈 화면에서 여는 추가 창. 추천할 후보가 있으면 추천 탭부터 보인다. */
async function suggestAdd(from) {
  let found = false;
  try { found = (await get("/candidates")).candidates.length > 0; } catch { /* 창이 이유를 다시 보인다 */ }
  openAdd(from, found ? "recommend" : "folder");
}

const inDialog = el => !!dialog?.contains(el);

/** 탐색 경로는 설정 화면과 추가 창이 같은 편집기를 쓴다. */
async function editRoot(el, action, path) {
  if (inDialog(el)) {
    const mode = add.mode;
    await run(async mine => {
      await post(action, { path });
      mine.values.root = "";
      changed();
      await load();
    });
    if (mode === "folder" && add.mode === mode && !add.error) await setMode("folder");
    return;
  }
  rootsError = "";
  try {
    await post(action, { path });
    rootsValues = { root: "" };
    changed();
  } catch (e) {
    rootsError = e.message;
    renderRoots(rootsBox, latest);
  }
}

async function edit(action, body) {
  pageError = "";
  try { await post(action, body); changed(); return true; }
  catch (e) { pageError = e.message; paintPage(); return false; }
}

const DO = {
  check: async el => {
    el.disabled = true;
    try {
      await post("check", { key: el.dataset.id });
      document.dispatchEvent(new CustomEvent("team:changed"));   // 목록은 서버가 다시 계산한다
    } catch (e) {
      el.disabled = false;
      el.textContent = "저장 못 함 · 다시";
      el.title = e.message;
    }
  },
  "suggest-add": el => suggestAdd(el),
  favorite: el => edit("update", { id: el.dataset.id, favorite: el.getAttribute("aria-pressed") !== "true" }),
  archive: el => edit("archive", { id: el.dataset.id }),
  restore: el => edit("restore", { id: el.dataset.id }),
  remove: el => {
    const name = latest?.projects?.find(p => p.id === el.dataset.id)?.display_name || "이 프로젝트";
    if (confirm(`${name}의 등록을 제거할까요?\n\n· 프로젝트 폴더와 파일, 메일함, 저장한 브리핑 파일은 지우지 않습니다.\n· 여기서 정한 이름, 즐겨찾기, 설정은 사라집니다.\n· 다시 등록해도 지난 브리핑은 이어지지 않습니다.\n· 팀 메일함이 있고 탐색 경로 아래에 있으면 자동 추천에 다시 나옵니다. 탐색 폴더 밖이면 팀 연결이 끊깁니다.`))
      return edit("remove", { id: el.dataset.id });
  },
  "add-root": el => editRoot(el, "add-root", el.dataset.id),
  "remove-root": el => editRoot(el, "remove-root", el.dataset.id),
  reload: el => { changed(); if (inDialog(el) && (!add.busy || add.reading)) setMode(add.mode, true); },
  close: () => dialog.close(),
  mode: el => setMode(el.dataset.id),
  pick: el => { add.values.path = el.dataset.id; paintDialog(); },
  enter: el => run(mine => browse(mine, mine.values.at, el.dataset.id), true),
  back: () => { add.preview = add.half = null; add.error = ""; paintDialog(); },
  "register-found": el => run(async mine => {
    await register(mine, el.dataset.id, true);
    Object.assign(mine, await get("/candidates"));
  }),
  create: () => run(async mine => {
    const { project } = await post("create", { confirm: mine.preview.confirm });
    mine.preview = mine.half = null;
    mine.values = { name: "", display_name: "" };
    mine.done = { id: project.id, name: project.display_name, text: "폴더를 만들고 등록했습니다." };
    changed();
  }),
};

const FORMS = {
  register: () => run(async mine => {
    await register(mine, mine.values.path);
    mine.values.path = "";   // 방금 등록한 폴더를 다시 누르지 않게
    if (mine.values.at) await browse(mine, mine.values.at, mine.listing?.relative || "");
  }),
  preview: () => run(async mine => {
    mine.preview = await post("create-preview", { name: mine.values.name, display_name: mine.values.display_name?.trim() || undefined });
  }),
  root: form => editRoot(form, "add-root", form.querySelector("input").value),
  settings: async form => {
    const id = form.dataset.id, value = name => form.querySelector(`[data-setting="${name}"]`);
    settingsError = "";
    try {
      await post("settings", { id, default_provider: value("default_provider").value || null,
        modules: Object.fromEntries(Object.keys(MODULES).map(k => [k, value(k).checked])) });
      delete settingsDrafts[id];
      changed();
    } catch (e) {
      settingsError = e.message;
      renderSettings(settingsBox, latest);
    }
  },
  save: async form => {
    const id = form.dataset.id, sent = { ...drafts };
    if (await edit("update", { id, ...sent }) && page.id === id) {
      for (const k in sent) if (drafts[k] === sent[k]) delete drafts[k];   // 저장하는 사이에 더 친 글자는 남긴다
    }
  },
};

/** 확인 필요 요청을 읽음으로 남긴다. 실패하면 안 읽음으로 남을 뿐이라 원본을 여는 일을 막지 않는다. */
const markSeen = (key, version) => post("seen", { key, version }).then(changed, () => {});

const ProjectsView = { render, renderSettings, markOpened, settingsHTML, markSeen, openAdd, suggestAdd, renderRoots, markHTML, listHTML, archivedTeams, detailHTML, dialogHTML };
if (typeof module !== "undefined") module.exports = ProjectsView;
else {
  globalThis.ProjectsView = ProjectsView;
  document.addEventListener("click", e => {
    if (inDialog(e.target) && e.target.closest("a[href]")) return dialog.close();
    const el = e.target.closest("[data-do]");
    if (el) DO[el.dataset.do](el);
  });
  document.addEventListener("submit", e => {
    const fn = FORMS[e.target.dataset.form];
    if (fn) { e.preventDefault(); fn(e.target); }
  });
  document.addEventListener("input", e => {
    const setting = e.target.dataset.setting;
    if (setting) {
      const id = e.target.closest("form").dataset.id;
      (settingsDrafts[id] ||= {})[setting] = e.target.type === "checkbox" ? e.target.checked : e.target.value;
      return;
    }
    const field = e.target.dataset.field;
    if (!field) return;
    if (inDialog(e.target)) {
      if (field === "at") run(mine => browse(mine, e.target.value, ""), true);
      else add.values[field] = e.target.value;
    } else (field === "root" ? rootsValues : drafts)[field] = e.target.value;
  });
  window.addEventListener("hashchange", () => { opened = null; drafts = {}; pageError = ""; rootsError = ""; rootsValues = {}; });
}
})();
