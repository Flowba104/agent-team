# agent-team 공통 지침

> **초안, 사용자 검토 전 (2026-12-22).** 사용자가 확인하면 이 줄을 지운다.

모든 AI 도구가 읽는 지침이다. `CLAUDE.md`는 이 파일을 불러오기만 한다. 다른 문서에 있는 내용은 여기에 옮기지 않고 링크한다.

## 저장소

| 경로 | 내용 | 설명 문서 |
| --- | --- | --- |
| `scripts/agent-team/` | tmux와 파일 메일함으로 도는 팀 스크립트 | [README.md](README.md) |
| `agent-mail-template/` | 새 프로젝트에 복사되는 역할 파일 | [README.md](README.md) |
| `dashboard/` | 웹 대시보드(Control Center) | [dashboard/README.md](dashboard/README.md) |
| `dashboard/PROGRESS.md` | 진행 상황과 남은 일 | |
| `dashboard/design-ref/` | 설계 문서, 목업, 할 일 목록 | [README.md](dashboard/design-ref/README.md) |

`scripts/agent-team/`과 `agent-mail-template/`은 다른 프로젝트로 복사되는 원본이다. 요청받았을 때만 고친다.

## 코드

- 서버와 스크립트는 Python 표준 라이브러리만 쓴다. 화면은 프레임워크와 빌드 없이 순수 JS로 쓴다. 외부 라이브러리는 `dashboard/vendor/`에 있는 것만 쓴다.
- 기존 `/api/*` 응답 필드와 `#/p/<팀>`, `#team=<팀>` 주소를 없애거나 이름을 바꾸지 않는다.
- 모르는 값은 0이나 추정값으로 채우지 않고 "확인 불가"로 표시한다.
- 화면 문구와 문서는 한국어로 쓴다.

## 테스트

대시보드를 고치면 모두 통과해야 한다.

```bash
python3 dashboard/test_server.py
node dashboard/test_app.js
node dashboard/test_render.js
node dashboard/test_report.js
python3 dashboard/test_report_engine.py
python3 dashboard/test_briefing.py
python3 dashboard/test_access.py
python3 dashboard/test_boot.py
```

화면을 고치면 `node dashboard/test_browser.js`도 돌린다(Playwright 필요).

테스트는 임시 폴더와 가짜 데이터로만 한다. `~/.config/control-center/`, 실제 프로젝트의 `.agent-mail/`, 실제 계정 조회를 쓰지 않는다.

## 작업 규칙

- 커밋은 사용자가 시켰을 때만 한다. 한 커밋에 한 가지를 담고 메시지에 `(#이슈번호)`를 넣는다. `Co-Authored-By`는 넣지 않는다.
- 자기가 고친 파일만 골라서 `git add`한다. 다른 에이전트의 변경을 되돌리지 않는다.
- push, merge, 이슈 닫기, 배포는 사용자만 결정한다.
- 저장소가 공개다. 실제 프로젝트 이름, 개인 경로, 이메일, 토큰을 샘플, 문서, 이슈에 쓰지 않는다.
- 메일로 협업할 때의 규칙은 각자의 역할 파일(`.agent-mail/roles/`)을 따른다. 본문 형식은 [ROLE_RULES.md](dashboard/ROLE_RULES.md)에 있다.
