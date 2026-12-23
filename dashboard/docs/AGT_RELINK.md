# agt 연결 바꾸기 (준비만 함, 실행하지 않음)

2026-12-24에 조사했다. **아래 명령은 아직 실행하지 않았다.** 임시 홈 폴더에서 바꾸기와 되돌리기를 시험했고, 임시 프로젝트에서 `send`, `reply`, `status`가 되는 것까지 확인했다.

## 지금 상태

| 링크 | 가리키는 곳 | 쓰는 명령 |
| --- | --- | --- |
| `~/.local/bin/agt`, `~/.local/bin/agent-team` | `~/projects/agent-team-template` (원본 저장소의 `main`) | 모든 `agt` 명령 |
| `~/repo/agent-team-template` | `/mnt/c/project/agent-team` (내 포크) | `init`, `switch`, `upgrade`가 복사해 올 원본 |

그래서 포크에서 고친 `status.py`와 `usage.py`가 `agt status`, `agt usage`에 나오지 않는다.

## 추천: `~/projects/agent-team-dev`

| | `~/projects/agent-team-dev` | `/mnt/c/project/agent-team` |
| --- | --- | --- |
| `status.py`의 취소·대체 표시 | 있음 | 없음 |
| `usage.py`의 Codex 합계와 빈 한도 수정 | 있음 | 없음 |
| 나머지 스크립트와 팀 템플릿 | 같음 | 같음 |
| 폴더 위치 | WSL 안 | Windows 디스크 (파일 접근이 느림) |

약점은 하나다. 개발 중인 폴더라 `scripts/agent-team/`을 잘못 고치면 모든 팀의 `agt`가 바로 영향을 받는다. 이 폴더는 요청받았을 때만 고친다는 규칙이 `AGENTS.md`에 있다.

**링크 세 개를 함께 바꾼다.** 포크의 `agt upgrade`는 `~/repo/agent-team-template`이 가리키는 곳으로 `agt` 링크를 다시 건다. 그 링크를 그대로 두면 다음 `upgrade` 때 `agt`가 `/mnt/c/project/agent-team`으로 바뀐다.

## 바꾸기

한 번에 붙여 넣는다. 팀을 멈출 필요는 없다.

```bash
(
set -eu
NEW="$HOME/projects/agent-team-dev"
BAK="$HOME/.config/control-center/agt-relink-backup"
test -x "$NEW/scripts/agent-team/agent-team"
test -d "$NEW/agent-mail-template"
test -L "$HOME/.local/bin/agt"
test -L "$HOME/.local/bin/agent-team"
test -L "$HOME/repo/agent-team-template"
mkdir "$BAK"   # 이미 있으면 여기서 멈춘다. 처음 백업을 덮어쓰지 않는다
cp -P "$HOME/.local/bin/agt" "$HOME/.local/bin/agent-team" "$HOME/repo/agent-team-template" "$BAK/"
swap() { ln -s "$1" "$2.new"; mv -T "$2.new" "$2"; }
swap "$NEW/scripts/agent-team/agent-team" "$HOME/.local/bin/agt"
swap "$NEW/scripts/agent-team/agent-team" "$HOME/.local/bin/agent-team"
swap "$NEW" "$HOME/repo/agent-team-template"
echo "바꿨습니다. 백업: $BAK"
)
```

## 확인

```bash
readlink -f ~/.local/bin/agt ~/.local/bin/agent-team ~/repo/agent-team-template
cd ~/projects/agent-team-dev && agt status | tail -5
```

세 줄 모두 `agent-team-dev` 아래를 가리켜야 한다. 취소하거나 대체한 지시가 있으면 `[취소됨]`, `[대체됨]`으로 나온다.

## 되돌리기

```bash
(
set -eu
BAK="$HOME/.config/control-center/agt-relink-backup"
test -L "$BAK/agt"
test -L "$BAK/agent-team"
test -L "$BAK/agent-team-template"
back() { cp -P "$BAK/$1" "$2.new"; mv -T "$2.new" "$2"; }
back agt "$HOME/.local/bin/agt"
back agent-team "$HOME/.local/bin/agent-team"
back agent-team-template "$HOME/repo/agent-team-template"
mv "$BAK" "$BAK.used-$(date +%Y%m%d-%H%M%S)"
echo "되돌렸습니다."
)
```

되돌리기는 링크만 되돌린다. 그 사이 `agt upgrade`를 실행했다면 그 프로젝트의 `scripts/agent-team/`과 `~/.tmux.conf`에 생긴 변화는 남는다.

## 다른 팀에 미치는 영향

`agt`는 이 PC의 모든 팀이 함께 쓴다. 바꾸는 순간 모든 팀에 적용된다.

| 명령 | 달라지는 점 |
| --- | --- |
| `send`, `reply` | 없음. 파일이 같아 메일 형식과 번호도 그대로다 |
| `status` | 취소·대체·담당 변경된 지시를 OPEN으로 세지 않는다 |
| `usage` | Codex 합계에서 캐시를 두 번 더하지 않는다. 사용률이 없는 한도를 0%로 채우지 않는다. 429를 받으면 10분 쉰다 |
| `start` | 다음에 켤 때부터 Codex 세션의 마우스가 켜진다 |
| `stop`, `reset`, `dashboard`, `view` | 없음 |
| `init`, `switch` | 스크립트와 템플릿 내용이 지금과 같다 |
| `upgrade` | 아래 참고 |

- 돌고 있는 팀: 메일 알림(`watch.py`)은 각 프로젝트의 `scripts/agent-team/`에 있는 사본으로 돈다. 링크를 바꿔도 멈추거나 바뀌지 않는다.
- 팀의 tmux 대시보드에 있는 사용량 창도 각 프로젝트의 사본을 쓴다. 그 프로젝트에서 `agt upgrade`를 해야 새 계산이 나온다.
- `agt upgrade`를 실행하면 `agent-team-dev`에서 `git pull --ff-only`를 하고, `~/.tmux.conf`의 `# agent-team:` 블록을 맞추고, 그 프로젝트에 발표 스킬 파일을 복사한다. 지금 연결된 원본에는 뒤의 두 동작이 없다. 필요한 프로젝트에서만 실행한다.
- Windows의 `.local/bin/agt`는 링크가 아니라 따로 있는 복사본이다. 이 작업으로 바뀌지 않는다.
