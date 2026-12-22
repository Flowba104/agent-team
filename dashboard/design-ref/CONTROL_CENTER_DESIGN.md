# Control Center 설계 검토 (CONTROL_CENTER_DESIGN)

Agent Team 대시보드를 여러 프로젝트(Agent Team, Hack App, YouTube Studio, Web Studio, 이후 추가)를 한 화면에서 보는 개인용 Control Center로 넓히기 위한 검토 문서다. 구현 전에 검토받기 위한 것이며, 이 문서만으로는 코드를 바꾸지 않는다.

검토 기준 시점: `dashboard-ui` 브랜치 `14faabf` (보고서 1단계까지).

## 0. 요약

- 지금 대시보드는 이미 Control Center의 뼈대 대부분을 갖고 있다. 여러 프로젝트 자동 탐색(`--scan`), 프로젝트별 상태 API, 계정 단위 한도 조회, 10종 블록 보고서 렌더러가 그대로 재사용된다. 새로 만들 것은 **App Shell, 모듈 구조, Provider 실행기, 작업 대기열, 승인**이다.
- Claude Code와 Codex는 둘 다 공식 비대화형 실행(`claude -p`, `codex exec`)과 JSON 이벤트 스트림, 세션 이어가기를 지원한다. 구독 로그인으로 돌릴 수 있어 API 키가 필요 없다. 둘을 같은 인터페이스로 감싸는 Provider 계층이 현실적이다.
- 공통 지침은 저장소 루트의 `AGENTS.md` 하나로 둔다. Codex는 원래 이 파일을 읽고, Claude Code도 CLAUDE.md가 없으면 이 파일을 읽는다.
- 기존 tmux 팀(agt)은 대체하지 않는다. "사람이 대화하며 오래 도는 팀"은 agt, "정해진 작업 한 건을 돌리고 끝나는 실행"은 새 Provider 실행기로 나눈다.
- 가장 큰 위험은 보안이다. 지금 agt 워커 세션은 Claude와 Codex 모두 권한 확인과 샌드박스를 끈 채 돈다. Control Center가 실행 주체가 되는 순간 이 설정을 그대로 가져가면 안 된다.

## 1. 기존 구조에서 재사용할 것

| 기존 | Control Center에서 |
|---|---|
| `server.py`의 `--scan`, `scan_teams`, `refresh` | 프로젝트 탐색의 기본. 모듈 레지스트리로 일반화 |
| `/api/projects`, `/api/state?team=` | Agent Team 모듈의 API로 그대로 유지 |
| `Limits` 클래스 (계정 단위 한도 조회, 429 백오프) | Usage 화면과 Provider 선택의 입력 |
| `Usage` 클래스, `usage.py` 토큰 집계 | Usage 화면의 Agent Team 부분 |
| `report.js` (10종 블록, diagram 4종 배치, SSE 샘플 모드) | 공통 보고서 렌더러. 그대로 모든 모듈이 쓴다 |
| `render.js` (Markdown, KaTeX, mermaid, chart, DOMPurify) | 공통 |
| `app.js`의 상세 패널, 3초 갱신, 상태 보존 | App Shell 안의 Agent Team 화면 |
| `static/design-tokens.css`, 아이콘, 폰트 | 공통 디자인 |
| `run.sh` (tmux `agentstudio` 세션) | Control Center 실행 스크립트 |
| 커밋 훅, attribution 설정, 이슈 단위 커밋 규칙 | 실행기가 만드는 모든 커밋에 강제 |

다시 만들지 않는 것: 보고서 렌더러, 블록 스키마, 근거 검증 설계(REPORT_DESIGN 5장), 분량 제한과 인젝션 방어(6장). 이 문서는 그것들을 Agent Team 밖에서도 쓰도록 **위치만 옮긴다**.

## 2. Claude Code와 Codex CLI 연동 범위

두 CLI 모두 공식 문서 기준으로 확인한 내용이다.

### Claude Code (`claude -p`)

- 비대화형 실행: `claude -p "<작업>"`. 성공 시 종료 코드 0.
- 출력: `--output-format json`(결과, `session_id`, 사용량 메타데이터), `stream-json`(줄 단위 이벤트, `--verbose` 필요).
- 구조화 출력: `--output-format json --json-schema '<스키마>'`면 결과가 `structured_output` 필드에 스키마에 맞춰 들어온다. 보고서 블록 생성에 그대로 쓸 수 있다.
- 세션 이어가기: `--resume <session_id>` 또는 `--continue`.
- 권한: `--allowedTools "Read,Edit,Bash(git commit *)"`처럼 도구 단위 허용, `--permission-mode`(`acceptEdits`, `dontAsk`, `auto` 등). 사람이 없는 실행은 `--permission-prompts none`으로 승인 대기를 막는다(필요 버전 이상).
- 지침 추가: `--append-system-prompt`, `--append-system-prompt-file`.
- 한도 신호: `stream-json`의 `system/api_retry` 이벤트에 `error: rate_limit`이 오고, 설정에 따라 `usage_limit.resets_at`(리셋 시각)이 실린다. 이건 공식 신호라 Provider 전환 판단에 쓸 수 있다.
- 비용 필드: `json` 출력의 `total_cost_usd`는 **클라이언트가 계산한 추정치**이고 실제 청구와 다를 수 있다고 문서에 명시돼 있다. 구독 실행에서는 청구되지 않으므로 "API로 환산한 추정치"로만 표시한다.
- 주의 1: `--bare`는 빠르지만 **구독 로그인을 쓰지 않고 API 키를 요구한다.** 구독으로 돌리려면 `--bare`를 쓰지 않는다.
- 주의 2: `--bare` 없이 `claude -p`를 돌리면, 그 폴더의 `.claude/settings.json` 훅과 `.mcp.json` 서버를 신뢰 확인 없이 실행한다. 등록된(내가 만든) 저장소에서만 실행해야 한다.

### Codex CLI (`codex exec`)

- 비대화형 실행: `codex exec "<작업>"`.
- 출력: `--json`이면 stdout이 JSON Lines 이벤트 스트림이 된다. `thread.started`(thread_id), `turn.started`, `turn.completed`, `turn.failed`, `item.*`(메시지, 명령 실행, 파일 변경, 계획 등), `error`.
- 마지막 메시지만 파일로: `-o, --output-last-message <파일>`.
- 세션 이어가기: `codex exec resume <thread_id> "<다음 지시>"` 또는 `resume --last`. 작업 폴더와 샌드박스는 resume 전에 지정해야 한다.
- 샌드박스: `-s read-only | workspace-write | danger-full-access`. 작업 폴더 지정 `-C <dir>`.
- 지침: 저장소 루트부터 현재 폴더까지의 `AGENTS.md`를 이어 붙여 읽는다(기본 32KiB까지). 전역 기본값은 `~/.codex/AGENTS.md`.
- 구조화 출력 옵션은 Claude의 `--json-schema`만큼 직접적이지 않다. 지시문으로 JSON Lines를 요구하고 서버가 검증한다(REPORT_DESIGN 8장 방식 그대로).
- 주의: 이 PC의 agt 워커처럼 bubblewrap 네트워크 네임스페이스가 안 되는 커널에서는 샌드박스가 셸 명령을 막는다(start.sh 주석의 실측). WSL에서 `workspace-write`가 실제로 도는지 먼저 확인해야 한다.

### 인증과 과금 원칙

- 두 Provider 모두 각 CLI의 공식 로그인(구독)으로만 실행한다.
- 실행기는 자식 프로세스 환경에서 `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`를 **지운다.** 실수로 키가 잡혀 종량제로 과금되는 것을 막는다.
- 계정 여러 개를 번갈아 쓰는 방식은 지원하지 않는다. OpenAI 약관이 사용량 제한 우회를 금지하고 있고 계정 정지 위험이 있다.

## 3. 두 AI 간 컨텍스트 공유와 작업 위임

### 지침 파일 한 벌

```
<저장소>/
  AGENTS.md              공통 지침 (스택, 명령, 금지 영역, 커밋 규칙, 메일 형식)
  CLAUDE.md              (선택) 한 줄: @AGENTS.md  ← 예전 버전 Claude Code 대비
  docs/project/
    SPEC.md              작업 명세
    DECISIONS.md         결정 기록 (날짜, 결정, 이유, 근거 이슈/메일)
    handoff/<이슈>.md    작업별 인수인계 (누가, 무엇을, 어디까지, 남은 것)
```

- Claude Code는 CLAUDE.md가 없으면 AGENTS.md를 프로젝트 지침으로 읽는다. 다만 일부 세션에서는 못 읽으니 CLAUDE.md에 `@AGENTS.md` 한 줄로 가져오는 방식을 예비로 둔다.
- 지금 각 role 파일의 "프로젝트 컨텍스트" 칸과 "메일 본문 형식" 규칙은 AGENTS.md로 옮기고, role 파일에는 역할(main/code/review)만 남긴다. 같은 내용을 두 곳에서 관리하지 않게 된다.

### 작업 단위와 기록

- **기준 기록은 GitHub 이슈다.** 작업 하나 = 이슈 하나 = 브랜치 하나 = worktree 하나.
- 실행기의 작업(Job) 기록에 `issue`, `branch`, `worktree`, `provider`, `role(implement|review)`, `session_id/thread_id`, `files`(건드릴 범위)를 남긴다.
- agt 팀과는 기존 메일(`inbox.md`, `relay.log`)로 연결한다. Control Center가 팀에 일을 넘길 때는 `agt send`를 등록된 작업으로 호출한다.
- 인수인계: 작업이 끝나면 실행기가 `handoff/<이슈>.md`를 갱신하게 하고, 다음 작업자(다른 Provider일 수 있음)는 이 파일과 이슈, `git diff`를 받는다. 세션 기억이 아니라 파일로 넘기므로 Provider가 바뀌어도 맥락이 이어진다.

### 교차 검증 흐름

```mermaid
flowchart LR
  I[이슈] --> A[구현: Provider A, worktree, 쓰기 권한]
  A --> D[diff + handoff]
  D --> R[검토: Provider B, 같은 worktree, 읽기 전용]
  R -->|승인| H[사람 승인: 머지]
  R -->|수정 요청| A
```

- 구현자와 검토자는 작업마다 정한다. 기본값은 "구현 Claude, 검토 Codex"가 아니라 설정에서 프로젝트별로 고르고, 작업마다 바꿀 수 있다.
- 검토 결과는 `{verdict: approve|changes, comments:[{file, line, text}]}` JSON으로 받는다. Claude 검토는 `--json-schema`로 강제하고, Codex 검토는 JSON Lines + 서버 검증으로 받는다.
- 수정 왕복은 최대 2회. 그 뒤엔 사람에게 넘긴다.

### 중복과 충돌 방지

- 작업 생성 시 `files`(글롭)를 적게 하고, 실행 중인 작업과 겹치면 대기열에 세운다.
- 같은 worktree에서 쓰기 작업은 한 번에 하나만 돈다(worktree 잠금).
- agt 팀이 쓰는 작업 폴더(예: `~/projects/Hack_app`)에서는 실행기가 쓰기 작업을 하지 않는다. 실행기는 항상 자기 worktree(`~/projects/.cc-worktrees/<프로젝트>/<이슈>-<provider>`)를 쓴다.
- 같은 이슈를 두 Provider가 동시에 구현하는 "경쟁 구현"은 v1에서 하지 않는다. 비용 대비 이득이 작다.

## 4. Provider와 모듈 구조

### 폴더 구조 (기존 `dashboard/` 안에서 늘린다)

```
dashboard/
  server.py              라우팅과 공통 미들웨어만 남기고 점점 얇게
  core/
    registry.py          프로젝트 등록(projects.json)과 모듈 로딩
    jobs.py              대기열, 실행 기록, 잠금
    actions.py           등록된 실행 방식(Action)과 파라미터 검증
    approvals.py         승인 요청과 결정 기록
    redact.py            로그·보고서의 비밀값 가리기
    limits.py            지금의 Limits 클래스를 옮김
  providers/
    base.py              Provider 인터페이스와 정규화 이벤트
    claude_cli.py
    codex_cli.py
  modules/
    agent_team.py        지금 server.py의 snapshot/parse 코드를 옮김
    repo.py              모든 git 저장소 공통 (브랜치, worktree, 이슈, 커밋)
    hack_app.py          (나중에)
    web_studio.py        (나중에)
    youtube_studio.py    (나중에)
  reports/
    engine.py            REPORT_DESIGN의 데이터셋·검증·스트리밍 (공통)
  static/ vendor/        그대로
  app.js                 App Shell, 라우팅, 사이드바
  views/
    agent-team.js        지금 app.js의 팀 화면 부분을 옮김
    overview.js usage.js settings.js
    hack-app.js ...      (나중에, 필요한 화면만)
  report.js render.js    그대로
```

### 모듈 인터페이스 (서버)

```python
class Module:
    id: str                       # "agent-team"
    title: str                    # "Agent Team"
    def discover(self, cfg) -> list[Project]           # 이 모듈이 다루는 프로젝트
    def state(self, project) -> dict                   # 화면에 줄 상태 (가볍게)
    def attention(self, project) -> list[Attention]    # Overview의 "확인 필요"
    def datasets(self, project) -> dict                # 보고서용 데이터셋 (REPORT_DESIGN 2장)
    def sources(self, project) -> SourceIndex          # 근거로 쓸 수 있는 원본 (메일, 이슈, 커밋, 파일)
    actions: list[ActionSpec]                          # 이 모듈이 허용하는 실행
```

- 모듈은 해당 프로젝트의 파일을 읽고 등록된 Action만 실행한다. 프로젝트 자체의 의존성(npm, Unity, ffmpeg 등)을 Control Center가 import하지 않는다.
- 모듈 하나의 예외나 지연이 전체를 멈추지 않게, 모듈 호출마다 시간 제한과 예외 격리를 둔다. 실패한 모듈은 그 카드만 "읽기 실패"로 보인다.
- 화면 모듈은 해당 경로에 처음 들어갈 때만 스크립트를 불러온다(필요한 모듈만 로드).

### Provider 인터페이스

```python
class Provider:
    id: str                         # "claude", "codex"
    def available(self) -> Availability        # 로그인 여부, 한도 상태(공식 신호 우선)
    def run(self, task: TaskSpec) -> Iterator[Event]
    def resume(self, ref, prompt) -> Iterator[Event]

TaskSpec = {
  "cwd": "<worktree 경로>",
  "prompt": "...", "instructions_file": "AGENTS.md 외 추가 지침",
  "mode": "read_only" | "write",          # Provider별 권한 플래그로 바뀐다
  "output": "text" | "json_schema",
  "schema": {...}, "timeout_s": 1800, "max_input_chars": 60000
}
Event = status | message | tool | file_change | result | usage | limit | error
```

권한 매핑(기본값, 설정에서 좁힐 수만 있다):

| mode | Claude | Codex |
|---|---|---|
| read_only | `--permission-mode dontAsk` + `--allowedTools "Read,Grep,Glob"` | `-s read-only` |
| write | `--permission-mode acceptEdits` + 허용 명령 목록 | `-s workspace-write` (WSL에서 동작 확인 후) |

`--dangerously-skip-permissions`, `--dangerously-bypass-approvals-and-sandbox`, `danger-full-access`는 실행기에서 쓰지 않는다.

### Provider 선택

우선순위: 사용자 지정 > 작업 종류별 기본값(설정) > 가용성(로그인, 한도 신호) > 최근 사용량이 적은 쪽.
한도에 걸리면 자동으로 다른 Provider로 넘기지 않고 "Codex로 바꿔 실행할까요?"를 승인 요청으로 띄운다. 같은 작업을 다른 모델이 하면 결과가 달라지기 때문이다. 설정에서 "자동 전환 허용"을 켤 수는 있게 한다.

## 5. 예상되는 문제

### 보안

- **현재 agt 워커 권한이 넓다.** start.sh는 Claude 워커를 `--dangerously-skip-permissions`, Codex 워커를 `--dangerously-bypass-approvals-and-sandbox`로 띄운다. Codex main도 `danger-full-access`다. 로컬에서 사람이 지켜보는 팀이라 감수해온 설정이지만, Control Center가 이 팀에 명령을 넣게 되면 대시보드가 사실상 무제한 셸 창구가 된다. 원격 접속 전에 워커 권한을 좁히는 작업을 따로 해야 한다.
- 임의 셸 금지: 화면이나 AI 출력에서 명령 문자열을 받지 않는다. 실행은 `ActionSpec`(id, 실행 파일, 인자 템플릿, 파라미터별 타입·정규식·열거값, cwd 제한, 필요한 승인 등급)으로만 한다.
- 승인 등급: 읽기(자동) / 작업 폴더 쓰기(작업 시작 시 1회 승인) / 머지·push·배포·외부 게시·업로드·삭제(매번 승인, diff나 미리보기와 함께).
- 비밀값: 실행 환경에서 토큰 변수 제거, 로그·보고서·이벤트 저장 전에 `redact.py`(키 형식 패턴, 홈 경로의 자격 증명 파일 경로, 실제 환경변수 값 일치)로 가린다.
- 메일·이슈·커밋 메시지 안의 프롬프트 인젝션: REPORT_DESIGN 6장 규칙을 모든 Provider 입력에 적용한다. 다른 AI의 출력도 신뢰하지 않는 입력으로 다룬다(검토자에게 넘기는 diff 포함).
- `claude -p`가 저장소의 훅과 MCP 설정을 묻지 않고 실행하므로, Control Center는 등록된 저장소에서만 Provider를 돌리고, 등록할 때 `.claude/settings.json`과 `.mcp.json` 내용을 보여주고 승인받는다.
- 서버는 127.0.0.1 바인드와 POST 토큰을 유지한다. 원격 접속은 Tailscale 안에서만, 인증을 붙인 다음에 연다.

### 충돌

- 같은 파일 동시 수정: 4장의 `files` 겹침 검사와 worktree 잠금으로 막는다.
- `/mnt/c` 위 저장소의 git 잠금·CRLF 문제: Control Center용 worktree는 WSL 홈(`~/projects/.cc-worktrees`)에 둔다.
- agt 팀과 실행기가 같은 저장소를 쓰는 경우: 팀은 기존 폴더, 실행기는 별도 worktree. 머지는 사람 승인으로만.
- 두 Provider의 지침 차이: AGENTS.md 한 벌로 맞추고, Provider별 차이는 실행기가 붙이는 짧은 추가 지침 파일로만 둔다.

### 성능

- 지금도 3초마다 모든 팀의 `tmux capture-pane`을 부른다. 프로젝트가 늘면 Overview는 가벼운 집계만, 터미널 화면은 열린 프로젝트에서만 읽게 바꾼다.
- `gh` 호출은 느리다(검증기 샘플에서도 지적됨). 이슈 목록은 60초 캐시, 화면에서 새로고침 버튼으로만 강제 갱신.
- Provider 실행은 무겁다. 동시 실행 상한(기본: Claude 1, Codex 2)을 둔다. WSL CPU·메모리 사용도 Usage에 같이 보인다.
- 파이썬 `ThreadingHTTPServer`는 1인 사용에는 충분하다. SSE 연결이 늘면 실행 중 작업만 SSE, 나머지는 폴링으로 둔다.

### 사용량 표시의 한계

- 공식으로 받을 수 있는 것: CLI가 실행 결과로 보고하는 토큰·세션 정보, Claude의 한도 재시도 이벤트(`rate_limit`, `resets_at`), Codex의 실패 이벤트.
- 지금 상단 한도 막대는 두 CLI의 로그인 토큰으로 내부 엔드포인트를 조회한 값이다(`api.anthropic.com/api/oauth/usage`, `chatgpt.com/backend-api/codex/usage`). 공개 API가 아니라서 바뀌거나 막힐 수 있다. 화면에 "비공식 조회"라고 표시하고, 실패하면 숫자를 지어내지 않고 "확인 불가"로 둔다.
- 비용: Claude의 `total_cost_usd`는 추정치다. 구독 실행은 별도로 청구되지 않으므로 "API 환산 추정"으로만, 실제 청구 금액과 같은 칸에 두지 않는다.

## 6. 최소 변경으로 넓히는 방법

1. **옮기기만 하는 리팩터링부터.** `server.py`의 팀 관련 함수를 `modules/agent_team.py`로, `Limits`를 `core/limits.py`로 옮긴다. 동작과 API는 바꾸지 않고 기존 테스트 4개가 그대로 통과해야 한다.
2. **App Shell은 화면을 감싸기만 한다.** 지금 홈 화면 → Overview, 상세 화면 → `#/p/<프로젝트>`의 Agent Team 뷰. 기존 `app.js` 렌더 코드는 `views/agent-team.js`로 옮기기만 한다.
3. **프로젝트 등록은 `--scan` 결과에 설정 파일을 덮어쓰는 방식.** `~/.config/control-center/projects.json`에 등록한 프로젝트(모듈 종류, 경로, 기본 Provider)가 우선하고, 등록 안 된 agt 팀은 지금처럼 자동으로 Agent Team 모듈로 잡는다.
4. **Provider 실행기의 첫 사용처는 보고서다.** REPORT_DESIGN 4단계(codex 연결)를 Provider 계층 위에서 만든다. 읽기 전용 작업이라 위험이 낮고, Claude와 Codex 둘 다로 같은 보고서를 만들어 비교해볼 수 있다.
5. **쓰기 작업은 그다음.** worktree, 잠금, 승인이 다 갖춰진 뒤에만 연다.

## 7. 단계별 로드맵

구현 순서는 [CC_REQUIREMENTS §19~21](CC_REQUIREMENTS.md), Provider 범위는 [CC_PROVIDERS](CC_PROVIDERS.md)를 따른다. 아래 Phase 순서와 프로젝트 등록 범위가 기존 §6의 확장 순서에 우선한다. Phase 1의 승인 대상과 검증 기준은 [Phase 1 계획](PHASE1_PLAN.md)에 둔다.

| 기존 기반 | 재사용 범위와 검수 기준 |
| --- | --- |
| R1 | 보고서 샘플 6종, 10종 블록 렌더러와 스트리밍. 사용자가 확인한 샘플과 기존 회귀를 보존한다. |
| C1 | 팀 API·한도·뷰 모듈 분리. 기존 테스트와 API 호환을 유지한다. |
| C2 | App Shell·Overview 확인 필요·읽기 전용 설정. 기존 Agent Team 상세 경로를 보존한다. |
| R2 | 실제 팀 데이터셋·블록 검증기·근거 이동. 실제 팀 보고서 진입을 유지한다. |

| 단계 | 개발 범위 | 다음 단계로 넘어가는 기준 |
| --- | --- | --- |
| **Phase 1 · 홈과 프로젝트 관리** | 홈은 헤더/설명하기, Claude/Codex 사용량, 확인 필요, 즐겨찾기, 최근 사용 순이다. 홈·프로젝트·사용량·보관함·설정의 전역 메뉴를 둔다. #14 결정에 따라 기존 폴더 선택, 제한된 새 빈 폴더 생성, 자동 발견 추천, 탐색 경로 설정을 한 창에 둔다. 발견과 등록·에이전트 연결을 분리한다. C4 중 기존 조회 기반 사용량과 출처를 먼저 표시하고 Gemini CLI/Antigravity는 미확인으로 둔다. | 목업 승인 후 구현. 홈과 기존 팀 화면 검수, 즐겨찾기·최근·보관·경로의 재시작 유지, 중복 등록 방지, 설정한 생성 루트와 확인 동선 검증. |
| **Phase 2 · 주문형 브리핑과 프로젝트 지식** | 설명하기 버튼을 실제 브리핑에 연결하고 R1/R2 렌더러·데이터셋·검증기를 재사용한다. C3 읽기 전용 Provider·실행 기록과 C4의 작업별 토큰 출처를 붙인다. 저장된 지식, 근거·기준점, 증분 갱신과 전체 재분석, 문서 목차·검색을 지원한다. R3 자연어 질문은 브리핑을 검수한 뒤 검토한다. Gemini/Antigravity는 가용성, 구독과 과금 조건을 확인한 뒤 별도 연결을 판단한다. | Phase 1 사용자 확인 뒤 착수. 같은 근거에서 읽기 전용 브리핑을 생성하고, 최신/이전 자료와 변경 기준점·출처를 확인할 수 있다. |
| **Phase 3 · 프로젝트 상세와 AI 협업** | 기존 팀 상세에 프로젝트 특성별 Git·이슈·상태별 기능 개수를 연결한다. #4 메시지 입력과 작업 요청을 S1의 워커 권한 범위와 함께 검토한다. C5는 worktree, 잠금, 승인과 교차 검토를 선행한다. M1 Hack App 연결을 먼저 검토하고 M2 Web·M3 YouTube는 해당 저장소와 운영 범위가 확정된 뒤 적용한다. | 프로젝트 상세와 역할 검수 후, 승인된 작업 한 건에서 구현 → 다른 Provider의 읽기 전용 검토 → 사람 승인까지 확인한다. |
| **Phase 4 · 통합 알림** | 보류. 앱 내부·PC·외부 알림 채널, 인증된 원격 접속·답장·승인(S1의 원격 범위)을 후속으로 검토한다. | 별도 승인 뒤 중복 방지, 방해 금지, 인증과 권한 경계를 검증한다. |

Phase 1의 폴더 생성은 사용자가 확인한 위치에 빈 디렉터리 하나와 등록 정보를 만드는 범위다. 에이전트 실행·작업 파일 쓰기·원격 승인과는 별도 권한이다. 프로젝트 진행 정보는 상세 화면 또는 브리핑에서 상태별 개수로 표시한다.

## 8. REPORT_DESIGN.md와의 통합

- 블록 스키마(3장), diagram(4장), 레이아웃(7장), 스트리밍 이벤트(8장): **바꾸지 않는다.** 이미 프로젝트 종류와 무관하다.
- 데이터셋(2장): Agent Team 전용 목록이었다. `Module.datasets()`가 모듈별로 데이터셋을 내도록 바꾸고, 2장의 목록은 Agent Team 모듈의 데이터셋으로 남긴다. 저장소 공통 데이터셋(커밋 추이, 이슈 상태, worktree별 진행)은 `repo` 모듈이 낸다.
- 근거(5장): 지금은 메일 번호(`MSG-0012`)만 근거로 받는다. 근거를 `{kind, id}`로 넓힌다: `mail:MSG-0012`, `issue:#31`, `commit:14faabf`, `job:J-0007`, `file:docs/project/DECISIONS.md#L12`. 인용 대조는 종류별로 원문을 가져와 같은 방식으로 한다. 렌더러의 근거 칩은 종류별 아이콘만 다르게 그리면 된다. 기존 `MSG-` 형식은 `mail:`의 줄임으로 계속 받는다.
- 입력 제한과 인젝션 방어(6장): Provider 공통 규칙으로 올린다. "메일"을 "원문 소스"로 바꿔 읽으면 된다. 조회 도구는 `tools/source.py show <kind>:<id>` 하나로 합치고, 종류별로 허용된 id 형식만 받는다.
- 4단계(codex 연결): Provider 계층으로 대체한다. 보고서 작성 Provider를 Claude, Codex 중에서 고를 수 있게 된다. Claude는 `--json-schema`로 블록 배열 스키마를 강제할 수 있어 JSON 깨짐이 줄고, Codex는 JSON Lines로 스트리밍이 자연스럽다. 둘 다 같은 서버 검증을 거친다.
- 5단계(`/api/ask`): `/api/p/<프로젝트>/ask`로 일반화한다.

## 9. 결정이 필요한 것

1. 프로젝트별 기본 Provider 배정 (예: Agent Team 보고서는 Codex, Hack App 구현은 Claude, 검토는 반대쪽)
2. 쓰기 작업 승인 등급을 이 문서의 3단계로 할지
3. 한도에 걸렸을 때 자동 전환을 허용할지, 매번 묻게 할지 (기본: 묻기)
4. agt 워커 권한 좁히기(S1)를 C5 앞으로 당길지. Control Center가 팀에 명령을 넣는 기능을 C5에서 쓰려면 앞당기는 편이 안전하다
5. Control Center worktree 위치를 `~/projects/.cc-worktrees`로 할지
6. YouTube Studio의 실제 작업 범위 (영상 생성·편집 도구를 무엇을 쓸지에 따라 Action이 달라진다)

## 참고한 공식 문서

- Claude Code 비대화형 실행: https://code.claude.com/docs/en/headless
- Claude Code AGENTS.md 읽기: https://code.claude.com/docs/en/memory
- Codex 비대화형 실행: https://developers.openai.com/codex/noninteractive
- Codex CLI 명령: https://developers.openai.com/codex/cli/reference
