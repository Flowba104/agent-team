"""Build deterministic report datasets from one Agent Team mail snapshot."""

import math
import re
import time
from datetime import date, datetime, timedelta, timezone
from collections import Counter, defaultdict

KST = timezone(timedelta(hours=9))


def _messages(agent_team, maildir):
    parsed = agent_team.parse_inbox(agent_team.read(maildir / "inbox.md"))
    msgs, by_id = [], {}
    for message in parsed:
        mid = message["id"]
        if mid in by_id:
            continue
        copy = {**message, "_source_reply_to": message["reply_to"], "ts": agent_team.epoch(message["time"]),
                "attn": [], "delivery": []}
        by_id[mid] = copy
        msgs.append(copy)

    for message in msgs:
        if message["reply_to"] not in by_id:
            message["reply_to"] = None

    order = {message["id"]: i for i, message in enumerate(msgs)}
    done = set()
    for message in msgs:
        if message["id"] in done:
            continue
        path, at = [], {}
        current = message["id"]
        while current and current not in done:
            if current in at:
                cycle = path[at[current]:]
                root = min(cycle, key=order.__getitem__)
                by_id[root]["reply_to"] = None
                break
            at[current] = len(path)
            path.append(current)
            current = by_id[current]["reply_to"]
        done.update(path)

    relay = agent_team.parse_relay(agent_team.read(maildir / "relay.log"))
    attention = [line for line in agent_team.read(maildir / "NEEDS_ATTN").splitlines() if line.strip()]
    attn_by_id = agent_team.parse_attn(attention)
    for message in msgs:
        message["attn"] = attn_by_id.get(message["id"], [])
        message["delivery"] = relay.get(message["id"], [])
    names = [a["name"] for a in agent_team.parse_agents(agent_team.read(maildir / "agents.conf"))]
    return msgs, agent_team.build_threads(msgs, names), attention, relay


def _iso(message):
    if message.get("ts") is None:
        return None
    try:
        return datetime.fromtimestamp(message["ts"], KST).strftime("%Y-%m-%dT%H:%M+09:00")
    except (ValueError, OverflowError, OSError):
        return None


def _kst_iso(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.astimezone()
        return parsed.astimezone(KST).strftime("%Y-%m-%dT%H:%M+09:00")
    except (ValueError, OverflowError, OSError):
        return None


def _median(values):
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return None
    mid = n // 2
    return ordered[mid] if n % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def build(agent_team, team_info, repo_sources=None, now=None):
    """Return datasets, source availability, and the exact mail evidence index."""
    repo, team, maildir = team_info[:3]
    now = time.time() if now is None else now
    repo_sources = repo_sources or {}
    relay_available = (maildir / "relay.log").is_file()
    attn_available = (maildir / "NEEDS_ATTN").is_file()
    msgs, threads, attention, relay = _messages(agent_team, maildir)
    by_id = {message["id"]: message for message in msgs}
    configured = [agent["name"] for agent in agent_team.parse_agents(agent_team.read(maildir / "agents.conf"))]
    names = list(configured)
    for message in msgs:
        for name in [message["from"], *message["to"]]:
            if name and name not in names:
                names.append(name)

    sent, received = Counter(), Counter()
    reply_minutes = defaultdict(list)
    first_responses = {}
    for message in msgs:
        if message["from"]:
            sent[message["from"]] += 1
        for recipient in set(message["to"]):
            received[recipient] += 1
        parent = by_id.get(message["reply_to"])
        if (parent and message["from"] in parent["to"] and parent["ts"] is not None
                and message["ts"] is not None):
            delta = (message["ts"] - parent["ts"]) / 60
            if delta >= 0 and message["from"]:
                key = (parent["id"], message["from"])
                first_responses[key] = min(delta, first_responses.get(key, delta))
    for (_, actor), delta in first_responses.items():
        reply_minutes[actor].append(delta)

    reply_agents = [name for name in names if reply_minutes.get(name)]
    medians = [_median(reply_minutes[name]) for name in reply_agents]
    maxima = [max(reply_minutes[name]) for name in reply_agents]

    wait_rows, wait_refs, open_rows, open_refs = [], [], [], []
    wait_durations, wait_message_refs = [], []
    for thread in threads:
        if not agent_team.waiting(thread):
            continue
        root = by_id[thread["id"]]
        missing = list(dict.fromkeys(thread["missing"]))
        duration = None
        if root["ts"] is not None and now >= root["ts"]:
            duration = math.floor((now - root["ts"]) / 60)
        refs = [root["id"]]
        open_rows.append({"subject": root["subject"] or "(제목 없음)", "owner": ", ".join(missing), "state": "답장 대기"})
        open_refs.append(refs)
        for recipient in missing:
            wait_rows.append({"from": root["from"], "to": recipient, "subject": root["subject"] or "(제목 없음)", "minutes": duration})
            wait_refs.append(refs)
            if duration is not None:
                wait_durations.append(duration)
                wait_message_refs.extend(refs)

    relay_items = [event for events in relay.values() for event in events]
    failures = [(mid, event) for mid, events in relay.items() for event in events if event["state"] == "failed"]
    attn_lines = []
    for line in attention:
        match = agent_team.ATTN_RE.match(line)
        mid = match.group(1) if match and match.group(1) in by_id else None
        attn_lines.append({"text": line, "ref": mid})

    daily_mail, daily_commits = Counter(), Counter()
    events = []
    for message in msgs:
        ts = _iso(message)
        if ts:
            daily_mail[ts[:10]] += 1
            target = ", ".join(message["to"])
            events.append({"ts": ts, "actor": message["from"], "target": target or None,
                           "type": "reply" if message["reply_to"] else "delegate",
                           "label": message["subject"] or "(제목 없음)", "ref": message["id"]})
    for mid, event in failures:
        relay_ts = _kst_iso(event["time"].replace(" ", "T")) if isinstance(event.get("time"), str) else None
        if relay_ts:
            events.append({"ts": relay_ts, "actor": None, "target": event["to"], "type": "fail",
                           "label": f"relay 자동 배달 실패 · {event['to'] or '수신자 미상'}", "ref": mid if mid in by_id else None})
    for item in attn_lines:
        message = by_id.get(item["ref"])
        ts = _iso(message) if message else None
        if ts:
            event = {"ts": ts, "actor": message["from"], "target": None, "type": "attn", "label": item["text"][:80]}
            if item["ref"]:
                event["ref"] = item["ref"]
            events.append(event)

    commits_src = repo_sources.get("commits") or {"items": [], "error": "저장소 기록을 읽지 못했습니다"}
    commits = commits_src.get("items") or []
    for commit in commits:
        ts = commit.get("time", "")
        normalized_ts = _kst_iso(ts)
        if normalized_ts:
            ts = normalized_ts
            daily_commits[ts[:10]] += 1
            events.append({"ts": ts, "actor": None, "target": None, "type": "commit",
                           "label": commit.get("subject") or commit.get("hash", "")[:12],
                           "ref": f"commit:{commit['hash']}"})

    issues_src = repo_sources.get("issues") or {"issues": [], "error": "GitHub 이슈를 읽지 못했습니다"}
    # 저장소나 원격이 없는 것은 오류가 아니지만 0개로 세면 안 된다
    no_issues = issues_src.get("status") in ("no_repo", "no_remote", "not_connected")
    no_commits = commits_src.get("status") == "no_repo"
    issues = issues_src.get("issues") or []
    issue_rows, issue_refs = [], []
    for issue in issues:
        number = issue.get("number")
        if not isinstance(number, int) or number < 1:
            continue
        issue_ref = f"issue:#{number}"
        related = [message["id"] for message in msgs
                   if re.search(rf"(?<![\w])#{number}(?!\d)", f"{message['subject']}\n{message['body']}")]
        issue_rows.append({"num": f"#{number}", "title": issue.get("title") or "(제목 없음)",
                           "state": "닫힘" if str(issue.get("state", "OPEN")).upper() == "CLOSED" else "열림"})
        issue_refs.append([issue_ref, *related])
        created = _kst_iso(issue.get("created_at"))
        if created:
            events.append({"ts": created, "actor": None, "target": None,
                           "type": "issue_open",
                           "label": issue.get("title") or f"#{number}", "ref": issue_ref})
        closed = _kst_iso(issue.get("closed_at"))
        if closed:
            events.append({"ts": closed, "actor": None, "target": None, "type": "issue_close",
                           "label": issue.get("title") or f"#{number}", "ref": issue_ref})
    # 첫 메일부터 오늘까지. 팀이 생기기 전의 커밋과 이슈는 원본 저장소의 이력이라 뺀다
    today = datetime.fromtimestamp(now, KST).date()
    last = max([today, *map(date.fromisoformat, daily_mail)])
    first = min(map(date.fromisoformat, daily_mail), default=last - timedelta(days=13))
    first = max(first, last - timedelta(days=365))   # shortcut: 1년까지만 그린다, 더 긴 팀이 생기면 주 단위로 묶는다
    days = [str(first + timedelta(days=i)) for i in range((last - first).days + 1)]
    events = [event for event in events if event["ts"][:10] >= days[0]]
    events.sort(key=lambda event: event["ts"])

    # 조회 한도에 걸렸으면 가장 오래된 커밋의 날까지는 다 읽지 못했다. 0으로 적지 않는다
    unread = min(daily_commits, default="") if commits_src.get("truncated") else ""
    activity_series = [{"name": "메일", "unit": "건", "data": [daily_mail[day] for day in days]}]
    if commits_src.get("error") is None and not no_commits:
        activity_series.append({"name": "커밋", "unit": "건", "data": [None if day <= unread else daily_commits[day] for day in days]})

    edge_refs = defaultdict(list)
    for message in msgs:
        if message["reply_to"]:
            continue
        for recipient in message["to"]:
            if recipient and recipient != message["from"]:
                edge_refs[(message["from"], recipient)].append(message["id"])
    graph = {"kind": "graph", "nodes": [{"id": name, "label": name, "tone": "neutral"} for name in names],
             "edges": [{"from": source, "to": target, "label": f"{len(refs)}건", "weight": len(refs), "refs": refs}
                       for (source, target), refs in edge_refs.items()]}

    issue_available = issues_src.get("error") is None and not no_issues
    issue_dataset = {"kind": "table", "available": issue_available,
                     "columns": [{"key": "num", "label": "이슈"}, {"key": "title", "label": "제목"}, {"key": "state", "label": "상태"}],
                     "rows": issue_rows, "row_refs": issue_refs}
    if not issue_available:
        issue_dataset["reason"] = str(issues_src["error"] or "GitHub 저장소 없음")[:240]

    metric_values = {"total_mail_count": {"value": len(msgs), "unit": "건", "refs": []}}
    if relay_available:
        metric_values["failed_delivery_count"] = {"value": len(failures), "unit": "건",
                                                   "refs": [mid for mid, _ in failures if mid in by_id]}
    if wait_durations:
        metric_values["average_wait_min"] = {"value": round(sum(wait_durations) / len(wait_durations), 1),
                                              "unit": "분", "refs": list(dict.fromkeys(wait_message_refs))}
        longest = max(wait_durations)
        longest_refs = []
        for row, row_refs in zip(wait_rows, wait_refs):
            if row["minutes"] == longest:
                longest_refs.extend(row_refs)
        metric_values["longest_wait_min"] = {"value": longest, "unit": "분",
                                              "refs": list(dict.fromkeys(longest_refs))}
    if issue_available:
        metric_values["open_issues"] = {"value": sum(row["state"] == "열림" for row in issue_rows), "unit": "개",
                                         "refs": [refs[0] for refs, row in zip(issue_refs, issue_rows) if row["state"] == "열림"]}

    datasets = {
        "msg_counts_by_agent": {"kind": "series", "labels": names,
                                "series": [{"name": "보낸 메일", "unit": "건", "data": [sent[name] for name in names]},
                                           {"name": "받은 메일", "unit": "건", "data": [received[name] for name in names]}]},
        "reply_time_by_agent": {"kind": "series", "labels": reply_agents,
                                "series": [{"name": "답장 시간 중앙값", "unit": "분", "data": medians},
                                           {"name": "최장", "unit": "분", "data": maxima}]},
        "daily_activity": {"kind": "series", "labels": days, "series": activity_series},
        "waiting_pairs": {"kind": "table", "columns": [{"key": "from", "label": "기다리는 쪽"},
                                                           {"key": "to", "label": "답할 쪽"},
                                                           {"key": "subject", "label": "메일"},
                                                           {"key": "minutes", "label": "대기", "unit": "분"}],
                          "rows": wait_rows, "row_refs": wait_refs},
        "open_threads": {"kind": "table", "columns": [{"key": "subject", "label": "제목"},
                                                          {"key": "owner", "label": "담당"},
                                                          {"key": "state", "label": "상태"}],
                          "rows": open_rows, "row_refs": open_refs},
        "timeline_events": {"kind": "events", "items": events},
        "delegation_graph": graph,
        "issue_status": issue_dataset,
        "key_metrics": {"kind": "metrics", "values": metric_values},
    }
    availability = {"mail": {"state": "available", "count": len(msgs)},
                    "relay": {"state": "available" if relay_available else "unavailable",
                              "count": len(relay_items) if relay_available else None},
                    "needs_attn": {"state": "available" if attn_available else "unavailable",
                                   "count": len(attn_lines) if attn_available else None},
                    "commits": {"state": "none" if no_commits else "available" if commits_src.get("error") is None else "unavailable",
                                "count": len(commits) if commits_src.get("error") is None and not no_commits else None,
                                "error": commits_src.get("error")},
                    "issues": {"state": "none" if no_issues else "available" if issue_available else "unavailable",
                               "count": len(issues) if issue_available else None, "error": issues_src.get("error")}}
    return {"team": team, "repo": str(repo), "datasets": datasets, "mails": by_id,
            "agents": configured, "availability": availability,
            "sources": {"relay": relay_items, "needs_attn": attn_lines}}


def calculated_blocks(snapshot):
    datasets, availability = snapshot["datasets"], snapshot["availability"]
    if availability["mail"]["count"] == 0:
        return []
    blocks = []
    if datasets["msg_counts_by_agent"]["labels"]:
        blocks.append({"type": "bar_chart", "id": "mail-by-agent", "data_ref": "msg_counts_by_agent",
                       "caption": "에이전트별 메일 수"})
    if datasets["reply_time_by_agent"]["labels"]:
        blocks.append({"type": "bar_chart", "id": "reply-time", "data_ref": "reply_time_by_agent",
                       "caption": "답장 시간 중앙값과 최장"})
    if datasets["daily_activity"]["labels"]:
        blocks.append({"type": "line_chart", "id": "daily-activity", "data_ref": "daily_activity",
                       "caption": "날짜별 메일·커밋 (KST)"})
    if datasets["waiting_pairs"]["rows"]:
        blocks.append({"type": "table", "id": "waiting-pairs", "data_ref": "waiting_pairs", "caption": "답장을 기다리는 수신자"})
    if datasets["open_threads"]["rows"]:
        blocks.append({"type": "table", "id": "open-threads", "data_ref": "open_threads", "caption": "미완료 메일 스레드"})
    if datasets["timeline_events"]["items"]:
        blocks.append({"type": "timeline", "id": "timeline", "data_ref": "timeline_events", "caption": "메일함·저장소 이벤트 (KST)"})
    if datasets["delegation_graph"]["nodes"]:
        blocks.append({"type": "dependency_graph", "id": "delegation-graph", "data_ref": "delegation_graph",
                       "caption": "실제 메일 수신 관계"})
    if availability["issues"]["state"] == "available":
        blocks.append({"type": "table", "id": "issue-status", "data_ref": "issue_status", "caption": "저장소 이슈 상태"})
    return blocks


def find_mail(agent_team, maildir, message_id):
    msgs, threads, _, _ = _messages(agent_team, maildir)
    message = next((item for item in msgs if item["id"] == message_id), None)
    if message is None:
        return None
    root_id = next((thread["id"] for thread in threads
                    if thread["id"] == message_id or any(reply["id"] == message_id for reply in thread["replies"])), None)
    result = {**message, "reply_to": message.get("_source_reply_to"), "thread_id": root_id}
    result.pop("_source_reply_to", None)
    return result
