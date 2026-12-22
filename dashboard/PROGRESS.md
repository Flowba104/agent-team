# 대시보드 개편 진행 상황

요구사항: `design-ref/README.md`, `design-ref/UIUX_REQUIREMENTS.md`, 디자인: `design-ref/ui-reference/`.

| 단계 | 상태 |
| --- | --- |
| 1. 디자인, 메일 스레드 탭, 상단 상태, 오른쪽 패널 | 완료 |
| 1-2. 디자인 에셋(`static/`), 이름으로 정해지는 프로젝트 색 | 완료 |
| 2. 메일 본문 Markdown, 표, 코드, 수식 (`render.js`) | 완료 |
| 3. mermaid, chart (`render.js`), `ROLE_RULES.md` | 완료 |
| 4. 여러 팀 홈 화면 (`--repo` 여러 번, `/api/projects`, `/api/state?team=`) | 완료 |
| 5. 폰트, 토큰 색, MSG 번호 정리, 모바일 폭, 요구사항 섹션 1~7 (#6) | 완료 |
| 6. 메일 본문 형식 규칙을 `agent-mail-template/roles/`에 반영 (#2) | 완료. 이미 깔린 9곳도 `switch.sh`로 교체 (이전 구성은 각 메일함의 `prev-team/`) |
| 7. 새 프로젝트 자동으로 찾기 (`--scan`, `run.sh`) (#7) | 완료 |
| 8. 대화 흐름 보고서 1단계: 블록 렌더러 10종, diagram 배치, 샘플 스트리밍 (`report.js`, `/api/report/stream?sample=`) (#9) | 완료. 2·3단계는 #15에서 완료. 4·5단계 남음 |

## 데이터 매핑

| 화면 | 출처 (`/api/state`) |
| --- | --- |
| 홈 카드 | `/api/projects`의 `agents`, `busy`, `limited`, `open`, `needs_attn`. 읽지 못한 팀은 `error` |
| 한도 | `usage.limits[cli].windows`, 조회 시각 `usage.limits_at`. 팀이 쓰는 CLI만 표시하고 값이 없으면 "확인 불가" |
| 답장 대기 건수 | `thread_counts.open` (스레드 단위, `status.py`와 같은 판정) |
| 직접 확인 건수 | `needs_attn` 줄 수 |
| 스레드의 "직접 확인" | 추가 필드 `attn` (NEEDS_ATTN의 `MSG-id: 이유`). 목록에서는 `reasonText()`가 사람 말로 바꾸고 원문은 패널에 보인다 |
| 에이전트 카드의 "직접 확인 필요" | 그 에이전트 앞 메일에 `attn`이나 전송 실패가 있을 때 (이미 답한 요청은 제외) |
| 전송 상태 | 추가 필드 `delivery` (`relay.log` 전체에서 읽음: sent / failed / held / unknown). 기록이 없으면 "알림 기록 없음" |
| 대기 시간 | `now - ts` (추가 필드 `ts`는 메일 `Time`을 서버 시간대로 바꾼 값) |
| 에이전트 카드 | `agents[].state/label/pending/delegated`. 토큰과 마지막 출력은 패널 머리 |
| 협업 그래프 | `threads`의 발신자와 수신자. 답장을 기다리는 쌍만 실선 |
| 활동 기록 | `threads`의 메일과 `delivery`의 실패, 최근 60개. 개발자 로그는 `relay` (마지막 60줄) |
| 패널 | 터미널 `agents[].tail`, 메일 `threads`, 로그 `relay`, 컨텍스트 `context` |

- 기존 응답 필드는 그대로 두고 메시지마다 `ts`, `attn`, `delivery`만 추가했다.
- `threads`는 60개까지만 보내는데, 직접 확인이 필요한 것은 60개를 넘어도 남긴다.
- NEEDS_ATTN은 팀을 다시 시작하거나 reset할 때만 비워진다. 그래서 완료된 스레드에도 표시가 남을 수 있다.
- `tmux capture-pane`을 `-e` 없이 부르므로 ANSI 색 코드는 오지 않는다.

## 파일

- `server.py`: API와 정적 파일(목록에 있는 페이지, `vendor/`), CSP 헤더
- `index.html`, `style.css`, `app.js`: 화면. 바뀐 영역만 다시 그린다
- 나중에 입력창을 넣을 자리: `index.html`의 `#panel-foot`

## 검증

- `python3 dashboard/test_server.py`: 파서, 정적 파일 경로, 팀 간 분리
- 가짜 `.agent-mail`과 분리된 tmux 소켓을 `/tmp`에 만들고, 실제 `send.py`/`reply.py`/`watch.py`로 메일을 만든 뒤 curl로 `/api/state`와 페이지 확인: 통과
  (3단계에서는 `server.py`가 바뀌지 않았고 tmux 실행이 승인되지 않아, 손으로 쓴 가짜 메일함으로 세션이 없는 상태만 다시 확인했다)
- 3단계: `/api/state`에 mermaid, chart 블록 원문이 그대로 담기고 페이지, `vendor/`, `static/` 파일이 모두 200, `/vendor/../server.py`는 404
- `node dashboard/test_render.js`: Markdown, 미리보기, chart 검증
- 4단계: 팀 두 개를 띄우고 Chromium으로 홈, 팀 전환(늦게 온 응답 포함), 미리보기, 패널 폭 조절, 모바일 폭 확인
- `node dashboard/test_app.js`: 직접 확인 대상 판정, 이유 문구, 모르는 한도, 목록의 내부 식별자 노출
- 5: 가짜 팀으로 1440, 1024, 390px 화면을 찍어 확인 (`dashboard/screenshots/`, 커밋하지 않음). 카드 토글, 경고에서 메시지로 이동, 새 답장이 온 뒤의 스크롤과 탭과 차트 유지, 가로 넘침, 콘솔 오류도 확인
- 6: 9곳의 메일 파일 해시가 전후로 같고, `prev-team/`이 이전 구성과 같고, 새 role이 템플릿과 같은지 확인
- 7: 가짜 홈 폴더와 분리된 tmux 소켓으로 `run.sh`의 교체 실행, 다른 프로그램이 쓰는 포트 거절, Chromium에서 새로고침 없이 카드가 늘고 주는 것 확인
- 8: `node dashboard/test_report.js` (report-invalid.json의 expected 중 렌더러 몫: x1, x2, x3, x8, x9, x10. x4~x7은 3단계 검증기). 가짜 팀으로 세 샘플을 1440, 1024, 390px로 찍어 가로 넘침, 콘솔 오류, 근거 칩에서 패널 열기 확인

## 2026-12-22 Control Center

- C2에서 Overview, 프로젝트 사이드바, Usage 자리, 읽기 전용 Settings를 연결했다. 기존 팀 화면은 `#/p/<팀>`과 기존 `#team=<팀>` 주소에서 열린다. [#13](https://github.com/Flowba104/agent-team/issues/13)
- Overview는 직접 확인, 답장 대기, 사람 확인이 필요한 에이전트, 각 저장소의 열린 `결정 필요` 이슈를 표시한다. GitHub 결과는 저장소별로 60초 캐시하며, 조회가 늦거나 실패해도 로컬 항목을 표시한다.
- 테스트 4개와 `git diff --check`가 통과했다. 임시 팀으로 Chromium 1440·1024·390px에서 메일·에이전트 패널, 새로고침, Settings, 키보드 탐색, 가로 넘침과 콘솔 오류를 확인했다. 검수 이미지는 #13에 첨부했다.
- Settings는 `--repo`와 `--scan`의 현재 팀 목록을 사용한다. 별도 프로젝트 등록 파일 도입 여부는 결정 이슈에 남겼다. [#14 결정 필요](https://github.com/Flowba104/agent-team/issues/14)
- R2에서 `reports/`에 데이터셋 9종과 블록·근거 검증기를 추가했다. `GET /api/analysis?team=`으로 실제 메일함과 조회 가능한 Git·GitHub 기록에서 계산한 결과를 제공한다. 기록 조회는 커밋 100건과 이슈 1,000건까지다. 시각을 UTC로 맞추고 저장소 조회 실패를 보고서에 표시한다. [#15](https://github.com/Flowba104/agent-team/issues/15)
- 팀 화면의 **대화 흐름 보고서 → 실제 팀 보고서**에서 표·차트·타임라인·위임 관계를 볼 수 있다. 실제 보고서는 계산 블록만 표시한다. 근거 칩은 같은 팀의 원본 메일을 연다. 기존 샘플 모드도 유지했다.
- 기존 테스트 4개, `python3 dashboard/test_report_engine.py`, `git diff --check`가 통과했다. 실제 팀 메일함과 임시 팀으로 계산값, 열린·닫힌 이슈, 오래된 근거, 샘플과 실데이터 전환, 이전 팀의 늦은 응답 폐기를 확인했다.

## 2026-12-22 Control Center Phase 1

- #16 홈은 헤더 → Claude Code·Codex 사용량 → 확인 필요 → 즐겨찾기 → 최근 사용 순이다. 홈·프로젝트·사용량·보관함·설정과 검색·추가를 연결했다. 설명하기는 Phase 2 준비 상태로 표시한다. 기존 팀 URL과 오른쪽 메일 패널의 원본 이동을 유지했다.
- #17 폴더 목록과 직접 입력은 같은 확인된 탐색 경로를 사용한다. 자동 발견 프로젝트는 추가 창의 후보이고 명시적으로 등록한다. 등록, 별표, 최근 사용, 보관, 탐색 경로는 `~/.config/control-center/projects.json`에 유지한다. 새 프로젝트는 최종 경로 확인 후 `~/projects`에 빈 폴더 하나를 만들고 등록한다.
- #18 Claude/Codex의 계정 한도와 로컬 로그 토큰을 출처 및 상태와 함께 따로 표시한다. 기존 캐시와 429 대기를 사용한다. Gemini CLI와 Antigravity는 미확인으로 표시한다.
- 홈과 사용량의 한도 막대는 실제 조회값이 있는 창에만 나온다. 80%부터 경고, 100%에서 소진 색이고 기준은 팀 상세와 같다. 토큰 기록이 없는 로그는 "0 토큰"이 아니라 기록 없음으로 표시한다.
- 390px 홈은 사용량 카드의 이름과 상태를 한 줄에 둔다. 가짜 데이터 기준으로 확인 필요 제목이 773px에서 677px로 올라와 첫 행이 첫 화면(844px)에 들어온다. 구역 순서는 그대로다.
- 테스트 5개 명령을 통과했다. 임시 레지스트리와 가짜 한도 응답으로 Chromium 1440·1024·390px에서 다섯 메뉴와 팀 상세의 가로 넘침, 7개 아이콘, 구역 순서, 한도 막대, 확인 필요 중복 제거와 전달 실패, 기존 `#/overview`·`#team=`·`#/p/` 주소, 검색, 화면 이동 뒤 초점, 추가 창 초점 복귀, 콘솔 오류를 확인했다. 폴더 등록·생성, 저장 실패 뒤 재시도, 추천, 보관·복원, 최근 갱신도 임시 폴더에서 확인했다. 실제 계정 한도 값과의 대조, 실제 휴대폰, 스크린리더는 확인하지 않았다.
- 교차 검토: #16은 main-claude, #17과 #18은 code2가 읽기 전용으로 봤다. code1(Codex)의 #16·#17 검토는 한도 소진으로 끝나지 않았다.
- 개발 사본 화면은 `python3 dashboard/server.py --scan ~/projects --port 7782`로 열 수 있다. 기존 7777 실행용 사본 반영은 별도 결정이다.

### Phase 1에서 고치지 않고 기록한 것

| 항목 | 내용 |
| --- | --- |
| "갱신 대기" 재조회 간격 | 60초를 유지했다. 이 상태는 한도를 읽을 팀이 하나도 없을 때만 나와서 자주 조회해도 바뀌지 않는다. 문구를 "조회할 팀 없음"으로 바꿀지는 미정 |
| 홈의 로컬 토큰 | 저장소가 여럿이어도 첫 저장소의 누적값 하나만 저장소 이름 없이 보인다. 전체는 사용량 화면에 있다. 이름을 붙일지, 홈에서 뺄지 미정 |
| 390px 상단 | 연결 상태, 검색, 버튼 줄이 약 150px를 차지한다. 검색이나 비활성 "설명하기"를 접으면 확인 필요가 더 올라온다 |
| 팀 상세의 "← 프로젝트" | `#/overview`를 가리켜 홈으로 간다. 기존 팀 링크라 두었다 |
| 예전 `usage.py`를 가진 `--repo` 팀 | 한도 조회에 그 팀의 사본을 쓰면 사용률이 빠진 창이 0%로 나올 수 있다. `--scan` 팀은 해당 없다 |
| 터미널 사용량 표 | `scripts/agent-team/usage.py`의 표는 Codex 캐시 입력을 합계에 한 번 더 더한다 |

## 남은 일

#14의 등록 방식 결정은 Phase 1의 추가 창에 반영했다. GitHub #4의 메시지 입력(`#panel-foot`), 실제 보고서의 Provider 연결, 보고서 저장, 자연어 질문은 후속 단계다.

`~/repo/agent-team-template`은 이 저장소를 가리키는 심볼릭 링크다. 그래서 `agt init`, `agt switch`, `agt upgrade`는 지금 체크아웃된 브랜치의 파일을 쓴다.
