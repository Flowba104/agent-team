# 대시보드 개편 진행 상황

요구사항: `design-ref/README.md`, 디자인: `design-ref/ui-reference/`. 팀 하나만 지원한다.

| 단계 | 상태 |
| --- | --- |
| 1. 디자인, 메일 스레드 탭, 상단 상태, 오른쪽 패널 | 완료 |
| 1-2. 디자인 에셋(`static/`), 이름으로 정해지는 프로젝트 색 | 완료 |
| 2. 메일 본문 Markdown, 표, 코드, 수식 (`render.js`) | 완료 |
| 3. mermaid, chart, `ROLE_RULES.md` 초안 | 할 일 |

## 데이터 매핑

| 화면 | 출처 (`/api/state`) |
| --- | --- |
| 한도 | `usage.limits[cli].windows`, 조회 시각 `usage.limits_at`. 팀이 쓰는 CLI만 표시하고 값이 없으면 "확인 불가" |
| 답장 대기 건수 | `thread_counts.open` (스레드 단위, `status.py`와 같은 판정) |
| 직접 확인 건수 | `needs_attn` 줄 수 |
| 스레드의 "직접 확인" | 추가 필드 `attn` (NEEDS_ATTN의 `MSG-id: 이유`) |
| 전송 상태 | 추가 필드 `delivery` (`relay.log` 전체에서 읽음: sent / failed / held / unknown). 기록이 없으면 "알림 기록 없음" |
| 대기 시간 | `now - ts` (추가 필드 `ts`는 메일 `Time`을 서버 시간대로 바꾼 값) |
| 에이전트 카드 | `agents[].state/label/pending/delegated/tokens/last_output` |
| 협업 그래프 | `threads`의 발신자와 수신자. 답장을 기다리는 쌍만 실선 |
| 활동 기록 | `relay` (마지막 60줄) |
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

- `python3 dashboard/test_server.py`: 파서와 정적 파일 경로
- 가짜 `.agent-mail`과 분리된 tmux 소켓을 `/tmp`에 만들고, 실제 `send.py`/`reply.py`/`watch.py`로 메일을 만든 뒤 curl로 `/api/state`와 페이지 확인: 통과
- 이 환경에서는 브라우저와 node 실행이 승인되지 않아 **JS 실행과 화면은 확인하지 못했다**
