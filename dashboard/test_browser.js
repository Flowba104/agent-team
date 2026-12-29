// node dashboard/test_browser.js  (실제 Chromium으로 화면을 끝까지 눌러 본다. 임시 폴더만 쓴다)
// Playwright가 필요하다. 저장소에는 넣지 않으므로 PLAYWRIGHT=<playwright 폴더>로 알려 줄 수 있다.
const assert = require("assert"), fs = require("fs"), os = require("os"), path = require("path");
const { spawn } = require("child_process");

function playwright() {
  for (const where of [process.env.PLAYWRIGHT, "playwright", path.join(os.homedir(), ".claude/skills/playwright-skill/node_modules/playwright")]) {
    try { if (where) return require(where); } catch { /* 다음 후보 */ }
  }
  console.error("Playwright를 찾지 못해 브라우저 테스트를 하지 못했습니다. PLAYWRIGHT=<폴더>를 지정하세요.");
  process.exit(2);
}
const { chromium } = playwright();

/** 시나리오마다 서버와 임시 폴더를 따로 써서 동시에 돌린다. */
async function scenario(browser, name, width, run, ...mode) {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), "control-center-"));
  const child = spawn("python3", ["-B", path.join(__dirname, "test_browser_server.py"), base, ...mode], { stdio: ["ignore", "pipe", "pipe"] });
  let log = "";
  child.stderr.on("data", d => { log += d; });
  const page = await browser.newPage({ viewport: { width, height: width < 500 ? 844 : 900 } });
  try {
    const port = await new Promise((ok, no) => { child.stdout.once("data", d => ok(String(d).trim())); child.once("exit", () => no(new Error(log))); });
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    const url = `http://127.0.0.1:${port}/`;
    await run({ page, base, url, dialog: page.locator('dialog[aria-labelledby="add-title"]'), view: page.locator("#projects-view"),
      go: hash => page.goto(url + hash),
      saved: () => JSON.parse(fs.readFileSync(path.join(base, "conf/projects.json"), "utf8")),
      fail: (what, on) => on ? fs.writeFileSync(path.join(base, `fail-${what}`), "") : fs.unlinkSync(path.join(base, `fail-${what}`)),
      focused: () => page.evaluate(() => document.activeElement.id),
      overflow: () => page.evaluate(() => document.documentElement.scrollWidth - innerWidth) });
    assert.deepStrictEqual(errors, []);
    console.log(`ok ${name} (${width}px)`);
  } catch (e) {
    if (process.env.SHOT) await page.screenshot({ path: path.join(process.env.SHOT, `${name}-${width}.png`) });
    e.message = `${name} (${width}px): ${e.message}\n${log.slice(-600)}`;
    throw e;
  } finally {
    await page.close();
    child.kill();
    fs.rmSync(base, { recursive: true, force: true });
  }
}

/** 화면이 첫 응답까지 그려질 때를 기다린다. 정해진 시간을 쉬면 느린 PC에서 그리기 전 화면을 검사한다. */
const settled = page => page.waitForFunction(() => ![...document.querySelectorAll("main:not([hidden]), #conn")].some(x => x.innerText.includes("불러오는 중")));

/** 탐색 경로 하나를 확인하고 그 아래 폴더를 등록한다. */
async function register({ page, base, dialog }, folder) {
  await page.click("#add-project");
  await dialog.getByRole("button", { name: "자동 탐색 경로 설정" }).click();
  await dialog.locator("[data-field=root]").fill(path.join(base, "work"));
  await page.keyboard.press("Enter");
  await dialog.getByRole("button", { name: /work 제거$/ }).waitFor();
  await dialog.getByRole("button", { name: "기존 프로젝트 폴더 선택" }).click();
  await dialog.getByRole("button", { name: folder, exact: true }).click();
  // 좁은 화면에서도 "안쪽 보기"는 한 줄이고 창이 가로로 넘치지 않는다
  assert(await dialog.evaluate(x => x.scrollWidth <= x.clientWidth && [...x.querySelectorAll('[data-do="enter"]')].every(b => b.getBoundingClientRect().height <= 60)));
  await dialog.getByRole("button", { name: "폴더 등록" }).click();
  await dialog.getByText("등록했습니다.").waitFor();
  assert.strictEqual(await dialog.locator("[data-field=path]").inputValue(), "");
  assert.strictEqual(await dialog.locator('[data-do="pick"][aria-pressed="true"]').count(), 0);
  assert.strictEqual(await dialog.getByRole("button", { name: "취소" }).count(), 0);
  await dialog.getByRole("button", { name: "닫기", exact: true }).waitFor();
  await page.keyboard.press("Escape");
}

// 1, 4. 등록 → 상세 → 이름·아이콘 → 별표 → 보관 → 꺼내기가 화면과 파일에 모두 남는다
async function manage(t) {
  const { page, view, go, saved, base, focused } = t;
  await go("#/projects");
  await view.getByText("등록한 프로젝트가 없습니다").waitFor();
  await register(t, "가짜-서점");
  assert.strictEqual(await focused(), "add-project");
  assert.strictEqual(saved().projects[0].last_opened_at, null);   // 등록과 목록은 최근 사용이 아니다

  await view.getByRole("link", { name: "가짜-서점" }).click();
  await view.getByRole("heading", { name: "가짜-서점" }).waitFor();
  await view.getByText(path.join(base, "work/가짜-서점")).waitFor();
  await view.getByText("로컬 프로젝트").waitFor();
  await view.locator("[data-field=display_name]").fill("바꾼 이름");
  await view.locator("[data-field=icon]").selectOption("flask");
  await view.getByRole("button", { name: "저장" }).click();
  await view.getByRole("heading", { name: "바꾼 이름" }).waitFor();
  await view.getByRole("button", { name: "바꾼 이름 즐겨찾기" }).click();
  await view.locator("[data-do=favorite][aria-pressed=true]").waitFor();
  const kept = saved().projects[0];
  assert.deepStrictEqual([kept.display_name, kept.icon, kept.favorite, kept.last_opened_at > 0], ["바꾼 이름", "flask", true, true]);

  await go("#/home");
  await page.locator("#home-favorites").getByText("바꾼 이름").waitFor();
  await page.locator("#home-recent").getByText("바꾼 이름").waitFor();
  await go("#/projects");
  await view.getByRole("button", { name: "바꾼 이름 보관" }).click();
  await view.getByText("등록한 프로젝트가 없습니다").waitFor();
  await go("#/home");
  await page.getByText("즐겨찾기한 프로젝트가 없습니다").waitFor();
  await go("#/archive");
  await page.reload();
  await view.getByRole("button", { name: "바꾼 이름 꺼내기" }).click();
  await view.getByText("보관한 프로젝트가 없습니다").waitFor();
  const back = saved().projects[0];
  assert.deepStrictEqual([back.favorite, back.last_opened_at, back.archived_at], [true, kept.last_opened_at, null]);

  // 연결된 팀은 추천으로 등록하고, 상세에서 기존 팀 화면을 연다
  await page.click("#add-project");
  await t.dialog.getByRole("button", { name: /자동 발견된/ }).click();
  await t.dialog.getByRole("button", { name: "가짜-팀 등록" }).click();
  await t.dialog.getByRole("link", { name: "가짜-팀 열기" }).click();
  await page.waitForURL(/#\/p\//);   // 팀이 있으면 상세는 팀 화면부터
  await page.locator("#detail .detail-head h1", { hasText: "가짜-팀" }).waitFor();
  await page.locator("#project-tabs").getByRole("link", { name: "프로젝트 정보" }).click();
  await view.getByText("에이전트 연결됨").waitFor();

  // 보관한 프로젝트의 팀은 설정, 실행 중인 팀, 추천에서 빠지고 보관함에만 남는다. 꺼내면 제자리로 돌아온다
  const teams = page.locator("#settings-projects"), running = page.locator("#team-list");
  await go("#/settings");
  await teams.getByText("가짜-팀", { exact: true }).waitFor();
  await go("#/projects");
  await running.getByRole("link", { name: "가짜-팀" }).waitFor();
  await view.getByRole("button", { name: "가짜-팀 보관" }).click();
  await running.getByText("찾은 팀이 없습니다").waitFor();
  await go("#/settings");
  await page.reload();
  await teams.getByText("찾은 팀이 없습니다").waitFor();
  await page.click("#add-project");
  await t.dialog.getByRole("button", { name: /자동 발견된/ }).click();
  await t.dialog.getByText("새로 찾은 프로젝트가 없습니다").waitFor();
  await page.keyboard.press("Escape");
  await go("#/archive");
  await view.getByRole("button", { name: "가짜-팀 꺼내기" }).click();
  await view.getByText("보관한 프로젝트가 없습니다").waitFor();
  await go("#/settings");
  await teams.getByText("가짜-팀", { exact: true }).waitFor();
  await go("#/home");
  await page.locator("#home-recent").getByText("가짜-팀").waitFor();
  await go("#/projects/없는-id");
  await view.getByText("등록된 프로젝트를 찾을 수 없습니다").waitFor();
}

// 3. 검색은 등록하고 보관하지 않은 프로젝트만 찾는다
async function search(t) {
  const { page, view, go, focused } = t, box = page.locator("#search-input"), results = page.locator("#search-results");
  await go("#/projects");
  await register(t, "가짜-날씨");
  await box.fill("가짜");
  await results.getByRole("link").waitFor();
  assert.deepStrictEqual(await results.getByRole("link").allInnerTexts(), ["가짜-날씨"]);   // 등록하지 않은 팀과 폴더는 나오지 않는다
  await box.fill("없는 이름");
  await results.getByText("일치하는 등록 프로젝트가 없습니다").waitFor();
  await page.keyboard.press("Escape");
  assert.deepStrictEqual([await box.inputValue(), await results.isVisible(), await focused()], ["", false, "search-input"]);
  await box.fill("날씨");
  await page.keyboard.press("Enter");
  await view.getByRole("heading", { name: "가짜-날씨" }).waitFor();
  await view.getByRole("button", { name: "보관" }).click();
  await view.getByRole("button", { name: "꺼내기" }).waitFor();
  await box.fill("날씨");
  await results.getByText("일치하는 등록 프로젝트가 없습니다").waitFor();
}

// 2. 원본을 열면 읽음이 남고, 읽어도 목록에서 빠지지 않는다. 새 알림이 붙으면 다시 안 읽음이고, 원본이 해결돼야 빠진다
async function seen({ page, base, go, saved }) {
  const rows = page.locator("#home-attention .request-row"), count = page.locator("#count-attention");
  const alerts = path.join(base, "scanned/가짜-팀/.agent-mail/NEEDS_ATTN"), inbox = path.join(base, "scanned/가짜-팀/.agent-mail/inbox.md");
  await go("#/home");
  await rows.filter({ hasText: "열린 요청" }).getByRole("link").click();
  await page.locator("#panel").getByText("가짜 본문 3").waitFor();
  await go("#/home");
  await count.getByText("2 · 안 읽음 1").waitFor();
  assert.match(await rows.last().innerText(), /읽음[\s\S]*열린 요청/);
  assert.deepStrictEqual(Object.keys(saved().seen_requests), ["가짜-팀:MSG-0003"]);
  assert.doesNotMatch(JSON.stringify(saved()), /열린 요청|자동 배달/);   // 메일 내용은 옮겨 적지 않는다
  await page.reload();
  await count.getByText("2 · 안 읽음 1").waitFor();
  fs.appendFileSync(alerts, "MSG-0003: 새로운 알림\n");
  await count.getByText("2", { exact: true }).waitFor();
  // 메일함을 비워 같은 번호가 다시 쓰여도 새 요청은 안 읽음이다
  await rows.filter({ hasText: "열린 요청" }).getByRole("link").click();
  await go("#/home");
  await count.getByText("2 · 안 읽음 1").waitFor();
  fs.writeFileSync(inbox, fs.readFileSync(inbox, "utf8").replace(/(Subject: 열린 요청\nTime: 2026-01-0)2/, "$13"));
  await count.getByText("2", { exact: true }).waitFor();
  fs.appendFileSync(inbox, "## MSG-0004\nFrom: code1\nTo: main\nReply-To: MSG-0003\nSubject: 답장\nTime: 2026-01-02 09:00\n\n끝\n\n---\n");
  await count.getByText("1", { exact: true }).waitFor();
  assert.strictEqual(await rows.filter({ hasText: "열린 요청" }).count(), 0);
}

// 상세 패널: 갱신돼도 펼침·초점·글자 선택이 남고, 접기와 닫기, 기존 주소가 동작한다
async function panel({ page, base, go }) {
  const box = page.locator("#panel"), sec = name => box.locator("details", { has: page.locator(`summary:text-is("${name}")`) });
  const inbox = path.join(base, "scanned/가짜-팀/.agent-mail/inbox.md");
  const add = (id, from, to, head, body) => fs.appendFileSync(inbox, `## ${id}\nFrom: ${from}\nTo: ${to}\n${head}\nTime: 2026-01-02 09:00\n\n${body}\n\n---\n`);
  await go("#/p/가짜-팀?agent=code1");
  await box.getByRole("heading", { name: "역할" }).waitFor();
  await sec("주요 책임").locator("summary").click();
  await box.getByRole("listitem").filter({ hasText: "지정된 파일만 고친다" }).waitFor();
  // 원격 모드가 아니면 보낼 수 없고 이유를 적는다
  assert(await box.locator(".compose textarea").isDisabled() && await box.locator(".compose button").isDisabled());
  await box.getByText("--listen으로 켜고 로그인하면 보낼 수 있습니다").waitFor();
  await sec("터미널").locator("summary").click();
  add("MSG-0020", "main", "code1", "Subject: 새 업무", "본문");
  await box.getByRole("button", { name: /새 업무/ }).waitFor();   // 3초 갱신이 지나갔다
  assert(await sec("터미널").evaluate(x => x.open), "갱신 뒤 펼친 구역이 닫혔다");
  assert.strictEqual(await page.evaluate(() => document.activeElement.textContent), "터미널");
  await box.getByRole("button", { name: "상세 패널 접기" }).click();
  assert.strictEqual(await page.locator("#panel-body").isVisible(), false);
  await box.getByRole("button", { name: "상세 패널 펼치기" }).click();
  assert(await sec("터미널").isVisible());

  // 대체된 지시와 새 지시를 서로 눌러 간다
  await go("#/p/가짜-팀?thread=MSG-0012");
  await page.reload();
  await box.getByText("업무 상태: 대체됨").waitFor();
  await box.getByRole("button", { name: /대체한 메일: 새 지시/ }).click();
  await box.getByText("업무 상태: 진행 중").waitFor();
  await box.getByRole("button", { name: "이전 지시: 옛 지시" }).click();
  await box.getByText("code1의 답장 없음").waitFor();
  assert.doesNotMatch(await page.locator(".thread", { hasText: "옛 지시" }).innerText(), /답장 대기/);
  await go("#/p/가짜-팀?agent=code1");
  await page.reload();
  await sec("터미널").locator("summary").waitFor();

  // 업무 줄을 누르면 그 메시지로 간다
  await box.getByRole("button", { name: /로그인 화면 정리/ }).first().click();
  await box.getByRole("heading", { name: "로그인 화면 정리" }).waitFor();
  assert(await box.evaluate(x => x.contains(document.activeElement)), "패널을 바꾼 뒤 초점이 패널 밖으로 나갔다");
  const body = box.locator(".msg-body").first();
  await body.evaluate(x => getSelection().selectAllChildren(x));
  add("MSG-0021", "code1", "main", "Reply-To: MSG-0010", "새 답장");
  await box.getByText("새 답장").waitFor();
  assert.match(await page.evaluate(() => String(getSelection())), /숨겨야 할 본문/);

  await go("#/p/가짜-팀?thread=MSG-0010");
  await page.reload();
  await box.getByText("새 답장").waitFor();
  assert.deepStrictEqual(await box.locator("details.msg").evaluateAll(xs => xs.map(x => x.open)), [false, true]);
  await box.getByRole("button", { name: "상세 패널 닫기" }).click();
  assert.strictEqual(await box.isVisible(), false);
  assert.strictEqual(await page.evaluate(() => document.activeElement.dataset.id), "MSG-0010");
}

// 6. 실패는 빈 목록처럼 보이지 않고, 원인이 풀리면 화면에서 다시 시도할 수 있다
async function failures(t) {
  const { page, view, go, fail, base, dialog } = t, alert = view.getByRole("alert"), star = view.locator("[data-do=favorite]");
  await go("#/projects");
  await register(t, "가짜-서점");
  fail("registry", true);
  await page.reload();
  await alert.getByText("파일을 읽거나 쓰지 못했습니다").waitFor();
  fail("registry", false);
  await view.getByRole("button", { name: "다시 시도" }).click();
  await view.getByRole("link", { name: "가짜-서점" }).waitFor();

  fail("save", true);
  await star.click();
  await alert.getByText("저장하지 못했습니다").waitFor();
  const file = path.join(base, "conf/projects.json"), data = t.saved();
  data.projects[0].display_name = "새로 읽은 이름";
  fs.writeFileSync(file, JSON.stringify(data));
  await page.evaluate(() => document.dispatchEvent(new CustomEvent("registry:changed")));   // 자동 갱신이 와도 안내가 남는다
  await view.getByRole("link", { name: "새로 읽은 이름" }).waitFor();
  assert(await alert.isVisible() && await star.getAttribute("aria-pressed") === "false");
  fail("save", false);
  await star.click();
  await view.locator("[data-do=favorite][aria-pressed=true]").waitFor();
  assert.strictEqual(await alert.count(), 0);

  // 추가 창에서 다시 시도해도 입력하던 이름이 남는다
  await page.click("#add-project");
  await dialog.getByRole("button", { name: "새 프로젝트 생성" }).click();
  await dialog.locator("[data-field=name]").fill("쓰던-이름");
  fail("registry", true);
  await page.evaluate(() => document.dispatchEvent(new CustomEvent("registry:changed")));
  await alert.getByText("파일을 읽거나 쓰지 못했습니다").waitFor();
  await page.keyboard.press("Enter");
  await dialog.getByRole("alert").nth(1).waitFor();   // 제출이 끝나야 두 안내가 모두 보인다
  fail("registry", false);
  await dialog.getByRole("button", { name: "다시 시도" }).click();
  await dialog.locator("[data-field=name]").waitFor();
  assert.strictEqual(await dialog.locator("[data-field=name]").inputValue(), "쓰던-이름");
  await page.keyboard.press("Escape");

  fs.renameSync(path.join(base, "scanned"), path.join(base, "moved"));
  await page.click("#add-project");
  await dialog.getByRole("button", { name: /자동 발견된/ }).click();
  await dialog.getByText("읽지 못한 탐색 경로").waitFor();
  await page.keyboard.press("Escape");
  await go("#/home");
  await page.locator("#overview-warnings").getByText("탐색 폴더를 읽지 못했습니다").waitFor();
  await page.locator("#home-attention").getByText("알 수 없습니다").waitFor();
  fs.renameSync(path.join(base, "moved"), path.join(base, "scanned"));
  await page.locator("#home-attention .request-row").first().waitFor();
  assert.strictEqual(await page.locator("#overview-warnings li").count(), 0);
  fail("usage", true);
  await page.reload();
  await page.locator("#home-usage").getByText("사용량을 읽지 못했습니다").waitFor();
}

// 7, 8. 폭마다 넘침이 없고 기존 주소가 그대로 열린다
async function pages({ page, go, overflow, focused }) {
  const routes = { "": "home", "#/home": "home", "#/overview": "home", "#/projects": "projects-page", "#/usage": "usage-page",
    "#/archive": "projects-page", "#/settings": "settings", "#/p/가짜-팀": "detail", "#team=가짜-팀": "detail", "#/p/가짜-팀?view=graph&agent=code1": "detail" };
  for (const [hash, id] of Object.entries(routes)) {
    await go(hash);
    await page.locator(`#${id}`).waitFor();
    await settled(page);
    assert(await overflow() <= 0, `가로 넘침 ${hash}`);
  }
  // 목록에는 본문 없이 제목과 요약만. 옛 메일의 제목은 그대로, HTML은 글자로만
  await go("#/p/가짜-팀");
  await page.locator(".thread").first().waitFor();
  const list = await page.locator(".threads").innerText();
  for (const shown of ["로그인 화면 정리", "버튼 배치를 한 줄로 바꿉니다", "열린 요청", "끝난 요청", "<b>굵게</b>", "<img src=x onerror=alert(1)>"]) assert(list.includes(shown), shown);
  assert.doesNotMatch(list, /가짜 본문|숨겨야 할 본문|내부 제목|MSG-/);
  assert.strictEqual(await page.locator(".threads img, .threads b, .agents img, .agents b").count(), 0);
  assert.match(await page.locator("#agents").innerText(), /main\s+팀장[\s\S]*역할 미확인[\s\S]*배정된 업무[\s\S]*· 기능 개발/);
  // 카드 아래에서 열린 패널도 화면 안으로 들어온다
  const size = page.viewportSize();
  await page.setViewportSize({ width: 1024, height: 500 });
  await page.evaluate(() => scrollTo(0, 0));
  await page.locator(".agent").first().click();
  await page.waitForFunction(() => { const r = document.querySelector("#panel").getBoundingClientRect(); return r.height && r.top < innerHeight - 200; });
  await page.locator('#panel [data-act="close"]').click();
  await page.setViewportSize(size);
  await go("#/home");
  await page.locator("#home-usage .tile").first().waitFor();   // 사용량이 나온 뒤라야 확인 필요의 자리가 정해진다
  await page.locator("#home-attention .request-row").first().waitFor();
  assert(await page.locator("#home-attention .request-row p").evaluateAll(xs => xs.every(x => x.scrollWidth <= x.clientWidth)), "확인 필요 제목이 잘렸다");
  assert.doesNotMatch(await page.locator("#home").innerText(), /GitHub|미연결 *:/);   // 저장소가 없으면 아무 말도 하지 않는다
  assert.strictEqual(await page.locator("#overview-warnings li").count(), 0);
  // 끝난 요청의 낡은 알림은 빼고, 전달되지 않은 답장과 열린 요청만 남는다
  assert.strictEqual(await page.locator("#home-attention .request-row").count(), 2);
  assert.deepStrictEqual(await page.locator("#home-usage .tile").evaluateAll(tiles => tiles.map(x => [...x.querySelectorAll(".bar i")].map(i => i.style.width))), [["38%", "84%"], [], []]);
  const row = await page.locator("#home-attention li").first().boundingBox();
  assert(row.y + row.height <= page.viewportSize().height, "확인 필요 첫 행이 첫 화면 밖에 있다");
  await page.locator("#home-attention a").first().focus();
  await page.keyboard.press("Enter");
  await page.locator("#panel").getByText("가짜 본문 2").waitFor();
  assert.strictEqual(await focused(), "detail");
  if (page.viewportSize().width <= 1000) return;   // 좁은 화면에서는 패널이 전체를 덮어 추가 버튼을 누를 수 없다
  await page.click("#add-project");
  await page.keyboard.press("Escape");
  assert(await page.locator("#panel").isVisible(), "추가 창의 Escape가 뒤 패널까지 닫았다");
  assert.strictEqual(await focused(), "add-project");
}

// 설명하기: 요청 → 생성 → 문서. 열기와 새로 고침은 AI를 부르지 않는다
async function briefing(t) {
  const { page, base, go, url, fail, overflow } = t;
  const view = page.locator("#briefing-view"), ask = page.locator('dialog[aria-labelledby="ask-title"]');
  const calls = () => fs.existsSync(path.join(base, "calls")) ? fs.readFileSync(path.join(base, "calls"), "utf8").trim().split("\n") : [];
  const sections = view.locator(".sec"), start = () => ask.getByRole("button", { name: "시작" }).click();
  const width = page.viewportSize().width;
  const shot = async name => { if (process.env.CAPTURE) await page.screenshot({ path: path.join(process.env.CAPTURE, `${name}-${width}.png`), fullPage: true }); };
  await go("#/home");
  await register(t, "가짜-서점");
  const id = t.saved().projects[0].id;

  // 홈의 기본 대상은 작업 공간 전체다
  await page.locator(".topbar [data-explain]").click();
  await ask.locator("[data-ask=provider]:not([disabled])").waitFor();
  assert.strictEqual(await ask.locator("[data-ask=target]").inputValue(), "workspace");
  assert.strictEqual(await ask.locator("option[value=codex]").evaluate(x => x.disabled), true);
  assert.match(await ask.innerText(), /AI를 최대 한 번[\s\S]*/);
  await shot("briefing-ask");
  await page.keyboard.press("Escape");
  assert.strictEqual(await page.evaluate(() => document.activeElement.hasAttribute("data-explain")), true);
  assert.deepStrictEqual(calls(), []);

  await page.locator(".topbar [data-explain]").click();
  await start();
  await view.getByText("설명을 만드는 중").waitFor();
  assert.strictEqual(await view.getByRole("button", { name: /모두 (펼치기|접기)|복사하기/ }).count() + await view.getByRole("link", { name: "Markdown 내보내기" }).count(), 0);
  assert.notStrictEqual(await view.getByRole("button", { name: "전체 재분석" }).evaluate(x => getComputedStyle(x).borderTopColor), "rgba(0, 0, 0, 0)");
  await view.getByText("가짜 설명 1번").first().waitFor();
  await view.getByRole("button", { name: "복사하기" }).waitFor();
  assert.match(page.url(), /#\/briefing\/workspace\?type=progress$/);
  assert.deepStrictEqual(await view.locator(".brief-head a.crumb").evaluate(x => [x.textContent, x.getAttribute("href")]), ["홈", "#/home"]);
  assert.strictEqual(await sections.count(), 2);
  assert.strictEqual(calls().length, 1);

  // 프로젝트 상세에서는 그 프로젝트가 기본 대상이다
  await go(`#/projects/${id}`);
  // 기본 AI 도구를 쓸 수 없으면 몰래 바꾸지 않고 고르게 한다. 직접 고른 뒤에는 대상을 바꿔도 그대로다
  const conf = path.join(base, "conf/projects.json"), kept = fs.readFileSync(conf, "utf8");
  const changed = JSON.parse(kept);
  changed.schema_version = 2;
  changed.projects[0].default_provider = "codex";
  fs.writeFileSync(conf, JSON.stringify(changed));
  await page.locator("#projects-view [data-explain]").click();
  await ask.getByText("기본 AI 도구를 쓸 수 없습니다").waitFor();
  assert(await ask.getByRole("button", { name: "시작" }).isDisabled());
  await ask.locator("[data-ask=target]").selectOption("workspace");
  await ask.locator("[data-ask=provider]").selectOption("claude");
  await ask.locator("[data-ask=target]").selectOption(id);
  assert.strictEqual(await ask.locator("[data-ask=provider]").inputValue(), "claude");
  assert(await ask.getByRole("button", { name: "시작" }).isEnabled());
  await page.keyboard.press("Escape");
  fs.writeFileSync(conf, kept);
  await page.locator("#projects-view [data-explain]").click();
  assert.strictEqual(await ask.locator("[data-ask=target]").inputValue(), id);
  await start();
  await view.getByText("가짜 설명 2번").first().waitFor();
  await page.reload();
  await view.getByText("가짜 설명 2번").first().waitFor();
  assert.strictEqual(calls().length, 2);
  assert.strictEqual(await view.locator("img").count(), 0);
  assert.doesNotMatch(await view.innerText(), /onerror/);
  assert.match(await view.innerText(), /버린 블록 \d+개/);
  assert.match(await view.locator(".brief-meta").innerText(), /현재 진행 상황[\s\S]*fake-main/);
  assert.strictEqual(await view.locator(".brief-head a.crumb").getAttribute("href"), `#/projects/${id}`);
  assert.strictEqual(await view.locator(".brief-head a.crumb").innerText(), "가짜-서점");
  await view.locator(".dg-svg").first().waitFor();
  await view.locator(".rb-chart canvas").first().waitFor();
  assert(await overflow() <= 0, "브리핑 가로 넘침");
  await shot("briefing-document");

  // 바뀐 것이 없으면 부르지 않는다
  await page.locator(".topbar [data-explain]").click();
  await start();
  await view.getByText("AI를 부르지 않았습니다").waitFor();
  assert.strictEqual(calls().length, 2);

  // 근거 창: 인용을 표시하고, 닫으면 누른 칩으로 초점이 돌아간다
  for (const text of await view.locator(".sec .chip").allInnerTexts()) assert.doesNotMatch(text, /^(file|commit|issue):/);
  const chip = view.locator(".sec .chip").first();
  await chip.focus();
  await page.keyboard.press("Enter");
  const proof = page.locator("dialog.proof");
  await proof.locator("mark").first().waitFor();
  assert.doesNotMatch(await proof.innerText(), /null|undefined/);
  await shot("briefing-proof");
  await page.keyboard.press("Escape");
  assert.strictEqual(await chip.evaluate(x => x === document.activeElement), true);

  // 목차, 접기, 키보드
  const toc = view.getByRole("navigation", { name: "목차" }).getByRole("button");
  await toc.nth(1).focus();
  await page.keyboard.press("Enter");
  await view.locator('[data-toc][aria-current="location"]').and(toc.nth(1)).waitFor();   // 스크롤이 끝나야 정해진다
  await view.getByRole("button", { name: "모두 접기" }).click();
  assert.strictEqual(await view.locator(".sec[open]").count(), 0);
  await page.waitForTimeout(3500);   // 주기 갱신이 접은 섹션을 펴지 않는다
  assert.strictEqual(await view.locator(".sec[open]").count(), 0);
  await view.getByRole("button", { name: "모두 펼치기" }).click();

  // 오래된 섹션만 다시 분석한다
  fs.appendFileSync(path.join(base, "work/가짜-서점/PROGRESS.md"), "장바구니 담기를 새로 확인했습니다.\n");
  await page.reload();
  await view.locator(".sec.stale").first().waitFor();
  assert.strictEqual(await view.locator(".sec.stale").count(), 1);
  await shot("briefing-stale");
  await view.getByRole("button", { name: "바뀐 부분만 다시 분석" }).click();
  await view.getByText("가짜 설명 3번").waitFor();
  assert.deepStrictEqual(calls().slice(2), ["progress"]);

  // 실패하면 이유를 보이고 이전 내용을 둔다. 전체 재분석은 한 번 더 묻는다
  page.once("dialog", d => d.dismiss());
  await view.getByRole("button", { name: "전체 재분석" }).click();
  assert.strictEqual(calls().length, 3);
  fail("provider", true);
  page.once("dialog", d => d.accept());
  await view.getByRole("button", { name: "전체 재분석" }).click();
  await view.getByRole("alert").getByText("사용 한도를 넘었습니다").waitFor();
  await view.getByText("가짜 설명 3번").waitFor();
  assert.strictEqual(calls().length, 4);
  await shot("briefing-failed");
  fail("provider", false);

  // 이전 브리핑과 Markdown
  await view.getByText(/이전 브리핑 \d+개/).click();
  await view.locator(".brief-past a").last().click();
  await view.getByText("이전 브리핑을 보고 있습니다").waitFor();
  await view.getByText("가짜 설명 2번").first().waitFor();
  assert.strictEqual(await view.getByRole("button", { name: /분석/ }).count(), 0);
  const link = await view.getByRole("link", { name: "Markdown 내보내기" }).getAttribute("href");
  const markdown = await page.request.get(new URL(link, url).href);
  assert.match(markdown.headers()["content-disposition"], /attachment/);
  assert.match(await markdown.text(), /## 진행 상황[\s\S]*가짜 설명 2번/);
  assert(await overflow() <= 0, "이전 브리핑 가로 넘침");

  // 복사하기: 이전 브리핑이 글로 복사된다. clipboard가 없으면 textarea로 복사한다
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  const copy = view.getByRole("button", { name: "복사하기" }), done = view.getByRole("status").getByText("복사했습니다");
  const top = () => view.locator(".brief-wrap").evaluate(x => x.getBoundingClientRect().top + scrollY);
  const before = await top();
  await copy.click();
  await done.waitFor();
  assert.strictEqual(await top(), before, "복사 알림이 본문을 밀었다");
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  assert.match(copied, /Control Center에서 생성[\s\S]*## 진행 상황[\s\S]*가짜 설명 2번[\s\S]*책 목록 → 장바구니 \(담기\)/);
  assert(await overflow() <= 0, "복사 버튼 가로 넘침");
  await page.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
    document.addEventListener("copy", () => { window.byHand = document.activeElement.value; });
    document.querySelector(".brief-copy").textContent = "";
  });
  await copy.click();
  await done.waitFor();
  assert.strictEqual(await page.evaluate(() => window.byHand), copied);
  assert.strictEqual(await page.locator("textarea[aria-hidden]").count(), 0);
  await page.evaluate(() => { delete navigator.clipboard; });

  // 팀 화면 제목 옆 버튼. 등록하지 않은 팀은 작업 공간이 기본이다
  await go("#/p/가짜-팀");
  await page.locator(".detail-title [data-explain]").click();
  assert.strictEqual(await ask.locator("[data-ask=target]").inputValue(), "workspace");
  await page.keyboard.press("Escape");
  // 방금(60초 안에) 읽었어도 화면에 들어오면 다시 읽는다
  await go("#/usage");
  await page.locator("#usage-view .tile").first().waitFor();
  await go("#/home");
  const again = page.waitForRequest(r => r.url().endsWith("/api/usage"), { timeout: 3000 });
  await page.evaluate(() => { location.hash = "#/usage"; });
  await again;
  await page.locator("#usage-view").getByText("설명하기로 쓴 호출 · 오늘 4회 · 최근 7일 4회(실패 1회)").waitFor();
  assert.strictEqual(calls().length, 4);
}

// 상세 화면의 공통/전용 구분과 프로젝트별 설정
async function detail({ page, base, go, view, overflow }) {
  const width = page.viewportSize().width;
  const shot = async name => {
    if (!process.env.CAPTURE) return;
    await page.evaluate(() => scrollTo(0, 0));   // 스크롤한 채 전체를 찍으면 건너뛰기 링크가 본문 위에 찍힌다
    await page.screenshot({ path: path.join(process.env.CAPTURE, `${name}-${width}.png`), fullPage: true });
  };
  const conf = path.join(base, "conf/projects.json");
  const original = JSON.stringify({ schema_version: 1, scan_roots: [], projects: [
    { id: "aaaaaaaaaaaa", display_name: "혼자 하는 일", canonical_path: fs.realpathSync(path.join(base, "work/가짜-서점")) },
    { id: "bbbbbbbbbbbb", display_name: "팀이 하는 일", canonical_path: fs.realpathSync(path.join(base, "scanned/가짜-팀")) }] });
  fs.mkdirSync(path.dirname(conf), { recursive: true });
  fs.writeFileSync(conf, original);
  const section = name => view.locator("section.home-section", { has: page.locator(`h2:text-is("${name}")`) });
  const tabs = page.locator("#project-tabs");

  await go("#/project/aaaaaaaaaaaa");
  await section("Git").getByText("가짜 커밋: 책 목록을 만들었습니다").waitFor();
  await section("Git").getByText("원격이 없습니다").waitFor();
  await section("이슈").getByText("확인 불가 · 원격이 없습니다").waitFor();
  await section("브리핑").getByText("아직 없음").waitFor();
  await section("상태").getByText("커밋").waitFor();
  assert.strictEqual(await view.locator("a.crumb").getAttribute("href"), "#/projects");
  assert(await tabs.isHidden() && await page.locator("#detail").isHidden());
  assert(await overflow() <= 0, "공통 화면 가로 넘침");

  await go("#/project/bbbbbbbbbbbb");
  await page.waitForURL(/#\/p\//);
  await page.locator("#agents").getByText("code1").first().waitFor();
  await tabs.getByRole("link", { name: "Agent Team" }).and(page.locator("[aria-current=page]")).waitFor();
  assert(await overflow() <= 0, "팀 화면 가로 넘침");
  await shot("project-team");
  await tabs.getByRole("link", { name: "프로젝트 정보" }).click();
  await section("확인 필요").getByText("열린 요청").first().waitFor();
  await section("Git").getByText("확인 불가 · git 저장소가 아닙니다").waitFor();
  await shot("project-common");
  await go("#/project/nope");
  await view.getByText("등록된 프로젝트를 찾을 수 없습니다").waitFor();

  await go("#/settings");
  const form = page.locator('form[data-id="bbbbbbbbbbbb"]');
  await page.getByText("팀이나 파일을 멈추거나 지우지 않습니다").waitFor();
  const before = fs.readFileSync(conf, "utf8");   // 상세를 열면 최근 사용만 남고 버전은 그대로다
  assert(JSON.parse(before).schema_version === 1 && !fs.existsSync(`${conf}.v1.bak`));
  await form.getByRole("checkbox", { name: "Agent Team" }).uncheck();
  await form.locator("select").selectOption("codex");
  await shot("settings-project");
  assert(await overflow() <= 0, "설정 가로 넘침");
  await form.getByRole("button", { name: /설정 저장/ }).click();
  await page.waitForFunction(() => !document.querySelector('form[data-id="bbbbbbbbbbbb"] input').checked);
  for (let i = 0; i < 50 && fs.readFileSync(conf, "utf8") === before; i++) await page.waitForTimeout(100);
  const saved = JSON.parse(fs.readFileSync(conf, "utf8"));
  assert.deepStrictEqual([saved.schema_version, saved.projects[1].default_provider, saved.projects[1].enabled_modules], [2, "codex", ["repo"]]);
  assert.strictEqual(fs.readFileSync(`${conf}.v1.bak`, "utf8"), before);

  const asked = [];
  page.on("request", r => asked.push(r.url()));
  await go("#/p/가짜-팀");
  await page.locator("#module-off").getByRole("link", { name: "설정에서 켜기" }).waitFor();
  assert(await page.locator("#detail").isHidden() && await tabs.isHidden());
  assert(!asked.some(u => u.includes("/api/state")), "끈 모듈을 조회했다");
  await go("#/home");
  await page.locator("#home-attention").getByText("확인할 항목이 없습니다.").waitFor();
}

// 원격 모드: 로그인하면 보던 화면으로 돌아오고, 패널에서 메시지를 보낸다
async function remote({ page, base, url, overflow }) {
  const width = page.viewportSize().width;
  const shot = async name => { if (process.env.CAPTURE) await page.screenshot({ path: path.join(process.env.CAPTURE, `remote-${name}-${width}.png`) }); };
  const hash = "#/p/%EA%B0%80%EC%A7%9C-%ED%8C%80?agent=main";
  const login = async token => { await page.fill("#token", token); await page.keyboard.press("Enter"); };
  await page.goto(url + hash);
  await page.waitForURL(`${url}login${hash}`);
  assert(await page.locator("#login-reason").isHidden(), "처음 여는 사람에게 로그인 풀림 안내가 보인다");
  assert(await page.locator("#token").evaluate(x => x === document.activeElement && parseFloat(getComputedStyle(x).fontSize) >= 16));
  assert(await overflow() <= 0, "로그인 가로 넘침");
  await shot("login");
  await page.route("**/api/login", r => r.abort());
  await login("x".repeat(43));
  await page.getByText("서버에 연결하지 못했습니다.").waitFor();
  assert(await page.getByRole("button", { name: "로그인" }).isEnabled());
  await page.unroute("**/api/login");
  await login("x".repeat(43));
  await page.getByText("토큰이 맞지 않습니다.").waitFor();
  const token = fs.readFileSync(path.join(base, "conf/access-token"), "utf8").trim();
  await login(token);
  await page.waitForURL(url + hash);

  const box = page.locator("#panel"), area = box.locator(".compose textarea"), send = box.getByRole("button", { name: "보내기" });
  const inbox = path.join(base, "scanned/가짜-팀/.agent-mail/inbox.md");
  const mails = () => fs.readFileSync(inbox, "utf8").match(/^From: 사용자$/gm)?.length || 0;
  await area.click();
  await page.keyboard.type("테스트를 돌려 주세요");
  await page.keyboard.press("Enter");
  await page.keyboard.type("결과는 메일로");
  await area.evaluate(x => { x.setSelectionRange(3, 3); window.kept = x; });
  fs.appendFileSync(inbox, "## MSG-0040\nFrom: code1\nTo: main\nSubject: 갱신 확인\nTime: 2026-01-02 09:00\n\n본문\n\n---\n");
  await box.getByRole("button", { name: /갱신 확인/ }).first().waitFor();   // 3초 갱신이 지나갔다
  assert.deepStrictEqual(await area.evaluate(x => [x === window.kept, x === document.activeElement, x.selectionStart, x.value]),
    [true, true, 3, "테스트를 돌려 주세요\n결과는 메일로"]);
  const size = await send.boundingBox();
  assert(size.height >= 44 && size.y + size.height <= page.viewportSize().height, JSON.stringify(size));
  assert(await overflow() <= 0, "보내기 가로 넘침");
  await shot("compose");

  // 승인 대기인 에이전트는 거절하고 쓴 글을 남긴다. 글은 에이전트마다 따로다
  await go("?agent=code1");
  await box.getByRole("heading", { name: "code1" }).waitFor();
  assert.strictEqual(await area.inputValue(), "");
  await area.fill("이건 안 간다");
  await box.getByText('tmux attach -t "=가짜-팀/code1"').waitFor();
  await box.getByText("보낼 수 없음: 승인을 기다리는 창이 떠 있습니다").waitFor();
  assert(await send.isDisabled());
  await area.press("Control+Enter");
  assert.strictEqual(await area.inputValue(), "이건 안 간다");
  assert.strictEqual(mails(), 0);
  await shot("failed");

  await go("?agent=main");
  await box.getByRole("heading", { name: "main" }).waitFor();
  assert.strictEqual(await area.inputValue(), "테스트를 돌려 주세요\n결과는 메일로");
  // 연결이 끊기면 쓴 글을 남긴다
  await page.route("**/api/message", r => r.abort());
  await send.click();
  await box.getByText("서버에 연결하지 못했습니다. 보내졌는지").waitFor();
  assert.deepStrictEqual([await area.inputValue(), await send.isEnabled(), mails()], ["테스트를 돌려 주세요\n결과는 메일로", true, 0]);
  await page.unroute("**/api/message");

  // 보내는 중에 다시 누르거나 Ctrl+Enter를 눌러도 한 번만 보낸다
  let posts = 0;
  await page.route("**/api/message", async r => { posts++; await new Promise(ok => setTimeout(ok, 500)); await r.continue(); });
  await send.evaluate(x => { x.click(); x.click(); x.form.requestSubmit(); });
  await area.press("Control+Enter");
  const link = box.getByRole("button", { name: /MSG-\d+ 보냄/ });
  await link.waitFor();
  assert.strictEqual(posts, 1);
  await page.unroute("**/api/message");
  assert.strictEqual(await area.inputValue(), "");
  assert.strictEqual(mails(), 1);
  await box.locator(".compose-last").getByText("답장 전").waitFor();
  assert.match(await box.locator(".compose-last").innerText(), /전달됨[\s\S]*읽음 확인 불가[\s\S]*답장 전/);
  await shot("sent");
  if (process.env.ROUND9 && width < 500) await page.screenshot({ path: path.join(process.env.ROUND9, "sent-390.png") });
  await link.click();
  await box.getByRole("heading", { name: "테스트를 돌려 주세요" }).waitFor();
  await page.locator("#view .thread", { hasText: "테스트를 돌려 주세요" }).first().waitFor();

  // 로그인이 풀리면 로그인 화면으로 갔다가 보던 곳으로 돌아온다
  const at = new URL(page.url()).hash;
  await page.context().clearCookies();
  await page.waitForURL(`${url}login?expired${at}`);
  await page.locator("#login-reason").waitFor();
  await login(token);
  await page.waitForURL(url + at);

  async function go(query) { await page.evaluate(h => { location.hash = h; }, hash.replace("?agent=main", query)); }
}

// 폰 한 손 흐름: 로그인 → 홈 → 에이전트 → 보내기 → 답장 확인. 키보드가 올라온 높이, 막힌 창, 서버 재시작
async function phone({ page, base, url, overflow }) {
  const inbox = path.join(base, "scanned/가짜-팀/.agent-mail/inbox.md"), box = page.locator("#panel");
  const shot = async name => {
    assert(await overflow() <= 0, `${name} 가로 넘침`);
    if (process.env.ROUND9) await page.screenshot({ path: path.join(process.env.ROUND9, `${name}-390.png`), fullPage: name.startsWith("home") });
  };
  const small = () => page.evaluate(() => [...document.querySelectorAll("a, button, summary, input, textarea, select")]
    .filter(x => { const r = x.getBoundingClientRect(); return r.width && r.height && r.height < 44 && !x.closest(".skip-link, .msg-body, .resizer") && !x.matches(".skip-link, .search-box input"); })
    .map(x => `${x.tagName}.${x.className} "${x.textContent.trim().slice(0, 20)}" ${Math.round(x.getBoundingClientRect().height)}px`));
  await page.goto(url);
  await shot("login");
  await page.fill("#token", fs.readFileSync(path.join(base, "conf/access-token"), "utf8").trim());
  await page.keyboard.press("Enter");
  const waiting = page.locator("#home-attention .request-row").filter({ hasText: "입력 대기" });
  await waiting.getByText("가짜-팀/code1").waitFor();
  assert(await page.locator("#home-sent-section").isHidden());
  assert.deepStrictEqual(await small(), [], "홈");
  await shot("home");

  await page.goto(url + "#/p/가짜-팀");
  await page.locator(".agent", { hasText: "SSH로 들어가 직접 눌러야 함" }).waitFor();
  assert.deepStrictEqual(await small(), [], "팀");
  await page.locator(".agent", { hasText: "code1" }).click();
  await box.getByText('tmux attach -t "=가짜-팀/code1"').waitFor();
  assert(await box.getByRole("button", { name: "보내기" }).isDisabled());
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await box.getByRole("button", { name: "명령 복사" }).click();
  await box.getByRole("button", { name: "복사했습니다" }).waitFor();
  assert.strictEqual(await page.evaluate(() => navigator.clipboard.readText()), 'tmux attach -t "=가짜-팀/code1"');
  assert.deepStrictEqual(await small(), [], "막힌 에이전트");
  await shot("blocked-agent");
  await box.getByRole("button", { name: "상세 패널 닫기" }).click();

  await page.locator(".agent", { hasText: "main" }).first().click();
  const area = box.locator(".compose textarea"), send = box.getByRole("button", { name: "보내기" });
  await area.fill("상태를 알려 주세요");
  await page.setViewportSize({ width: 390, height: 420 });
  const fits = async () => {
    for (const el of [area, send]) {
      // 창 높이가 바뀐 뒤 한 번 더 그려질 때까지 기다린다. 끝내 가려지면 아래에서 실패한다
      for (let i = 0; i < 20; i++) { const b = await el.boundingBox(); if (b && b.y + b.height <= 420) break; await page.waitForTimeout(50); }
      const r = await el.boundingBox();
      assert(r && r.y >= 0 && r.y + r.height <= 420, `420px에서 가려짐 ${JSON.stringify(r)}`);
    }
  };
  await fits();
  await shot("keyboard-420");
  await send.click();
  await box.locator(".compose-last").getByText("답장 전").waitFor();
  await fits();   // 보낸 단계가 생겨도 남는다
  assert.deepStrictEqual(await small(), [], "보낸 뒤");

  await page.setViewportSize({ width: 390, height: 844 });
  const id = fs.readFileSync(inbox, "utf8").match(/## (MSG-\d+)\nFrom: 사용자/)[1];
  fs.appendFileSync(inbox, `## MSG-0090\nFrom: main\nTo: 사용자\nReply-To: ${id}\nSubject: 답장\nTime: 2099-01-01 09:00\n\n확인 요청: 화면 보기\n\n---\n`);
  await box.locator(".compose-last").getByText("읽음(답장으로 확인)").waitFor();
  await box.getByRole("button", { name: "상세 패널 닫기" }).click();
  await page.goto(url + "#/home");
  const row = page.locator("#home-sent a");
  await row.getByText("읽음(답장으로 확인)").waitFor();
  await page.locator("#home-attention .request-type", { hasText: /^직접 확인$/ }).waitFor();
  const top = async s => (await page.locator(s).boundingBox()).y;
  const tops = [await top("#home-attention"), await top("#home-sent"), await top("#home-usage"), await top("#home-favorites")];
  assert.deepStrictEqual(tops, [...tops].sort((a, b) => a - b), "폰 홈 순서");
  assert.deepStrictEqual(await small(), [], "답장 뒤 홈");
  await shot("home-replied");
  await row.click();
  await box.locator("#panel-head .stages").waitFor();
  assert.deepStrictEqual(await small(), [], "스레드");

  // 같은 포트로 서버를 껐다 켜도 로그인이 남고 메시지가 보내진다
  fs.writeFileSync(path.join(base, "restart"), "");
  await page.locator("#conn").getByText("서버 연결 끊김").waitFor({ timeout: 10000 });
  await page.locator("#conn").getByText("연결됨").waitFor({ timeout: 15000 });
  assert.doesNotMatch(page.url(), /login/);
  await box.getByRole("button", { name: "상세 패널 닫기" }).click();
  await page.goto(url + "#/p/가짜-팀?agent=main");
  await area.fill("재시작 뒤 메시지");
  await send.click();
  await box.getByRole("button", { name: /MSG-\d+ 보냄/ }).waitFor();
}

// 막힌 업무 → 스레드 → 답할 곳, 메일 검색, 겹친 업무, 관련 이슈와 관련 업무
async function extras({ page, base, url, go, overflow }) {
  const width = page.viewportSize().width, box = path.join(base, "scanned/가짜-팀/.agent-mail");
  const shot = async name => {
    assert(await overflow() <= 0, `${name} 가로 넘침`);
    if (process.env.CAPTURE) await page.screenshot({ path: path.join(process.env.CAPTURE, `${name}-${width}.png`) });
  };
  const mail = (id, from, to, head, at, reply = "") => `## ${id}\nFrom: ${from}\nTo: ${to}\n${reply}Subject: ${id}\nTime: 2026-01-02 ${at}\n\n${head}\n\n가짜 본문\n\n---\n`;
  fs.writeFileSync(path.join(box, "inbox.md"), mail("MSG-0001", "main", "code1", "제목: 검색 만들기\n이슈: #7", "08:00")
    + mail("MSG-0002", "code1", "main", "업무: 막힘", "09:00", "Reply-To: MSG-0001\n")
    + mail("MSG-0003", "main", "code1", "제목: 결제 다시 맡김\n이슈: #7", "09:30"));
  fs.writeFileSync(path.join(box, "NEEDS_ATTN"), "");
  await page.goto(url);
  await page.fill("#token", fs.readFileSync(path.join(base, "conf/access-token"), "utf8").trim());
  await page.keyboard.press("Enter");
  const row = page.locator("#home-attention .request-row").filter({ hasText: "업무 막힘" });
  await row.getByText("검색 만들기").waitFor();
  await shot("blocked-home");

  fs.appendFileSync(path.join(box, "inbox.md"), mail("MSG-0005", "code1", "main", "업무: 막힘\n확인 요청: 휴대폰에서 검색 상자 보기", "09:40", "Reply-To: MSG-0001\n"));
  const check = page.locator("#home-attention .request-row").filter({ has: page.locator(".request-type", { hasText: /^직접 확인$/ }) });
  await check.getByText("휴대폰에서 검색 상자 보기").waitFor();
  await shot("check-home");
  await check.getByRole("link").click();
  assert.match(page.url(), /thread=MSG-0001/);
  await page.locator("#alerts").getByText("직접 확인 필요: 휴대폰에서 검색 상자 보기").waitFor();
  await page.locator("#alerts").getByRole("button", { name: "메일 보기" }).waitFor();
  assert.match(await page.locator('#stats [data-id="attn"]').innerText(), /1건[\s\S]*휴대폰에서 검색 상자 보기/);
  assert.strictEqual(await page.locator('#view [data-act="filter"][data-id="attn"]').innerText(), "직접 확인 1");
  await page.locator("#panel").getByText("확인 요청: 휴대폰에서 검색 상자 보기").first().waitFor();
  // 확인함: 홈에서 누르면 빠지고 기록에 남는다. 저장하지 못하면 남아 있다. 팀 화면에서도 누를 수 있다
  const more = (id, title, text) => fs.appendFileSync(path.join(box, "inbox.md"), mail(id, "code1", "code1", `제목: ${title}\n확인 요청: ${text}`, "09:41"));
  more("MSG-0006", "가 화면", "가로로 돌려 보기");
  more("MSG-0007", "나 화면", "글자 크기 보기");
  await go("#/home");
  const pressed = check.filter({ hasText: "휴대폰에서 검색 상자 보기" }).getByRole("button", { name: /확인함$/ }), handled = page.locator("#home-checked");
  await check.nth(2).waitFor();
  assert(await handled.isHidden());
  assert(width > 500 || (await pressed.boundingBox()).height >= 44);
  await shot("check-buttons");
  await page.route("**/api/registry/check", route => route.fulfill({ status: 500, json: { error: "가짜 실패" } }));
  await pressed.click();
  await check.getByText("저장 못 함 · 다시").waitFor();
  assert.strictEqual(await check.count(), 3);
  await page.unroute("**/api/registry/check");
  await pressed.click();
  await handled.locator("summary").getByText("1", { exact: true }).waitFor();
  assert.strictEqual(await check.count(), 2);
  assert.doesNotMatch(fs.readFileSync(path.join(base, "conf/projects.json"), "utf8"), /검색 상자/);   // 내용은 옮겨 적지 않는다
  await go("#/p/가짜-팀");
  await page.locator("#alerts").getByRole("button", { name: "가로로 돌려 보기 확인함" }).click();
  await page.locator("#alerts").getByText("가로로 돌려 보기").waitFor({ state: "detached" });
  // 화면에서 그 에이전트에게 메시지를 보내면 남은 요청은 답장함이 된다
  await page.locator(".agent", { hasText: "code1" }).first().waitFor();
  fs.appendFileSync(path.join(box, "inbox.md"), mail("MSG-0008", "사용자", "code1", "제목: 다 봤습니다", "09:42"));
  await page.locator("#alerts").getByText("글자 크기 보기").waitFor({ state: "detached" });
  await go("#/home");
  await page.reload();
  await handled.locator("summary").click();
  assert.deepStrictEqual((await handled.locator("li").allInnerTexts()).map(x => x.match(/(확인함|답장함|대체됨)$/)?.[1]).sort(), ["답장함", "확인함", "확인함"]);
  assert.strictEqual(await check.count(), 0);
  await shot("check-done");
  fs.writeFileSync(path.join(box, "inbox.md"), fs.readFileSync(path.join(box, "inbox.md"), "utf8").replace(/## MSG-0005[\s\S]*$/, ""));
  await go("#/home");

  await row.getByRole("link").click();
  const panel = page.locator("#panel"), reply = panel.getByRole("button", { name: "code1에게 메시지 보내기" });
  await reply.waitFor();
  await page.locator("#alerts").getByText("이슈 #7 업무 2개가 함께 열려 있습니다").waitFor();
  await shot("thread-reply");
  await reply.click();
  await panel.getByRole("heading", { name: "code1" }).waitFor();
  await page.waitForFunction(() => document.activeElement.matches(".compose textarea"));
  await panel.locator("summary", { hasText: "관련 이슈" }).click();
  await panel.getByText("#7", { exact: true }).waitFor();
  await panel.getByRole("button", { name: "관련 업무(추정): 검색 만들기" }).first().waitFor();
  await panel.getByRole("button", { name: "상세 패널 닫기" }).click();

  // 겹친 업무 하나를 취소하면 경고가 사라진다
  const before = fs.readFileSync(path.join(box, "inbox.md"), "utf8");
  fs.appendFileSync(path.join(box, "inbox.md"), mail("MSG-0009", "main", "code1", "취소: MSG-0003", "09:50"));
  await page.locator("#alerts").getByText("함께 열려 있습니다").waitFor({ state: "detached" });
  fs.writeFileSync(path.join(box, "inbox.md"), before);

  const search = page.getByRole("searchbox", { name: "메일 검색" }), threads = page.locator("#view .thread");
  await search.click();
  await page.keyboard.type("결제");
  assert.strictEqual(await threads.count(), 1);
  await search.evaluate(x => { x.setSelectionRange(1, 1); window.kept = x; });
  fs.appendFileSync(path.join(box, "inbox.md"), mail("MSG-0004", "main", "code1", "제목: 결제 확인", "10:00"));
  await page.waitForFunction(() => document.querySelectorAll("#view .thread").length === 2);   // 3초 갱신
  assert.deepStrictEqual(await search.evaluate(x => [x === window.kept, x === document.activeElement, x.selectionStart, x.value]), [true, true, 1, "결제"]);
  await shot("search");
  await search.fill("없는 낱말");
  await page.getByText("검색 결과가 없습니다").waitFor();
  await page.locator("#view").getByRole("button", { name: "지우기" }).click();
  assert.deepStrictEqual([await search.inputValue(), await threads.count()], ["", 3]);
}

// 등록 제거, 홈에 보일 도구, 좁은 화면의 상단
async function tidy(t) {
  const { page, base, view, go, saved, overflow } = t, width = page.viewportSize().width;
  const shot = async name => {
    assert(await overflow() <= 0, `${name} 가로 넘침`);
    if (process.env.CAPTURE) await page.screenshot({ path: path.join(process.env.CAPTURE, `${name}-${width}.png`) });
  };
  await go("#/projects");
  await register(t, "가짜-서점");
  await register(t, "가짜-날씨");
  if (width < 500) {
    assert((await page.locator(".topbar").boundingBox()).height <= 100, "상단이 두 줄을 넘는다");
    for (const x of await page.locator(".topbar .ui-action, .topbar .search-box").all()) assert((await x.boundingBox()).height >= 44);
    await page.getByRole("button", { name: "프로젝트 추가" }).first().waitFor();
  }
  await view.getByRole("button", { name: "가짜-서점 보관" }).click();
  assert.strictEqual(await view.getByRole("button", { name: /등록 제거/ }).count(), 0);   // 보관함에서만
  await go("#/archive");
  const remove = view.getByRole("button", { name: "가짜-서점 등록 제거" });
  await remove.waitFor();
  await shot("archive-remove");
  page.once("dialog", d => d.dismiss());
  await remove.click();
  assert.strictEqual(saved().projects.length, 2);
  page.once("dialog", d => { assert.match(d.message(), /지우지 않습니다[\s\S]*이어지지 않습니다/); d.accept(); });
  await remove.click();
  await view.getByText("보관한 프로젝트가 없습니다").waitFor();
  assert.deepStrictEqual(saved().projects.map(p => p.display_name), ["가짜-날씨"]);
  assert(fs.existsSync(path.join(base, "work/가짜-서점/README.md")));

  const usage = page.locator("#usage-view"), home = page.locator("#home-usage");
  await go("#/usage");
  await usage.getByRole("checkbox", { name: "Codex 홈에 표시" }).uncheck();
  await go("#/home");
  await home.locator(".tile").first().waitFor();
  assert.deepStrictEqual(await home.locator("h3").allInnerTexts(), ["Claude Code", "Antigravity"]);
  await page.reload();
  await home.locator(".tile").first().waitFor();
  assert.strictEqual(await home.locator(".tile").count(), 2);
  await shot("home-tool-off");
  await go("#/usage");
  assert.strictEqual(await usage.locator(".tile-grid > .tile").count(), 3);   // 사용량 화면은 모두
  for (const name of ["Claude Code", "Antigravity"]) await usage.getByRole("checkbox", { name: `${name} 홈에 표시` }).uncheck();
  await go("#/home");
  await home.getByText("표시할 도구를 고르지 않았습니다").waitFor();
  await page.evaluate(() => localStorage.setItem("cc-home-hidden", "{"));
  await page.reload();
  await home.locator(".tile").nth(2).waitFor();
}

// 사용량 막대: 기록된 값만 그리고, 누르면 아래의 그 기록으로 간다
async function usageChart({ page, go, overflow }) {
  const width = page.viewportSize().width, view = page.locator("#usage-view"), box = view.locator(".usage-chart"), bars = box.locator(".usage-bar");
  const shot = async name => {
    assert(await overflow() <= 0, `${name} 가로 넘침`);
    assert(await box.evaluate(x => x.scrollWidth <= x.clientWidth), `${name} 막대 넘침`);
    if (process.env.CAPTURE) await page.screenshot({ path: path.join(process.env.CAPTURE, `${name}-${width}.png`), fullPage: true });
  };
  const press = name => box.getByRole("button", { name, exact: true }).click();
  const names = () => bars.locator("strong").allInnerTexts();
  const widths = () => bars.locator("i").evaluateAll(all => all.map(x => Math.round(x.getBoundingClientRect().width / x.parentNode.getBoundingClientRect().width * 100)));
  await go("#/usage");
  await bars.first().waitFor();
  assert.deepStrictEqual([await names(), await widths()], [["main-claude", "code1", "code2"], [100, 50, 25]]);
  assert.match(await bars.nth(1).innerText(), /2,000,000 토큰[\s\S]*응답 31회 · 그중 출력 9,000 토큰/);
  await box.getByText("오늘 기록이 없는 에이전트 1명").click();   // 0으로 그리지 않는다
  await box.getByText("review-ui(가짜-팀 · Antigravity)").waitFor();
  await box.getByText("에이전트별 한도 대비 %는 확인 불가입니다").waitFor();
  assert.deepStrictEqual(await box.locator(".usage-legend li").allInnerTexts(), ["Claude Code", "Codex", "Antigravity"]);
  await box.getByText("오늘 기록이 없는 에이전트 1명").click();
  await shot("usage-agent-today");
  await press("최근 7일");
  assert.deepStrictEqual(await names(), ["main-claude", "code2", "code1", "review-ui"]);
  assert.strictEqual(await page.evaluate(() => document.activeElement.textContent), "최근 7일");   // 다시 그려도 초점이 남는다
  assert(await bars.evaluateAll(all => all.every(x => x.getBoundingClientRect().height >= 44)));
  // 도구마다 색이 다르고, 순위가 바뀌어도 그대로다
  assert.strictEqual(new Set(await bars.locator("i").evaluateAll(all => all.map(x => getComputedStyle(x).backgroundColor))).size, 3);
  await shot("usage-agent-week");
  await bars.filter({ hasText: "review-ui" }).click();
  const at = await page.evaluate(() => { const x = document.activeElement, r = x.getBoundingClientRect(); return [x.dataset.log, x.innerText, r.top >= 0 && r.bottom <= innerHeight]; });
  assert.strictEqual(at[0], "antigravity/가짜-팀/review-ui");
  assert.match(at[1], /오늘 기록 없음 · 최근 7일 4,213,569 토큰/);
  assert(at[2], "누른 막대의 기록이 화면 안에 있다");
  if (process.env.CAPTURE) await page.screenshot({ path: path.join(process.env.CAPTURE, `usage-log-${width}.png`) });
  await press("도구별");
  assert.deepStrictEqual(await names(), ["Claude Code", "Codex", "Antigravity"]);
  assert.match(await bars.first().innerText(), /에이전트 2명[\s\S]*232,980,537 토큰/);
  const limits = box.locator(".usage-limits > li");
  assert.match(await limits.nth(0).innerText(), /5시간 · 38%[\s\S]*7일 · 84%/);
  assert.match(await limits.nth(1).innerText(), /한도 확인 불가/);
  assert.deepStrictEqual([await limits.nth(0).locator(".bar").count(), await limits.nth(1).locator(".bar").count()], [2, 0]);
  await shot("usage-tool-week");
  await bars.first().click();
  assert.strictEqual(await page.evaluate(() => document.activeElement.dataset.log), "claude");
  // 홈에는 막대그래프가 없다. 읽지 못했거나 서버가 옛것이면 그 이유를 말한다
  await go("#/home");
  await page.locator("#home-usage .tile").first().waitFor();
  assert.strictEqual(await page.locator("#home-usage .usage-chart").count(), 0);
  for (const [history, words] of [[null, "세션 기록을 읽지 못해"], [undefined, "대시보드 서버를 다시 켜면"], [{ unread: ["codex"], agents: [] }, "Codex 기록 일부를 읽지 못했습니다"]]) {
    await page.route("**/api/usage", route => route.fulfill({ json: { providers: [{ id: "claude", status: "pending", windows: [] }], history } }));
    await go("#/usage");
    await page.reload();
    await box.getByText(words).waitFor();
    assert.strictEqual(await bars.count(), 0);
    await page.unroute("**/api/usage");
  }
}

// 처음 켠 상태: 빈 화면마다 이유와 다음 행동이 있고, 등록하면 팀이 연결된다
async function empty(t) {
  const { page, base, go, view, dialog, overflow } = t, width = page.viewportSize().width;
  const ask = page.locator('dialog[aria-labelledby="ask-title"]');
  const shot = async name => {
    assert(await overflow() <= 0, `${name} 가로 넘침`);
    if (process.env.CAPTURE) await page.screenshot({ path: path.join(process.env.CAPTURE, `${name}-${width}.png`), fullPage: true });
  };
  await go("#/home");
  await page.locator("#home-attention").getByText("아직 볼 것이 없습니다").waitFor();
  await settled(page);
  await shot("empty-home");
  for (const list of ["#home-favorites", "#home-recent"]) await page.locator(list).getByRole("button", { name: "프로젝트 추가" }).waitFor();
  // 빈 화면의 버튼은 실제로 추가 창을 연다
  await page.locator("#home-attention").getByRole("button", { name: "프로젝트 추가" }).click();
  await dialog.waitFor();
  await page.keyboard.press("Escape");
  await go("#/projects");
  await view.getByRole("button", { name: "프로젝트 추가" }).click();
  await dialog.waitFor();
  await page.keyboard.press("Escape");
  await shot("empty-projects");
  await go("#/usage");
  await page.locator("#usage-view").getByText("codex login").waitFor();
  await shot("empty-usage");

  await go("#/home");
  await page.locator(".topbar [data-explain]").click();
  await ask.getByText("프로젝트를 먼저 등록하세요").waitFor();
  assert.strictEqual(await ask.locator("select").count(), 0);
  await shot("empty-briefing");
  await ask.getByRole("button", { name: "프로젝트 추가" }).click();
  await dialog.getByRole("button", { name: "가짜-팀 등록" }).click();   // 후보가 있으면 추천 탭으로 연다
  await dialog.getByText("등록했습니다. 팀 가짜-팀을(를) 연결했습니다.").waitFor();
  await page.keyboard.press("Escape");

  // 팀이 없는 프로젝트
  await go("#/projects");
  await register(t, "가짜-날씨");
  const plain = t.saved().projects.find(p => p.display_name === "가짜-날씨").id;
  await go(`#/projects/${plain}`);
  await view.getByText("이 프로젝트에 연결된 팀이 없습니다").waitFor();

  // 등록해서 연결한 팀은 홈과 상세에 바로 보인다
  await go("#/home");
  await page.locator("#home-attention .request-row").filter({ hasText: "가짜-팀" }).first().waitFor();
  const linked = t.saved().projects.find(p => p.display_name === "가짜-팀").id;
  await go(`#/projects/${linked}`);
  await page.locator("#agents").getByText("code1").first().waitFor();

  // 같은 이름의 팀이 이미 있으면 연결했다고 하지 않고 이유를 알린다
  fs.mkdirSync(path.join(base, "work/다른곳/가짜-팀/.agent-mail"), { recursive: true });
  await go("#/projects");
  await page.click("#add-project");
  await dialog.getByRole("button", { name: "기존 프로젝트 폴더 선택" }).click();
  await dialog.getByRole("button", { name: "다른곳 안쪽 보기" }).click();
  await dialog.getByRole("button", { name: "가짜-팀", exact: true }).click();
  await dialog.getByRole("button", { name: "폴더 등록" }).click();
  await dialog.getByText("등록했습니다.").waitFor();
  assert.doesNotMatch(await dialog.innerText(), /연결했습니다/);
  await page.keyboard.press("Escape");
  const clash = t.saved().projects.find(p => p.canonical_path.includes("다른곳")).id;
  await go(`#/projects/${clash}`);
  await view.getByText("메일함은 있지만 연결되지 않았습니다").waitFor();
  await settled(page);
  await shot("teamless-detail");
  await page.locator("#projects-view [data-explain]").click();
  await ask.getByText("연결된 팀이 없어 메일 없이 설명합니다").waitFor();
}

(async () => {
  const browser = await chromium.launch();
  const results = await Promise.allSettled([
    scenario(browser, "프로젝트 관리", 1440, manage), scenario(browser, "프로젝트 관리", 390, manage),
    scenario(browser, "검색", 1024, search), scenario(browser, "읽음과 해결", 1440, seen), scenario(browser, "실패와 복구", 1024, failures),
    ...[1440, 1024, 390].map(width => scenario(browser, "주소와 폭", width, pages)),
    scenario(browser, "상세 패널", 1440, panel), scenario(browser, "상세 패널", 390, panel),
    ...[1440, 1024, 390].map(width => scenario(browser, "설명하기", width, briefing)),
    ...[1440, 1024, 390].map(width => scenario(browser, "원격 접속", width, remote, "remote")),
    scenario(browser, "폰 흐름", 390, phone, "remote"),
    ...[1440, 390].map(width => scenario(browser, "프로젝트 상세", width, detail)),
    ...[1440, 390].map(width => scenario(browser, "빈 화면", width, empty, "empty")),
    ...[1440, 390].map(width => scenario(browser, "팀 보강", width, extras, "remote")),
    ...[1440, 390].map(width => scenario(browser, "정리", width, tidy)),
    ...[1440, 390].map(width => scenario(browser, "사용량 막대", width, usageChart)),
  ]);
  await browser.close();
  const failed = results.filter(r => r.status === "rejected");
  for (const r of failed) console.error(r.reason.message, process.env.STACK ? r.reason.stack : "");
  if (failed.length) process.exit(1);
  console.log("ok");
})();
