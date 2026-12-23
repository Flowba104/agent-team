"use strict";
(() => {
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function render(data, conn, registry) {
  const roots = document.getElementById("settings-registry");
  if (roots) globalThis.ProjectsView?.renderRoots(roots, registry);
  const config = document.getElementById("settings-projects-config");
  if (config) globalThis.ProjectsView?.renderSettings(config, registry);
  const status = document.getElementById("settings-status");
  const list = document.getElementById("settings-projects");
  if (conn.state !== "ok" || !data) {
    status.textContent = conn.state === "loading" ? "팀 목록을 불러오는 중" : `팀 목록을 읽지 못했습니다: ${conn.msg || "서버 연결 끊김"}`;
    return;
  }
  if (!registry) { status.textContent = "팀 목록을 불러오는 중"; return; }   // 보관 여부를 알기 전에 그리면 보관한 팀이 잠깐 보인다
  const archived = globalThis.ProjectsView?.archivedTeams(registry);
  const projects = (data.projects || []).filter(p => !archived?.has(p.team));
  status.textContent = `${projects.length}개 팀`;
  const empty = data.projects?.length ? '보관한 팀을 빼면 찾은 팀이 없습니다. <a href="#/archive">보관함 열기</a>'
    : `찾은 팀이 없습니다. 팀 폴더가 있는 프로젝트를 등록하면 연결됩니다. <button type="button" class="ui-action" data-do="suggest-add" data-key="teams-add">프로젝트 추가</button>`;
  const html = projects.length ? projects.map(p => `<li><div><b>${esc(p.team)}</b><small>${esc(p.repo)}</small><small>${esc(p.maildir)}</small></div></li>`).join("") : `<li class="settings-empty">${empty}</li>`;
  if (list.dataset.html !== html) {
    list.innerHTML = html;
    list.dataset.html = html;
  }
}

const SettingsView = { render };
if (typeof module !== "undefined") module.exports = SettingsView;
else globalThis.SettingsView = SettingsView;
})();
