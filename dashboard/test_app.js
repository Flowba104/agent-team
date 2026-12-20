// node dashboard/test_app.js  (DOM이 필요 없는 부분만 확인한다)
const assert = require("assert");
global.Rich = require("./render.js");
const { ui, blocked, reasonText, shortTime, statsHTML, VIEWS } = require("./app.js");

const mail = (id, from, to, o = {}) => ({ id, from, to, subject: "제목", body: "본문", time: "2026-12-20 10:00", last: "2026-12-20 10:00",
  ts: 1000, attn: [], delivery: [], replies: [], missing: to, status: "open", ...o });
const depth = "depth=2 (1회 왕복 초과, 자동 배달 안 함)";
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
assert.match(stats, /agy.*확인 불가/);
assert.doesNotMatch(stats, /data-id="r1"/);

// 내부 식별자는 화면에 글자로 나오지 않는다 (data-id 같은 속성은 괜찮다)
const text = html => html.replace(/<[^>]+>/g, " ");
for (const v of ["mail", "log"]) assert.doesNotMatch(text(VIEWS[v][1](d)), /MSG-|depth|NEEDS_ATTN|send-keys/);
ui.raw = true;
assert.match(text(VIEWS.log[1](d)), /MSG-0001/);
console.log("ok");
