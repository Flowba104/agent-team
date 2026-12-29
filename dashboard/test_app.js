// node dashboard/test_app.js  (DOM이 필요 없는 부분만 확인한다)
const assert = require("assert");
global.Rich = require("./render.js");
const { panelParts, ui, blocked, reasonText, shortTime, statsHTML, flags, VIEWS, parseRoute, projectHref } = require("./app.js");
const Overview = require("./views/overview.js");

assert.deepStrictEqual(parseRoute("#/p/alpha?view=mail&thread=MSG-0061"), {
  page: "project", team: "alpha", view: "mail", thread: "MSG-0061", agent: null,
});
assert.deepStrictEqual(parseRoute("#team=베타%201"), {
  page: "project", team: "베타 1", view: "mail", thread: null, agent: null,
});
// 설명하기 주소. 유형이 없거나 모르면 진행 상황이다
assert.deepStrictEqual(parseRoute("#/briefing/workspace"), {
  page: "briefing", team: null, view: "mail", thread: null, agent: null, id: "workspace", report: null, type: "progress",
});
const past = parseRoute("#/briefing/ab%2012?type=next&report=1700000000000-next");
assert.deepStrictEqual([past.id, past.type, past.report], ["ab 12", "next", "1700000000000-next"]);
assert.strictEqual(parseRoute("#/briefing/a?type=nope").type, "progress");
assert.strictEqual(parseRoute("#/briefing/%E0").page, "invalid");
assert.strictEqual(parseRoute("#/project/abc").page, "registered");
assert.strictEqual(parseRoute("#/projects/abc").id, "abc");
assert.strictEqual(parseRoute("#/project/abc?tab=common").tab, "common");
assert.strictEqual(projectHref("Team #1"), "#/p/Team%20%231");
assert.strictEqual(projectHref("Team #1", { view: "mail", thread: "MSG-0061" }), "#/p/Team%20%231?view=mail&thread=MSG-0061");
assert.strictEqual(VIEWS.report[0], "대화 흐름 보고서");
assert.strictEqual(Overview.linkFor({ kind: "thread", team: "Team #1", id: "MSG-0061" }), "#/p/Team%20%231?view=mail&thread=MSG-0061");
assert.strictEqual(Overview.linkFor({ kind: "attention", team: "Team #1", id: "MSG-0062", thread: "MSG-0061" }), "#/p/Team%20%231?view=mail&thread=MSG-0061");
assert.strictEqual(Overview.linkFor({ kind: "agent", team: "Team #1", id: "code1" }), "#/p/Team%20%231?view=graph&agent=code1");
assert.deepStrictEqual(Overview.issueRows({ repositories: [
  { repo: "/one", teams: ["alpha"], issues: [{ number: 1, title: "결정", url: "https://github.com/a/b/issues/1" }], error: null },
  { repo: "/two", teams: ["beta"], issues: [], error: "gh 권한 없음" },
] }).map(x => x.kind), ["issue", "error"]);
assert.deepStrictEqual(Overview.issueRows({ repositories: [
  { repo: "/local", teams: ["local"], issues: [], error: null, status: "no_repo" },
  { repo: "/broken", teams: ["broken"], issues: [], error: "gh 권한 없음", status: "error" },
] }).map(x => x.kind), ["error"]);

const mail = (id, from, to, o = {}) => ({ id, from, to, subject: "제목", body: "본문", time: "2026-12-20 10:00", last: "2026-12-20 10:00",
  ts: 1000, attn: [], delivery: [], replies: [], missing: to, status: "open", ...o });
const depth = "depth=2 (1회 왕복 초과, 자동 배달 안 함)";
const head = git => require("./views/agent-team.js").headHTML({ team: "t", repo: "/r", now: 1000, git });
for (const status of ["no_repo", "connected", "not_connected"]) assert.doesNotMatch(head({ status }), /class="git/);
assert.match(head({ status: "no_remote", branch: "<b>", changed: 2, last_commit: { subject: "고침", time: "1970-01-01T00:10:00Z" } }), /브랜치 &lt;b&gt; · 최근 커밋 고침 \(.+\) · 바뀐 파일 2개/);
assert.match(head({ status: "error" }), /Git 정보를 읽지 못했습니다/);
const threads = [
  mail("MSG-0001", "main", ["code1", "code2"], { attn: ["=t/code2:에게 tmux send-keys 타임아웃 (자동 배달 실패)"], delivery: [{ to: "code1", state: "sent", time: "2026-12-20 10:00:01" }, { to: "code2", state: "failed", time: "2026-12-20 10:00:02" }] }),
  mail("MSG-0002", "main", ["code3"], { status: "done", missing: [], attn: ["=t/code3:에게"], replies: [mail("MSG-0003", "code3", ["main"], { depth: 1, attn: [depth] })] }),
];
const d = { now: 5000, threads, thread_counts: { total: 2, open: 1 }, relay: ["[2026-12-20 10:00:00] MSG-0001 depth=2"], agents: [] };
// 여러 명에게 보낸 메일은 전달되지 않은 사람에게만, 이미 답한 요청은 빼고, 답장은 받는 사람에게
assert.deepStrictEqual(["code1", "code2", "code3", "main"].map(n => blocked(d, n).length), [0, 1, 0, 1]);

assert.strictEqual(reasonText("=t/code2:에게 tmux send-keys 타임아웃 (자동 배달 실패)"), "code2에게 알림을 전달하지 못했습니다");
assert.strictEqual(reasonText("모르는 문구"), "모르는 문구");
const now = new Date(2026, 11, 20, 12).getTime() / 1000;
assert.deepStrictEqual(["2026-12-20 09:05", "2026-12-19 09:05:11", "2025-01-02 09:05", "?"].map(s => shortTime(s, now)), ["09:05", "12월 19일 09:05", "2025년 1월 2일", "?"]);

// 모르는 한도는 숫자를 만들지 않고, 80%를 넘으면 그 한도를 쓰는 에이전트로 연결한다
const agent = (name, cli) => ({ name, cli, model: "m", state: "idle", label: "", pending: [], delegated: [] });
const limits = { claude: { windows: [{ label: "주간", pct: 83, resets: null }] } };
const stats = statsHTML({ ...d, agents: [agent("main", "claude"), agent("r1", "antigravity")], needs_attn: ["x"], usage: { limits } });
assert.match(stats, /한도 임박: <span><button[^>]*data-id="main"/);
assert.match(stats, /agy.*사용량 메뉴에서/);   // 한도는 있지만 이 화면에서는 읽지 않는다
assert.doesNotMatch(stats, /data-id="r1"/);

// 목록은 본문 없이 제목·요약만. 요약이 없으면 줄을 만들지 않고, 옛 메일 제목은 그대로다
const fresh = mail("MSG-0004", "main", ["code1"], { display_title: "<b>새 제목</b>", display_summary: "한 줄 <img>", body: "숨길 본문" });
const oldList = VIEWS.mail[1](d), newList = VIEWS.mail[1]({ ...d, threads: [fresh] });
assert.doesNotMatch(oldList, /class="summary|본문/);
assert.match(oldList, /class="subject">제목</);
assert.match(newList, /&lt;b&gt;새 제목[\s\S]*한 줄 &lt;img&gt;/);
assert.doesNotMatch(newList, /<b>|<img|숨길 본문/);

// 패널: 가장 최근 메일과 확인이 필요한 메일만 펼치고, 이슈는 저장소 주소를 알 때만 링크다
const long = mail("MSG-0005", "main", ["code1"], { body: "#12 처리 <b>", replies: [mail("MSG-0006", "code1", ["main"], { depth: 1 }), mail("MSG-0007", "main", ["code1"], { depth: 1 })] });
ui.panel = { kind: "thread", id: "MSG-0005" };
const parts = extra => panelParts({ ...d, context: {}, threads: [long], ...extra });
assert.deepStrictEqual(parts().sections.map(s => [s.key, !!s.open]), [["MSG-0005", false], ["MSG-0006", false], ["MSG-0007", true], ["details", false]]);
assert.match(parts().sections.at(-1).html, /<span>#12<\/span>/);
assert.match(parts({ repo_url: "https://github.com/a/b" }).sections.at(-1).html, /href="https:\/\/github.com\/a\/b\/issues\/12"/);
assert.doesNotMatch(parts().head + parts().sections[0].html, /MSG-|<b>/);
// 머리에 나온 제목·요약·보낸이는 본문 위에서 되풀이하지 않는다. 답장과 다른 줄은 그대로다
const lone = { ...fresh, display_title: "새 제목", display_summary: "한 줄", body: "제목: 새 제목\n요약: 한 줄\n대체: MSG-0001\n\n본문\n요약: 다른 글" };
ui.panel = { kind: "thread", id: "MSG-0004" };
const one = parts({ threads: [lone] }), two = parts({ threads: [{ ...lone, replies: [mail("MSG-0008", "code1", ["main"], { body: "제목: 답" })] }] });
assert.deepStrictEqual([one.sections[0].label, one.sections[0].body, one.sections[0].open], ["", "대체: MSG-0001\n\n본문\n요약: 다른 글", true]);
assert.match(one.head, /class="route"/);
assert.doesNotMatch(two.head, /class="route"/);
assert.match(two.sections[0].label, /main[\s\S]*code1/);
assert.strictEqual(two.sections[1].body, "제목: 답");
ui.panel = { kind: "agent", id: "code1" };
const info = parts({ agents: [{ ...agent("code1", "claude"), tail: ["x"], session: "t/code1" }], usage: {} });
assert.deepStrictEqual(info.sections.filter(s => !s.fold).map(s => s.key), ["role", "jobs"]);
assert.match(info.sections[0].html, /미확인[\s\S]*미확인/);
// 작업 중이고 배정된 업무가 하나일 때만 "현재 업무". 팀장과 역할은 근거가 있을 때만
const cards = o => { const out = {}; ui.panel = null; global.document = { getElementById: id => out[id] ??= { contains: () => false, classList: { toggle() {} } },
  body: { classList: { toggle() {} } }, activeElement: null };
  require("./views/agent-team.js").render({ ...d, projects: [], team: "t", repo: "/r", needs_attn: [], usage: {}, context: {},
    agents: [{ ...agent("main", "claude"), ...o }] }, { state: "ok" }, "t"); delete global.document; return out.agents.innerHTML; };
const job = { id: "MSG-0001", subject: "일", work: "미확인" };
assert.match(cards({ state: "busy", pending: [{ ...job, work: "막힘" }] }), /배정된 업무/);
assert.match(cards({ state: "busy", pending: [job], is_lead: true, role: "<i>" }), /agent-lead">팀장[\s\S]*· &lt;i&gt;[\s\S]*현재 업무/);
for (const o of [{ state: "busy", pending: [job, job] }, { state: "idle", pending: [job] }]) assert.match(cards(o), /배정된 업무/);
assert.doesNotMatch(cards({ is_lead: null }), /팀장|대기 사유/);
assert.match(cards({ wait_reason: "승인 대기" }), /역할 미확인[\s\S]*대기 사유<\/small> 승인 대기/);
assert(info.sections.filter(s => s.fold).every(s => !s.open));

// 활동: 카드에는 하는 일만, 원본 명령은 패널에만. 추론은 추정, 모르면 확인 불가
const act = (text, basis, more = {}, rest = {}) => ({ activity: { now: { text, basis, source: "세션 기록", since: null, detail: null, ...more }, last_at: d.now - 720, last_source: "세션 기록", events: [], log: true, ...rest } });
const running = { state: "busy", ...act("테스트 실행 중", "inferred", { since: d.now - 40, detail: "node <x>.js" }, { events: [
  { at: d.now - 50, type: "error", title: "명령이 오류로 끝남", detail: "ls", basis: "observed", count: 2 }, { at: d.now - 60, type: "mail", title: "메일 보냄 → a", detail: "일", basis: "observed", count: 1, message: "MSG-0001" }] }) };
const line = cards(running);
assert.match(line, /활동<\/small><span class="clip">테스트 실행 중 · 40초째 · 추정</);
assert.doesNotMatch(line, /node/);
assert.match(cards({ state: "idle", ...act("쉬는 중", "observed") }), /활동<\/small><span class="clip">12분 전 활동</);
assert.match(cards({ state: "busy", ...act("응답 작성 중", "inferred") }), /응답 작성 중 · 마지막 확인 12분 전 · 추정</);
assert.match(cards({ state: "waiting", ...act("승인 대기", "observed") }), /b-attn">승인 대기/);
assert.match(cards({ state: "idle", ...act("쉬는 중", "observed", {}, { last_source: "화면 출력" }) }), /12분 전 화면 출력/);
assert.doesNotMatch(cards({ state: "waiting", wait_reason: "승인 대기", ...act("승인 대기", "observed") }), /대기 사유/);
assert.doesNotMatch(cards({}), /활동/);   // 활동을 주지 않는 응답도 그대로 그린다
ui.panel = { kind: "agent", id: "code1" };
const shown = o => parts({ agents: [{ ...agent("code1", "antigravity"), tail: [], session: "s", ...o }], usage: {} }).sections.filter(s => ["now", "events"].includes(s.key)).map(s => s.html).join("");
assert.match(shown(running), /원본<\/span><span>node &lt;x&gt;\.js[\s\S]*추정 \(세션 기록\)[\s\S]*b-attn">명령이 오류로 끝남 2번[\s\S]*data-act="thread" data-id="MSG-0001"/);
assert.match(shown({ state: "busy", ...act("작업 중, 내용 확인 불가", "unknown", {}, { log: false, last_at: null }) }), /마지막 활동 확인 불가[\s\S]*찾지 못했습니다/);
ui.panel = null;

// 취소·대체된 지시는 답장 대기가 아니고, 업무 상태가 미확인이면 목록에 적지 않는다
const gone = mail("MSG-0008", "main", ["code1"], { work: { state: "취소됨", by: "MSG-0009", to: null } });
assert.deepStrictEqual(flags(gone), []);
const goneList = VIEWS.mail[1]({ ...d, threads: [gone] });
assert.match(goneList, /취소됨/);
assert.match(goneList, /답장 대기 0/);
assert.doesNotMatch(VIEWS.mail[1](d), /미확인|업무/);

// 내부 식별자는 화면에 글자로 나오지 않는다 (data-id 같은 속성은 괜찮다)
const text = html => html.replace(/<[^>]+>/g, " ");
for (const v of ["mail", "log"]) assert.doesNotMatch(text(VIEWS[v][1](d)), /MSG-|depth|NEEDS_ATTN|send-keys/);
ui.raw = true;
assert.match(text(VIEWS.log[1](d)), /MSG-0001/);
// 등록 프로젝트: 이름과 경로는 글자로만 나오고, 보관 여부로 목록이 갈린다
const Projects = require("./views/projects.js");
const evil = { id: 'a"b', display_name: "<img src=x>", canonical_path: "/w/<b>", icon: "<svg onload=1>", favorite: true, archived_at: null, last_opened_at: null, exists: true, teams: ["T #1"] };
for (const html of [Projects.listHTML([evil], false), Projects.detailHTML(evil), Projects.markHTML(evil)]) assert.doesNotMatch(html, /<img|<b>x|\/w\/<b>|onload|data-id="a"b/);
assert.match(Projects.detailHTML(evil), /href="#\/p\/T%20%231"/);
assert.match(Projects.detailHTML({ ...evil, archived_at: 1 }), /data-do="restore"/);
// 새 폴더는 최종 경로를 보여 준 다음에만 만들기 버튼이 나온다
const reg = { projects: [], scan_roots: [], create_root: "/p" };
assert.doesNotMatch(Projects.dialogHTML(reg, { mode: "create", values: {} }), /data-do="create"/);
assert.match(Projects.dialogHTML(reg, { mode: "create", values: {}, preview: { path: "/p/new", display_name: "new" } }), /\/p\/new<\/code>[\s\S]*data-do="create"/);
// 사용량: 오래된 값·백오프·초기화 지난 창을 현재 값처럼 쓰지 않는다 (DOM은 글자만 모으는 흉내)
const node = () => ({ kids: [], style: {}, textContent: "", append(...x) { this.kids.push(...x); }, setAttribute() {}, replaceChildren() { this.kids = []; } });
const words = n => typeof n === "string" ? n : n.textContent + n.kids.map(words).join("") + (n.textContent ? "" : "\n");
global.document = { createElement: node };
const box = node(), soon = Date.now() / 1000 + 3600;
require("./views/usage.js").render(box, { providers: [
  { id: "claude", status: "stale", error: "조회 제한 중", observed_at: 1000, retry_at: soon,
    windows: [{ label: "5시간", pct: 38, resets: 1000 }, { label: "7일", pct: 21, resets: soon }],
    token_usage: { status: "available", entries: [{ repo_name: "r", total_tokens: 5, updated_at: 1000 }] } },
  { id: "codex", status: "backoff", retry_at: soon, windows: [], token_usage: { status: "no_data", entries: [] } },
] }, { compact: true });
// Antigravity는 묶음마다 따로 보이고, 초기화가 없으면 쓰지 않으며, 다른 회사 한도와 별개임을 적는다
const agyBox = node(), agy = [["Gemini Models", "5시간", 2, soon], ["Gemini Models", "7일", 100, 1000], ["Claude and GPT models", "5시간", 0, null]]
  .map(([group, label, pct, resets]) => ({ group, label, pct, resets }));
const agyWords = compact => { require("./views/usage.js").render(agyBox, { providers: [{ id: "antigravity", status: "connected", observed_at: 1000, windows: agy, token_usage: { status: "unverified" } }] }, { compact }); return words(agyBox); };
assert.match(agyWords(true), /Antigravity[\s\S]*Gemini Models · 5시간 2% · 7일 확인 불가[\s\S]*Claude and GPT models · 5시간 0%/);
assert.match(agyWords(false), /연결됨 · 계정 한도 조회[\s\S]*남은 %를 사용 %로 바꾼 값[\s\S]*별개[\s\S]*현재 사용률 확인 불가/);
assert.doesNotMatch(agyWords(false).split("Claude and GPT models")[1], /초기화/);
assert.doesNotMatch(agyWords(true), /Gemini CLI|미확인/);
delete global.document;
for (const part of [/조회 제한 중 · 아래 한도는 이전 값\(.*조회\) · .*이후 다시 조회/, /5시간[^%]*현재 사용률 확인 불가[^%]*초기화 지남 · 지난 값 38%/,
  /7일\s*· 이전 값 21%/, /로컬 로그\(r\) · 누적 5 토큰 · .*갱신/, /조회 제한 중 · 한도 확인 불가/, /조회 제한 중 · 한도 확인 불가 · .*이후 다시 조회/]) assert.match(words(box), part);
// 팀 상세도 초기화가 지난 창을 현재 사용률이나 "한도 소진"으로 쓰지 않는다
const old = require("./views/agent-team.js").limitHTML({ cli: "claude", agents: ["a"], windows: [{ label: "5시간", pct: 100, resets: 10 }, { label: "7일", pct: 20, resets: 9999 }] }, 100);
assert.match(old, /5시간 확인 불가 <small>초기화 지남 · 지난 값 100%/);
assert.doesNotMatch(old, /한도 소진|width:100%/);
assert.match(old, /7일 <span class="bar"[\s\S]*20%/);
// 막힘은 같은 스레드의 알림과 한 행이고, 새 막힘 답장이 오면 버전이 바뀐다
const stuck = reply => ({ team: "t", thread: "MSG-0001", id: "MSG-0001", reply, title: "막힌 일", owner: "code1", time: "2026-01-02 09:00" });
const blockedRows = Overview.attentionRows({ blocked: [stuck("MSG-0002")] });
assert.deepStrictEqual(blockedRows.map(x => [x.type, x.title, x.who]), [["업무 막힘", "막힌 일", "code1"]]);
assert.notStrictEqual(blockedRows[0].version, Overview.attentionRows({ blocked: [stuck("MSG-0003")] })[0].version);
const merged = Overview.attentionRows({ blocked: [stuck("MSG-0002")], threads: [{ team: "t", id: "MSG-0001", subject: "일" }],
  attention: [{ team: "t", id: "MSG-0001", thread: "MSG-0001", text: "MSG-0001: depth=4" }] });
assert.deepStrictEqual(merged.map(x => x.type), ["업무 막힘"]);

// 직접 확인은 요청마다 한 행이고 막힘·알림과 합치지 않는다
const check = (id, text) => ({ team: "t", thread: "MSG-0001", id, from: "code1", time: "2026-01-02 09:00", text });
const checks = Overview.attentionRows({ blocked: [stuck("MSG-0002")], checks: [check("MSG-0002", "화면 보기"), check("MSG-0003", "휴대폰 보기"), check("MSG-0003", "색 보기")] });
assert.deepStrictEqual(checks.map(x => [x.type, x.title]), [["업무 막힘", "막힌 일"], ["직접 확인", "화면 보기"], ["직접 확인", "휴대폰 보기"], ["직접 확인", "색 보기"]]);
assert.strictEqual(new Set(checks.map(x => x.key)).size, 4);
assert.ok(checks.every(x => x.version));
assert.match(checks[1].href, /thread=MSG-0001/);
// 확인함 버튼은 서버가 준 key가 있는 직접 확인에만 있다
assert.strictEqual(Overview.checkButton(undefined, "link", "a"), "");
assert.match(Overview.checkButton("ab", "link", '"<b>'), /data-do="check" data-id="ab" aria-label="&quot;&lt;b&gt; 확인함"/);

// 팀 화면도 닫히지 않은 확인 요청을 세고, 내용과 메일로 가는 버튼을 보인다
const Team = require("./views/agent-team.js");
const waiting = { ...d, needs_attn: [], tmux_ok: true, checks: [check("MSG-0002", "<b>화면")], thread_counts: { open: 0 }, usage: {}, threads: [] };
assert.match(Team.statsHTML(waiting), /직접 확인 필요<\/small><b>1건/);
assert.match(Team.alertsHTML(waiting), /직접 확인 필요: &lt;b&gt;화면 <button class="link" data-act="thread" data-id="MSG-0001">메일 보기/);
assert.match(Team.projectHTML({ team: "t", repo: "/r", needs_attn: 1, checks: 2 }), /직접 확인 3건/);

// 답하기 버튼은 보낼 수 있을 때만, 검색은 보낸이·받는이·제목·요약에서만, 겹친 업무는 알림 한 줄
const asked = mail("MSG-0009", "main", ["code1"], { display_title: "장바구니", body: "본문낱말" });
const base = { ...d, context: {}, threads: [asked], agents: [agent("main", "claude"), agent("code1", "claude")] };
ui.panel = { kind: "thread", id: "MSG-0009" };
assert.match(panelParts({ ...base, can_message: true }).head, /data-act="message" data-id="code1">code1에게 메시지 보내기/);
assert.doesNotMatch(panelParts(base).head, /data-act="message"/);
const searched = q => { ui.query = q; const html = VIEWS.mail[1](base); ui.query = ""; return html; };
for (const q of ["장바구", "CODE1", "main"]) assert.match(searched(q), /class="thread/);
assert.match(searched("본문낱말"), /검색 결과가 없습니다[\s\S]*clear-search/);
assert.match(require("./views/agent-team.js").alertsHTML({ ...base, needs_attn: [], tmux_ok: true,
  duplicates: [{ issue: 7, threads: [{ id: "MSG-0001", title: "<b>" }, { id: "MSG-0002", title: "둘" }] }] }), /이슈 #7 업무 2개[\s\S]*data-id="MSG-0001">&lt;b&gt;/);
console.log("ok");
