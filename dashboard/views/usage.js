"use strict";

const UsageView = (() => {
  const PROVIDERS = [
    ["claude", "Claude Code"],
    ["codex", "Codex"],
  ];
  const UNVERIFIED = ["Gemini CLI", "Antigravity"];
  const TOKEN_FIELDS = [
    ["input_tokens", "입력"],
    ["output_tokens", "출력"],
    ["cache_read_tokens", "캐시 읽기"],
    ["cache_write_tokens", "캐시 쓰기"],
  ];
  const integer = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 0 });
  const finite = value => typeof value === "number" && Number.isFinite(value);

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }

  function timeLabel(epoch) {
    if (!finite(epoch)) return null;
    const date = new Date(epoch * 1000);
    if (!Number.isFinite(date.getTime())) return null;
    return date.toLocaleString("ko-KR", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }

  function stateLabel(provider) {
    const retry = timeLabel(provider.retry_at);
    const observed = timeLabel(provider.observed_at);
    switch (provider.status) {
      case "connected": return observed ? `연결됨 · 한도 조회 ${observed}` : "연결됨";
      case "stale": return `이전 조회값${observed ? ` · 조회 ${observed}` : ""}${retry ? ` · 재시도 ${retry}` : ""}`;
      case "backoff": return `재시도 대기${retry ? ` · ${retry}` : ""}`;
      case "not_connected": return "미연결";
      case "unavailable": return "조회 불가";
      case "pending": return "한도를 조회할 팀 없음";   // 조회는 요청 안에서 끝나므로 읽을 팀이 없을 때만 온다
      default: return "조회 상태 확인 불가";
    }
  }

  function windowRow(windowInfo) {
    const row = el("li");
    row.append(el("strong", null, windowInfo.label));
    row.append(el("span", null, ` · ${integer.format(windowInfo.pct)}%`));
    const reset = timeLabel(windowInfo.resets);
    if (reset) row.append(el("span", "muted", ` · ${reset} 초기화`));
    // 팀 상세의 한도 막대와 같은 모양과 기준. 숫자를 옆에 쓰므로 막대는 읽어 주지 않는다
    const bar = el("div", "bar"), fill = el("i", windowInfo.pct >= 100 ? "full" : windowInfo.pct >= 80 ? "warn" : "");
    bar.setAttribute("aria-hidden", "true");
    fill.style.width = `${Math.max(0, Math.min(100, windowInfo.pct))}%`;
    bar.append(fill);
    row.append(bar);
    return row;
  }

  function tokenRow(entry, providerId) {
    const row = el("li");
    const title = typeof entry.repo_name === "string" && entry.repo_name ? entry.repo_name : "저장소";
    row.append(el("strong", null, title));
    if (Array.isArray(entry.teams) && entry.teams.length) {
      row.append(el("span", "muted", ` · ${entry.teams.filter(name => typeof name === "string").join(", ")}`));
    }

    const summary = [];
    if (finite(entry.total_tokens)) {
      summary.push(`누적 ${integer.format(entry.total_tokens)} 토큰`);
    }
    for (const [key, label] of TOKEN_FIELDS) {
      if (!finite(entry[key])) continue;
      const actualLabel = providerId === "codex" && key === "cache_read_tokens" ? "캐시 읽기(입력 포함)" : label;
      summary.push(`${actualLabel} ${integer.format(entry[key])}`);
    }
    if (summary.length) row.append(el("span", null, ` · ${summary.join(" · ")}`));
    else row.append(el("span", "muted", " · 확인된 토큰 수치 없음"));

    const updated = timeLabel(entry.updated_at);
    if (updated) row.append(el("span", "muted", ` · 로그 갱신 ${updated}`));
    return row;
  }

  function providerTile(provider, label, compact) {
    const tile = el("article", "tile");
    const heading = el("div", "section-title");
    heading.append(el("h3", null, label));
    tile.append(heading, el("p", "muted", stateLabel(provider)));

    if (!compact && typeof provider.plan === "string" && provider.plan) {
      tile.append(el("p", "muted", `계정 계획 · ${provider.plan}`));
    }

    const windows = Array.isArray(provider.windows) ? provider.windows.filter(value => value && typeof value.label === "string"
      && value.label && finite(value.pct)) : [];
    const windowList = el("ul", "rows");
    if (windows.length) windows.forEach(value => windowList.append(windowRow(value)));
    else windowList.append(el("li", "muted", "조회된 한도 창 정보 없음"));
    tile.append(windowList);

    const tokenUsage = provider.token_usage && typeof provider.token_usage === "object" ? provider.token_usage : {};
    if (tokenUsage.status === "unverified") return tile;
    const entries = Array.isArray(tokenUsage.entries) ? tokenUsage.entries.filter(value => value && typeof value === "object") : [];
    if (compact) {
      if (tokenUsage.status === "unavailable") tile.append(el("p", "muted", "로컬 로그 조회 불가"));
      else if (entries.length && finite(entries[0].total_tokens)) {
        tile.append(el("p", "muted", `로컬 로그 · 누적 ${integer.format(entries[0].total_tokens)} 토큰`));
      } else if (entries.length) tile.append(el("p", "muted", "로컬 로그 · 누적 합계 미확인"));
      else tile.append(el("p", "muted", "로컬 로그 기록 없음"));
      return tile;
    }
    if (typeof tokenUsage.source === "string" && tokenUsage.source) {
      const scope = typeof tokenUsage.scope === "string" && tokenUsage.scope ? ` · ${tokenUsage.scope}` : "";
      tile.append(el("p", "muted", `${tokenUsage.source}${scope}`));
    }
    if (tokenUsage.status === "unavailable") {
      tile.append(el("p", "muted", "로컬 로그 조회 불가"));
      return tile;
    }
    if (tokenUsage.status === "partial") tile.append(el("p", "muted", "일부 로컬 로그 조회 불가"));

    if (!entries.length) {
      tile.append(el("p", "muted", "최근 갱신된 세션 로그 없음"));
      return tile;
    }
    const shown = compact ? entries.slice(0, 1) : entries;
    const tokenList = el("ul", "rows");
    shown.forEach(entry => tokenList.append(tokenRow(entry, provider.id)));
    tile.append(tokenList);
    return tile;
  }

  function render(container, data, options = {}) {
    const compact = options.compact === true;
    container.replaceChildren();
    container.setAttribute("aria-busy", data ? "false" : "true");
    if (!data) {
      const loading = el("p", "muted", "사용량 불러오는 중");
      loading.setAttribute("role", "status");
      container.append(loading);
      return;
    }
    if (!Array.isArray(data.providers)) {
      container.append(el("p", "muted", data.error || "사용량 정보를 읽지 못했습니다."));
      return;
    }
    if (!data.providers.length && data.error) {
      container.append(el("p", "muted", data.error));
      return;
    }

    const providers = new Map();
    for (const provider of data.providers) {
      if (provider && typeof provider.id === "string" && !providers.has(provider.id)) providers.set(provider.id, provider);
    }
    const grid = el("div", "tile-grid");
    for (const [id, label] of PROVIDERS) {
      const provider = providers.get(id);
      if (provider) grid.append(providerTile(provider, label, compact));
      else grid.append(el("article", "tile", `${label} · 제공자 정보 없음`));
    }
    container.append(grid);
    container.append(el("p", "muted", UNVERIFIED.map(label => `${label} · 미확인`).join(" · ")));
  }

  return { render };
})();

if (typeof module !== "undefined" && module.exports) module.exports = UsageView;
else globalThis.UsageView = UsageView;
