"""묻힌 메일 알림을 다시 보낸다. AI를 부르지 않는다.

    python3 dashboard/watchdog.py --repo <프로젝트> [--once] [--dry-run] [--auto-lead]

쉬고 있고 입력창이 빈 에이전트에게만 보낸다.
--auto-lead를 줬을 때만 팀장 승계를 하고, 그때만 lead.json, handoff를 고치고 안내 메일을 보낸다.
"""

import argparse
import fcntl
import json
import subprocess
import sys
import time
from pathlib import Path

import lead
from core.activity import BUSY_RE, WORK_RE, agent_state, agy_screen, composer, composer_text
from core.limits import Usage
from core.session_log import SessionLogs
from lead import open_work
from modules.agent_team import capture, parse_agents, read, resolve, tmux, tmux_sessions

POLL_SEC = 30
INTERVALS = (5 * 60, 15 * 60, 45 * 60)   # 메일 -> 1회 -> 2회 -> 3회. 3회 뒤 45분이 더 지나면 사람에게 넘긴다
APPROVAL_SEC = 10 * 60
LIMITS_STALE_SEC = 10 * 60
SPARE_PCT = 70   # 5시간 한도가 30% 넘게 남아야 팀장 후보
CONFIRM_TRIES = 5


class Tmux:
    """테스트는 같은 이름의 메서드를 가진 가짜를 넣는다."""
    sessions = staticmethod(tmux_sessions)
    capture = staticmethod(capture)

    def screen(self, session):
        return tmux("capture-pane", "-p", "-e", "-t", f"={session}:") or ""

    def keys(self, session, *keys):
        try:
            return subprocess.run(["tmux", "send-keys", "-t", f"={session}:", *keys], timeout=5).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False


def account_limits(maildir, now):
    """usage.py가 남긴 캐시만 읽는다. 없거나 10분 넘게 오래됐으면 모름({})."""
    try:
        cache = json.loads(read(maildir / "usage-limits.json"))
        if now - cache["_at"] > LIMITS_STALE_SEC:
            return {}
        return {cli: {"windows": [{"label": k, "pct": v[0], "resets": v[1]} for k, v in info.items() if not k.startswith("_")]}
                for cli, info in cache["data"].items()}
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        return {}


def send(io, session, cli, text, sleep):
    """글을 넣고, 입력창에 우리 글만 있을 때만 Enter를 누른다. 그사이 사람이 쓴 글을 같이 보내지 않기 위해서다."""
    if composer(cli, io.screen(session)) != "empty" or not io.keys(session, "-l", text):
        return False
    want = "".join(text.split())
    for _ in range(CONFIRM_TRIES):
        sleep(0.2)
        if composer_text(cli, io.screen(session)) == want:
            return io.keys(session, "Enter")
    return False


def delivered(io, session, cli, sleep):
    """보낸 뒤 입력창이 비고 작업 중이 됐는지. send-keys 성공만으로는 전달로 보지 않는다."""
    for _ in range(CONFIRM_TRIES):
        sleep(1)
        lines = io.capture(session)
        tail = "\n".join(lines[-12:])   # Codex는 입력창과 상태줄 위에 Working 줄이 있다
        busy = agy_screen(lines) == "busy" if cli == "antigravity" else bool((WORK_RE if cli == "claude" else BUSY_RE).search(tail))
        if busy and composer(cli, io.screen(session)) != "typed":
            return True
    return False


class Watchdog:
    def __init__(self, team, maildir, io=None, clock=time.time, sleep=time.sleep, dry_run=False, say=print, auto_lead=False, activity=None):
        self.auto_lead, self.activity = auto_lead, activity
        self.team, self.maildir, self.io = team, maildir, io or Tmux()
        self.clock, self.sleep, self.dry_run, self.say = clock, sleep, dry_run, say
        self.path = maildir / "watchdog.json"
        try:
            state = json.loads(read(self.path))["agents"]
            self.state = state if all(isinstance(v, dict) for v in state.values()) else {}
        except (ValueError, KeyError, TypeError, AttributeError):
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
        threads = lead.threads_in(self.maildir)
        sessions = self.io.sessions()
        # 팀 세션이 하나도 없으면 팀을 내렸거나 tmux를 못 읽은 것이다
        if not any(f"{self.team}/{a['name']}" in sessions for a in agents):
            return self.say("팀 세션이 없어 아무것도 하지 않습니다")
        limits = account_limits(self.maildir, now)
        for agent in agents:
            self.watch(agent, threads, sessions, limits, now)
        if self.auto_lead:
            self.succeed(agents, threads, sessions, limits, now)
        self.save()

    def note_once(self, key, text):
        """같은 사정은 한 번만 적는다. 메일 번호가 없는 줄이다."""
        me = self.state.setdefault("_lead", {})
        if me.get("noted") == key:
            return
        me["noted"] = key
        self.say(f"NEEDS_ATTN {text}")
        if not self.dry_run:
            with open(self.maildir / "NEEDS_ATTN", "a", encoding="utf-8") as f:
                f.write(f"{text}\n")

    def trouble(self, agent, sessions, limits, now):
        """(이어받아야 할 이유, 한도가 풀리는 시각). 승인 창은 사람 몫이라 이유가 아니다."""
        name = agent["name"]
        if f"{self.team}/{name}" not in sessions:
            return "세션이 꺼짐", None
        windows = limits.get("agy" if agent["cli"] == "antigravity" else agent["cli"], {}).get("windows", [])
        resets = max((w["resets"] for w in windows if w["pct"] >= 100 and w["resets"] and w["resets"] - now > 600), default=None)
        if resets:
            return "한도 소진", resets
        if any(m["gave_up"] for m in self.state.get(name, {}).get("mails", {}).values()):
            return f"알림 {len(INTERVALS)}회 뒤에도 답이 없음", None
        return None, None

    def healthy(self, agent, sessions, limits, now):
        """돌아왔는가. 한도 때문에 넘겼으면 풀릴 시각이 지났거나 새 한도 값이 여유를 보여야 한다."""
        name, session = agent["name"], f"{self.team}/{agent['name']}"
        if self.trouble(agent, sessions, limits, now)[0]:
            return False
        cli = "agy" if agent["cli"] == "antigravity" else agent["cli"]
        windows = limits.get(cli, {}).get("windows", [])
        if any(w["pct"] >= 100 and not (w["resets"] and w["resets"] <= now) for w in windows):
            return False
        until = self.state.get("_lead", {}).get("until")
        if until and now < until and not windows:
            return False
        state, label = agent_state(agent, sessions[session], self.io.capture(session), [], limits, now)
        return state != "limit" and label != "직접 확인 필요"

    def spare(self, agent, sessions, limits, now):
        """후보의 5시간 사용률. 후보가 아니거나 모르면 None."""
        if self.trouble(agent, sessions, limits, now)[0]:
            return None
        for w in limits.get(agent["cli"], {}).get("windows", []):
            if w["label"] == "5시간" and not (w["resets"] and w["resets"] <= now):
                return w["pct"] if w["pct"] < SPARE_PCT else None
        return None

    def succeed(self, agents, threads, sessions, limits, now):
        by_name = {a["name"]: a for a in agents}
        current = lead.load(self.maildir)
        moved = lead.handoff(self.maildir)
        # 복귀: 알림만 돌려놓고 팀장은 그대로 둔다
        if moved and moved[2] and moved[0] in by_name and self.healthy(by_name[moved[0]], sessions, limits, now):
            self.say(f"{moved[0]}이(가) 돌아와 handoff를 지웁니다")
            if not self.dry_run:
                (self.maildir / "handoff").unlink(missing_ok=True)
                if current and current["lead"] != moved[0]:
                    lead.send(self.maildir, lead.NOTICE, moved[0], "팀장 안내",
                              f"제목: 지금 팀장은 {current['lead']}입니다\n요약: 팀장은 자동으로 돌아오지 않습니다\n\n답장하지 않아도 됩니다.")
            self.state.pop("_lead", None)
            moved = None
        if not current or current["lead"] not in by_name:
            return
        old = current["lead"]
        why, until = self.trouble(by_name[old], sessions, limits, now)
        if not why:
            self.state.get("_lead", {}).pop("noted", None)
            return
        if moved and not moved[2]:
            return self.note_once(f"handoff:{old}", f"팀장 {old} {why}. 직접 만든 handoff가 있어 팀장을 넘기지 않음")
        spares = [(pct, a["name"]) for a in agents if a["name"].startswith("main") and a["name"] != old
                  and (pct := self.spare(a, sessions, limits, now)) is not None]
        if not spares:
            return self.note_once(f"none:{old}", f"팀장 {old} {why}. 이어받을 main이 없음 (켜져 있고 5시간 한도가 30% 넘게 남은 쪽)")
        new = min(spares)[1]
        self.say(f"팀장 승계: {old} -> {new} ({why})")
        if self.dry_run or not lead.swap(self.maildir, current["term"], new, f"{old} {why}", now, moved=old):
            return
        self.state["_lead"] = {"until": until}
        listed = [f"- {mid} ({a['name']})" for a in agents for mid, _ in open_work(threads, a["name"], blocked=True)]
        lead.send(self.maildir, lead.NOTICE, new, "팀장 승계",
                  "\n".join([f"제목: {new}이(가) 팀장을 넘겨받았습니다", f"요약: {old} {why}", "",
                             "열린 업무는 그대로 두고 다시 보내지 마세요.", *(listed or ["- 열린 업무 없음"]), "",
                             f"{self.maildir.name}/context.md의 {old} 부분을 읽어 주세요. 답장하지 않아도 됩니다."]))

    def stalled(self, me, agent, mid, output_at, label, now):
        """세션 기록으로 본 정체. 터미널에는 손대지 않고 사람에게 한 번만 적는다. 기록을 못 읽으면 그대로 둔다."""
        try:
            doing = self.activity(agent, "busy", label, output_at, f"{self.team}/{agent['name']}")
        except Exception as e:   # 기록 형식이 달라져도 알림 일은 계속한다
            return self.say(f"{agent['name']}: 세션 기록을 읽지 못함 ({type(e).__name__})")
        if doing["text"] != "정체 의심":
            if doing["basis"] != "unknown":
                me.pop("hung_noted", None)
        elif not me.get("hung_noted"):
            self.attention(mid, f"{agent['name']}이(가) 작업 중 표시로 {int((now - doing['since']) // 60)}분째 멈춰 있음 (추정)")
            me["hung_noted"] = True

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
        if state != "busy" or not work:
            me.pop("hung_noted", None)

        def skip(why):
            if work:
                self.say(f"{name}: {why}, 보내지 않음 ({', '.join(mid for mid, _ in work)})")

        moved = lead.handoff(self.maildir) if self.auto_lead else None
        if moved and moved[0] == name:
            return skip(f"알림을 {moved[1]}에게 돌리는 중")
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
            if work and self.activity:
                self.stalled(me, agent, work[0][0], sessions.get(session), label, now)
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
        ok = send(self.io, session, cli, text, self.sleep) and delivered(self.io, session, cli, self.sleep)
        self.say(f"{name}: {'알림 전송' if ok else '알림 전달 실패'} ({', '.join(aged)})")
        if not ok:
            for mid in due:
                mails[mid]["failed"] += 1
            # 우리 글이 입력창에 남으면 그 뒤로는 "쓰던 글"이라 다시 보내지 못한다
            if composer(cli, self.io.screen(session)) == "typed":
                self.attention(aged[0], f"{name}에게 보낸 알림이 입력창에 남아 전달되지 않음")


def session_activity(team, maildir):
    """화면과 같은 세션 기록 판정. agent_team의 "지금 활동"과 같은 값을 돌려주는 함수."""
    repo, logs = maildir.parent, SessionLogs()
    usage = Usage(repo, team, maildir, Path(__file__).resolve().parent.parent / "scripts" / "agent-team")
    return lambda agent, state, label, output_at, session: logs.get(repo, usage.mod, agent, state, label, output_at, session)["now"]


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
    args.add_argument("--auto-lead", action="store_true", help="팀장이 멈추면 다른 main에게 넘김 (기본: 꺼짐)")
    args.add_argument("--dry-run", action="store_true", help="보내지도 기록하지도 않고 할 일만 출력")
    args = args.parse_args(argv)
    _, team, maildir = resolve(args.repo, None)
    held = None if args.dry_run else lock(maildir)
    if not args.dry_run and held is None:
        sys.exit("이 팀의 watchdog이 이미 돌고 있습니다.")
    say = lambda line: print(f"[{time.strftime('%H:%M:%S')}] {line}", flush=True)
    dog = Watchdog(team, maildir, dry_run=args.dry_run, say=say, auto_lead=args.auto_lead,
                   activity=session_activity(team, maildir))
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
