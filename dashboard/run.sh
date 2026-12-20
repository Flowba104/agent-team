#!/usr/bin/env bash
# 떠 있는 대시보드를 끄고 tmux 세션 "agentstudio"에서 새로 띄운다. 터미널을 닫아도 계속 돈다.
#   bash dashboard/run.sh              끄기: tmux kill-session -t =agentstudio
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
SESSION=agentstudio
PORT="${DASH_PORT:-7777}"

listener() { ss -ltnpH "sport = :$PORT" | grep -oP 'pid=\K\d+' | head -1 || true; }

pid="$(listener)"
if [[ -n "$pid" ]] && ! tr '\0' ' ' < "/proc/$pid/cmdline" | grep -q 'dashboard/server\.py'; then
  echo "${PORT}번 포트를 대시보드가 아닌 프로그램이 쓰고 있어서 그대로 둡니다 (pid $pid)." >&2
  exit 1
fi
tmux kill-session -t "=$SESSION" 2>/dev/null || true
[[ -n "$pid" ]] && kill "$pid" 2>/dev/null || true
for _ in {1..50}; do [[ -z "$(listener)" ]] && break; sleep 0.1; done

cmd=(python3 dashboard/server.py --scan "$HOME/projects" --port "$PORT")
tmux new-session -d -s "$SESSION" -c "$PWD" "${cmd[@]}"
while [[ -z "$(listener)" ]]; do
  if ! tmux has-session -t "=$SESSION" 2>/dev/null; then
    echo "대시보드가 바로 꺼졌습니다. 직접 실행해서 오류를 확인하세요: ${cmd[*]}" >&2
    exit 1
  fi
  sleep 0.1
done
echo "대시보드: http://localhost:$PORT   (로그: tmux attach -t $SESSION)"
