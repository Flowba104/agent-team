"use strict";
// 시작, 라우팅, 이벤트 처리와 주기 갱신만 둔다. 화면은 AgentTeamView에 위임한다.

const View = typeof module !== "undefined" ? require("./views/agent-team.js") : globalThis.AgentTeamView;
const ui = View.ui;
const $ = View.$;
const focusOn = View.focusOn;
const target = View.target;
const routeTeam = () => new URLSearchParams(location.hash.slice(1)).get("team");   // 없으면 홈
let last = null, conn = { state: "loading" };   // last: 지금 화면(홈 또는 팀 하나)의 응답
function render() { View.render(last, conn, routeTeam()); }

let timer, turn = 0;
async function tick() {
  clearTimeout(timer);
  const mine = ++turn, team = routeTeam();
  let d = null;
  try {
    const r = await fetch(team ? `/api/state?team=${encodeURIComponent(team)}` : "/api/projects", { cache: "no-store", signal: AbortSignal.timeout(45000) });
    d = await r.json();
  } catch { /* d가 null이면 연결 끊김 */ }
  if (mine !== turn) return;   // 기다리는 사이 다른 팀으로 옮겼다. 늦게 온 응답은 버린다
  if (!d) conn = { state: "lost" };
  else if (d.error) conn = { state: "error", msg: d.error };
  else { last = d; conn = { state: "ok" }; }
  try { render(); } finally { timer = setTimeout(tick, 3000); }
}

// 메일 번호와 에이전트 이름은 팀마다 겹치므로 선택도 함께 비운다
function navigate() {
  last = null;
  conn = { state: "loading" };
  ui.panel = null;
  ui.filter = "all";
  render();
  window.scrollTo(0, 0);
  tick();
}

// 패널 폭. 최소, 최대는 style.css의 clamp가 정하므로 실제 폭을 다시 읽어 쓴다.
function resizePanel(px) {
  $("columns").style.setProperty("--panel-w", `${px}px`);
  $("resizer").setAttribute("aria-valuenow", Math.round(100 * $("panel").offsetWidth / $("columns").offsetWidth));
}

function closePanel() {
  const p = ui.panel;
  ui.panel = null;
  render();
  if (p) focusOn($("detail"), p.kind, p.id);
}

// 열려 있는 항목을 다시 누르면 닫는다
function toggle(kind, id) {
  ui.panel = ui.panel?.kind === kind && ui.panel.id === id ? null : { kind, id };
}

const ACTIONS = {
  view: id => ui.view = id,
  filter: id => { ui.view = "mail"; ui.filter = id; },
  jump: id => {
    const t = target(last, id);
    ui.view = "mail";
    ui.filter = id;
    if (t) ui.panel = { kind: "thread", id: t.id };
  },
  tab: id => ui.tab = id,
  raw: () => ui.raw = !ui.raw,
  thread: id => toggle("thread", id),
  mail: id => toggle("mail", id),
  sample: id => Report.start(id),
  agent: id => toggle("agent", id),
  close: closePanel,
};

if (typeof module !== "undefined") {
  module.exports = View;
} else {
  document.addEventListener("click", e => {
    const el = e.target.closest("[data-act]");
    if (!el || !last) return;
    ACTIONS[el.dataset.act](el.dataset.id);
    render();
  });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && ui.panel) closePanel();
    // diagram의 노드와 연결선(SVG)은 버튼이 아니라서 Enter로 눌리지 않는다
    if ((e.key === "Enter" || e.key === " ") && e.target instanceof SVGElement && e.target.dataset.act) {
      e.preventDefault();
      e.target.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    }
  });
  window.addEventListener("hashchange", navigate);
  const bar = $("resizer");
  bar.addEventListener("pointerdown", e => { e.preventDefault(); bar.focus(); bar.setPointerCapture(e.pointerId); });
  bar.addEventListener("pointermove", e => {
    if (bar.hasPointerCapture(e.pointerId)) resizePanel($("panel").getBoundingClientRect().right - e.clientX);
  });
  bar.addEventListener("keydown", e => {
    const step = { ArrowLeft: 24, ArrowRight: -24 }[e.key];
    if (step) { e.preventDefault(); resizePanel($("panel").offsetWidth + step); }
  });
  render();
  tick();
}
