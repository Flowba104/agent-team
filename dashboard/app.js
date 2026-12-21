"use strict";
// 홈은 /api/projects, 상세는 /api/state?team= 을 주기적으로 읽어 그린다. 화면에 나오는 값은 모두 그 응답에서만 온다.

const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const icon = name => `<i class="icon i-${name}" aria-hidden="true"></i>`;   // static/icons/*.svg
// 프로젝트 색은 이름으로 정해진다 (같은 팀은 항상 같은 색)
const COLORS = ["blue", "purple", "teal", "indigo", "gray"];
const projectColor = name => COLORS[[...name].reduce((h, c) => (h * 31 + c.codePointAt(0)) >>> 0, 0) % COLORS.length];
const symbol = name => `<span class="symbol p-${projectColor(name)}" aria-hidden="true">${esc([...name][0])}</span>`;

// panel: null | {kind: "thread"|"agent", id}
const ui = { view: "mail", filter: "all", panel: null, tab: "term" };

// ── 값 다듬기 ────────────────────────────────────────────────────────────────

function dur(s) {
  s = Math.max(0, Math.round(s));
  if (s < 60) return `${s}초`;
  if (s < 3600) return `${Math.floor(s / 60)}분`;
  if (s < 86400) return `${Math.floor(s / 3600)}시간 ${Math.floor(s % 3600 / 60)}분`;
  return `${Math.floor(s / 86400)}일 ${Math.floor(s % 86400 / 3600)}시간`;
}
const ago = (ts, now) => ts ? `${dur(now - ts)} 전` : "기록 없음";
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
const title = t => t.subject || Rich.preview(t.body) || "(제목 없음)";
const route = m => `${esc(m.from)} → ${esc(m.to.join(", "))}`;
const messages = t => [t, ...t.replies];

// 한 스레드가 여러 상태일 수 있다 (예: 답장 대기이면서 전송 실패)
function flags(t) {
  const ms = messages(t);
  const f = [];
  if (ms.some(m => m.attn.length)) f.push("attn");
  if (ms.some(m => undelivered(m).length)) f.push("failed");
  f.push(t.status === "open" ? "open" : "done");
  return f;
}
const FLAG = { attn: "직접 확인", failed: "전송 실패", open: "답장 대기", done: "완료" };
const rank = t => Object.keys(FLAG).indexOf(flags(t)[0]);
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
const blocked = (d, name) => d.threads.filter(t => messages(t).some(m => m.to.includes(name) && (m !== t || t.missing.includes(name))
  && (undelivered(m).length ? undelivered(m).some(x => x.to === name) : m.attn.length)));

const limitKey = cli => cli === "antigravity" ? "agy" : cli;
function limitItems(d) {
  const limits = d.usage.limits || {};
  return [...new Set(d.agents.map(a => limitKey(a.cli)))].map(cli => {
    const v = limits[cli];
    const retry = v?.retry_at ? `, ${dur(v.retry_at - d.now)} 뒤 다시 시도` : "";
    return { cli, agents: d.agents.filter(a => limitKey(a.cli) === cli).map(a => a.name), plan: v?.plan, windows: v?.windows || [],
             stale: v?.stale ? `${dur(d.now - v.at)} 전 값` : "",
             why: (v?.error && v.error + retry) || d.usage.error || (v ? "한도 창 정보 없음" : "이 CLI는 한도를 제공하지 않음") };
  });
}

// ── HTML 조각 ────────────────────────────────────────────────────────────────

function projectHTML(p) {
  return `<a class="project-card p-${projectColor(p.team)}" href="#team=${encodeURIComponent(p.team)}">
    ${symbol(p.team)}
    <h3>${esc(p.team)}</h3><p class="clip">${esc(p.repo)}</p>
    <div class="card-bottom">${p.error ? `<span>상태를 읽지 못함: ${esc(p.error)}</span>` : `<span>에이전트 ${p.agents}명</span><span>작업 중 ${p.busy}명</span>
      <span>답장 대기 ${p.open}건</span><span>직접 확인 ${p.needs_attn}건</span>
      ${p.limited ? `<span>한도 소진 ${p.limited}명</span>` : ""}`}</div></a>`;
}

function headHTML(d) {
  return `<div class="clip"><a class="crumb" href="#">${icon("left")}프로젝트</a><div class="line">${symbol(d.team)}<h1 class="clip">${esc(d.team)}</h1></div><small>${esc(d.repo)}</small></div>`;
}

// CLI 하나가 한 줄. 80%를 넘으면 그 한도를 같이 쓰는 에이전트로 바로 갈 수 있게 한다.
function limitHTML(l, now) {
  const name = `<b>${esc(l.cli)}${l.plan ? ` <small>${esc(l.plan)}</small>` : ""}${l.stale ? ` <small>${esc(l.stale)}</small>` : ""}</b>`;
  if (!l.windows.length) return `<div class="limit">${name}<span class="muted">확인 불가 <small>${esc(l.why)}</small></span></div>`;
  const top = Math.max(...l.windows.map(w => Math.round(w.pct)));
  return `<div class="limit">${name}${l.windows.map(w => {
    const pct = Math.round(w.pct), cls = pct >= 100 ? "full" : pct >= 80 ? "warn" : "";
    const reset = w.resets ? (w.resets > now ? `${dur(w.resets - now)} 뒤 초기화` : "곧 초기화") : "";
    return `<span class="window">${esc(w.label)} <span class="bar" aria-hidden="true"><i class="${cls}" style="width:${Math.max(0, Math.min(100, pct))}%"></i></span>${pct}% <small>${reset}</small></span>`;
  }).join("")}${top >= 80 ? `<span class="window ${top >= 100 ? "full" : "warn"}">${top >= 100 ? "한도 소진" : "한도 임박"}: <span>${l.agents.map(n => `<button class="link" data-act="agent" data-id="${esc(n)}">${esc(n)}</button>`).join(", ")}</span></span>` : ""}</div>`;
}

// 숫자 카드. 누르면 목록을 거르고, 먼저 볼 메시지(target)를 패널에 연다.
const target = (d, flag) => d.threads.filter(t => flags(t).includes(flag)).sort((a, b) => (a.ts ?? Infinity) - (b.ts ?? Infinity))[0];
function jumpHTML(d, flag, n, name, hint) {
  const t = target(d, flag);
  return `<button class="stat ${n ? `hot-${flag}` : ""}" data-act="jump" data-id="${flag}">
    <small>${name}</small><b>${n}건</b><span class="hint">${t ? `${esc(title(t))}<br><small>${hint(t)}</small>` : "<small>지금은 없습니다</small>"}</span></button>`;
}

function statsHTML(d) {
  const open = d.thread_counts.open, attn = d.needs_attn.length;
  const items = limitItems(d);
  const at = items.some(l => l.windows.length) && d.usage.limits_at ? ` · ${clock(d.usage.limits_at)} 조회` : "";
  return `<div class="stat limits"><small>API 사용량${at}</small><div class="limit-list">${items.map(l => limitHTML(l, d.now)).join("") || '<span class="muted">확인 불가</span>'}</div></div>
    ${jumpHTML(d, "open", open, "답장 대기", t => `${esc(t.missing.join(", "))}${t.ts ? ` · ${dur(d.now - t.ts)}째` : ""}`)}
    ${jumpHTML(d, "attn", attn, "직접 확인 필요", t => esc(messages(t).flatMap(problems)[0]))}`;
}

function alertsHTML(d) {
  const out = [];
  if (!d.tmux_ok) out.push('<div class="alert">tmux를 실행할 수 없습니다. 대시보드를 팀과 같은 WSL 안에서 실행하세요.</div>');
  if (d.handoff) out.push(`<div class="alert info"><b>${esc(d.handoff[0])}</b> 앞 알림을 <b>${esc(d.handoff[1])}</b>에게 돌리는 중</div>`);
  // 스레드에 붙일 수 없는 NEEDS_ATTN 줄만 여기에. 나머지는 해당 스레드에 이유와 함께 나온다.
  const shown = new Set(d.threads.flatMap(messages).map(m => m.id));
  for (const l of d.needs_attn) {
    if (!shown.has(l.split(":")[0])) out.push(`<div class="alert">직접 확인 필요: ${esc(reasonText(l.replace(/^MSG-\d+:\s*/, "")))} <small>${esc(l)}</small></div>`);
  }
  return out.join("");
}

// 받은 일이 먼저, 없으면 남에게 맡기고 기다리는 일
function task(a) {
  const jobs = a.pending.length ? a.pending : a.delegated;
  return jobs.length ? (jobs[0].subject || "(제목 없음)") + (jobs.length > 1 ? ` 외 ${jobs.length - 1}건` : "") : "맡은 일 없음";
}
const waitingFor = a => [...new Set(a.delegated.flatMap(x => x.to))].join(", ");

// style을 주면 그래프 위에 놓는 작은 카드
function agentHTML(d, a, style) {
  const on = ui.panel?.kind === "agent" && ui.panel.id === a.name, stuck = blocked(d, a.name).length;
  return `<button class="agent ${on ? "selected" : ""}" data-act="agent" data-id="${esc(a.name)}" aria-pressed="${on}" style="${style || ""}">
    <span class="agent-top"><strong class="clip">${esc(a.name)}</strong><span class="state s-${a.state}"><i class="dot"></i>${esc(a.label)}</span></span>
    <small class="clip">${esc(a.cli)} · ${esc(a.model)}</small>${style ? "" : `<span class="agent-rows">
      <span>작업</span><span class="task">${esc(task(a))}</span>
      <span>대기</span><span class="clip">${a.delegated.length ? `${esc(waitingFor(a))}의 답장` : "없음"}</span></span>`}
    ${stuck ? `<span class="need">${icon("info")}직접 확인 필요${stuck > 1 ? ` ${stuck}건` : ""}</span>` : ""}</button>`;
}

function agentFacts(d, a) {
  const t = a.tokens;
  const mail = xs => xs.map(p => p.subject || "(제목 없음)").join(" / ") || "없음";
  const rows = [["받은 일", mail(a.pending)], ["맡긴 일", mail(a.delegated)], ["마지막 출력", ago(a.last_output, d.now)],
    ["토큰", t ? `입력 ${fmtTok(t.inp)} · 출력 ${fmtTok(t.out)} · 캐시 ${fmtTok(t.cache_r + t.cache_w)}` : "확인 불가"]];
  return `<span class="facts-list">${rows.map(([k, v]) => `<span>${k}</span><span>${esc(v)}</span>`).join("")}</span>`;
}

function threadRow(d, t) {
  const ms = messages(t), f = flags(t);
  const last = ms.reduce((a, b) => parseInt(b.id.slice(4)) > parseInt(a.id.slice(4)) ? b : a);
  const why = [...new Set(ms.flatMap(problems))];
  const on = ui.panel?.kind === "thread" && ui.panel.id === t.id;
  const wait = t.status === "open" ? `${esc(t.missing.join(", "))}의 답장 대기${t.ts ? ` · ${dur(d.now - t.ts)}째` : ""}` : "완료";
  return `<button class="thread ${on ? "selected" : ""}" data-act="thread" data-id="${esc(t.id)}" aria-pressed="${on}">
    <span class="line"><span class="route">${route(t)}</span>${t.replies.length ? `<small>답장 ${t.replies.length}개</small>` : ""}<span class="end" title="${esc(t.last)}">${esc(shortTime(t.last, d.now))}</span></span>
    <span class="subject">${esc(title(t))}</span>
    <span class="preview">${last === t ? "" : `<b>${esc(last.from)}</b> `}${esc(Rich.preview(last.body).slice(0, 200))}</span>
    <span class="facts"><span class="state b-${t.status}"><i class="dot"></i>${wait}</span>
      ${why.map(r => `<span class="state b-${f[0]}">${icon("info")}${esc(r)}</span>`).join("")}</span></button>`;
}

function mailHTML(d) {
  const list = [...d.threads].sort((a, b) => rank(a) - rank(b));
  const has = k => list.filter(t => k === "all" || flags(t).includes(k));
  const rows = has(ui.filter);
  const total = d.thread_counts.total;
  return `<div class="filters">${[["all", "전체"], ...Object.entries(FLAG)].map(([k, n]) =>
      `<button class="${ui.filter === k ? "on" : ""}" aria-pressed="${ui.filter === k}" data-act="filter" data-id="${k}">${n} ${has(k).length}</button>`).join("")}
      ${total > list.length ? `<small>전체 ${total}개 중 ${list.length}개 표시</small>` : ""}</div>
    ${rows.length ? `<div class="threads">${rows.map(t => threadRow(d, t)).join("")}</div>`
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
    if (m === t && t.missing.includes(to)) e.live = true;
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
  report: ["대화 흐름 요약 (샘플)", null, "list"],   // report.js가 #report 안을 직접 그린다
};
const tabsHTML = () => Object.entries(VIEWS).map(([k, [n, , i]]) =>
  `<button class="${ui.view === k ? "on" : ""}" aria-pressed="${ui.view === k}" data-act="view" data-id="${k}">${icon(i)}${n}</button>`).join("");

// ── 오른쪽 패널 ──────────────────────────────────────────────────────────────

const PANEL_TABS = { term: ["터미널", "terminal"], mail: ["메일", "mail"], log: ["로그", "activity"], ctx: ["컨텍스트", "list"] };
const closeBtn = `<button class="close" data-act="close" aria-label="상세 패널 닫기">${icon("x")}</button>`;

function msgHTML(m) {
  return `<article class="msg ${problems(m).length ? "flagged" : ""}" style="margin-left:${Math.min(m.depth || 0, 3) * 12}px">
    <div class="msg-head"><b>${route(m)}</b><span>${esc(m.time)}</span><span>${esc(m.id)}</span><span>${esc(deliveryText(m))}</span></div>
    ${m.attn.map(r => `<div class="reason">직접 확인: ${esc(reasonText(r))}${reasonText(r) === r ? "" : ` <small>${esc(r)}</small>`}</div>`).join("")}
    <div class="msg-body">${esc(m.body)}</div></article>`;
}

// {head, body, msgs, bottom}. msgs 가 있으면 body 대신 메일을 그린다.
function panelParts(d) {
  if (ui.panel.kind === "mail") {
    // 보고서의 근거 칩. 팀 메일함에 없으면 샘플 메일에서 찾는다
    const m = d.threads.flatMap(messages).find(x => x.id === ui.panel.id) || sampleMail(ui.panel.id);
    if (!m) return { head: `<div class="line"><h3>${esc(ui.panel.id)}</h3>${closeBtn}</div>`, body: '<div class="empty">이 메일을 찾을 수 없습니다.</div>' };
    return { head: `<div class="line"><h3>${esc(m.subject || "(제목 없음)")}</h3>${closeBtn}</div><div class="line"><small>${esc(m.id)}</small>${m.sample ? "<small>샘플 메일</small>" : ""}</div>`,
             msgs: [{ ...m, depth: 0 }] };
  }
  if (ui.panel.kind === "thread") {
    const t = d.threads.find(x => x.id === ui.panel.id);
    if (!t) return { head: `<div class="line"><h3>${esc(ui.panel.id)}</h3>${closeBtn}</div>`, body: '<div class="empty">이 스레드는 더 이상 목록에 없습니다.</div>' };
    return { head: `<div class="line"><h3>${esc(title(t))}</h3>${closeBtn}</div><div class="line">${badges(t)}<small>${esc(t.id)}</small>${t.missing.length ? `<small>대기: ${esc(t.missing.join(", "))}</small>` : ""}</div>`,
             msgs: messages(t) };
  }
  const a = d.agents.find(x => x.name === ui.panel.id);
  if (!a) return { head: `<div class="line"><h3>${esc(ui.panel.id)}</h3>${closeBtn}</div>`, body: '<div class="empty">agents.conf에 없는 에이전트입니다.</div>' };
  const head = `<div class="line"><div class="clip"><h3>${esc(a.name)}</h3><small>${esc(a.cli)} · ${esc(a.model)}</small></div><span class="state s-${a.state}"><i class="dot"></i>${esc(a.label)}</span>${closeBtn}</div>
    ${agentFacts(d, a)}
    <div class="tabs">${Object.entries(PANEL_TABS).map(([k, [n, i]]) => `<button class="${ui.tab === k ? "on" : ""}" aria-pressed="${ui.tab === k}" data-act="tab" data-id="${k}">${icon(i)}${n}</button>`).join("")}</div>`;
  if (ui.tab === "term")
    return { head, body: a.state === "off" ? '<div class="empty">tmux 세션이 없습니다.</div>' : a.tail.length ? `<pre class="term">${esc(a.tail.join("\n"))}</pre>` : '<div class="empty">터미널 화면이 비어 있습니다.</div>', bottom: true };
  if (ui.tab === "mail") {
    const msgs = d.threads.flatMap(messages).filter(m => m.from === a.name || m.to.includes(a.name))
      .sort((x, y) => parseInt(y.id.slice(4)) - parseInt(x.id.slice(4))).map(m => ({ ...m, depth: 0 }));
    return { head, body: '<div class="empty">이 에이전트의 메일이 없습니다.</div>', msgs };
  }
  if (ui.tab === "log") {
    const ids = new Set(d.threads.flatMap(messages).filter(m => m.from === a.name || m.to.includes(a.name)).map(m => m.id));
    const lines = d.relay.filter(l => ids.has(l.match(/MSG-\d+/)?.[0]));
    return { head, body: (lines.length ? `<pre class="term">${logLines(lines)}</pre>` : '<div class="empty">최근 relay.log에 이 에이전트의 기록이 없습니다.</div>') + `<p class="session"><small>tmux 세션: ${esc(a.session)}</small></p>`, bottom: true };
  }
  // 자기 섹션을 먼저, 나머지 섹션은 그 아래에
  const ctx = Object.entries(d.context).sort(([x], [y]) => (y === a.name) - (x === a.name));
  return { head, body: ctx.map(([k, v]) => `<section class="ctx"><h4>${esc(k)}</h4><pre class="term">${esc(v) || "(비어 있음)"}</pre></section>`).join("") || '<div class="empty">context.md가 없거나 비어 있습니다.</div>' };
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

// 이미 그린 메일은 노드를 그대로 쓴다. 새 답장이 와도 차트가 다시 그려지거나 스크롤이 튀지 않는다.
let shown = new Map();   // msgHTML -> 노드
function putMsgs(el, msgs) {
  const next = new Map(msgs.map(m => {
    const html = msgHTML(m);
    let node = shown.get(html);
    if (!node) {
      const box = document.createElement("div");
      box.innerHTML = html;
      node = box.firstElementChild;
      Rich.render(node.querySelector(".msg-body"), m.body);
    }
    return [html, node];
  }));
  const nodes = [...next.values()];
  if (nodes.length !== el.children.length || nodes.some((n, i) => n !== el.children[i])) el.replaceChildren(...nodes);
  shown = next;
  delete drawn["panel-body"];
}

let panelKey = null;
function renderPanel(d) {
  $("panel").hidden = !ui.panel;
  $("columns").classList.toggle("open", !!ui.panel);
  if (!ui.panel) { panelKey = null; return; }
  const p = panelParts(d), el = $("panel-body");
  const key = JSON.stringify([ui.panel, ui.panel.kind === "agent" && ui.tab]);
  const top = el.scrollTop, atBottom = el.scrollHeight - top - el.clientHeight < 8;
  put("panel-head", p.head);
  if (p.msgs?.length) putMsgs(el, p.msgs);
  else { put("panel-body", p.body); shown.clear(); }
  if (key !== panelKey) {
    el.scrollTop = p.bottom ? el.scrollHeight : 0;
    if (ui.panel.kind === "thread") el.querySelector(".msg.flagged")?.scrollIntoView({ block: "nearest" });
  }
  else el.scrollTop = p.bottom && atBottom ? el.scrollHeight : top;
  panelKey = key;
}

const routeTeam = () => new URLSearchParams(location.hash.slice(1)).get("team");   // 없으면 홈
let last = null, conn = { state: "loading" };   // last: 지금 화면(홈 또는 팀 하나)의 응답
function render() {
  const team = routeTeam(), detail = !!team;
  document.body.classList.toggle("detail", detail);
  document.body.classList.toggle("stale", !!last && conn.state !== "ok");
  const seen = last ? ` · ${clock(last.now)} 값 표시 중` : "";
  const text = { loading: "불러오는 중", ok: `연결됨 · ${last ? clock(last.now) : ""} 갱신`,
                 lost: `서버 연결 끊김, 다시 연결 중${seen}`, error: `서버 오류: ${conn.msg}${seen}` }[conn.state];
  $("conn").className = `conn ${conn.state}`;
  put("conn", `<span class="dot"></span>${esc(text)}`);
  $("home").hidden = detail;
  $("detail").hidden = !detail;
  document.title = detail ? `${team} · agentstudio.` : "agentstudio.";
  if (!last) {
    // 앞에 보던 팀의 내용이 남지 않게 비운다
    for (const id of ["detail-head", "stats", "alerts", "agents", "tabs"]) put(id, "");
    renderPanel(null);
    put(detail ? "view" : "project", `<div class="empty">${esc(text)}</div>`);
    return;
  }
  const d = last;
  if (!detail) { put("project", d.projects.map(projectHTML).join("") || `<div class="empty">아직 찾은 프로젝트가 없습니다</div>`); return; }
  put("detail-head", headHTML(d));
  put("stats", statsHTML(d));
  put("alerts", alertsHTML(d));
  put("agents", d.agents.map(a => agentHTML(d, a)).join(""));
  put("tabs", tabsHTML());
  const report = ui.view === "report";
  $("view").hidden = report;
  $("report").hidden = !report;
  if (report) Report.mount($("report"));
  else put("view", VIEWS[ui.view][1](d));
  renderPanel(d);
}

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
  module.exports = { ui, blocked, reasonText, shortTime, flags, limitItems, projectHTML, statsHTML, alertsHTML, VIEWS, PANEL_TABS, panelParts };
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
