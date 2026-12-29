"use strict";
(() => {
// 홈은 /api/projects, 상세는 /api/state?team= 을 주기적으로 읽어 그린다. 화면에 나오는 값은 모두 그 응답에서만 온다.

const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const icon = name => `<i class="icon i-${name}" aria-hidden="true"></i>`;   // static/icons/*.svg
// 프로젝트 색은 이름으로 정해진다 (같은 팀은 항상 같은 색)
const COLORS = ["blue", "purple", "teal", "indigo", "gray"];
const projectColor = name => COLORS[[...name].reduce((h, c) => (h * 31 + c.codePointAt(0)) >>> 0, 0) % COLORS.length];
const symbol = name => `<span class="symbol p-${projectColor(name)}" aria-hidden="true">${esc([...name][0])}</span>`;

// panel: null | {kind: "thread"|"agent", id}
const ui = { view: "mail", filter: "all", query: "", panel: null, folded: false, compose: false };

// ── 값 다듬기 ────────────────────────────────────────────────────────────────

function dur(s) {
  s = Math.max(0, Math.round(s));
  if (s < 60) return `${s}초`;
  if (s < 3600) return `${Math.floor(s / 60)}분`;
  if (s < 86400) return `${Math.floor(s / 3600)}시간 ${Math.floor(s % 3600 / 60)}분`;
  return `${Math.floor(s / 86400)}일 ${Math.floor(s % 86400 / 3600)}시간`;
}
const ago = (ts, now) => ts ? `${dur(now - ts)} 전` : "기록 없음";
const dayClock = (ts, now) => {   // 오늘이 아니면 날짜도
  const t = new Date(ts * 1000);
  return `${t.toDateString() === new Date(now * 1000).toDateString() ? "" : `${t.getMonth() + 1}월 ${t.getDate()}일 `}${clock(ts)}`;
};
const clock = ts => new Date(ts * 1000).toLocaleTimeString("ko-KR", { hour12: false });
function fmtTok(n) {
  return n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(n);
}
// 메일 시각("2026-12-20 19:05")을 짧게. 오늘이면 시각만
function shortTime(s, now) {
  const m = /^(\d+)-(\d+)-(\d+) (\d+:\d+)/.exec(s);
  if (!m) return s;
  const n = new Date(now * 1000), [, y, mo, d, hm] = m;
  if (+y !== n.getFullYear()) return `${y}년 ${+mo}월 ${+d}일`;
  return +mo === n.getMonth() + 1 && +d === n.getDate() ? hm : `${+mo}월 ${+d}일 ${hm}`;
}
const title = t => t.display_title || t.subject || (t.body && Rich.preview(t.body)) || "(제목 없음)";
const route = m => `${esc(m.from)} → ${esc(m.to.join(", "))}`;
const messages = t => [t, ...t.replies];

// 한 스레드가 여러 상태일 수 있다 (예: 답장 대기이면서 전송 실패)
// 사람이 볼 문제를 찾을 메일들. 취소되거나 바뀐 지시는 전달되지 않았어도 문제가 아니다
const live = t => dropped(t) && t.work.state !== "안내" ? t.replies : messages(t);

function flags(t) {
  const ms = live(t);
  const f = [];
  if (t.check || ms.some(m => m.attn.length)) f.push("attn");
  if (ms.some(m => undelivered(m).length)) f.push("failed");
  if (t.status !== "open") f.push("done");
  else if (!dropped(t)) f.push("open");
  return f;
}
// 업무 상태는 답장이 왔는지(status)와 따로다. 취소·대체·담당 변경된 지시는 답장을 기다리지 않는다
const WORK = { "완료": "업무 완료", "진행 중": "업무 진행 중", "막힘": "업무 막힘", "취소됨": "취소됨", "대체됨": "대체됨", "담당 변경됨": "담당 변경됨", "안내": "안내" };
const dropped = t => ["취소됨", "대체됨", "담당 변경됨", "안내"].includes(t.work?.state);
const workClass = t => t.work?.state === "막힘" ? "b-attn" : t.work?.state === "완료" ? "b-done" : "muted";
const waits = (t, name) => t.missing.includes(name) && !dropped(t);
const FLAG = { attn: "직접 확인", failed: "전송 실패", open: "답장 대기", done: "답장 옴" };
const rank = t => (i => i < 0 ? Object.keys(FLAG).length : i)(Object.keys(FLAG).indexOf(flags(t)[0]));
const badges = t => flags(t).map(f => `<span class="badge b-${f}">${FLAG[f]}</span>`).join("");

// watch.py가 NEEDS_ATTN에 남기는 이유를 사람 말로. 모르는 문구는 그대로 둔다 (원문은 상세 패널에도 있다)
function reasonText(r) {
  if (r.startsWith("depth=")) return "답장이 여러 번 오가서 자동으로 전달되지 않았습니다";
  const to = /^=[^/\s]+\/([^:\s]+):/.exec(r);
  return to ? `${to[1]}에게 알림을 전달하지 못했습니다` : r;
}
// 이 메일을 사람이 봐야 하는 이유들
const problems = m => m.attn.length ? m.attn.map(reasonText)
  : undelivered(m).map(x => x.state === "unknown" ? `${x.to}는 팀에 없는 수신자입니다` : `${x.to || "받는 쪽"}에게 알림을 전달하지 못했습니다`);

// relay.log 에 남은 알림 결과. 기록이 없으면 없다고만 말한다.
function deliveryText(m) {
  const say = { sent: "알림 전송", failed: "알림 실패", unknown: "알 수 없는 수신자", held: "자동 배달 안 함" };
  return m.delivery.map(x => say[x.state] + (x.to ? `: ${x.to}` : "")).join(" · ") || "알림 기록 없음";
}

const undelivered = m => m.delivery.filter(x => x.state === "failed" || x.state === "unknown");
// 이 에이전트 앞 메일 가운데 전달되지 않아 사람이 봐야 하는 스레드. 이미 답한 요청은 뺀다.
const blocked = (d, name) => d.threads.filter(t => live(t).some(m => m.to.includes(name) && (m !== t || t.missing.includes(name))
  && (undelivered(m).length ? undelivered(m).some(x => x.to === name) : m.attn.length)));

const limitKey = cli => cli === "antigravity" ? "agy" : cli;
function limitItems(d) {
  const limits = d.usage.limits || {};
  return [...new Set(d.agents.map(a => limitKey(a.cli)))].map(cli => {
    const v = limits[cli];
    const retry = v?.retry_at ? `, ${dur(v.retry_at - d.now)} 뒤 다시 시도` : "";
    return { cli, agents: d.agents.filter(a => limitKey(a.cli) === cli).map(a => a.name), plan: v?.plan, windows: v?.windows || [],
             stale: v?.stale ? `${dur(d.now - v.at)} 전 값` : "",
             why: (v?.error && v.error + retry) || d.usage.error || (v ? "한도 창 정보 없음" : cli === "agy" ? "사용량 메뉴에서 따로 조회합니다" : "이 CLI는 한도를 제공하지 않음") };
  });
}

// ── HTML 조각 ────────────────────────────────────────────────────────────────

function projectHTML(p) {
  return `<a class="project-card p-${projectColor(p.team)}" href="#/p/${encodeURIComponent(p.team)}">
    ${symbol(p.team)}
    <h3>${esc(p.team)}</h3><p class="clip">${esc(p.repo)}</p>
    <div class="card-bottom">${p.error ? `<span>상태를 읽지 못함: ${esc(p.error)}</span>` : `<span>에이전트 ${p.agents}명</span><span>작업 중 ${p.busy}명</span>
      <span>답장 대기 ${p.open}건</span><span>직접 확인 ${p.needs_attn + (p.checks || 0)}건</span>
      ${p.limited ? `<span>한도 소진 ${p.limited}명</span>` : ""}`}</div></a>`;
}

// 저장소가 없거나 원격까지 연결됐으면 줄을 만들지 않는다. 원격이 없을 때만 로컬 정보를 보인다
function gitLine(git, now) {
  if (git?.status === "error") return '<small class="git b-attn">Git 정보를 읽지 못했습니다</small>';
  if (git?.status !== "no_remote") return "";
  const last = git.last_commit;
  return `<small class="git">${[git.branch ? `브랜치 ${esc(git.branch)}` : "브랜치 없음",
    last ? `최근 커밋 ${esc(last.subject)} (${esc(ago(Date.parse(last.time) / 1000, now))})` : "커밋 없음",
    `바뀐 파일 ${git.changed}개`].join(" · ")}</small>`;
}

function headHTML(d) {
  return `<div class="clip"><a class="crumb" href="#/overview">${icon("left")}프로젝트</a><div class="line">${symbol(d.team)}<h1 class="clip">${esc(d.team)}</h1></div><small>${esc(d.repo)}</small>${gitLine(d.git, d.now)}</div>`;
}

// CLI 하나가 한 줄. 80%를 넘으면 그 한도를 같이 쓰는 에이전트로 바로 갈 수 있게 한다.
function limitHTML(l, now) {
  const name = `<b>${esc(l.cli)}${l.plan ? ` <small>${esc(l.plan)}</small>` : ""}${l.stale ? ` <small>${esc(l.stale)}</small>` : ""}</b>`;
  if (!l.windows.length) return `<div class="limit">${name}<span class="muted">${l.cli === "agy" ? "" : "확인 불가 "}<small>${esc(l.why)}</small></span></div>`;
  const passed = w => w.resets && w.resets <= now;   // 초기화가 지난 값은 지금 사용률이 아니다
  const top = Math.max(0, ...l.windows.filter(w => !passed(w)).map(w => Math.round(w.pct)));
  return `<div class="limit">${name}${l.windows.map(w => {
    const pct = Math.round(w.pct), cls = pct >= 100 ? "full" : pct >= 80 ? "warn" : "";
    if (passed(w)) return `<span class="window">${esc(w.label)} 확인 불가 <small>초기화 지남 · 지난 값 ${pct}%</small></span>`;
    const reset = w.resets ? `${dur(w.resets - now)} 뒤 초기화` : "";
    return `<span class="window">${esc(w.label)} <span class="bar" aria-hidden="true"><i class="${cls}" style="width:${Math.max(0, Math.min(100, pct))}%"></i></span>${pct}% <small>${reset}</small></span>`;
  }).join("")}${top >= 80 ? `<span class="window ${top >= 100 ? "full" : "warn"}">${top >= 100 ? "한도 소진" : "한도 임박"}${l.agents.length ? ": " : ""}<span>${l.agents.map(n => `<button class="link" data-act="agent" data-id="${esc(n)}">${esc(n)}</button>`).join(", ")}</span></span>` : ""}</div>`;
}

// 스레드에 사람이 볼 이유들. 닫히지 않은 `확인 요청:`도 직접 확인이다
const reasons = (d, t) => [...live(t).flatMap(problems), ...(d.checks || []).filter(x => x.thread === t.id).map(x => x.text)];

// 숫자 카드. 누르면 목록을 거르고, 먼저 볼 메시지(target)를 패널에 연다.
const target = (d, flag) => d.threads.filter(t => flags(t).includes(flag)).sort((a, b) => (a.ts ?? Infinity) - (b.ts ?? Infinity))[0];
function jumpHTML(d, flag, n, name, hint) {
  const t = target(d, flag);
  return `<button class="stat ${n ? `hot-${flag}` : ""}" data-act="jump" data-id="${flag}">
    <small>${name}</small><b>${n}건</b><span class="hint">${t ? `<span class="clamp">${esc(title(t))}</span><small>${hint(t)}</small>` : "<small>지금은 없습니다</small>"}</span></button>`;
}

function statsHTML(d) {
  const open = d.thread_counts.open, attn = d.needs_attn.length + (d.checks?.length || 0);
  const items = limitItems(d);
  const at = items.some(l => l.windows.length) && d.usage.limits_at ? ` · ${clock(d.usage.limits_at)} 조회` : "";
  return `<div class="stat limits"><small>API 사용량${at}</small><div class="limit-list">${items.map(l => limitHTML(l, d.now)).join("") || '<span class="muted">확인 불가</span>'}</div></div>
    ${jumpHTML(d, "open", open, "답장 대기", t => `${esc(t.missing.join(", "))}${t.ts ? ` · ${dur(d.now - t.ts)}째` : ""}`)}
    ${jumpHTML(d, "attn", attn, "직접 확인 필요", t => esc(reasons(d, t)[0]))}`;
}

const overviewAPI = () => typeof module !== "undefined" ? require("./overview.js") : globalThis.OverviewView;

function alertsHTML(d) {
  const out = [];
  if (!d.tmux_ok) out.push('<div class="alert">tmux를 실행할 수 없습니다. 대시보드를 팀과 같은 WSL 안에서 실행하세요.</div>');
  if (d.handoff) out.push(`<div class="alert info"><b>${esc(d.handoff[0])}</b> 앞 알림을 <b>${esc(d.handoff[1])}</b>에게 돌리는 중</div>`);
  // 스레드에 붙일 수 없는 NEEDS_ATTN 줄만 여기에. 나머지는 해당 스레드에 이유와 함께 나온다.
  const shown = new Set(d.threads.flatMap(messages).map(m => m.id));
  for (const l of d.needs_attn) {
    if (shown.has(l.split(":")[0])) continue;
    const raw = l.replace(/^MSG-\d+:\s*/, ""), say = reasonText(raw);
    out.push(`<div class="alert">${icon("info")} 직접 확인 필요: ${esc(say)}${say === raw ? "" : ` <small>${esc(raw)}</small>`}</div>`);
  }
  for (const x of d.checks || []) out.push(`<div class="alert">${icon("info")} 직접 확인 필요: ${esc(x.text)} <button class="link" data-act="thread" data-id="${esc(x.thread)}">메일 보기</button> ${overviewAPI().checkButton(x.key, "link", x.text)}</div>`);
  for (const x of d.duplicates || []) out.push(`<div class="alert">${icon("info")} 이슈 #${esc(x.issue)} 업무 ${x.threads.length}개가 함께 열려 있습니다: ${x.threads.map((t, i) =>   // 쉼표가 버튼 밖에 있으면 다음 줄 맨 앞으로 떨어진다
    `<button class="link" data-act="thread" data-id="${esc(t.id)}">${esc(t.title)}${i < x.threads.length - 1 ? "," : ""}</button>`).join(" ")}</div>`);
  return out.join("");
}

// 지금 활동 한 줄. 추론한 값에는 "추정"을 붙이고, 원본 명령과 파일 이름은 패널에서만 보인다
function activityText(a, now) {
  const x = a.activity, { text, basis, since } = x.now;
  const quiet = x.last_at && now - x.last_at >= 60;
  const when = since ? `${dur(now - since)}째` : !x.last_at || a.state === "off" ? ""
    : a.state !== "busy" ? `${dur(now - x.last_at)} 전 ${x.last_source === "화면 출력" ? "화면 출력" : "활동"}` : quiet ? `마지막 확인 ${dur(now - x.last_at)} 전` : "";
  if (text === "쉬는 중" && when) return when;   // 쉬는 중인 것은 상태에 이미 있다
  return [text, when, basis === "inferred" ? "추정" : ""].filter(Boolean).join(" · ");
}
const activityLine = (a, now) => a.activity ? `<span class="agent-task"><small>활동</small><span class="clip${/^(승인 대기|정체 의심)$/.test(a.activity.now.text) ? " b-attn" : ""}">${esc(activityText(a, now))}</span></span>` : "";

// 보낸 메시지의 단계. 홈, 스레드 패널, 에이전트 패널이 같이 쓴다. 근거가 없으면 "확인 불가"다
function stagesHTML(s, now) {
  const hm = t => new Date(t * 1000).toLocaleTimeString("ko-KR", { hour12: false, hour: "2-digit", minute: "2-digit" });
  const read = s.read.state === "replied" ? "읽음(답장으로 확인)" : s.read.state === "read" ? `읽음 ${hm(s.read.at)}`
    : s.read.state === "notified" ? "알림 받음 · 읽음 확인 불가" : "읽음 확인 불가";
  return `<span class="stages"><span>전달됨${s.delivery.notify_failed ? ' · <span class="b-attn">터미널 알림 실패</span>' : ""}</span><span>${read}</span><span>${s.reply ? `답장 옴 ${esc(shortTime(s.reply.time, now))}` : "답장 전"}</span></span>`;
}

const attach = session => `tmux attach -t "=${session}"`;

// style을 주면 그래프 위에 놓는 작은 카드
function agentHTML(d, a, style) {
  const on = ui.panel?.kind === "agent" && ui.panel.id === a.name, stuck = blocked(d, a.name).length;
  const model = `<small class="agent-model"><span class="clip">${esc(a.cli)} · ${esc(a.model)}</span><span class="clip">· ${a.role ? esc(a.role) : "역할 미확인"}</span></small>`;
  const lead = a.is_lead ? '<span class="agent-lead">팀장</span>' : "";
  const job = a.state === "busy" && a.pending.length === 1 && a.pending[0].work !== "막힘" ? "현재 업무" : "배정된 업무";   // 여럿이면 어느 것을 하는지 알 수 없다
  const need = stuck ? `<span class="need">${icon("info")}직접 확인 필요${stuck > 1 ? ` ${stuck}건` : ""}</span>` : "";
  const block = a.input_block ? `<span class="need">${icon("info")}<span>SSH로 들어가 직접 눌러야 함 · tmux 세션 ${esc(a.input_block.session)}</span></span>` : "";
  const wait = a.wait_reason && !a.activity?.now.text.startsWith(a.wait_reason) ? a.wait_reason : "";   // 활동 줄에 이미 적힌 사유는 되풀이하지 않는다
  return `<button class="agent ${on ? "selected" : ""}" data-act="agent" data-id="${esc(a.name)}" aria-pressed="${on}" style="${style || ""}">
    <span class="agent-top"><strong class="clip">${esc(a.name)}</strong>${lead}${style ? "" : model}<span class="state s-${a.state}"><i class="dot"></i>${esc(a.label)}</span></span>
    ${style ? `${model}${need}${block}` : `<span class="agent-task"><small>${job}</small><span class="clip">${a.pending.length ? esc(title(a.pending[0])) : "없음"}</span>${a.pending.length > 1 ? `<small>외 ${a.pending.length - 1}건</small>` : ""}</span>${activityLine(a, d.now)}${wait || need ? `
    <span class="agent-foot">${wait ? `<span class="agent-wait clip"><small>대기 사유</small> ${esc(wait)}</span>` : ""}${need}</span>` : ""}${block}`}</button>`;
}

function threadRow(d, t) {
  const f = flags(t);
  const why = [...new Set(reasons(d, t))];
  const on = ui.panel?.kind === "thread" && ui.panel.id === t.id;
  return `<button class="thread ${on ? "selected" : ""}" data-act="thread" data-id="${esc(t.id)}" aria-pressed="${on}">
    <span class="line"><span class="route">${route(t)}</span><span class="end">${t.status === "done" || !dropped(t) ? `<span class="state b-${t.status}"><i class="dot"></i>${FLAG[t.status === "open" ? "open" : "done"]}</span> · ` : ""}${WORK[t.work?.state] ? `<span class="${workClass(t)}">${WORK[t.work.state]}</span> · ` : ""}<span title="${esc(t.last)}">${esc(shortTime(t.last, d.now))}</span></span></span>
    <span class="subject">${esc(title(t))}</span>${t.display_summary ? `
    <span class="summary clip">${esc(t.display_summary)}</span>` : ""}${why.length ? `
    <span class="facts">${why.map(r => `<span class="state b-${f[0]}">${icon("info")}${esc(r)}</span>`).join("")}</span>` : ""}</button>`;
}

// 표시 중인 스레드의 보낸이, 받는이, 제목, 요약에서만 찾는다
const found = (t, q) => messages(t).some(m => [m.from, ...m.to, m.subject, m.display_title, m.display_summary]
  .some(v => String(v ?? "").toLowerCase().includes(q)));

function mailHTML(d) {
  const q = ui.query.trim().toLowerCase();
  const list = [...d.threads].sort((a, b) => rank(a) - rank(b)).filter(t => !q || found(t, q));
  const has = k => list.filter(t => k === "all" || flags(t).includes(k));
  const rows = has(ui.filter);
  const total = d.thread_counts.total;
  return `<div class="filters">${[["all", "전체"], ...Object.entries(FLAG)].map(([k, n]) =>
      `<button class="${ui.filter === k ? "on" : ""}" aria-pressed="${ui.filter === k}" data-act="filter" data-id="${k}">${n} ${has(k).length}</button>`).join("")}
      ${total > d.threads.length ? `<small>전체 ${total}개 중 ${d.threads.length}개 표시</small>` : ""}</div>
    ${rows.length ? `<div class="threads">${rows.map(t => threadRow(d, t)).join("")}</div>`
      : q ? '<div class="empty">검색 결과가 없습니다. <button class="ui-action" data-act="clear-search">지우기</button></div>'
      : `<div class="empty">${total ? "해당하는 스레드가 없습니다." : "아직 주고받은 메일이 없습니다."}</div>`}`;
}

// main* 은 위 줄, 나머지는 아래 줄 (agents.conf 의 이름 규칙)
function graphHTML(d) {
  if (!d.agents.length) return '<div class="empty">agents.conf에 에이전트가 없습니다.</div>';
  const isMain = a => a.name.startsWith("main");
  const pos = {};
  for (const [row, y] of [[d.agents.filter(isMain), 22], [d.agents.filter(a => !isMain(a)), 78]])
    row.forEach((a, i) => pos[a.name] = { x: 100 * (i + .5) / row.length, y, n: row.length });

  const edges = {};
  for (const t of d.threads) for (const m of messages(t)) for (const to of m.to) {
    if (!pos[m.from] || !pos[to] || m.from === to) continue;
    const key = [m.from, to].sort((a, b) => pos[a].y - pos[b].y || pos[a].x - pos[b].x).join("\n");
    const e = edges[key] ??= { n: 0, live: false };
    e.n++;
    if (m === t && waits(t, to)) e.live = true;
  }
  const lines = [], labels = [];
  for (const [key, e] of Object.entries(edges)) {
    const [a, b] = key.split("\n").map(n => pos[n]);
    const bend = a.y === b.y ? (a.y < 50 ? 18 : -18) : 0;   // 같은 줄이면 안쪽으로 휜다
    const c1 = { x: a.x, y: bend ? a.y + bend : 50 }, c2 = { x: b.x, y: bend ? b.y + bend : 50 };
    const s = .35, at = k => (1 - s) ** 3 * a[k] + 3 * (1 - s) ** 2 * s * c1[k] + 3 * (1 - s) * s * s * c2[k] + s ** 3 * b[k];
    lines.push(`<path class="${e.live ? "live" : ""}" d="M${a.x} ${a.y} C${c1.x} ${c1.y} ${c2.x} ${c2.y} ${b.x} ${b.y}"/>`);
    labels.push(`<span class="edge-label ${e.live ? "live" : ""}" style="left:${at("x")}%;top:${at("y")}%">${e.n}통${e.live ? "<span> · 답장 대기</span>" : ""}</span>`);
  }
  return `<div class="graph"><svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${lines.join("")}</svg>${labels.join("")}
    ${d.agents.map(a => agentHTML(d, a, `left:${pos[a.name].x}%;top:${pos[a.name].y}%;width:${Math.min(40, 90 / pos[a.name].n)}%`)).join("")}</div>
    <small>표시된 스레드 ${d.threads.length}개 기준. 실선은 아직 답장을 기다리는 연결입니다.</small>`;
}

const logLines = lines => lines.map(l => /실패|타임아웃|알 수 없는|자동 배달 안 함/.test(l) ? `<span class="err">${esc(l)}</span>` : esc(l)).join("\n");
function logHTML(d) {
  const rows = d.threads.flatMap(t => messages(t).flatMap(m => [
    { time: m.time, t, text: `${route(m)}`, kind: m === t ? "메일" : "답장" },
    ...m.delivery.filter(x => x.state !== "sent").map(x => ({ time: x.time, t, bad: true, kind: "전달 안 됨",
      text: esc(x.state === "held" ? reasonText("depth=") : problems({ attn: [], delivery: [x] })[0]) })),
  ])).sort((a, b) => b.time < a.time ? -1 : b.time > a.time ? 1 : 0).slice(0, 60);
  return `${rows.length ? `<div class="threads">${rows.map(r => `<button class="event ${r.bad ? "bad" : ""}" data-act="thread" data-id="${esc(r.t.id)}">
      <small title="${esc(r.time)}">${esc(shortTime(r.time, d.now))}</small><small>${r.kind}</small><span><b>${r.text}</b> ${esc(title(r.t))}</span></button>`).join("")}</div>`
      : '<div class="empty">아직 활동 기록이 없습니다.</div>'}
    <button class="more" data-act="raw" aria-expanded="${!!ui.raw}">개발자 로그 ${ui.raw ? "닫기" : "보기"}</button>
    ${ui.raw ? `<pre class="log">${logLines([...d.relay].reverse()) || "relay.log 기록이 없습니다."}</pre>` : ""}`;
}

const VIEWS = {
  mail: ["팀 대화", mailHTML, "mail"],
  graph: ["협업 그래프", graphHTML, "network"],
  log: ["활동 기록", logHTML, "activity"],
  report: ["대화 흐름 보고서", null, "list"],   // report.js가 #report 안을 직접 그린다
};
const tabsHTML = () => Object.entries(VIEWS).map(([k, [n, , i]]) =>
  `<button class="${ui.view === k ? "on" : ""}" aria-pressed="${ui.view === k}" data-act="view" data-id="${k}">${icon(i)}${n}</button>`).join("");

// ── 오른쪽 패널 ──────────────────────────────────────────────────────────────

// {head, sections, flagged}. 구역 하나는 {key, html, label?, fold?, open?, cls?, body?}.
// fold면 <details>. open은 처음 만들 때만 쓰고, 그 뒤로는 사람이 연 상태를 그대로 둔다. label이 없으면 접는 줄을 숨긴다. body는 열렸을 때 Markdown으로 그린다
const headBtns = () => `<button class="close" data-act="fold" aria-expanded="${!ui.folded}" aria-label="상세 패널 ${ui.folded ? "펼치기" : "접기"}">${ui.folded ? "펼치기" : "접기"}</button><button class="close" data-act="close" aria-label="상세 패널 닫기">${icon("x")}</button>`;
const headLine = (name, extra = "") => `<div class="line"><h3>${esc(name)}</h3>${extra}${headBtns()}</div>`;
const fixed = (key, html, label) => ({ key, html, label });
const folded = (key, label, html, more = {}) => ({ key, label: esc(label), html, fold: true, ...more });
const nothing = text => `<p class="muted">${esc(text)}</p>`;
const only = (name, text) => ({ head: headLine(name), sections: [fixed("empty", `<div class="empty">${esc(text)}</div>`)] });
const num = m => parseInt(m.id.slice(4));

// 머리에 이미 보인 제목·요약 줄은 본문에서 되풀이하지 않는다
const bodyOf = m => [["제목", m.display_title], ["요약", m.display_summary]].reduce((s, [k, v]) => v ? s.replace(new RegExp(`^${k}:[ \\t]*(.*)(\\n|$)`, "m"), (all, x) => x.trim() === v ? "" : all) : s, m.body).trim();

// 메일이 하나면 보낸이와 시각도 머리에 있으므로 접는 줄 없이 본문만 둔다. head는 머리에 제목이 나온 메일
function msgSection(m, open, { alone = false, head = false } = {}) {
  const body = head ? bodyOf(m) : m.body;
  const bad = problems(m).length;
  return { key: m.id, fold: true, open, cls: `msg ${bad ? "flagged" : ""}`, depth: Math.min(m.depth || 0, 3), body,
    label: alone ? "" : `<b>${route(m)}</b> <span>${esc(m.time)}</span>${bad ? ' <span class="b-attn">확인 필요</span>' : ""}`,
    html: `${m.sample ? "" : `<small>${esc(deliveryText(m))}</small>`}
      ${m.attn.map(r => `<div class="reason">직접 확인: ${esc(reasonText(r))}${reasonText(r) === r ? "" : ` <small>${esc(r)}</small>`}</div>`).join("")}
      <div class="msg-body">${esc(body)}</div>` };
}

function rejected(ms) {
  const rows = ms.flatMap(m => (m.ignored || []).map(x => `<p><code>${esc(x.line)}</code><br><small>${esc(x.reason)}</small></p>`));
  return rows.length ? [fixed("ignored", rows.join(""), "인정되지 않은 변경")] : [];
}

// 저장소 주소(d.repo_url)를 알 때만 이슈를 링크로 건다
function issueLinks(d, ms) {
  const found = ms.flatMap(m => [...`${m.display_title || ""} ${m.subject} ${m.body}`.matchAll(/(?<![\w&#/])#(\d{1,5})(?!\w)/g)].map(x => +x[1]));
  return [...new Set(found)].sort((a, b) => a - b).map(n => d.repo_url
    ? `<a href="${esc(d.repo_url)}/issues/${n}" target="_blank" rel="noopener noreferrer">#${n}</a>` : `#${n}`);
}

function details(d, ms) {
  const issues = issueLinks(d, ms);
  return folded("details", "세부 정보", `<span class="facts-list">${issues.length ? `<span>관련 이슈</span><span>${issues.join(", ")}</span>` : ""}
    <span>메시지 ID</span><span>${ms.map(m => esc(m.id)).join(", ")}</span></span>`);
}

// 이전 지시 ↔ 새 지시
function links(d, t) {
  const go = (id, say) => `<button class="link" data-act="thread" data-id="${esc(id)}">${say}: ${esc((x => x ? title(x) : id)(d.threads.find(x => x.id === id)))}</button>`;
  const out = [...(t.work?.by ? [go(t.work.by, `${t.work.state.replace("됨", "")}한 메일${t.work.to ? ` (새 담당 ${esc(t.work.to)})` : ""}`)] : []),
    ...(t.changes || []).map(id => go(id, "이전 지시"))];
  return out.length ? `<p class="links">${out.join("")}</p>` : "";
}

// 답할 상대는 이 스레드에서 업무를 받은 팀 에이전트. 받은 쪽이 팀에 없으면 보낸 에이전트다
function replyButtons(d, t) {
  if (!d.can_message) return "";
  const inTeam = names => names.filter(n => d.agents.some(a => a.name === n));
  const to = inTeam(t.to).length ? inTeam(t.to) : inTeam([t.from]);
  return to.length ? `<p class="row-actions">${to.map(n => `<button class="ui-action" data-act="message" data-id="${esc(n)}">${esc(n)}에게 메시지 보내기</button>`).join("")}</p>` : "";
}

function threadParts(d, t) {
  const ms = messages(t), latest = ms.reduce((a, b) => num(b) > num(a) ? b : a);
  const mine = (d.sent || []).find(s => s.id === t.id);
  return { head: `${headLine(title(t))}${mine ? stagesHTML(mine, d.now) : ""}<div class="line meta">${ms.length > 1 ? "" : `<span class="route">${route(t)}</span><small>${esc(t.time)}</small>`}${badges(t)}<span class="${workClass(t)}">업무 상태: ${esc(t.work?.state || "미확인")}</span>${t.missing.length ? `<small>${esc(t.missing.join(", "))}의 답장 ${dropped(t) ? "없음" : "대기"}</small>` : ""}</div>
      ${links(d, t)}${replyButtons(d, t)}
      ${t.display_summary ? `<p class="gist">${esc(t.display_summary)}</p>` : ""}`,
    sections: [...ms.map(m => msgSection(m, m === latest || problems(m).length > 0, { alone: ms.length === 1, head: m === t })), ...rejected(ms), details(d, ms)], flagged: true };
}

const RESULT = { test: "테스트", edit: "수정", commit: "커밋", error: "오류", mail: "메일", lead: "팀장", start: "시작", end: "종료" };
function activitySections(d, a) {
  const x = a.activity;
  if (!x) return [];
  const now = x.now, facts = [["하는 일", now.text + (now.since ? ` · ${dur(d.now - now.since)}째` : "")], ...(now.detail ? [["원본", now.detail]] : []),
    ["근거", `${{ observed: "관측", inferred: "추정", unknown: "확인 불가" }[now.basis]} (${now.source})${now.since && now.since === x.last_at ? "" : ` · 마지막 활동 ${x.last_at ? `${ago(x.last_at, d.now)}${now.source.includes(x.last_source) ? "" : ` (${x.last_source})`}` : "확인 불가"}`}`]];
  const rows = x.events.map(e => {
    const bad = e.type === "error" || e.title === "테스트 실패";
    const inside = `<span${bad ? ' class="b-attn"' : ""}>${esc(e.title)}${e.count > 1 ? ` ${e.count}번` : ""}</span><small>${esc(dayClock(e.at, d.now))} · ${RESULT[e.type]}${e.basis === "inferred" ? " · 추정" : ""}</small>${e.detail ? `<small class="${e.message ? "" : "mono"}">${esc(e.detail)}</small>` : ""}`;
    const task = e.related ? `<button class="link" data-act="thread" data-id="${esc(e.related.id)}">관련 업무(추정): ${esc(e.related.title)}</button>` : "";
    return (e.message ? `<button class="item" data-act="thread" data-id="${esc(threadOf(d, e.message))}">${inside}</button>` : `<div class="item">${inside}</div>`) + task;
  });
  const note = x.log ? "" : `<p><small>이 에이전트의 세션 기록을 찾지 못했습니다. 명령과 파일 수정은 확인 불가입니다.</small></p>`;
  return [fixed("now", `<span class="facts-list">${facts.map(([k, v]) => `<span>${k}</span><span>${esc(v)}</span>`).join("")}</span>`, "지금 활동"),
    folded("events", `최근 활동 ${rows.length}건`, (rows.join("") || nothing("기록 없음")) + note, { open: true })];
}
// 답장을 누르면 그 답장이 든 스레드를 연다
const threadOf = (d, id) => d.threads.find(t => messages(t).some(m => m.id === id))?.id || id;

function agentParts(d, a) {
  const all = d.threads.flatMap(t => messages(t).map(m => ({ m, t })));
  const mine = all.filter(({ m }) => m.from === a.name || m.to.includes(a.name)).sort((x, y) => num(y.m) - num(x.m));
  const basis = `<p><small>표시된 스레드 ${d.threads.length}개 기준</small></p>`;
  const row = (id, name, sub) => `<button class="item" data-act="thread" data-id="${esc(id)}"><span>${esc(name)}</span><small>${sub}</small></button>`;
  const list = (rows, none) => rows.length ? rows.join("") : nothing(none);

  const jobs = a.pending.map(p => row(p.id, title(p), `${esc(p.from)}에게 받음 · ${WORK[p.work] || "답장 전"}`));
  const stuck = blocked(d, a.name).map(t => row(t.id, title(t), `<span class="b-attn">${esc(live(t).flatMap(problems)[0])}</span>`));
  const done = d.threads.filter(t => t.to.includes(a.name) && !t.missing.includes(a.name))
    .map(t => row(t.id, title(t), `${esc(t.from)}에게 받음 · 답장함 · 업무 상태 ${esc(t.work?.state || "미확인")}`));
  const asked = a.delegated.map(x => row(x.id, title(x), `${esc(x.to.join(", "))}의 답장 대기`));
  const peers = {};
  for (const { m } of mine) for (const name of new Set(m.from === a.name ? m.to : [m.from])) if (name !== a.name) peers[name] = (peers[name] || 0) + 1;
  const tok = a.tokens, limit = limitItems(d).find(l => l.cli === limitKey(a.cli));
  const facts = [["CLI", a.cli], ["모델", a.model], ["마지막 출력", ago(a.last_output, d.now)],
    ["토큰", tok ? `입력 ${fmtTok(tok.inp)} · 출력 ${fmtTok(tok.out)} · 캐시 ${fmtTok(tok.cache_r + tok.cache_w)}` : "확인 불가"]];
  const ids = new Set(mine.map(x => x.m.id));
  const lines = d.relay.filter(l => ids.has(l.match(/MSG-\d+/)?.[0]));
  // 자기 섹션을 먼저, 나머지 섹션은 그 아래에
  const ctx = Object.entries(d.context).sort(([x], [y]) => (y === a.name) - (x === a.name));

  const role = [["기본 역할", a.role || "미확인"], ["팀장", a.is_lead == null ? "미확인" : a.is_lead ? "예" : "아니오"],
    ...(a.wait_reason ? [["대기 사유", a.wait_reason]] : [])];

  const issues = issueLinks(d, mine.map(x => x.m));
  const block = a.input_block;
  return { head: headLine(a.name, `<span class="state s-${a.state}"><i class="dot"></i>${esc(a.label)}</span>`), sections: [
    ...(block ? [fixed("block", `<p class="b-attn">${esc(block.text)}</p><p>SSH로 들어가 직접 눌러야 함 · tmux 세션 <b>${esc(block.session)}</b></p><pre class="term">${esc(attach(block.session))}</pre><button class="ui-action" data-act="copy" data-id="${esc(attach(block.session))}">${esc(ui.copied || "명령 복사")}</button>`, "창에 막힘")] : []),
    fixed("role", `<span class="facts-list">${role.map(([k, v]) => `<span>${k}</span><span>${esc(v)}</span>`).join("")}</span>`, "역할"),
    folded("duties", "주요 책임", a.duties ? `<div class="msg-body">${esc(a.duties)}</div>` : nothing("미확인"), { body: a.duties }),
    ...(stuck.length ? [fixed("stuck", stuck.join(""), "직접 확인 필요")] : []),
    fixed("jobs", list(jobs, "없음"), `배정된 업무 ${jobs.length}건`),
    ...activitySections(d, a),
    folded("done", `답장한 업무 ${done.length}건`, list(done, "없음") + basis),
    folded("waits", `기다리는 대상 ${asked.length}건`, list(asked, "없음")),
    folded("issues", "관련 이슈", (issues.length ? `<p>${issues.join(", ")}</p>` : nothing("없음")) + basis),
    folded("peers", "협업 상대", (Object.keys(peers).length
      ? `<span class="facts-list">${Object.entries(peers).map(([k, n]) => `<span>${esc(k)}</span><span>메일 ${n}통</span>`).join("")}</span>` : nothing("없음")) + basis),
    folded("recent", "최근 메시지", list(mine.slice(0, 5).map(({ m, t }) => row(t.id, title(m.subject || m.display_title ? m : t), `${route(m)} · ${esc(shortTime(m.time, d.now))}`)), "없음") + basis),
    folded("model", "모델과 사용량", `<span class="facts-list">${facts.map(([k, v]) => `<span>${k}</span><span>${esc(v)}</span>`).join("")}</span>${limit ? limitHTML({ ...limit, agents: [] }, d.now) : ""}`),
    folded("term", "터미널", a.state === "off" ? nothing("tmux 세션이 없습니다.") : a.tail.length ? `<pre class="term">${esc(a.tail.join("\n"))}</pre>` : nothing("터미널 화면이 비어 있습니다."), { cls: "tail" }),
    folded("log", "로그", `${lines.length ? `<pre class="term">${logLines(lines)}</pre>` : nothing("최근 relay.log에 이 에이전트의 기록이 없습니다.")}<p><small>tmux 세션: ${esc(a.session)}</small></p>`),
    folded("ctx", "컨텍스트", ctx.map(([k, v]) => `<h4>${esc(k)}</h4><pre class="term">${esc(v) || "(비어 있음)"}</pre>`).join("") || nothing("context.md가 없거나 비어 있습니다.")),
  ] };
}

function panelParts(d) {
  const id = ui.panel.id;
  if (ui.panel.kind === "mail") {
    // 샘플 근거는 샘플 원문, 실제 보고서 근거는 같은 팀 메일함에서 찾는다.
    if (d.report_mail_loading === id) return only(id, "원본 메일을 불러오는 중…");
    const sample = Report.current() === "live" ? null : sampleMail(id);
    const m = sample || d.threads.flatMap(messages).find(x => x.id === id) || (d.report_mail?.id === id ? d.report_mail : null);
    if (!m) return only(id, d.report_mail_error || "이 메일을 찾을 수 없습니다.");
    return { head: `${headLine(title(m))}<div class="line meta"><span class="route">${route(m)}</span><small>${esc(m.time)}</small>${m.sample ? "<small>샘플 메일</small>" : ""}</div>
        ${m.display_summary ? `<p class="gist">${esc(m.display_summary)}</p>` : ""}`,
      sections: [msgSection({ ...m, depth: 0 }, true, { alone: true, head: true }), details(d, [m])] };
  }
  if (ui.panel.kind === "thread") {
    const t = d.threads.find(x => x.id === id);
    return t ? threadParts(d, t) : only(id, "이 스레드는 더 이상 목록에 없습니다.");
  }
  const a = d.agents.find(x => x.name === id);
  return a ? agentParts(d, a) : only(id, "agents.conf에 없는 에이전트입니다.");
}

const sampleMail = id => {
  const m = typeof Report !== "undefined" && Report.mail(id);
  return m && { id, from: String(m.from), to: [].concat(m.to).map(String), subject: String(m.subject ?? ""), time: String(m.time ?? ""),
                body: String(m.body ?? ""), attn: [], delivery: [], sample: true };
};

// ── 그리기 ───────────────────────────────────────────────────────────────────

const $ = id => document.getElementById(id);
const drawn = {};

// 내용이 바뀐 곳만 다시 그린다 (텍스트 선택, 스크롤, 포커스가 3초마다 날아가지 않게)
function put(id, html) {
  if (drawn[id] === html) return false;
  drawn[id] = html;
  const el = $(id), f = el.contains(document.activeElement) ? document.activeElement.dataset : null;
  el.innerHTML = html;
  if (f?.act) focusOn(el, f.act, f.id);
  return true;
}
function focusOn(root, act, id) {
  [...root.querySelectorAll(`[data-act="${act}"]`)].find(x => x.dataset.id === id)?.focus({ preventScroll: true });
}

// 패널 구역은 key마다 노드를 하나씩 두고 내용이 바뀐 곳만 고친다. 펼침, 스크롤, 초점, 글자 선택이 3초 갱신에도 남는다
const nodes = new Map();
const selecting = el => { const s = getSelection(); return !s.isCollapsed && el.contains(s.anchorNode); };
function drawBody(node) {
  if (!node.pending || (node.tagName === "DETAILS" && !node.open)) return;   // 닫힌 곳의 도표는 크기를 잴 수 없다
  Rich.render(node.querySelector(".msg-body"), node.pending);
  node.pending = null;
}
function sectionNode(s) {
  let node = nodes.get(s.key);
  if (!node) {
    node = document.createElement(s.fold ? "details" : "section");
    node.append(document.createElement(s.fold ? "summary" : "h4"), document.createElement("div"));
    node.open = !!s.open;
    node.addEventListener("toggle", () => drawBody(node));
    nodes.set(s.key, node);
  }
  const [label, box] = node.children;
  node.className = `sec ${s.cls || ""}`;
  node.style.marginLeft = s.depth ? `${s.depth * 12}px` : "";
  label.hidden = !s.label;
  if (node.label !== s.label) label.innerHTML = node.label = s.label || "";
  if (node.html !== s.html && !selecting(box)) {
    const f = box.contains(document.activeElement) ? document.activeElement.dataset : null;
    box.innerHTML = node.html = s.html;
    if (f?.act) focusOn(box, f.act, f.id);
    node.pending = s.body;
    drawBody(node);
  }
  return node;
}
function putSections(el, sections) {
  const wanted = sections.map(sectionNode);
  wanted.forEach((n, i) => { if (el.children[i] !== n) el.insertBefore(n, el.children[i] || null); });
  while (el.children.length > wanted.length) el.lastChild.remove();
}

// ── 메시지 보내기 ────────────────────────────────────────────────────────────

// 에이전트마다 입력 요소를 하나씩 두고 다시 만들지 않는다. 쓰던 글, 커서, 한글 조합이 3초 갱신에도 남는다
const composers = new Map();
const SEND_HINT = globalThis.matchMedia?.("(pointer: coarse)").matches ? "" : "Ctrl/⌘+Enter로 보내기";   // 폰에는 없는 키다
const NO_SEND = "--listen으로 켜고 로그인하면 보낼 수 있습니다";

function composer(team, to) {
  const key = JSON.stringify([team, to]);
  if (composers.has(key)) return composers.get(key);
  const make = (tag, props) => Object.assign(document.createElement(tag), props);
  const form = make("form", { className: "compose" });
  const area = make("textarea", { rows: 2, maxLength: 4000, placeholder: `${to}에게 보낼 메시지` });
  area.setAttribute("aria-label", `${to}에게 보낼 메시지`);
  const note = make("span", { className: "compose-note" });
  note.setAttribute("role", "status");
  const button = make("button", { className: "ui-action primary", type: "submit", textContent: "보내기", title: "Ctrl/⌘+Enter" });
  const row = make("div", { className: "compose-row" });
  row.append(note, button);
  const last = make("div", { className: "compose-last" });
  form.append(last, area, row);
  const c = { form, area, note, button, last, sending: false, can: false, block: "" };
  composers.set(key, c);
  const say = (text, bad) => { note.className = `compose-note ${bad ? "bad" : "muted"}`; note.textContent = text; };
  // block은 창에 막힌 이유. 보내기만 끄고 글칸은 두어 쓰던 글을 이어 쓸 수 있다
  c.allow = (can, block = "") => {
    if (c.shown && c.can === can && c.block === block) return;
    c.shown = true;
    c.can = can;
    c.block = block;
    area.disabled = !can;
    button.disabled = !can || !!block || c.sending;
    say(!can ? NO_SEND : block ? `보낼 수 없음: ${block}` : SEND_HINT, !!block);
  };
  area.addEventListener("keydown", e => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
  });
  form.addEventListener("submit", async e => {
    e.preventDefault();
    if (c.sending || !c.can || c.block || !area.value.trim()) return;
    c.sending = button.disabled = area.readOnly = true;
    say("보내는 중…");
    try {
      const registry = await (await fetch("/api/registry", { cache: "no-store" })).json();
      const response = await fetch("/api/message", { method: "POST", body: JSON.stringify({ team, to, body: area.value }),
        headers: { "Content-Type": "application/json", "X-Control-Token": registry.token || "" } });
      if (response.status === 401) globalThis.toLogin?.();
      const data = await response.json();
      if (!response.ok) say(data.error || "보내지 못했습니다.", true);
      else {
        area.value = "";
        const link = make("button", { className: "link", type: "button", textContent: `${data.id} 보냄 · 스레드 열기` });
        link.dataset.act = "thread";
        link.dataset.id = data.id;
        say("");
        note.classList.add("sent");
        note.append(link);
        document.dispatchEvent(new CustomEvent("team:changed"));
      }
    } catch { say("서버에 연결하지 못했습니다. 보내졌는지 메일 목록을 확인하세요.", true); }
    c.sending = area.readOnly = false;
    button.disabled = !c.can || !!c.block;
  });
  return c;
}

function renderCompose(d, team) {
  const foot = $("panel-foot");
  const a = ui.panel?.kind === "agent" && d.agents.find(x => x.name === ui.panel.id);
  foot.hidden = !a;
  if (!a) return;
  const c = composer(team, a.name);
  if (foot.firstChild !== c.form) foot.replaceChildren(c.form);
  c.allow(!!d.can_message, a.input_block?.text);
  const s = (d.sent || []).find(x => x.to.includes(a.name));
  const html = s ? `<small>마지막으로 보낸 것 <button type="button" class="link" data-act="thread" data-id="${esc(s.thread)}">${esc(s.title)}</button></small>${stagesHTML(s, d.now)}` : "";
  if (c.html !== html) c.last.innerHTML = c.html = html;
  if (ui.compose) { ui.compose = false; c.area.focus(); }
}

let panelKey = null;
function renderPanel(d, team) {
  const panel = $("panel");
  panel.hidden = !ui.panel;
  $("columns").classList.toggle("open", !!ui.panel);
  if (!ui.panel) { panelKey = null; return; }
  const key = JSON.stringify(ui.panel), fresh = key !== panelKey, el = $("panel-body");
  const hadFocus = panel.contains(document.activeElement);
  if (fresh) { ui.folded = false; nodes.clear(); el.replaceChildren(); }
  panel.classList.toggle("folded", !!ui.folded);
  $("columns").classList.toggle("folded", !!ui.folded);
  const p = panelParts(d);
  if (fresh || !selecting($("panel-head"))) put("panel-head", p.head);
  putSections(el, p.sections);
  renderCompose(d, team);
  if (fresh) {
    el.scrollTop = 0;
    // 카드가 여러 줄이면 패널이 화면 아래에서 열려 누른 반응이 없어 보인다
    if (panel.getBoundingClientRect().top > innerHeight - 200) panel.scrollIntoView({ block: "nearest" });
    if (p.flagged) el.querySelector(".msg.flagged")?.scrollIntoView({ block: "nearest" });
  }
  // 누른 줄이 사라지면 초점을 패널에 남긴다
  if (hadFocus && !panel.contains(document.activeElement)) focusOn(panel, "close");
  panelKey = key;
}

function render(last, conn, team) {
  const detail = !!team;
  document.body.classList.toggle("detail", detail);
  document.body.classList.toggle("stale", !!last && conn.state !== "ok");
  const seen = last ? ` · ${clock(last.now)} 값 표시 중` : "";
  const text = { loading: "불러오는 중", ok: `연결됨 · ${last ? clock(last.now) : ""} 갱신`,
                 lost: `서버 연결 끊김, 다시 연결 중${seen} · 계속되면 SSH에서 bash dashboard/boot.sh`, error: `서버 오류: ${conn.msg}${seen}` }[conn.state];
  $("conn").className = `conn ${conn.state}`;
  put("conn", `<span class="dot"></span>${esc(text)}`);
  $("home").hidden = detail;
  $("detail").hidden = !detail;
  document.title = detail ? `${team} · agentstudio.` : "agentstudio.";
  if (!last) {
    // 앞에 보던 팀의 내용이 남지 않게 비운다
    for (const id of ["detail-head", "stats", "alerts", "agents", "tabs"]) put(id, "");
    // hash로 지정된 패널 선택은 보존하고, 응답이 도착하면 그때 내용을 만든다.
    $("panel").hidden = true;
    $("columns").classList.remove("open");
    panelKey = null;
    put(detail ? "view" : "project", `<div class="empty">${esc(text)}</div>`);
    return;
  }
  const d = last;
  for (const t of d.threads || []) t.check = (d.checks || []).some(x => x.thread === t.id);
  if (!detail) { put("project", d.projects.map(projectHTML).join("") || `<div class="empty">아직 찾은 프로젝트가 없습니다</div>`); return; }
  put("detail-head", headHTML(d));
  put("stats", statsHTML(d));
  put("alerts", alertsHTML(d));
  put("agents", d.agents.map(a => agentHTML(d, a)).join(""));
  put("tabs", tabsHTML());
  $("mail-search").hidden = ui.view !== "mail";   // 입력창은 다시 그리지 않는다. 글자, 커서, 한글 조합이 남는다
  const report = ui.view === "report";
  $("view").hidden = report;
  $("report").hidden = !report;
  if (report) Report.mount($("report"), team);
  else put("view", VIEWS[ui.view][1](d));
  renderPanel(d, team);
}

const AgentTeamView = { limitHTML,
  ui, blocked, reasonText, shortTime, flags, limitItems, projectHTML, statsHTML, alertsHTML, headHTML,
  VIEWS, panelParts, target, focusOn, render, $, stagesHTML,
};

if (typeof module !== "undefined") module.exports = AgentTeamView;
else globalThis.AgentTeamView = AgentTeamView;
})();
