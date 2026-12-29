"""Agent Team discovery, parsing, and live state assembly."""

import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

if __package__ and "." in __package__:
    from ..core.activity import ACTIVE_SEC, BUSY_RE, TAIL_LINES, WORK_RE, agent_state, agy_screen, codex_approval, input_block
    from ..core.limits import Usage
    from ..core.session_log import SHOW, SessionLogs, event, mask
else:
    from core.activity import ACTIVE_SEC, BUSY_RE, TAIL_LINES, WORK_RE, agent_state, agy_screen, codex_approval, input_block
    from core.limits import Usage
    from core.session_log import SHOW, SessionLogs, event, mask

HERE = Path(__file__).resolve().parent.parent

SCAN_SEC = 10           # --scan 폴더를 다시 찾는 간격
SENDER = "사용자"        # 화면에서 보낸 메일의 보낸 이
SENT_SHOW = 5
CHECKS_DONE_SHOW = 20
# ── 경로 결정 (_resolve.sh 와 같은 규칙) ──────────────────────────────────────

def find_repo(start):
    p = Path(start).resolve()
    for d in [p, *p.parents]:
        if (d / ".agent-mail").is_dir() or any(x.is_dir() for x in d.glob(".agent-mail-*")):
            return d
    return None


def resolve(repo_arg, team_arg):
    repo = Path(repo_arg).expanduser().resolve() if repo_arg else find_repo(os.getcwd())
    if repo is None:
        sys.exit("`.agent-mail`을 찾지 못했습니다. --repo 로 프로젝트 경로를 지정하세요.")
    default_team = repo.name
    team = team_arg or os.environ.get("TEAM") or default_team
    maildir = repo / (".agent-mail" if team == default_team else f".agent-mail-{team}")
    if not maildir.is_dir():
        sys.exit(f"메일함이 없습니다: {maildir}")
    return repo, team, maildir


# ── 파일 파싱 ────────────────────────────────────────────────────────────────

MSG_RE = re.compile(r"^## (MSG-\d+)\s*$")
FIELD_RE = re.compile(r"^([A-Za-z-]+):\s*(.*)$")
RELAY_RE = re.compile(r"^\[([^\]]+)\] (MSG-\d+):? (.*)$")
ATTN_RE = re.compile(r"^(MSG-\d+):\s*(.*)$")
HEAD_RE = re.compile(r"^(제목|요약|대체|취소|담당 변경|업무|이슈|답장|확인 요청):(.*)$")
CHANGED = {"대체": "대체됨", "취소": "취소됨", "담당 변경": "담당 변경됨"}
NOTICE = "watchdog"   # 이 이름으로 온 메일은 안내라 답할 업무가 아니다. 보낸 이가 `답장: 불필요`라고 쓴 메일도 같다
DROPPED = {*CHANGED.values(), "안내"}   # 답장이 없어도 기다리지 않는 메일


def read(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def display_fields(body):
    """본문 맨 앞에 이어진 약속된 줄. 제목·요약은 없거나 비어 있으면 None, 나머지는 directives에 순서대로."""
    found, directives = {}, []
    for line in body:
        m = HEAD_RE.match(line)
        if not m:
            break
        key, value = m.group(1), m.group(2).strip()
        if not value:
            continue
        if key in ("제목", "요약"):
            found.setdefault(key, value)
        else:
            directives.append([key, value])
    return {"display_title": found.get("제목"), "display_summary": found.get("요약"), "directives": directives}


def parse_inbox(text):
    """lib.parse_inbox 와 같은 형식. lib를 import하지 않는 건 MAILDIR 전역에 묶여 있어서."""
    msgs, lines, i = [], text.splitlines(), 0
    while i < len(lines):
        m = MSG_RE.match(lines[i])
        if not m:
            i += 1
            continue
        mid, i, fields = m.group(1), i + 1, {}
        while i < len(lines) and FIELD_RE.match(lines[i]):
            k, v = FIELD_RE.match(lines[i]).groups()
            fields[k] = v
            i += 1
        body = []
        while i < len(lines) and lines[i].strip() != "---":
            body.append(lines[i])
            i += 1
        i += 1
        text_body = "\n".join(body).strip("\n")
        msgs.append({
            "id": mid,
            "from": fields.get("From", "").strip(),
            "to": [x.strip() for x in fields.get("To", "").split(",") if x.strip()],
            "reply_to": fields.get("Reply-To", "").strip() or None,
            "subject": fields.get("Subject", "").strip(),
            "time": fields.get("Time", "").strip(),
            "body": text_body,
            **display_fields(text_body.splitlines()),
        })
    return msgs


def parse_relay(text):
    """relay.log에서 메일별 알림 결과를 뽑는다. {MSG-id: [{to, state, time}]} (문구는 watch.py 기준)"""
    out = {}
    for line in text.splitlines():
        m = RELAY_RE.match(line)
        if not m:
            continue
        ts, mid, rest = m.groups()
        session = re.search(r"=[^/\s]+/([^:\s]+):", rest)
        to = session.group(1) if session else None
        if "알림 전송 (" in rest:
            state = "sent"
        elif "자동 배달 실패" in rest:
            state = "failed"
        elif "자동 배달 안 함" in rest:
            state = "held"
        elif "알 수 없는 수신자" in rest:
            name = re.search(r"'([^']*)'", rest)
            if name and name.group(1) == "사용자":   # 화면에서 보낸 메일의 답장. 사람은 터미널 알림 대상이 아니다
                continue
            state, to = "unknown", name.group(1) if name else None
        else:
            continue
        out.setdefault(mid, []).append({"to": to, "state": state, "time": ts})
    return out


def parse_attn(lines):
    out = {}
    for line in lines:
        m = ATTN_RE.match(line)
        if m:
            out.setdefault(m.group(1), []).append(m.group(2))
    return out


def epoch(text):
    """메일의 Time(서버 현지 시각) -> epoch. 브라우저 시간대와 무관하게 대기 시간을 계산하려고 둔다."""
    try:
        return time.mktime(time.strptime(text, "%Y-%m-%d %H:%M"))
    except (ValueError, OverflowError):
        return None


def work_states(msgs, agents=()):
    """약속된 줄로 업무 상태를 계산한다. ({지시 id: work}, {메일 id: 바꾼 지시들}, {메일 id: 인정하지 않은 줄들})"""
    by_id = {m["id"]: m for m in msgs}
    order = {m["id"]: i for i, m in enumerate(msgs)}
    leads = {name for name in agents if name.startswith("main")}

    def root_of(m):
        seen = set()
        while m["reply_to"] in by_id and m["id"] not in seen:
            seen.add(m["id"])
            m = by_id[m["reply_to"]]
        return m

    work = {m["id"]: {"state": "안내" if m["from"] == NOTICE else "미확인", "by": None, "to": None} for m in msgs}
    changes, ignored = {}, {}
    for m in msgs:
        for key, value in m.get("directives", []):
            reason = None
            if key in ("이슈", "확인 요청"):   # 상태를 바꾸지 않는 줄
                continue
            if key == "답장":
                if m["reply_to"]:
                    reason = "답장이 아닌 새 메일에만 쓸 수 있습니다"
                elif value != "불필요":
                    reason = "불필요만 쓸 수 있습니다"
                else:
                    work[m["id"]]["state"] = "안내"
            elif key == "업무":
                root = root_of(m)
                if root is m:
                    reason = "답장에만 쓸 수 있습니다"
                elif m["from"] not in root["to"]:
                    reason = "지시를 받은 사람만 쓸 수 있습니다"
                elif value not in ("완료", "진행 중", "막힘"):
                    reason = "완료, 진행 중, 막힘 중 하나가 아닙니다"
                elif work[root["id"]]["state"] not in DROPPED:
                    work[root["id"]]["state"] = value
            else:
                found = re.fullmatch(r"(MSG-\d+)\s*→\s*(\S+)" if key == "담당 변경" else r"(MSG-\d+)", value)
                target = by_id.get(found.group(1)) if found else None
                new_owner = found.group(2) if found and key == "담당 변경" else None
                if m["reply_to"]:
                    reason = "답장이 아닌 새 메일에만 쓸 수 있습니다"
                elif not found:
                    reason = "형식이 맞지 않습니다"
                elif target is None:
                    reason = "대상 메일이 없습니다"
                elif order[target["id"]] >= order[m["id"]]:
                    reason = "대상이 이 메일보다 앞선 지시가 아닙니다"
                elif root_of(target) is not target:
                    reason = "대상이 지시가 아니라 답장입니다"
                elif m["from"] != target["from"] and m["from"] not in leads:
                    reason = "원래 발신자나 main 에이전트만 바꿀 수 있습니다"
                elif new_owner and new_owner not in m["to"]:
                    reason = "새 담당이 받는 사람에 없습니다"
                else:
                    work[target["id"]] = {"state": CHANGED[key], "by": m["id"], "to": new_owner}
                    changes.setdefault(m["id"], []).append(target["id"])
            if reason:
                ignored.setdefault(m["id"], []).append({"line": f"{key}: {value}", "reason": reason})
    return work, changes, ignored


def waiting(thread):
    return thread["status"] == "open" and thread["work"]["state"] not in DROPPED


def unfinished(thread, name):
    """답장은 했지만 진행 중이거나 막혔다고 적은 업무."""
    return name in thread["to"] and name not in thread["missing"] and thread["work"]["state"] in ("진행 중", "막힘")


def build_threads(msgs, agents=()):
    work, changes, ignored = work_states(msgs, agents)
    msgs = [{**m, "changes": changes.get(m["id"], []), "ignored": ignored.get(m["id"], [])} for m in msgs]
    by_id = {m["id"]: m for m in msgs}
    children = {}
    for m in msgs:
        if m["reply_to"]:
            children.setdefault(m["reply_to"], []).append(m)

    threads = []
    for root in (m for m in msgs if not m["reply_to"] or m["reply_to"] not in by_id):
        flat, stack = [], [(c, 1) for c in reversed(children.get(root["id"], []))]
        while stack:
            c, d = stack.pop()
            flat.append({**c, "depth": d})
            stack.extend((g, d + 1) for g in reversed(children.get(c["id"], [])))
        direct = {c["from"] for c in children.get(root["id"], [])}
        missing = [r for r in root["to"] if r not in direct]
        last = max([root["time"]] + [c["time"] for c in flat])
        threads.append({**root, "depth": 0, "replies": flat, "work": work[root["id"]],
                        "status": "open" if missing else "done",
                        "missing": missing, "last": last})
    threads.sort(key=lambda t: t["last"], reverse=True)
    threads.sort(key=lambda t: t["status"] != "open")
    return threads


UNFINISHED = ("진행 중", "막힘")


def status_of(message):
    """답장의 `업무:` 줄. 없으면 None."""
    return next((v for k, v in reversed(message.get("directives", [])) if k == "업무"), None)


def short_title(thread):
    return mask(thread["display_title"] or thread["subject"], prose=True) or "(제목 없음)"


def blocked_work(threads):
    """업무 상태가 막힘인 스레드. reply는 가장 최근에 막혔다고 적은 답장이라, 새 답장이 오면 화면이 다시 안 읽음으로 본다."""
    out = []
    for t in threads:
        if t["work"]["state"] != "막힘":
            continue
        said = [r for r in t["replies"] if r["from"] in t["to"] and status_of(r) == "막힘"]
        if said:
            last = max(said, key=lambda r: int(r["id"][4:]))
            out.append({"thread": t["id"], "id": t["id"], "reply": last["id"], "title": short_title(t),
                        "owner": last["from"], "time": last["time"]})
    return out


def topic(text):
    """같은 주제인지 비교할 글. 다시 올렸다는 말, 띄어쓰기, 문장 부호만 다른 것은 같은 주제로 본다."""
    return re.sub(r"^\s*re\s*:|재요청|다시 (?:요청|올림)|[\W_]+", "", text or "", flags=re.I).lower()


def check_requests(threads, maildir, marks=()):
    """사용자가 직접 볼 `확인 요청:` 줄 -> {"checks": 남은 것, "checks_done": 최근에 처리한 것}. 업무가 완료여도 남는다.
    `끝`은 같은 스레드의 앞선 요청을 모두 닫는다. marks는 사용자가 "확인함"을 누른 key. 메일함은 고치지 않는다."""
    number = lambda m: int(m["id"][4:])
    found, latest, told = [], {}, {}   # latest: 같은 주제의 마지막 요청, told: 사용자가 그 에이전트에게 마지막으로 보낸 메일
    for t in threads:
        kept = []
        for m in sorted([t, *t["replies"]], key=number):
            if m["from"] == SENDER:
                for name in m["to"]:
                    told[name] = max(told.get(name, 0), number(m))
            for key, value in m.get("directives", []):
                if key != "확인 요청" or value.rstrip(".") == "없음":
                    continue
                if value == "끝":
                    kept = []
                    continue
                # 답장의 제목은 원래 지시의 것일 때가 많아 주제로 보지 않는다
                subjects = {(m["from"], kind, topic(text)) for kind, text in (
                    ("title", None if m["reply_to"] else m["display_title"] or m["subject"]), ("text", value)) if topic(text)}
                for subject in subjects:
                    latest[subject] = max(latest.get(subject, 0), number(m))
                # 메일함을 비우면 번호가 다시 쓰이므로 시각과 내용도 넣는다. 등록 파일에 내용이 남지 않게 줄인다
                digest = hashlib.sha256("\0".join((str(maildir), m["id"], m["time"], value)).encode()).hexdigest()[:32]
                kept.append((number(m), subjects, {"key": digest, "thread": t["id"], "id": m["id"], "from": m["from"], "time": m["time"],
                                                   "text": mask(value, prose=True)}))
        if t["work"]["state"] == CHANGED["대체"]:
            kept = [(0, subjects, item) for _, subjects, item in kept]   # 어느 요청보다도 앞선 것으로 본다
        elif t["work"]["state"] in CHANGED.values():
            continue
        found += kept
    out = {"checks": [], "checks_done": []}
    for at, subjects, item in found:
        state = ("확인함" if item["key"] in marks else "대체됨" if not at or any(latest[s] > at for s in subjects)
                 else "답장함" if told.get(item["from"], 0) > at else None)
        if state:
            out["checks_done"].append({**item, "state": state})
        else:
            out["checks"].append(item)
    out["checks_done"] = sorted(out["checks_done"], key=lambda x: int(x["id"][4:]), reverse=True)[:CHECKS_DONE_SHOW]
    return out


def duplicate_work(threads):
    """`이슈: #n` 줄이 같은 지시가 둘 이상 끝나지 않은 경우. 제목이나 본문의 #번호로는 짐작하지 않는다."""
    found = {}
    for t in threads:
        state = t["work"]["state"]
        if state != "완료" and (waiting(t) or state in UNFINISHED):
            numbers = [n for k, v in t.get("directives", []) if k == "이슈" for n in re.findall(r"#(\d{1,5})(?!\w)", v)]
            for n in dict.fromkeys(map(int, numbers)):
                found.setdefault(n, []).append(t)
    return [(n, ts) for n, ts in sorted(found.items()) if len(ts) > 1]


def task_at(threads, name, at):
    """그 시각에 name에게 배정돼 있던 업무가 하나뿐이면 그 스레드, 아니면 None.

    메일 시각은 분 단위라 답장이나 취소는 그 분이 지난 뒤부터 끝난 것으로 본다.
    """
    by_reply = {r["id"]: r for t in threads for r in t["replies"]}
    found = []
    for t in threads:
        if name not in t["to"] or t["work"]["state"] == "안내" or t["ts"] is None or t["ts"] > at:
            continue
        changed = by_reply.get(t["work"]["by"]) or next((x for x in threads if x["id"] == t["work"]["by"]), None)
        if changed and changed["ts"] is not None and changed["ts"] + 60 <= at:
            continue
        mine = [r for r in t["replies"] if r["from"] == name and r["ts"] is not None and r["ts"] + 60 <= at]
        said = [status_of(r) for r in mine if status_of(r)]
        if said[-1] == "완료" if said else any(r["reply_to"] == t["id"] for r in mine):
            continue
        found.append(t)
    return found[0] if len(found) == 1 else None


def parse_agents(text):
    agents = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(":")
        if len(parts) >= 3:
            agents.append({"name": parts[0].strip(), "cli": parts[1].strip(),
                           "model": ":".join(parts[2:]).strip()})
    return agents


def parse_context(text):
    sections, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"^##\s+(\S+)", line)
        if m:
            cur = m.group(1)
            sections[cur] = []
        elif cur:
            sections[cur].append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items()}


REMOTE_RE = re.compile(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?")


@functools.lru_cache(maxsize=None)   # shortcut: 원격 주소가 바뀌면 대시보드를 다시 켜야 반영된다
def repo_url(repo):
    """origin이 GitHub일 때만 웹 주소, 모르면 None."""
    try:
        r = subprocess.run(["git", "-C", str(repo), "remote", "get-url", "origin"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = REMOTE_RE.fullmatch(r.stdout.strip()) if r.returncode == 0 else None
    return f"https://github.com/{m.group(1)}" if m else None


def role_info(maildir, name):
    """역할 파일의 `기본 역할:` 줄과 `## 역할 / 목적` 부분. 없으면 None."""
    text = read(maildir / "roles" / f"{name}.md")
    role = re.search(r"^기본 역할:[ \t]*(\S.*?)[ \t]*$", text, re.M)
    duties = re.search(r"^## 역할 / 목적[ \t]*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    return {"role": role.group(1) if role else None, "duties": (duties.group(1).strip() or None) if duties else None}


def lead_data(maildir):
    """lead.py의 load와 같은 기준 (lead.py가 이 모듈을 import하므로 여기서 부르지 않는다). 모르면 None."""
    try:
        data = json.loads((maildir / "lead.json").read_text(encoding="utf-8"))
        return data if isinstance(data["lead"], str) and isinstance(data["term"], int) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def wait_reason(state, label, delegated):
    """근거가 있을 때만. agent_state의 "직접 확인 필요"는 승인 창을 알아본 경우뿐이다."""
    if state == "waiting" and label == "직접 확인 필요":
        return "승인 대기"
    if state == "limit":
        return "한도 소진"
    if state == "idle" and delegated:
        return f"{', '.join(dict.fromkeys(n for x in delegated for n in x['to']))}의 답장 대기"
    return None


# ── tmux ─────────────────────────────────────────────────────────────────────

def tmux(*args):
    try:
        r = subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=3)
        return r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def tmux_sessions():
    """{세션 이름: 마지막 출력 epoch}"""
    out = tmux("list-windows", "-a", "-F", "#{session_name}\t#{window_activity}")
    res = {}
    for line in (out or "").splitlines():
        name, _, act = line.partition("\t")
        try:
            res[name] = max(res.get(name, 0), int(act))
        except ValueError:
            pass
    return res


def capture(session):
    # '=세션' 뒤 콜론을 꼭 붙인다 (tmux 3.4 대상 파싱 버그, watch.py 주석 참고)
    out = tmux("capture-pane", "-p", "-J", "-t", f"={session}:", "-S", f"-{TAIL_LINES * 3}")
    if out is None:
        return []
    lines = out.rstrip("\n").splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    return lines[-TAIL_LINES:]


def capture_styled(session):
    return tmux("capture-pane", "-p", "-e", "-t", f"={session}:")


def blocked_input(agent, session, state, label, act, lines, now):
    found = input_block(agent["cli"], state, label, act, lines, lambda: capture_styled(session), now)
    return found and {**found, "session": session}


# ── 상태 조립 ────────────────────────────────────────────────────────────────

SESSION_LOGS = SessionLogs()


def activity(repo, maildir, usage, agent, state, label, output_at, msgs, session=None):
    """세션 기록의 활동에 메일과 팀장 변경을 시간순으로 더한다."""
    out = SESSION_LOGS.get(repo, getattr(usage, "mod", None), agent, state, label, output_at, session)
    name = agent["name"]
    extra = [event(m["ts"], "mail", f"{'답장' if m['reply_to'] else '메일'} 보냄 → {', '.join(m['to'])}", mask(m["display_title"] or m["subject"]) or None, message=m["id"])
             for m in msgs if m["from"] == name and m["ts"]]
    lead = lead_data(maildir)
    if lead and lead["lead"] == name and isinstance(lead.get("since"), (int, float)):
        extra.append(event(lead["since"], "lead", "팀장이 됨"))
    # 메일이 많아도 세션 기록의 시작보다 앞선 것이 자리를 채우지 않게, 합친 뒤 최근 것만 남긴다
    out["events"] = sorted(out["events"] + extra, key=lambda e: e["at"], reverse=True)[:SHOW]
    return out


def hide(message):
    """화면에 보일 메일에서 비밀값을 가린다. 메일함의 원본은 그대로다."""
    for key in ("subject", "display_title", "display_summary", "body"):
        if message.get(key):
            message[key] = mask(message[key], prose=True)
    return message


def sent_messages(repo, team, maildir, usage, threads, agents, delivery, sessions):
    """사용자가 보낸 최근 메일이 어디까지 갔는지. 근거가 없는 단계는 "unknown"이며 안 읽음으로 추정하지 않는다."""
    mine = sorted((t for t in threads if t["from"] == SENDER), key=lambda t: int(t["id"][4:]), reverse=True)[:SENT_SHOW]
    out = []
    for t in mine:
        replies = [r for r in t["replies"] if r["from"] in t["to"]]
        reply = min(replies, key=lambda r: int(r["id"][4:]), default=None)
        since = epoch(t["time"])
        read = {"state": "replied", "at": None} if reply else {"state": "unknown", "at": None}
        if not reply and since is not None:
            receipts = []
            for agent in (a for a in agents if a["name"] in t["to"]):
                session = f"{team}/{agent['name']}"
                receipts.append(SESSION_LOGS.receipt(repo, getattr(usage, "mod", None), agent,
                                                     session if session in sessions else None, t["id"], since))
            # 받는 이가 여럿이면 모두에게 근거가 있는 단계만 말한다
            if receipts and len(receipts) == len(t["to"]):
                if all(r for _, r in receipts):
                    read = {"state": "read", "at": max(r for _, r in receipts)}
                elif all(n or r for n, r in receipts):
                    read = {"state": "notified", "at": None}
        out.append({"thread": t["id"], "id": t["id"], "to": t["to"], "title": short_title(t), "time": t["time"],
                    "delivery": {"delivered": True, "notify_failed": any(x["state"] in ("failed", "unknown") for x in delivery.get(t["id"], []))},
                    "read": read, "reply": {"time": reply["time"]} if reply else None})
    return out


def snapshot(repo, team, maildir, usage, thread_id=None, with_activity=False, marks=()):
    now = time.time()
    agents = parse_agents(read(maildir / "agents.conf"))
    msgs = parse_inbox(read(maildir / "inbox.md"))
    needs_attn = [l for l in read(maildir / "NEEDS_ATTN").splitlines() if l.strip()]
    relay_text = read(maildir / "relay.log")
    attn, delivery = parse_attn(needs_attn), parse_relay(relay_text)
    for m in msgs:
        m.update(ts=epoch(m["time"]), attn=attn.get(m["id"], []), delivery=delivery.get(m["id"], []))
    threads = build_threads(msgs, [a["name"] for a in agents])
    # 취소되거나 바뀐 지시는 전달되지 않았어도 사람이 볼 일이 아니다. 답장에 붙은 것은 남긴다
    void = {t["id"] for t in threads if t["work"]["state"] in CHANGED.values()}   # 안내가 전달되지 않은 것은 문제다
    needs_attn = [l for l in needs_attn if l.split(":")[0] not in void]
    # 오래된 스레드는 자르되, 직접 확인이 필요한 것은 잘리지 않게 남긴다
    shown = threads[:60] + [t for t in threads[60:] if any(m["attn"] for m in [t, *t["replies"]])]
    if thread_id:
        selected = next((t for t in threads if t["id"] == thread_id or any(m["id"] == thread_id for m in t["replies"])), None)
        if selected is not None and selected not in shown:
            shown.append(selected)
    # 이전 지시와 새 지시는 서로 눌러 갈 수 있어야 하므로 같이 보낸다 (덧붙인 것의 연결도 따라간다)
    for t in shown:
        linked = {t["work"]["by"], *t["changes"]}
        shown.extend([x for x in threads if x["id"] in linked and x not in shown])
    sessions = tmux_sessions()
    u = usage.get()
    limits = u.get("limits", {}) if isinstance(u, dict) else {}

    sent = sent_messages(repo, team, maildir, usage, threads, agents, delivery, sessions)
    shown.extend(t for t in threads if t["id"] in {x["id"] for x in sent} and t not in shown)

    handoff = read(maildir / "handoff").split()
    lead = (lead_data(maildir) or {}).get("lead")
    out_agents = []
    for a in agents:
        sess = f"{team}/{a['name']}"
        act = sessions.get(sess)
        lines = capture(sess) if act is not None else []
        pending = [{"id": t["id"], "subject": t["subject"], "display_title": t["display_title"], "from": t["from"], "work": t["work"]["state"]}
                   for t in threads if a["name"] in t["missing"] and waiting(t) or unfinished(t, a["name"])]
        working_on = [{"id": t["id"], "subject": t["subject"], "display_title": t["display_title"], "to": t["missing"]}
                      for t in threads if t["from"] == a["name"] and waiting(t)]
        unanswered = [p for p in pending if p["work"] not in ("진행 중", "막힘")]   # 이미 답한 업무는 처리할 메일이 아니다
        state, label = agent_state(a, act, lines, unanswered, limits, now)
        out_agents.append({
            **a, **role_info(maildir, a["name"]), "session": sess, "state": state, "label": label,
            "is_lead": None if lead is None else a["name"] == lead, "wait_reason": wait_reason(state, label, working_on),
            "last_output": act, "tail": [mask(line) for line in lines], "pending": pending,
            "delegated": working_on,
            "input_block": blocked_input(a, sess, state, label, act, lines, now),
            "tokens": (u.get("tokens") or {}).get(a["name"]) if isinstance(u, dict) else None,
            **({"activity": activity(repo, maildir, usage, a, state, label, act, msgs, sess)} if with_activity else {}),
        })
        if with_activity:   # 업무를 하나로 정할 수 있는 활동에만 붙인다. 추정이다
            events = []
            for e in out_agents[-1]["activity"]["events"]:   # 원본은 세션 기록의 캐시라 복사해서 붙인다
                task = task_at(threads, a["name"], e["at"])
                if task:
                    e = {**e, "related": {"id": task["id"], "title": short_title(task)}}
                    if task not in shown:
                        shown.append(task)
                events.append(e)
            out_agents[-1]["activity"] = {**out_agents[-1]["activity"], "events": events}

    duplicates = []
    for number, same in duplicate_work(threads):
        shown.extend(t for t in same if t not in shown)
        duplicates.append({"issue": number, "threads": [{"id": t["id"], "title": short_title(t)} for t in same]})

    checks = check_requests(threads, maildir, marks)
    asked = {x["thread"] for x in checks["checks"]}
    shown.extend([t for t in threads if t["id"] in asked and t not in shown])
    for t in shown:   # 다 쓴 뒤 내보내기 직전에
        for m in (t, *t["replies"]):
            hide(m)
    return {
        "now": now, "team": team, "repo": str(repo), "repo_url": repo_url(repo), "maildir": str(maildir),
        "tmux_ok": tmux("-V") is not None,
        "agents": out_agents,
        "threads": shown,
        "duplicates": duplicates,
        "thread_counts": {"open": sum(map(waiting, threads)), "total": len(threads)},
        "context": parse_context(mask(read(maildir / "context.md"), prose=True)),
        "relay": [mask(line, prose=True) for line in relay_text.splitlines()[-60:]],
        "needs_attn": needs_attn,
        **checks,
        "sent": sent,
        "handoff": handoff[:2] if len(handoff) >= 2 else None,
        "usage": u,
    }


def overview(team_info, marks=()):
    """Return compact local attention data; deliberately does not call Usage.get()."""
    repo, team, maildir = team_info[:3]
    # read()는 못 읽은 파일을 빈 글로 바꾼다. 그대로 두면 읽지 못한 팀이 "확인할 항목 없음"으로 보인다
    if not maildir.is_dir() or any((maildir / f).exists() and not os.access(maildir / f, os.R_OK) for f in ("inbox.md", "NEEDS_ATTN")):
        return {"team": team, "repo": str(repo), "error": "메일함을 읽지 못했습니다", "attention": [], "blocked": [], "checks": [], "threads": [], "agents": [], "sent": []}
    msgs = parse_inbox(read(maildir / "inbox.md"))
    agents = parse_agents(read(maildir / "agents.conf"))
    threads = build_threads(msgs, [a["name"] for a in agents])
    attention = []
    message_ids = {message["id"]: message["time"] for message in msgs}
    thread_by_message = {message["id"]: thread["id"] for thread in threads for message in [thread, *thread["replies"]]}
    for line_no, line in enumerate(read(maildir / "NEEDS_ATTN").splitlines()):
        if not line.strip():
            continue
        match = ATTN_RE.match(line)
        message_id = match.group(1) if match and match.group(1) in message_ids else None
        attention.append({"key": str(line_no), "id": message_id,
                          "thread": thread_by_message.get(message_id), "text": line, "time": message_ids.get(message_id)})
    open_threads = [{"id": t["id"], "subject": t["subject"] or "(제목 없음)", "display_title": t["display_title"],
                     "to": t["missing"], "time": t["time"]}
                    for t in threads if waiting(t)]

    now = time.time()
    sessions = tmux_sessions()
    human = []
    for a in agents:
        sess = f"{team}/{a['name']}"
        act = sessions.get(sess)
        lines = capture(sess) if act is not None else []
        pending = [{"id": t["id"], "subject": t["subject"]} for t in threads if a["name"] in t["missing"] and waiting(t)]
        state, label = agent_state(a, act, lines, pending, {}, now)
        block = blocked_input(a, sess, state, label, act, lines, now)
        if not block or block["kind"] == "typed":
            continue
        human.append({"name": a["name"], "cli": a["cli"], "label": label if block["kind"] == "approval" else block["text"],
                      "session": sess, "input_block": block})
    usage = team_info[3] if len(team_info) > 3 else None   # Usage.get()은 부르지 않는다
    delivery = parse_relay(read(maildir / "relay.log"))
    return {"team": team, "repo": str(repo), "attention": attention, "blocked": blocked_work(threads), **check_requests(threads, maildir, marks),
            "threads": open_threads, "agents": human,
            "sent": sent_messages(repo, team, maildir, usage, threads, agents, delivery, sessions)}


def report_snapshot(team_info, repo_sources=None, now=None):
    """Build one bounded report snapshot without usage or tmux access."""
    if __package__ and "." in __package__:
        from ..reports.engine import build
    else:
        from reports.engine import build
    return build(sys.modules[__name__], team_info, repo_sources, now)


def datasets(team_info, repo_sources=None, now=None):
    """Return the nine Agent Team report datasets from a single maildir read."""
    return report_snapshot(team_info, repo_sources, now)["datasets"]


def mail_message(team_info, message_id):
    """Find one exact source message, including messages outside the 60-thread view."""
    if __package__ and "." in __package__:
        from ..reports.engine import find_mail
    else:
        from reports.engine import find_mail
    found = find_mail(sys.modules[__name__], team_info[2], message_id)
    return found and hide(found)


def project(team, marks=()):
    """홈 카드 한 장. 한 팀을 읽지 못해도 나머지 팀은 보이게 오류를 카드에 담는다."""
    out = {"team": team[1], "repo": str(team[0])}
    try:
        s = snapshot(*team, marks=marks)
    except Exception as e:
        return {**out, "error": repr(e)}
    states = [a["state"] for a in s["agents"]]
    return {**out, "agents": len(states), "busy": states.count("busy"), "limited": states.count("limit"),
            "open": s["thread_counts"]["open"], "needs_attn": len(s["needs_attn"]), "checks": len(s["checks"])}


def load_teams(repos, team):
    """{팀 이름: (repo, team, maildir)}. repo가 여럿이면 팀 이름은 폴더명이다 (환경변수 TEAM도 쓰지 않는다)."""
    if len(repos) < 2:
        found = [resolve(repos[0] if repos else None, team)]
    elif team:
        sys.exit("--team 은 --repo 가 하나일 때만 쓸 수 있습니다.")
    else:
        found = [resolve(r, Path(r).expanduser().resolve().name) for r in repos]
    teams = {}
    for t in found:
        if t[1] in teams:   # tmux 세션 이름(<팀>/<에이전트>)도 겹쳐서 구분할 수 없다
            sys.exit(f"팀 이름이 겹칩니다: {t[1]} ({teams[t[1]][0]}, {t[0]})")
        teams[t[1]] = t
    return teams


def scan_teams(folders, repos=()):
    """폴더 아래 1~2단계 깊이의 프로젝트와 repos 폴더 자체에 있는 메일함 -> [(repo, team, maildir)]"""
    found = {}
    mail = (".agent-mail", ".agent-mail-?*")
    places = [(f, f"{depth}{name}") for f in folders for depth in ("*/", "*/*/") for name in mail]
    for folder, pattern in places + [(Path(r), name) for r in repos for name in mail]:
        for d in sorted(folder.glob(pattern)):
            if os.path.isdir(d):
                repo = d.parent.resolve()   # 링크로 들어와도 같은 팀으로 본다 (_resolve.sh 와 같은 규칙)
                found[repo / d.name] = (repo, d.name.removeprefix(".agent-mail-") if d.name != ".agent-mail" else repo.name, repo / d.name)
    return list(found.values())


REFRESH_LOCK = threading.Lock()   # 탐색 스레드와 등록 요청이 겹치지 않게


def refresh(teams, folders, fixed, clashes, registry=None):
    """teams를 찾은 결과에 맞춘다. 그대로 있는 팀의 항목은 건드리지 않고, fixed(--repo로 준 팀)는 빼지 않는다."""
    with REFRESH_LOCK:
        _refresh(teams, folders, fixed, clashes, registry)


def _refresh(teams, folders, fixed, clashes, registry):
    repos, unread = [], False
    if registry:
        try:
            repos = [p["canonical_path"] for p in registry.load()["projects"]]   # 보관한 것도. 알림을 놓치지 않게
        except Exception as e:
            unread = True
            print(f"등록 정보를 읽지 못해 이미 연결한 팀은 그대로 둡니다: {e}", file=sys.stderr, flush=True)
    found = scan_teams(folders, repos)
    maildirs = {t[2] for t in found}
    # 등록 정보를 못 읽은 차례에는 메일함이 실제로 없어진 팀만 뺀다
    for name in [n for n, t in teams.items() if n not in fixed and t[2] not in maildirs and not (unread and t[2].is_dir())]:
        print(f"팀 빠짐: {name} ({teams.pop(name)[2]})", flush=True)
    for t in found:
        if t[1] not in teams:
            # 찾았다는 이유만으로 남의 폴더에 있는 코드를 실행하지 않는다. usage.py는 이 저장소 것을 쓴다
            teams[t[1]] = (*t, Usage(*t, HERE.parent / "scripts" / "agent-team"))
            print(f"팀 {t[1]} ({t[2]})", flush=True)
        elif teams[t[1]][2] != t[2] and t[2] not in clashes:   # tmux 세션 이름도 겹쳐서 구분할 수 없다
            clashes.add(t[2])
            print(f"팀 이름이 겹쳐서 뺍니다: {t[1]} ({t[2]}, 이미 있는 팀: {teams[t[1]][2]})", file=sys.stderr, flush=True)


def keep_scanning(*args):
    while True:
        time.sleep(SCAN_SEC)
        try:
            refresh(*args)
        except Exception as e:   # 한 번 실패해도 다음 차례에 다시 찾는다
            print(f"프로젝트 찾기 실패: {e!r}", file=sys.stderr, flush=True)
