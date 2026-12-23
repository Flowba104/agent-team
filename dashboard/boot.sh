#!/usr/bin/env bash
# 재부팅 뒤 에이전트 팀, 대시보드(--listen), watchdog을 순서대로 켠다. 이미 떠 있는 것은 그대로 둔다.
#   bash dashboard/boot.sh           한 번 확인하고 끝낸다
#   bash dashboard/boot.sh --keep    확인한 뒤 계속 떠 있는다(작업 스케줄러용). 이 프로세스가 끝나면 WSL이 꺼질 수 있다
# 켤 프로젝트: ~/.config/control-center/boot-projects 에 한 줄에 하나씩. 파일이 없으면 이 저장소만 켠다.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
CONF="$HOME/.config/control-center"
LOG="$CONF/boot.log"
PORT="${DASH_PORT:-7778}"
failed=0

mkdir -p "$CONF"
say() { echo "[$(date '+%F %T')] $*" | tee -a "$LOG"; }

# 동시에 두 번 실행되면 뒤의 것은 앞의 것이 끝나기를 기다렸다가 확인만 한다.
exec 9>"$CONF/boot.lock"
flock -w 300 9 || { say "다른 boot.sh가 5분 넘게 끝나지 않아 그만둡니다"; exit 1; }

# 작업 스케줄러가 연 셸은 .bashrc를 읽지 않아 nvm으로 깐 claude, codex를 못 찾는다.
export PATH="$HOME/.local/bin:$PATH"
if ! command -v node >/dev/null && [[ -s "$HOME/.nvm/nvm.sh" ]]; then
  . "$HOME/.nvm/nvm.sh"
fi

projects=()
if [[ -f "$CONF/boot-projects" ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ -z "$line" || "$line" == \#* ]] || projects+=("${line/#\~/$HOME}")
  done < "$CONF/boot-projects"
else
  projects=("$(dirname "$HERE")")
fi

sessions() { tmux list-sessions -F '#{session_name}' 2>/dev/null; }

start_team() {
  local repo="$1" team
  [[ -d "$repo/.agent-mail" ]] || { say "실패: $repo 에 .agent-mail이 없습니다"; return 1; }
  repo="$(cd "$repo" && pwd -P)"; team="$(basename "$repo")"
  if sessions | grep -qF -- "$team/"; then
    say "$team: 이미 떠 있어 그대로 둡니다"
    kill -0 "$(cat "$repo/.agent-mail/watch.pid" 2>/dev/null)" 2>/dev/null ||
      { say "주의: $team 의 메일 알림(watch.py)이 꺼져 있습니다. agt stop 뒤 agt start가 필요합니다"; return 1; }
    return 0
  fi
  # 사람이 없는 실행이면 agt start가 context.md를 이어받지 않는다. 터미널을 만들어 주고 Y로 답한다.
  # sleep 1: 알림(watch.py)이 nohup으로 자리 잡기 전에 터미널이 닫히면 같이 죽는다.
  if (cd "$repo" && printf 'Y\n' | timeout 180 script -qec "agt start && sleep 1" /dev/null) >>"$LOG" 2>&1 9>&-; then
    say "$team: 켰습니다"
  else
    say "실패: $team 을 켜지 못했습니다. 기록: $LOG"; return 1
  fi
}

start_dashboard() {
  local pid
  pid="$(ss -ltnpH "sport = :$PORT" | grep -oP 'pid=\K\d+' | head -1)"
  if [[ -n "$pid" ]]; then
    if tr '\0' ' ' < "/proc/$pid/cmdline" | grep -q -- 'dashboard/server\.py.*--listen'; then
      say "대시보드: 이미 떠 있어 그대로 둡니다"; return 0
    fi
    say "실패: ${PORT}번 포트를 --listen 없는 대시보드나 다른 프로그램이 쓰고 있습니다 (pid $pid)"; return 1
  fi
  tmux new-session -d -s "dash$PORT" -c "$(dirname "$HERE")" \
    python3 dashboard/server.py --scan "$HOME/projects" --port "$PORT" --listen 9>&- 2>>"$LOG"
  for _ in {1..100}; do
    [[ -n "$(ss -ltnH "sport = :$PORT")" ]] && { say "대시보드: 켰습니다 (127.0.0.1:$PORT)"; return 0; }
    sleep 0.1
  done
  say "실패: 대시보드가 뜨지 않았습니다. 직접 실행해 오류를 보세요: python3 dashboard/server.py --port $PORT --listen"; return 1
}

start_watchdog() {
  local repo="$1" name
  [[ -d "$repo/.agent-mail" ]] || return 0   # 팀을 켤 때 이미 알렸다
  repo="$(cd "$repo" && pwd -P)"; name="watchdog-$(basename "$repo" | tr .: __)"
  # 손으로 띄운 watchdog이 있으면 새 것은 자기 잠금을 보고 바로 끝난다.
  if tmux has-session -t "=$name" 2>/dev/null; then say "$name: 이미 떠 있어 그대로 둡니다"; return 0; fi
  tmux new-session -d -s "$name" -c "$(dirname "$HERE")" \
    bash -c 'python3 dashboard/watchdog.py --repo "$1" 2>&1 | tee -a "$1/.agent-mail/watchdog.log"' _ "$repo" 9>&- 2>>"$LOG"
  sleep 1
  if tmux has-session -t "=$name" 2>/dev/null; then say "$name: 켰습니다"
  else say "주의: $name 이 바로 끝났습니다. 이미 다른 창에서 돌고 있거나 오류입니다"; fi
}

say "확인 시작"
if ! sessions | grep -q .; then   # 부팅 직후에는 인터넷이 늦게 붙는다. 모델 목록을 묻는 CLI가 있어 잠깐 기다린다
  for _ in {1..30}; do getent hosts github.com >/dev/null && break; sleep 2; done
fi
for repo in "${projects[@]}"; do start_team "$repo" || failed=1; done
start_dashboard || failed=1
for repo in "${projects[@]}"; do start_watchdog "$repo" || failed=1; done
say "확인 끝 (실패 $failed)"

if [[ "${1:-}" == "--keep" ]]; then
  flock -u 9; exec 9>&-
  exec sleep infinity
fi
exit "$failed"
