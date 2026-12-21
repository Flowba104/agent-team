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
  if (!raw || raw === "/" || raw === "/overview") return { page: "overview", team: null, view: "mail", thread: null, agent: null };
  if (raw.startsWith("team=")) {
    const team = new URLSearchParams(raw).get("team");
    return team ? project(team) : { page: "invalid", team: null, view: "mail", thread: null, agent: null };
  }
  const split = raw.indexOf("?");
  const path = split < 0 ? raw : raw.slice(0, split);
  const query = split < 0 ? "" : raw.slice(split + 1);
  if (path === "/settings") return { page: "settings", team: null, view: "mail", thread: null, agent: null };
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
let navRequest = null;
let mailRequest = 0;
let routePanelResolved = false;

function syncProjects(projects, current) {
  const list = $("nav-projects");
  if (projects) projectList = projects;
  const existing = new Map([...list.children].map(row => [row.dataset.team, row]));
  const wanted = [];
  for (const p of projectList) {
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
    const active = current.page === "project" && current.team === p.team;
    if (active) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
    wanted.push(row);
    existing.delete(p.team);
  }
  for (const row of existing.values()) row.remove();
  wanted.forEach((row, i) => {
    if (list.children[i] !== row) list.insertBefore(row, list.children[i] || null);
  });
  for (const [id, active] of [["nav-overview", current.page === "overview"], ["nav-settings", current.page === "settings"]]) {
    const link = $(id);
    if (active) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  }
}

function renderConnection() {
  const seen = projectData?.now || overviewData?.now;
  const suffix = seen ? ` · ${new Date(seen * 1000).toLocaleTimeString("ko-KR", { hour12: false })} 값 표시 중` : "";
  const text = conn.state === "loading" ? "불러오는 중" : conn.state === "ok" ? `연결됨${suffix}`
    : conn.state === "lost" ? `서버 연결 끊김, 다시 연결 중${suffix}` : `서버 오류: ${conn.msg}${suffix}`;
  const el = $("conn"), dot = document.createElement("span");
  dot.className = "dot";
  el.className = `conn ${conn.state}`;
  el.replaceChildren(dot, document.createTextNode(text));
}

function render() {
  if (route.page === "project" && projectData && !projectList.some(p => p.team === projectData.team)) {
    projectList = [...projectList, { team: projectData.team, repo: projectData.repo }];
  }
  document.body.classList.toggle("detail", route.page === "project");
  $("home").hidden = route.page !== "overview" && route.page !== "invalid";
  $("settings").hidden = route.page !== "settings";
  $("detail").hidden = route.page !== "project";
  syncProjects(null, route);
  if (route.page === "project") {
    $("settings").hidden = true;
    View.render(projectData, conn, route.team);
  } else {
    document.title = route.page === "settings" ? "Settings · agentstudio." : "Overview · agentstudio.";
    document.body.classList.toggle("stale", !!(overviewData || settingsData) && conn.state !== "ok");
    renderConnection();
    if (route.page === "settings") Settings.render(settingsData, conn);
    else if (route.page === "invalid") Overview.render(null, issuesData, { state: "error", msg: "주소가 올바르지 않습니다." });
    else Overview.render(overviewData, issuesData, conn);
  }
}

async function getJSON(url) {
  const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(45000) });
  return response.json();
}

function loadIssues() {
  if (issueRequest || Date.now() - issueRequestedAt < 60000) return;
  issueRequestedAt = Date.now();
  issueRequest = getJSON("/api/issues").then(data => { issuesData = data; })
    .catch(() => { issuesData = { repositories: [{ repo: "", teams: [], issues: [], error: "GitHub 조회에 실패했습니다" }] }; })
    .finally(() => {
      issueRequest = null;
      if (parseRoute().page === "overview") render();
    });
}

function primeProjects() {
  if (navRequest) return navRequest;
  navRequest = getJSON("/api/settings").then(data => {
    if (data.projects) {
      projectList = data.projects;
      syncProjects(null, route);
    }
  }).catch(() => {}).finally(() => { navRequest = null; });
  return navRequest;
}

async function tick() {
  clearTimeout(timer);
  const mine = ++turn, hash = location.hash, current = parseRoute(hash);
  if (current.page === "invalid") { render(); return; }
  if (current.page === "settings") {
    conn = { state: "loading" };
    render();
    let data = null;
    try { data = await getJSON("/api/settings"); } catch { /* connection state below */ }
    if (mine !== turn || hash !== location.hash) return;
    settingsData = data;
    if (!data) conn = { state: "lost" };
    else if (data.error) conn = { state: "error", msg: data.error };
    else { conn = { state: "ok" }; projectList = data.projects; }
    render();
    return;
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
  if (current.page === "overview") loadIssues();
  timer = setTimeout(tick, 3000);
}

function navigate() {
  Report.reset();
  mailRequest++;
  route = parseRoute();
  routePanelResolved = false;
  turn++;
  conn = { state: "loading" };
  projectData = null;
  if (route.page === "settings") settingsData = null;
  ui.view = route.view;
  ui.filter = "all";
  ui.panel = route.thread ? { kind: "thread", id: route.thread } : route.agent ? { kind: "agent", id: route.agent } : null;
  $("app-shell").classList.remove("nav-open");
  $("nav-toggle").setAttribute("aria-expanded", "false");
  render();
  window.scrollTo(0, 0);
  if (route.page === "project") primeProjects();
  tick();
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
  jump: id => {
    const thread = target(projectData, id);
    ui.view = "mail";
    ui.filter = id;
    if (thread) ui.panel = { kind: "thread", id: thread.id };
  },
  tab: id => ui.tab = id,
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
    if (e.key === "Escape" && $("app-shell").classList.contains("nav-open")) {
      $("app-shell").classList.remove("nav-open");
      $("nav-toggle").setAttribute("aria-expanded", "false");
      $("nav-toggle").focus({ preventScroll: true });
      return;
    }
    if (e.key === "Escape" && route.page === "project" && ui.panel) closePanel();
    if ((e.key === "Enter" || e.key === " ") && e.target instanceof SVGElement && e.target.dataset.act) {
      e.preventDefault();
      e.target.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    }
  });
  $("skip-link").addEventListener("click", e => {
    e.preventDefault();
    const main = route.page === "project" ? $("detail") : route.page === "settings" ? $("settings") : $("home");
    main.focus({ preventScroll: true });
  });
  window.addEventListener("hashchange", navigate);
  $("nav-toggle").addEventListener("click", () => {
    const open = $("app-shell").classList.toggle("nav-open");
    $("nav-toggle").setAttribute("aria-expanded", String(open));
    if (open) $("sidebar").querySelector("a.nav-item")?.focus({ preventScroll: true });
    else $("nav-toggle").focus({ preventScroll: true });
  });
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
