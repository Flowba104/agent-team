"""팀장(.agent-mail/lead.json)과 배정된 업무.

    python3 dashboard/lead.py [--repo <프로젝트>] show
    python3 dashboard/lead.py [--repo <프로젝트>] set <이름>
    python3 dashboard/lead.py [--repo <프로젝트>] mine <이름>
    python3 dashboard/lead.py [--repo <프로젝트>] assign <보내는 이> <받는 이> <이슈 번호> <제목> <본문>

--repo가 없으면 MAILDIR 환경변수, 그것도 없으면 지금 폴더에서 찾는다.
"""

import argparse
import contextlib
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from modules.agent_team import (HEAD_RE, NOTICE, build_threads, epoch, parse_agents, parse_inbox, read, resolve,
                                unfinished, waiting)

SEND = Path(__file__).resolve().parent.parent / "scripts/agent-team/send.py"   # 남의 저장소의 코드는 실행하지 않는다
MARK = "watchdog"     # handoff 셋째 단어. watch.py는 앞의 두 단어만 읽는다


def threads_in(maildir):
    names = [a["name"] for a in parse_agents(read(maildir / "agents.conf"))]
    return build_threads(parse_inbox(read(maildir / "inbox.md")), names)


def open_work(threads, name, blocked=False):
    """[(메일 id, 마지막으로 답을 기다리기 시작한 시각)]. 막힘은 blocked일 때만 넣는다."""
    out = []
    for t in threads:
        if (t["work"]["state"] == "막힘" and not blocked) or not (waiting(t) and name in t["missing"] or unfinished(t, name)):
            continue
        said = [epoch(m["time"]) for m in t["replies"] if m["from"] == name]
        out.append((t["id"], max(filter(None, said), default=None) or epoch(t["time"])))
    return sorted(out)


@contextlib.contextmanager
def locked(maildir):
    with open(maildir / "lead.lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def load(maildir):
    """lead.json 내용. 없거나 깨졌으면 None (누가 팀장인지 추측하지 않는다)."""
    try:
        data = json.loads((maildir / "lead.json").read_text(encoding="utf-8"))
        return data if isinstance(data["lead"], str) and isinstance(data["term"], int) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def swap(maildir, term, name, reason, now=None, moved=None):
    """읽었던 term(없었으면 0)이 그대로일 때만 팀장을 바꾼다. 늦었으면 None.

    handoff도 같은 잠금 안에서 고친다. moved가 있으면 그 에이전트의 알림을 새 팀장에게 돌리고, 없으면 자동 승계가 돌려 둔 것을 푼다.
    """
    with locked(maildir):
        old = load(maildir)
        if (old["term"] if old else 0) != term:
            return None
        new = {"lead": name, "term": term + 1, "since": int(now or time.time()), "reason": reason,
               "previous": old["lead"] if old else None}
        tmp = maildir / "lead.json.tmp"
        tmp.write_text(json.dumps(new, ensure_ascii=False), encoding="utf-8")
        tmp.replace(maildir / "lead.json")
        if moved:
            (maildir / "handoff").write_text(f"{moved} {name} {MARK}\n", encoding="utf-8")
        elif (old_handoff := handoff(maildir)) and old_handoff[2]:
            (maildir / "handoff").unlink()
        return new


def handoff(maildir):
    """(원래 수신자, 대신 받는 이, watchdog이 만들었는지) 또는 None."""
    parts = read(maildir / "handoff").split()
    return (parts[0], parts[1], parts[2:] == [MARK]) if len(parts) >= 2 else None


def send(maildir, sender, to, subject, body):
    r = subprocess.run([sys.executable, "-B", str(SEND), sender, to, subject, body], capture_output=True, text=True,
                       env={**os.environ, "MAILDIR": str(maildir)}, timeout=30)
    if r.returncode:
        raise RuntimeError(f"메일을 보내지 못했습니다: {r.stderr.strip()}")
    return r.stdout.strip()


def with_issue(body, issue):
    """본문 맨 앞의 약속된 줄 바로 아래에 `이슈:` 줄을 넣는다."""
    lines = body.strip().splitlines()
    at = next((i for i, line in enumerate(lines) if not HEAD_RE.match(line)), len(lines))
    return "\n".join([*lines[:at], f"이슈: #{issue}", *lines[at:]])


def same_issue(threads, issue):
    for t in threads:
        if ["이슈", f"#{issue}"] in t["directives"] and (waiting(t) or any(unfinished(t, name) for name in t["to"])):
            return t["id"]
    return None


def assign(maildir, sender, to, issue, subject, body):
    """(메일 id, None) 또는 (None, 거절한 이유). 잠금 안이라 팀장 확인과 중복 확인이 보내기까지 유지된다."""
    number = issue.removeprefix("#")
    if not number.isdigit():
        return None, f"이슈 번호가 아닙니다: {issue}"
    if "\n" in subject or not subject.strip():
        return None, "제목은 비어 있지 않은 한 줄이어야 합니다"
    if any(line.strip() == "---" for line in body.splitlines()):
        return None, "본문에 `---`만 있는 줄을 쓸 수 없습니다"
    if to not in [a["name"] for a in parse_agents(read(maildir / "agents.conf"))]:
        return None, f"agents.conf에 없는 이름입니다: {to}"
    with locked(maildir):
        lead = load(maildir)
        if not lead or lead["lead"] != sender:
            return None, f"지금 팀장만 배정할 수 있습니다 (팀장: {lead['lead'] if lead else '미확인'})"
        found = same_issue(threads_in(maildir), number)
        if found:
            return None, f"#{number}의 끝나지 않은 업무가 이미 있습니다: {found}"
        return send(maildir, sender, to, subject, with_issue(body, number)), None


def main(argv=None):
    top = argparse.ArgumentParser(description="팀장과 배정된 업무")
    top.add_argument("--repo")
    sub = top.add_subparsers(dest="command", required=True)
    for command, names in (("show", ()), ("set", ("name",)), ("mine", ("name",)),
                           ("assign", ("sender", "to", "issue", "subject", "body"))):
        p = sub.add_parser(command)
        for n in names:
            p.add_argument(n)
    args = top.parse_args(argv)
    if not args.repo and os.environ.get("MAILDIR"):
        maildir = Path(os.environ["MAILDIR"]).resolve()
        if not maildir.is_dir():
            sys.exit(f"메일함이 없습니다: {maildir}")
    else:
        maildir = resolve(args.repo, None)[2]

    if args.command == "show":
        lead = load(maildir)
        if not lead:
            print("미확인" + (" (lead.json을 읽지 못함)" if (maildir / "lead.json").exists() else ""))
        else:
            since = time.strftime("%Y-%m-%d %H:%M", time.localtime(lead.get("since", 0)))
            print(f"{lead['lead']} (term {lead['term']}, {since}부터, {lead.get('reason', '')})")
        return
    if args.command == "assign":
        mid, why = assign(maildir, args.sender, args.to, args.issue, args.subject, args.body)
        if why:
            sys.exit(why)
        print(mid)
        return
    if args.name not in [a["name"] for a in parse_agents(read(maildir / "agents.conf"))]:
        sys.exit(f"agents.conf에 없는 이름입니다: {args.name}")
    if args.command == "set":
        old = load(maildir)
        if not swap(maildir, old["term"] if old else 0, args.name, "사용자 지정"):
            sys.exit("그사이 팀장이 바뀌었습니다. 다시 확인하세요.")
        print(f"팀장: {args.name}")
        return
    threads = {t["id"]: t for t in threads_in(maildir)}
    work = open_work(threads.values(), args.name, blocked=True)
    for mid, _ in work:
        t = threads[mid]
        print(f"{mid}  [{t['work']['state']}]  {t['display_title'] or t['subject'] or '(제목 없음)'}")
    if not work:
        print("끝나지 않은 업무가 없습니다.")


if __name__ == "__main__":
    main()
