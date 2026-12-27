"use strict";
// 시작, 라우팅, 이벤트 처리와 주기 갱신만 둔다. 화면은 각 View에 위임한다.

const View = typeof module !== "undefined" ? require("./views/agent-team.js") : globalThis.AgentTeamView;
const Overview = typeof module !== "undefined" ? require("./views/overview.js") : globalThis.OverviewView;
const Settings = typeof module !== "undefined" ? require("./views/settings.js") : globalThis.SettingsView;
const ui = View.ui;
const $ = View.$;
const focusOn = View.focusOn;
const target = View.target;

function parseRoute(hash = (typeof location !== "undefined" ? location.hash : "")) {
  const raw = String(hash || "").replace(/^#/, "");
  const project = (team, query = "") => {
    const params = new URLSearchParams(query);
    const view = params.get("view");
    return { page: "project", team, view: ["mail", "graph", "log", "report"].includes(view) ? view : "mail",
      thread: params.get("thread"), agent: params.get("agent") };
  };
  const shell = (page, id) => ({ page, team: null, view: "mail", thread: null, agent: null, ...(id ? { id } : {}) });
  if (!raw || ["/", "/home", "/overview"].includes(raw)) return shell("home");
  if (raw.startsWith("team=")) {
    const team = new URLSearchParams(raw).get("team");
    return team ? project(team) : { page: "invalid", team: null, view: "mail", thread: null, agent: null };
  }
  const split = raw.indexOf("?");
  const path = split < 0 ? raw : raw.slice(0, split);
  const query = split < 0 ? "" : raw.slice(split + 1);
  if (["/projects", "/usage", "/archive", "/settings"].includes(path)) return shell(path.slice(1));
  const briefing = /^\/briefing\/([^/]+)$/.exec(path);
  if (briefing) {
    const params = new URLSearchParams(query), type = params.get("type");
    try {
      return { ...shell("briefing", decodeURIComponent(briefing[1])), report: params.get("report"),
        type: ["progress", "program", "architecture", "changes", "next"].includes(type) ? type : "progress" };
    } catch { return shell("invalid"); }
  }
  // #/project/<id>가 상세 주소다. 예전 #/projects/<id>도 같은 화면이다
  const registered = /^\/projects?\/([^/]+)$/.exec(path);
  if (registered) {
    try { return { ...shell("registered", decodeURIComponent(registered[1])), ...(new URLSearchParams(query).get("tab") === "common" ? { tab: "common" } : {}) }; }
    catch { return shell("invalid"); }
  }
  const match = /^\/p\/([^/]+)$/.exec(path);
  if (match) {
    try { return project(decodeURIComponent(match[1]), query); }
    catch { return { page: "invalid", team: null, view: "mail", thread: null, agent: null }; }
  }
  return { page: "invalid", team: null, view: "mail", thread: null, agent: null };
}

let route = parseRoute();
let projectData = null, overviewData = null, settingsData = null, issuesData = null;
let conn = { state: "loading" }, timer, turn = 0;
let projectList = [];
let issueRequestedAt = 0, issueRequest = null;
let registryData = null, registryTurn = 0;
let usageData = null, usageRequestedAt = 0, usageRequest = null;
let mailRequest = 0;
let routePanelResolved = false;
let registryReady = null, info = null, infoRequest = "";

function syncTeams() {
  const list = $("team-list");
  const existing = new Map([...list.children].map(row => [row.dataset.team, row]));
  const wanted = [];
  const archived = globalThis.ProjectsView?.archivedTeams(registryData);
  for (const p of registryData ? projectList : []) {
    if (archived?.has(p.team)) continue;
    let row = existing.get(p.team);
    if (!row) {
      row = document.createElement("li");
      row.dataset.team = p.team;
      row.innerHTML = '<a class="nav-item nav-project"></a>';
    }
    const link = row.firstElementChild;
    const href = Overview.projectHref(p.team);
    if (link.getAttribute("href") !== href) link.setAttribute("href", href);
    if (link.textContent !== p.team) link.textContent = p.team;
    wanted.push(row);
    existing.delete(p.team);
  }
  for (const row of existing.values()) row.remove();
  if (!wanted.length) {
    const row = document.createElement("li");
    row.className = "overview-empty";
    row.textContent = conn.state === "loading" || (conn.state === "ok" && !registryData) ? "불러오는 중" : conn.state === "ok" ? "찾은 팀이 없습니다. " : "팀 목록을 읽지 못했습니다.";
    if (conn.state === "ok" && registryData) {
      // 팀은 있는데 모두 보관한 것과 정말 없는 것은 할 일이 다르다
      if (archived?.size && projectList.length) row.append(Object.assign(document.createElement("a"), { href: "#/archive", textContent: "보관함 보기" }));
      else row.append("등록한 프로젝트 폴더에서 agt init을 실행하면 자동으로 연결됩니다.");
    }
    wanted.push(row);
  }
  wanted.forEach((row, i) => {
    if (list.children[i] !== row) list.insertBefore(row, list.children[i] || null);
  });
}

const PAGES = {
  home: ["home", "홈"], invalid: ["home", "홈"], usage: ["usage-page", "사용량"], settings: ["settings", "설정"],
  projects: ["projects-page", "프로젝트"], registered: ["projects-page", "프로젝트"], archive: ["projects-page", "보관함"],
  project: ["detail", "프로젝트"], briefing: ["briefing-page", "설명하기"],
};

function renderUsage(id, compact) {
  const box = $(id);
  if (!globalThis.UsageView) { box.textContent = "사용량 화면을 불러오지 못했습니다."; return; }
  const off = compact ? globalThis.UsageView.hidden().join() : "";
  if (box.usageData === usageData && box.usageOff === off) return;   // 3초 갱신마다 다시 그리지 않는다
  box.usageData = usageData;
  box.usageOff = off;
  globalThis.UsageView.render(box, usageData, { compact });
}

function renderSearch() {
  const query = $("search-input").value.trim().toLowerCase();
  const list = $("search-results");
  list.hidden = !query;
  const found = Overview.pickProjects(registryData).active.filter(p => String(p.display_name).toLowerCase().includes(query));
  list.replaceChildren(...(found.length ? found : [null]).map(p => {
    const row = document.createElement("li"), el = document.createElement(p ? "a" : "span");
    el.className = "pick-row";
    el.textContent = p ? p.display_name : !registryData ? "불러오는 중" : registryData.error ? "등록 목록을 읽지 못했습니다." : "일치하는 등록 프로젝트가 없습니다.";
    if (p) el.href = Overview.registeredHref(p.id);
    row.append(el);
    return row;
  }));
}

function renderConnection() {
  const seen = projectData?.now || overviewData?.now;
  const suffix = seen ? ` · ${new Date(seen * 1000).toLocaleTimeString("ko-KR", { hour12: false })} 값 표시 중` : "";
  const text = conn.state === "loading" ? "불러오는 중" : conn.state === "ok" ? `연결됨${suffix}`
    : conn.state === "lost" ? `서버 연결 끊김, 다시 연결 중${suffix} · 계속되면 SSH에서 bash dashboard/boot.sh` : `서버 오류: ${conn.msg}${suffix}`;
  const el = $("conn"), dot = document.createElement("span");
  dot.className = "dot";
  el.className = `conn ${conn.state}`;
  el.replaceChildren(dot, document.createTextNode(text));
}

const ownerOf = team => registryData?.projects?.find(p => p.teams?.includes(team));
const agentTeamOff = () => route.page === "project" && ownerOf(route.team)?.modules?.agent_team === false;

// 등록 프로젝트의 팀 화면과 공통 화면을 오가는 탭. 팀이 없거나 모듈을 껐으면 없다
function renderTabs() {
  const p = route.page === "project" ? ownerOf(route.team) : route.page === "registered" ? registryData?.projects?.find(x => x.id === route.id) : null;
  const teams = p && p.modules?.agent_team !== false ? p.teams || [] : [];
  const bar = $("project-tabs");
  bar.hidden = !teams.length;
  const links = teams.length ? [...teams.map(t => [teams.length > 1 ? `Agent Team · ${t}` : "Agent Team", Overview.projectHref(t), route.team === t]),
    ["프로젝트 정보", `#/project/${encodeURIComponent(p.id)}?tab=common`, route.page === "registered"]] : [];
  const key = JSON.stringify(links);
  if (bar.painted === key) return;
  bar.painted = key;
  bar.replaceChildren(...links.map(([text, href, here]) => {
    const a = Object.assign(document.createElement("a"), { textContent: text, href, className: here ? "on" : "" });
    if (here) a.setAttribute("aria-current", "page");
    return a;
  }));
}

/** 팀이 있는 등록 프로젝트의 상세 주소는 지금처럼 팀 화면부터 연다. */
function openTeamFirst() {
  if (route.page !== "registered" || route.tab) return false;
  const p = registryData?.projects?.find(x => x.id === route.id);
  if (!p?.teams?.length || p.archived_at || p.modules?.agent_team === false) return false;
  globalThis.ProjectsView?.markOpened(p.id);
  location.replace(Overview.projectHref(p.teams[0]));
  return true;
}

function loadInfo(id) {
  if (infoRequest === id) return;
  infoRequest = id;
  getJSON(`/api/project?id=${encodeURIComponent(id)}`).catch(() => ({ error: "서버에 연결하지 못했습니다." })).then(data => {
    infoRequest = "";
    info = { id, data };
    if (route.page === "registered" && route.id === id) render();
  });
}

function render() {
  if (openTeamFirst()) return;
  const off = agentTeamOff();
  const [main, name] = PAGES[route.page];
  document.body.classList.toggle("detail", route.page === "project");
  for (const id of new Set(Object.values(PAGES).map(page => page[0]))) $(id).hidden = id !== main || (off && id === "detail");
  $("module-off").hidden = !off;
  renderTabs();
  const nav = { home: "home", invalid: "home", registered: "projects", project: "projects",
    briefing: route.id === "workspace" ? "home" : "projects" }[route.page] || route.page;
  for (const key of ["home", "projects", "usage", "archive", "settings"]) {
    const link = $(`nav-${key}`);
    if (key === nav) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  }
  if (route.page !== "briefing") globalThis.BriefingView?.leave();
  if (route.page === "project") {
    if (!off) View.render(projectData, conn, route.team);
    else document.body.classList.remove("detail");
    return;
  }

  document.title = `${name} · Control Center`;
  document.body.classList.toggle("stale", !!(route.page === "settings" ? settingsData : overviewData) && conn.state !== "ok");
  renderConnection();
  if (route.page === "home") {
    Overview.render(overviewData, issuesData, registryData, conn);
    renderUsage("home-usage", true);
  } else if (route.page === "invalid") {
    Overview.render(null, issuesData, registryData, { state: "error", msg: "주소가 올바르지 않습니다." });
  } else if (route.page === "usage") renderUsage("usage-view", false);
  else if (route.page === "briefing") globalThis.BriefingView?.show($("briefing-view"), route);
  else if (route.page === "settings") Settings.render(settingsData, conn, registryData);
  else {
    $("teams-section").hidden = route.page !== "projects";
    syncTeams();
    if (globalThis.ProjectsView) {
      globalThis.ProjectsView.render($("projects-view"), { page: route.page === "registered" ? "project" : route.page, id: route.id || null, registry: registryData, conn,
        info: info && info.id === route.id ? info.data : null });
    } else $("projects-view").textContent = "프로젝트 화면을 불러오지 못했습니다.";
  }
}

// 원격 모드에서 로그인이 풀렸다. 로그인 뒤 돌아올 수 있게 해시만 넘긴다
function toLogin() { location.replace(`/login?expired${location.hash}`); }

async function getJSON(url) {
  const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(45000) });
  if (response.status === 401) toLogin();
  return response.json();
}

function loadIssues() {
  if (issueRequest || Date.now() - issueRequestedAt < 60000) return;
  issueRequestedAt = Date.now();
  issueRequest = getJSON("/api/issues").then(data => { issuesData = data; })
    .catch(() => { issuesData = { repositories: [{ repo: "", teams: [], issues: [], error: "GitHub 조회에 실패했습니다" }] }; })
    .finally(() => {
      issueRequest = null;
      if (parseRoute().page === "home") render();
    });
}

function loadRegistry() {
  const mine = ++registryTurn;
  return registryReady = getJSON("/api/registry").catch(() => null).then(data => {
    if (mine !== registryTurn) return registryReady;   // 더 새 요청이 있으면 그것까지 기다린다
    // 실패하면 예전 값을 버려 오류 화면이 되고, 그동안 화면에서 쓰기를 할 수 없다
    registryData = data?.projects ? data : { error: data?.error || "서버 연결 끊김" };
    if (route.page !== "project") { render(); renderSearch(); }
    else if (agentTeamOff()) render();
  });
}

function loadUsage() {
  if (usageRequest || Date.now() - usageRequestedAt < 60000) return;
  usageRequestedAt = Date.now();
  usageRequest = getJSON("/api/usage").catch(() => null).then(data => {
    usageRequest = null;
    usageData = data?.providers ? data : { providers: [], error: data?.error || "사용량 조회에 실패했습니다" };
    if (route.page === "home" || route.page === "usage") render();
  });
}

async function tick() {
  clearTimeout(timer);
  const mine = ++turn, hash = location.hash, current = parseRoute(hash);
  if (current.page === "invalid") { render(); return; }
  if (current.page !== "home" && current.page !== "project") {
    if (current.page === "usage") loadUsage();
    if (current.page === "registered") loadInfo(current.id);
    let data = null;
    try { data = await getJSON("/api/settings"); } catch { /* connection state below */ }
    if (mine !== turn || hash !== location.hash) return;
    settingsData = data;
    if (!data) conn = { state: "lost" };
    else if (data.error) conn = { state: "error", msg: data.error };
    else { conn = { state: "ok" }; projectList = data.projects; }
    render();
    timer = setTimeout(() => { loadRegistry(); tick(); }, current.page === "usage" ? 60000 : 30000);
    return;
  }

  if (current.page === "project") {
    await registryReady;   // 끈 모듈은 조회하지 않는다. 화면을 옮긴 직후에는 새 등록 정보를 기다린다
    if (mine !== turn || hash !== location.hash) return;
    if (agentTeamOff()) {
      render();
      timer = setTimeout(() => { loadRegistry(); tick(); }, 30000);
      return;
    }
  }

  const url = current.page === "project"
    ? `/api/state?team=${encodeURIComponent(current.team)}${current.thread ? `&thread=${encodeURIComponent(current.thread)}` : ""}`
    : "/api/overview";
  let data = null;
  try { data = await getJSON(url); } catch { /* connection state below */ }
  if (mine !== turn || hash !== location.hash) return;
  if (!data) conn = { state: "lost" };
  else if (data.error) conn = { state: "error", msg: data.error };
  else {
    conn = { state: "ok" };
    if (current.page === "project") {
      const selectedId = ui.panel?.kind === "mail" ? ui.panel.id : null;
      const selectedMail = selectedId && projectData?.report_mail?.id === selectedId ? projectData.report_mail : null;
      const selectedMailLoading = selectedId && projectData?.report_mail_loading === selectedId ? selectedId : null;
      const selectedMailError = selectedId && projectData?.report_mail_error ? projectData.report_mail_error : null;
      projectData = data;
      if (selectedMail) projectData.report_mail = selectedMail;
      else if (selectedMailLoading) projectData.report_mail_loading = selectedMailLoading;
      else if (selectedMailError) projectData.report_mail_error = selectedMailError;
      if (current.thread && !routePanelResolved) {
        const selected = data.threads?.find(thread => thread.id === current.thread || thread.replies.some(reply => reply.id === current.thread));
        if (selected) ui.panel = { kind: "thread", id: selected.id };
        routePanelResolved = true;
      }
    }
    else { overviewData = data; projectList = data.teams; }
  }
  render();
  if (current.page === "home") { loadIssues(); loadUsage(); if (registryData?.error) loadRegistry(); }
  timer = setTimeout(tick, 3000);
}

function navigate(event) {
  Report.reset();
  mailRequest++;
  route = parseRoute();
  routePanelResolved = false;
  turn++;
  conn = { state: "loading" };
  projectData = null;
  ui.view = route.view;
  ui.filter = "all";
  ui.query = "";
  if (typeof document !== "undefined" && $("mail-query")) $("mail-query").value = "";
  if (route.page === "usage") usageRequestedAt = 0;   // 방금 쓴 호출이 보이게. 한도는 서버가 5분 캐시한다
  ui.panel = route.thread ? { kind: "thread", id: route.thread } : route.agent ? { kind: "agent", id: route.agent } : null;
  $("search-input").value = "";
  $("search-results").hidden = true;
  render();
  // 링크로 화면을 바꿔 초점 둘 곳이 사라졌을 때만 main으로 옮긴다. 첫 로드, 입력 중, 열린 창은 건드리지 않는다
  const active = document.activeElement;
  if (event && !document.querySelector("dialog[open]") && (!active || active === document.body || active.closest("[hidden]"))) {
    $(PAGES[route.page][0]).focus({ preventScroll: true });
  }
  window.scrollTo(0, 0);
  loadRegistry();
  tick();
}

/** 지금 보는 화면의 프로젝트. 등록되지 않은 팀이면 null */
function explainTarget() {
  if (route.page === "registered" || route.page === "briefing") return route.id;
  if (route.page !== "project") return "workspace";
  return registryData?.projects?.find(p => !p.archived_at && p.teams?.includes(route.team))?.id || null;
}

function resizePanel(px) {
  $("columns").style.setProperty("--panel-w", `${px}px`);
  $("resizer").setAttribute("aria-valuenow", Math.round(100 * $("panel").offsetWidth / $("columns").offsetWidth));
}

function closePanel() {
  const panel = ui.panel;
  ui.panel = null;
  render();
  if (panel) focusOn($("detail"), panel.kind, panel.id);
}

function toggle(kind, id) {
  ui.panel = ui.panel?.kind === kind && ui.panel.id === id ? null : { kind, id };
}

async function openReportMail(id) {
  const messageId = String(id || "").startsWith("mail:") ? String(id).slice(5) : String(id || "");
  if (!projectData || route.page !== "project" || !/^MSG-\d{4,6}$/.test(messageId)) return;
  if (ui.panel?.kind === "mail" && ui.panel.id === messageId) {
    mailRequest++;
    ui.panel = null;
    render();
    return;
  }
  const local = (projectData.threads || []).flatMap(thread => [thread, ...(thread.replies || [])]).find(message => message.id === messageId);
  const mine = ++mailRequest, team = route.team;
  ui.panel = { kind: "mail", id: messageId };
  projectData = { ...projectData, report_mail: local || null, report_mail_loading: local ? null : messageId, report_mail_error: null };
  render();
  if (local) return;
  try {
    const data = await getJSON(`/api/mail?team=${encodeURIComponent(team)}&id=${encodeURIComponent(messageId)}`);
    if (mine !== mailRequest || route.page !== "project" || route.team !== team || ui.panel?.id !== messageId) return;
    projectData = { ...projectData, report_mail: data.message || null, report_mail_loading: null,
                    report_mail_error: data.error || (!data.message ? "메일을 찾을 수 없습니다." : null) };
    render();
  } catch {
    if (mine !== mailRequest || route.team !== team || ui.panel?.id !== messageId) return;
    projectData = { ...projectData, report_mail: null, report_mail_loading: null, report_mail_error: "메일을 불러오지 못했습니다." };
    render();
  }
}

const ACTIONS = {
  view: id => {
    if (ui.view === "report" && id !== "report") {
      Report.reset();
      mailRequest++;
      if (ui.panel?.kind === "mail") ui.panel = null;
    }
    ui.view = id;
  },
  filter: id => { ui.view = "mail"; ui.filter = id; },
  "clear-search": () => { ui.query = $("mail-query").value = ""; $("mail-query").focus(); },
  message: id => { ui.panel = { kind: "agent", id }; ui.compose = true; },
  jump: id => {
    const thread = target(projectData, id);
    ui.view = "mail";
    ui.filter = id;
    if (thread) ui.panel = { kind: "thread", id: thread.id };
  },
  fold: () => ui.folded = !ui.folded,
  raw: () => ui.raw = !ui.raw,
  thread: id => toggle("thread", id),
  mail: id => Report.current() === "live" ? openReportMail(id) : toggle("mail", id),
  sample: id => {
    mailRequest++;
    if (ui.panel?.kind === "mail") ui.panel = null;
    Report.start(id);
  },
  "actual-report": () => {
    mailRequest++;
    if (ui.panel?.kind === "mail") ui.panel = null;
    Report.startLive(route.team);
  },
  agent: id => toggle("agent", id),
  close: closePanel,
  copy: async text => {
    try { await navigator.clipboard.writeText(text); ui.copied = "복사했습니다"; }
    catch { ui.copied = "복사하지 못했습니다. 글을 길게 눌러 고르세요"; }
    render();
    setTimeout(() => { ui.copied = ""; render(); }, 3000);
  },
};

if (typeof module !== "undefined") {
  Object.assign(View, { parseRoute, projectHref: Overview.projectHref });
  module.exports = View;
} else {
  document.addEventListener("click", e => {
    const el = e.target.closest("[data-act]");
    if (!el || route.page !== "project" || !projectData) return;
    ACTIONS[el.dataset.act]?.(el.dataset.id);
    render();
  });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && route.page === "project" && ui.panel) closePanel();
    if ((e.key === "Enter" || e.key === " ") && e.target instanceof SVGElement && e.target.dataset.act) {
      e.preventDefault();
      e.target.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    }
  });
  $("skip-link").addEventListener("click", e => {
    e.preventDefault();
    const main = $(PAGES[route.page][0]);
    main.focus({ preventScroll: true });
  });
  window.addEventListener("hashchange", navigate);
  document.addEventListener("registry:changed", loadRegistry);
  document.addEventListener("team:changed", tick);
  // 화면 키보드가 가리지 않는 높이. 좁은 화면의 상세 패널이 쓴다
  const fit = () => {
    document.documentElement.style.setProperty("--vvh", `${window.visualViewport.height}px`);
    document.documentElement.style.setProperty("--vvt", `${window.visualViewport.offsetTop}px`);
  };
  window.visualViewport?.addEventListener("resize", fit);
  window.visualViewport?.addEventListener("scroll", fit);
  if (window.visualViewport) fit();   // 키보드가 이미 올라온 채로 열어도 맞게
  document.addEventListener("click", e => {
    const el = e.target.closest("[data-explain]");
    if (!el) return;
    const open = () => globalThis.BriefingView?.openAsk(el, explainTarget(), Overview.pickProjects(registryData).active, registryData?.projects?.length);
    if (registryData?.projects) return open();
    getJSON("/api/registry").catch(() => null).then(data => { if (data?.projects) registryData = data; open(); });
  });
  $("mail-query").addEventListener("input", e => { ui.query = e.target.value; render(); });
  $("add-project").addEventListener("click", e => globalThis.ProjectsView?.openAdd(e.currentTarget));
  $("search-input").addEventListener("input", renderSearch);
  $("search").addEventListener("keydown", e => {
    if (e.key === "Escape") { $("search-input").value = ""; renderSearch(); $("search-input").focus(); }
    if (e.key === "Enter" && e.target === $("search-input")) $("search-results").querySelector("a")?.click();
  });
  $("search").addEventListener("focusout", e => { if (!$("search").contains(e.relatedTarget)) $("search-results").hidden = true; });
  $("search-input").addEventListener("focus", renderSearch);
  const bar = $("resizer");
  bar.addEventListener("pointerdown", e => { e.preventDefault(); bar.focus(); bar.setPointerCapture(e.pointerId); });
  bar.addEventListener("pointermove", e => {
    if (bar.hasPointerCapture(e.pointerId)) resizePanel($("panel").getBoundingClientRect().right - e.clientX);
  });
  bar.addEventListener("keydown", e => {
    const step = { ArrowLeft: 24, ArrowRight: -24 }[e.key];
    if (step) { e.preventDefault(); resizePanel($("panel").offsetWidth + step); }
  });
  navigate();
}
