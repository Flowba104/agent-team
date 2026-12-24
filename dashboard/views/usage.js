"use strict";

const UsageView = (() => {
  const PROVIDERS = [
    ["claude", "Claude Code"],
    ["codex", "Codex"],
    ["antigravity", "Antigravity"],
  ];
  const AGY_NOTE = "agy usage의 남은 %를 사용 %로 바꾼 값 · Google 구독 한도이며 Claude Code·Codex 한도와 별개";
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
    const day = date.toDateString() === new Date().toDateString() ? {} : { month: "short", day: "numeric" };   // 오늘이면 시각만
    return date.toLocaleString("ko-KR", { ...day, hour: "2-digit", minute: "2-digit" });
  }

  // 첫 줄은 항상 계정 한도의 상태다. 토큰(로컬 로그)은 아래에 따로 적는다
  function stateLabel(provider) {
    const retry = timeLabel(provider.retry_at);
    const observed = timeLabel(provider.observed_at);
    const next = retry ? ` · ${retry} 이후 다시 조회` : "";
    switch (provider.status) {
      case "connected": return observed ? `연결됨 · 계정 한도 조회 ${observed}` : "연결됨 · 계정 한도 조회 시각 확인 불가";
      case "stale": return `${provider.error === "조회 제한 중" ? "조회 제한 중" : "조회 실패"} · 아래 한도는 이전 값(${observed ? `${observed} 조회` : "조회 시각 확인 불가"})${next}`;
      case "backoff": return `조회 제한 중 · 한도 확인 불가${next}`;
      case "not_connected": return "미연결";
      case "unavailable": return `계정 한도 조회 실패 · 한도 확인 불가${next}`;
      case "pending": return "한도를 조회할 팀 없음";   // 조회는 요청 안에서 끝나므로 읽을 팀이 없을 때만 온다
      default: return "조회 상태 확인 불가";
    }
  }

  const LOGIN = { claude: "claude를 실행한 뒤 /login을 입력하세요.", codex: "codex login을 실행하세요.", antigravity: "agy를 실행해 로그인하세요." };

  // 서버가 준 status와 retry_at으로만 말한다. 모르는 원인은 짐작하지 않는다
  function nextStep(provider) {
    const retry = timeLabel(provider.retry_at);
    const wait = retry ? `${retry}까지 기다리면 다시 조회할 수 있습니다.` : "";
    switch (provider.status) {
      case "not_connected": return `계정이 연결되어 있지 않습니다. 터미널에서 ${LOGIN[provider.id] || "로그인 명령 확인 불가"}`;
      case "backoff": return wait || "다시 조회할 시각은 확인 불가입니다.";
      case "unavailable": return wait ? `원인 확인 불가. ${wait}` : "원인과 다시 조회할 시각을 알 수 없습니다.";
      case "pending": return "팀이 연결된 프로젝트를 등록하면 조회합니다.";
      default: return "";
    }
  }

  // 홈에서 숨길 도구. 이 브라우저에만 남긴다. 저장소가 막혔거나 값이 깨졌으면 모두 보인다
  const HOME_KEY = "cc-home-hidden";
  function hidden() {
    try {
      const value = JSON.parse(localStorage.getItem(HOME_KEY));
      return Array.isArray(value) ? PROVIDERS.map(([id]) => id).filter(id => value.includes(id)) : [];
    } catch { return []; }
  }

  function homeToggle(id, label) {
    const row = el("label", "home-toggle"), box = el("input");
    box.type = "checkbox";
    box.checked = !hidden().includes(id);
    box.setAttribute("data-home", id);
    box.setAttribute("aria-label", `${label} 홈에 표시`);
    box.onchange = () => {
      const next = hidden().filter(x => x !== id);
      if (!box.checked) next.push(id);
      try { localStorage.setItem(HOME_KEY, JSON.stringify(next)); } catch { box.checked = true; }
    };
    row.append(box, el("span", null, "홈에 표시"));
    return row;
  }

  function windowRow(windowInfo, stale) {
    const row = el("li");
    row.append(el("strong", null, windowInfo.label));
    const reset = timeLabel(windowInfo.resets);
    const pct = `${integer.format(windowInfo.pct)}%`;
    // 초기화가 지난 값은 지금 사용률이 아니다. 막대를 그리지 않는다
    if (reset && expired(windowInfo)) {
      row.append(el("span", null, " · 현재 사용률 확인 불가"));
      row.append(el("span", "muted", ` · ${reset} 초기화 지남 · 지난 값 ${pct}`));
      return row;
    }
    row.append(el("span", null, ` · ${stale ? "이전 값 " : ""}${pct}`));
    if (reset) row.append(el("span", "muted", ` · ${reset} 초기화`));
    // 팀 상세의 한도 막대와 같은 모양과 기준. 숫자를 옆에 쓰므로 막대는 읽어 주지 않는다
    const bar = el("div", "bar"), fill = el("i", windowInfo.pct >= 100 ? "full" : windowInfo.pct >= 80 ? "warn" : "");
    bar.setAttribute("aria-hidden", "true");
    fill.style.width = `${Math.max(0, Math.min(100, windowInfo.pct))}%`;
    bar.append(fill);
    row.append(bar);
    return row;
  }

  const expired = row => finite(row.resets) && row.resets * 1000 <= Date.now();

  // Antigravity는 한도가 모델 묶음마다 따로다. 홈에서는 묶음당 한 줄로 줄인다
  function groupedWindows(windows, stale, compact) {
    const list = el("ul", "rows");
    for (const group of new Set(windows.map(row => row.group))) {
      const rows = windows.filter(row => row.group === group);
      const item = el("li");
      item.append(el("strong", null, group));
      if (compact) {
        item.append(el("span", null, rows.map(row => ` · ${row.label} ${expired(row) ? "확인 불가" : `${integer.format(row.pct)}%`}`).join("")));
      } else {
        const inner = el("ul", "rows");
        rows.forEach(row => inner.append(windowRow(row, stale)));
        item.append(inner);
      }
      list.append(item);
    }
    return list;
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

  function providerTile(provider, label, compact, calls) {
    const tile = el("article", "tile");
    const heading = el("div", "section-title");
    heading.append(el("h3", null, label));
    if (!compact) heading.append(homeToggle(provider.id, label));
    tile.append(heading, el("p", "muted", stateLabel(provider)));
    const step = compact ? "" : nextStep(provider);   // 홈은 첫 줄의 상태만. 길어지면 확인 필요가 첫 화면에서 밀린다
    if (step) tile.append(el("p", "muted", step));
    if (!compact && provider.status === "pending") {
      const add = el("button", "ui-action", "프로젝트 추가");
      add.type = "button";
      add.setAttribute("data-do", "suggest-add");
      tile.append(add);
    }
    // null은 기록을 읽지 못한 것이다. 0회로 적지 않는다
    if (!compact && calls !== undefined && ["claude", "codex", "antigravity"].includes(provider.id)) {
      const count = calls?.[provider.id];
      tile.append(el("p", "muted", `설명하기로 쓴 호출 · ${count ? `오늘 ${integer.format(count.today)}회 · 최근 7일 ${integer.format(count.week)}회(실패 ${integer.format(count.failed_week)}회)` : "확인 불가"}`));
    }

    if (!compact && typeof provider.plan === "string" && provider.plan) {
      tile.append(el("p", "muted", `계정 계획 · ${provider.plan}`));
    }

    const windows = Array.isArray(provider.windows) ? provider.windows.filter(value => value && typeof value.label === "string"
      && value.label && finite(value.pct)) : [];
    const grouped = provider.id === "antigravity" && windows.length > 0;
    if (provider.id === "antigravity") {
      tile.title = AGY_NOTE;
      if (!compact) tile.append(el("p", "muted", AGY_NOTE));
    }
    const windowList = grouped ? groupedWindows(windows, provider.status === "stale", compact) : el("ul", "rows");
    if (grouped) { /* 위에서 채웠다 */ }
    else if (windows.length) windows.forEach(value => windowList.append(windowRow(value, provider.status === "stale")));
    else windowList.append(el("li", "muted", "계정 한도 창 확인 불가"));
    if (windows.length || !compact) tile.append(windowList);   // 홈에서는 첫 줄이 이미 이유를 말한다

    const tokenUsage = provider.token_usage && typeof provider.token_usage === "object" ? provider.token_usage : {};
    if (tokenUsage.status === "unverified") return tile;
    const entries = Array.isArray(tokenUsage.entries) ? tokenUsage.entries.filter(value => value && typeof value === "object") : [];
    if (compact) {
      // 홈은 한 줄. 첫 저장소의 값이라는 것과 로그 시각을 같이 적는다
      const first = entries[0];
      let line = "로컬 로그 기록 없음";
      if (tokenUsage.status === "unavailable") line = "로컬 로그 조회 불가";
      else if (first) {
        const updated = timeLabel(first.updated_at);
        line = [`로컬 로그(${first.repo_name || "저장소"}${entries.length > 1 ? ` 외 ${entries.length - 1}곳 제외` : ""})`,
          finite(first.total_tokens) ? `누적 ${integer.format(first.total_tokens)} 토큰` : "누적 합계 확인 불가",
          updated ? `${updated} 갱신` : "갱신 시각 확인 불가"].join(" · ");
      }
      if (tokenUsage.status === "partial") line += " · 일부 조회 불가";
      tile.append(el("p", "muted", line));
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
    const tokenList = el("ul", "rows");
    entries.forEach(entry => tokenList.append(tokenRow(entry, provider.id)));
    tile.append(tokenList);
    return tile;
  }

  function render(container, data, options = {}) {
    const compact = options.compact === true;
    const focused = container.contains?.(document.activeElement) ? document.activeElement.dataset?.home : null;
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
    const off = compact ? hidden() : [];
    if (off.length === PROVIDERS.length) {
      const none = el("p", "overview-empty", "표시할 도구를 고르지 않았습니다. ");
      const link = el("a", null, "사용량에서 고르기");
      link.href = "#/usage";
      none.append(link);
      container.append(none);
      return;
    }
    const grid = el("div", "tile-grid");
    for (const [id, label] of PROVIDERS) {
      if (off.includes(id)) continue;
      const provider = providers.get(id);
      if (provider) grid.append(providerTile(provider, label, compact, data.briefing_calls));
      else grid.append(el("article", "tile", `${label} · 제공자 정보 없음`));
    }
    container.append(grid);
    if (focused) container.querySelector(`[data-home="${focused}"]`)?.focus({ preventScroll: true });
  }

  return { render, hidden };
})();

if (typeof module !== "undefined" && module.exports) module.exports = UsageView;
else globalThis.UsageView = UsageView;
