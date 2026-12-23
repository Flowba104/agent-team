#!/usr/bin/env python3
"""각 top-level 메일 스레드의 완료 상태(수신자 전원 답장 여부)를 계산해서 출력."""

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib

HEAD_RE = re.compile(r"(제목|요약|대체|취소|담당 변경|업무|이슈|답장):(.*)")
CHANGED = {"대체": "대체됨", "취소": "취소됨", "담당 변경": "담당 변경됨"}


def changed_orders(messages):
    """대체·취소·담당 변경된 지시 -> (상태, 바꾼 메일). 규칙은 대시보드 work_states와 같다."""
    leads = {name for name in lib.load_agents() if name.startswith("main")}
    roots, changed = {}, {}
    for m in messages:
        if m.reply_to:
            continue
        for line in m.body.splitlines():
            head = HEAD_RE.fullmatch(line)
            if not head:
                break
            key, value = head.group(1), head.group(2).strip()
            if key not in CHANGED:
                continue
            found = re.fullmatch(r"(MSG-\d+)\s*→\s*(\S+)" if key == "담당 변경" else r"(MSG-\d+)", value)
            target = roots.get(found.group(1)) if found else None
            if (target and (m.sender == target.sender or m.sender in leads)
                    and (key != "담당 변경" or found.group(2) in m.recipients)):
                changed[target.id] = (CHANGED[key], m.id)
        roots[m.id] = m
    return changed


def main():
    team = os.environ.get("TEAM") or lib.MAILDIR.parent.name
    print(f"팀: {team}  ({lib.MAILDIR})")

    text = lib.INBOX.read_text() if lib.INBOX.exists() else ""
    messages = lib.parse_inbox(text)
    if not messages:
        print("(메일 없음)")
        return

    roots = [m for m in messages if not m.reply_to]
    changed = changed_orders(messages)
    for m in roots:
        replies = [r for r in messages if r.reply_to == m.id]
        replied_by = {r.sender for r in replies}
        recipients = set(m.recipients)
        missing = recipients - replied_by
        status, by = changed.get(m.id, ("DONE" if not missing else "OPEN", None))
        subj = m.fields.get("Subject", "").strip()
        header = f"{m.id} [{status}] {m.sender} -> {', '.join(sorted(recipients))}"
        if subj:
            header += f'  "{subj}"'
        if by:
            header += f"  ({by})"
        print(header)
        if missing and not by:
            print(f"    대기 중: {', '.join(sorted(missing))}")


if __name__ == "__main__":
    main()
