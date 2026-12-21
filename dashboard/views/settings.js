"use strict";
(() => {
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function render(data, conn) {
  const status = document.getElementById("settings-status");
  const list = document.getElementById("settings-projects");
  if (conn.state !== "ok" || !data) {
    status.textContent = conn.state === "loading" ? "등록 목록을 불러오는 중" : `등록 목록을 읽지 못했습니다: ${conn.msg || "서버 연결 끊김"}`;
    return;
  }
  const projects = data.projects || [];
  status.textContent = `${projects.length}개 팀 · 읽기 전용`;
  const html = projects.length ? projects.map(p => `<li><div><b>${esc(p.team)}</b><small>${esc(p.repo)}</small><small>${esc(p.maildir)}</small></div></li>`).join("") : '<li class="settings-empty">등록된 팀이 없습니다.</li>';
  if (list.dataset.html !== html) {
    list.innerHTML = html;
    list.dataset.html = html;
  }
}

const SettingsView = { render };
if (typeof module !== "undefined") module.exports = SettingsView;
else globalThis.SettingsView = SettingsView;
})();
