"""묻힌 메일 알림을 다시 보낸다. AI를 부르지 않는다.

    python3 dashboard/watchdog.py --repo <프로젝트> [--once] [--dry-run]

쉬고 있고 입력창이 빈 에이전트에게만 보낸다. inbox.md는 읽기만 한다.
"""

import argparse
import fcntl
import json
import subprocess
import sys
import time

from core.activity import BUSY_RE, WORK_RE, agent_state, agy_screen, composer
from modules.agent_team import (build_threads, capture, epoch, parse_agents, parse_inbox, read, resolve,
                                tmux, tmux_sessions, unfinished, waiting)

POLL_SEC = 30
INTERVALS = (5 * 60, 15 * 60, 45 * 60)   # 메일 -> 1회 -> 2회 -> 3회. 3회 뒤 45분이 더 지나면 사람에게 넘긴다
APPROVAL_SEC = 10 * 60
LIMITS_STALE_SEC = 10 * 60
CONFIRM_TRIES = 5


class Tmux:
    """테스트는 같은 이름의 메서드를 가진 가짜를 넣는다."""
    sessions = staticmethod(tmux_sessions)
    capture = staticmethod(capture)

    def screen(self, session):
        return tmux("capture-pane", "-p", "-e", "-t", f"={session}:") or ""

    def send(self, session, text):
        try:
            for keys in (["-l", text], ["Enter"]):
                if subprocess.run(["tmux", "send-keys", "-t", f"={session}:", *keys], timeout=5).returncode:
                    return False
                time.sleep(0.15)
            return True
        except (OSError, subprocess.TimeoutExpired):
            return False


def account_limits(maildir, now):
    """usage.py가 남긴 캐시만 읽는다. 없거나 10분 넘게 오래됐으면 모름({})."""
    try:
        cache = json.loads(read(maildir / "usage-limits.json"))
        if now - cache["_at"] > LIMITS_STALE_SEC:
            return {}
        return {cli: {"windows": [{"pct": v[0], "resets": v[1]} for k, v in info.items() if not k.startswith("_")]}
                for cli, info in cache["data"].items()}
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        return {}


def open_work(threads, name):
    """[(메일 id, 마지막으로 답을 기다리기 시작한 시각)]. 막힘은 다시 알리지 않는다."""
    out = []
    for t in threads:
        if t["work"]["state"] == "막힘" or not (waiting(t) and name in t["missing"] or unfinished(t, name)):
            continue
        said = [epoch(m["time"]) for m in t["replies"] if m["from"] == name]
        out.append((t["id"], max(filter(None, said), default=None) or epoch(t["time"])))
    return sorted(out)


def delivered(io, session, cli, sleep):
    """보낸 뒤 입력창이 비고 작업 중이 됐는지. send-keys 성공만으로는 전달로 보지 않는다."""
    for _ in range(CONFIRM_TRIES):
        sleep(1)
        lines = io.capture(session)
        tail = "\n".join(lines[-6:])
        busy = agy_screen(lines) == "busy" if cli == "antigravity" else bool((WORK_RE if cli == "claude" else BUSY_RE).search(tail))
        if busy and composer(cli, io.screen(session)) != "typed":
            return True
    return False


class Watchdog:
    def __init__(self, team, maildir, io=None, clock=time.time, sleep=time.sleep, dry_run=False, say=print):
        self.team, self.maildir, self.io = team, maildir, io or Tmux()
        self.clock, self.sleep, self.dry_run, self.say = clock, sleep, dry_run, say
        self.path = maildir / "watchdog.json"
        try:
            self.state = json.loads(read(self.path))["agents"]
        except (ValueError, KeyError, TypeError):
            self.state = {}

    def save(self):
        if self.dry_run:
            return
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"agents": self.state}, ensure_ascii=False, indent=1))
        tmp.replace(self.path)

    def attention(self, mid, reason):
        self.say(f"NEEDS_ATTN {mid}: {reason}")
        if not self.dry_run:
            with open(self.maildir / "NEEDS_ATTN", "a", encoding="utf-8") as f:
                f.write(f"{mid}: {reason}\n")

    def cycle(self):
        now = self.clock()
        agents = parse_agents(read(self.maildir / "agents.conf"))
        msgs = parse_inbox(read(self.maildir / "inbox.md"))
        threads = build_threads(msgs, [a["name"] for a in agents])
        sessions = self.io.sessions()
        # 팀 세션이 하나도 없으면 팀을 내렸거나 tmux를 못 읽은 것이다
        if not any(f"{self.team}/{a['name']}" in sessions for a in agents):
            return self.say("팀 세션이 없어 아무것도 하지 않습니다")
        limits = account_limits(self.maildir, now)
        for agent in agents:
            self.watch(agent, threads, sessions, limits, now)
        self.save()

    def watch(self, agent, threads, sessions, limits, now):
        name, cli = agent["name"], agent["cli"]
        session = f"{self.team}/{name}"
        me = self.state.setdefault(name, {})
        mails = me.setdefault("mails", {})
        work = open_work(threads, name)
        for mid in set(mails) - {mid for mid, _ in work}:
            del mails[mid]
        for mid, since in work:
            since = since or mails.get(mid, {}).get("since") or now
            if mails.get(mid, {}).get("since") != since:   # 새 메일이거나 진행 답장이 새로 왔다
                mails[mid] = {"since": since, "n": 0, "at": since, "failed": 0, "gave_up": False}
        aged = [mid for mid, m in mails.items() if not m["gave_up"] and now - m["since"] >= INTERVALS[0]]

        lines = self.io.capture(session) if session in sessions else []
        state, label = agent_state(agent, sessions.get(session), lines, [mid for mid, _ in work], limits, now)
        stuck = label == "직접 확인 필요"
        if not stuck:
            me.pop("stuck_since", None)
            me.pop("stuck_noted", None)
        if state != "off":
            me.pop("off_noted", None)

        def skip(why):
            if work:
                self.say(f"{name}: {why}, 보내지 않음 ({', '.join(mid for mid, _ in work)})")

        if state == "off":
            if aged and not me.get("off_noted"):
                self.attention(aged[0], f"{name} 세션이 꺼져 있어 알리지 못함")
                me["off_noted"] = True
            return
        if stuck:
            since = me.setdefault("stuck_since", now)
            if work and now - since >= APPROVAL_SEC and not me.get("stuck_noted"):
                self.attention(work[0][0], f"{name}이(가) 승인·선택 창에서 10분 넘게 멈춰 있음")
                me["stuck_noted"] = True
            return skip("승인·선택 창")
        if state == "limit":
            me["limited"] = True
            return skip("한도 소진")
        if state == "busy":
            return skip("작업 중")
        if not lines:
            return skip("화면을 읽지 못함")
        box = composer(cli, self.io.screen(session))
        if box != "empty":
            return skip("입력창에 쓰던 글이 있음" if box == "typed" else "입력창 상태 확인 불가")

        lifted = me.get("limited", False)   # 한도가 풀리면 간격을 기다리지 않고 한 번 알린다. 횟수로 세지 않는다
        due = [mid for mid in aged if now - mails[mid]["at"] >= INTERVALS[min(mails[mid]["n"], len(INTERVALS) - 1)]]
        for mid in [mid for mid in due if mails[mid]["n"] >= len(INTERVALS)]:
            self.attention(mid, f"{name}이(가) 알림 {len(INTERVALS)}회 뒤에도 답하지 않음")
            mails[mid]["gave_up"] = True
            aged.remove(mid)
            due.remove(mid)
        if not aged or not (due or lifted):
            if not aged:
                me.pop("limited", None)
            return skip("아직 알릴 때가 아님")

        text = (f"[MAIL] 답하지 않은 업무 {len(aged)}건 ({', '.join(aged)}). "
                f"{self.maildir.name}/inbox.md 확인하세요.")
        if self.dry_run:
            return self.say(f"{name}: 보낼 예정 -> {text}")
        me.pop("limited", None)
        for mid in aged if lifted else due:
            mails[mid]["n"] += 0 if lifted else 1
            mails[mid]["at"] = now
        self.save()   # 보내기 전에 적는다. 중간에 죽어도 다시 켰을 때 두 번 보내지 않는다
        ok = self.io.send(session, text) and delivered(self.io, session, cli, self.sleep)
        self.say(f"{name}: {'알림 전송' if ok else '알림 전달 실패'} ({', '.join(aged)})")
        if not ok:
            for mid in due:
                mails[mid]["failed"] += 1
            # 우리 글이 입력창에 남으면 그 뒤로는 "쓰던 글"이라 다시 보내지 못한다
            if composer(cli, self.io.screen(session)) == "typed":
                self.attention(aged[0], f"{name}에게 보낸 알림이 입력창에 남아 전달되지 않음")


def lock(maildir):
    """팀마다 하나만. 이미 돌고 있으면 None."""
    handle = open(maildir / "watchdog.lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def main(argv=None):
    args = argparse.ArgumentParser(description="답하지 않은 업무를 다시 알립니다.")
    args.add_argument("--repo", help="프로젝트 경로 (기본: 지금 폴더에서 찾음)")
    args.add_argument("--once", action="store_true", help="한 번만 살피고 끝냄")
    args.add_argument("--dry-run", action="store_true", help="보내지도 기록하지도 않고 할 일만 출력")
    args = args.parse_args(argv)
    _, team, maildir = resolve(args.repo, None)
    held = None if args.dry_run else lock(maildir)
    if not args.dry_run and held is None:
        sys.exit("이 팀의 watchdog이 이미 돌고 있습니다.")
    say = lambda line: print(f"[{time.strftime('%H:%M:%S')}] {line}", flush=True)
    dog = Watchdog(team, maildir, dry_run=args.dry_run, say=say)
    while True:
        try:
            dog.cycle()
        except Exception as e:   # 한 번 실패해도 다음 차례에 다시 본다
            if args.once:
                raise
            say(f"살피기 실패: {e!r}")
        if args.once:
            return
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
