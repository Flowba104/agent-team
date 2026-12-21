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
    row.textContent = emptyText;
    wanted.push(row);
    old.delete("__empty");
  }
  for (const row of old.values()) row.remove();
  wanted.forEach((row, i) => {
    if (list.children[i] !== row) list.insertBefore(row, list.children[i] || null);
  });
  if (focusedKey) [...list.children].find(row => row.dataset.key === focusedKey)?.querySelector("a")?.focus({ preventScroll: true });
}

function render(data, issueData, conn) {
  const now = data?.now ? new Date(data.now * 1000).toLocaleTimeString("ko-KR", { hour12: false }) : "";
  const status = conn.state === "loading" ? "불러오는 중" : conn.state === "ok" ? `${now} 갱신` : conn.state === "lost" ? "서버 연결 끊김 · 다시 연결 중" : `서버 오류 · ${conn.msg || "응답 없음"}`;
  document.getElementById("overview-status").textContent = status;
  const attention = data?.attention || [];
  const threads = data?.threads || [];
  const agents = data?.agents || [];
  const repositories = issueData?.repositories || [];
  const allIssues = issueRows(issueData);
  const issues = allIssues.filter(row => row.kind === "issue");
  const warnings = (data?.teams || []).filter(team => team.error).map(team => ({ team: team.team, error: team.error }));

  const counts = { attention, threads, agents, issues };
  for (const [key, items] of Object.entries(counts)) document.getElementById(`count-${key}`).textContent = items.length;
  reconcile(document.getElementById("overview-attention"), attention, x => `${x.team}:${x.key ?? x.text}`,
    x => `<a href="${linkFor({ ...x, kind: "attention" })}"><b>${esc(x.team)}</b><span>${esc(x.text)}</span></a>`,
    conn.state === "loading" && !data ? "불러오는 중" : "직접 확인 항목이 없습니다.");
  reconcile(document.getElementById("overview-threads"), threads, x => `${x.team}:${x.id}`,
    x => `<a href="${linkFor({ ...x, kind: "thread" })}"><b>${esc(x.team)} · ${esc(x.to.join(", "))}</b><span>${esc(x.subject)}</span></a>`,
    conn.state === "loading" && !data ? "불러오는 중" : "답장을 기다리는 요청이 없습니다.");
  reconcile(document.getElementById("overview-agents"), agents, x => `${x.team}:${x.name}`,
    x => `<a href="${linkFor({ kind: "agent", team: x.team, id: x.name })}"><b>${esc(x.team)} · ${esc(x.name)}</b><span>${esc(x.cli)} · ${esc(x.label)}</span></a>`,
    conn.state === "loading" && !data ? "불러오는 중" : "사람의 확인을 기다리는 에이전트가 없습니다.");
  reconcile(document.getElementById("overview-issues"), allIssues, x => x.kind === "issue" ? `${x.repo}:${x.number}` : `${x.repo}:error`,
    x => x.kind === "error" ? `<span><b>${esc(x.teams.join(", ") || x.repo)}</b><span>GitHub 조회 실패 · ${esc(x.error)}</span></span>`
      : `<a href="${esc(x.url)}" target="_blank" rel="noopener noreferrer"><b>${esc(x.teams.join(", "))} · #${x.number}</b><span>${esc(x.title)}</span></a>`,
    repositories.some(r => r.error) ? "GitHub 조회에 실패한 저장소가 있습니다." : issueData ? "결정이 필요한 열린 이슈가 없습니다." : "GitHub 확인 중");
  reconcile(document.getElementById("overview-warnings"), warnings, x => x.team,
    x => `<span><b>${esc(x.team)}</b> · ${esc(x.error)}</span>`, "");
}

const OverviewView = { projectHref, linkFor, issueRows, render };
if (typeof module !== "undefined") module.exports = OverviewView;
else globalThis.OverviewView = OverviewView;
})();
