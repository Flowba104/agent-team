"""python3 dashboard/test_report_engine.py"""

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import modules.agent_team as agent_team
from reports.validation import validate_report


class ReportDatasetTests(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmp_ctx.name)
        self.maildir = self.tmp / ".agent-mail"
        self.maildir.mkdir(exist_ok=True)
        (self.maildir / "agents.conf").write_text("main-gpt:codex:gpt\ncode1:claude:sonnet\ncode2:claude:sonnet\n")
        (self.maildir / "inbox.md").write_text("""## MSG-0001
From: main-gpt
To: code1, code2, code1
Subject: 두 사람에게 요청
Time: 2026-12-20 09:00

원본 요청 내용입니다.

---
## MSG-0002
From: code1
To: main-gpt
Reply-To: MSG-0001
Subject: Re: 두 사람에게 요청
Time: 2026-12-20 09:30

code1의 답장입니다.

---
## MSG-0006
From: code1
To: main-gpt
Reply-To: MSG-0001
Subject: Re: 두 사람에게 요청
Time: 2026-12-20 09:40

같은 수신자의 반복 답장입니다.

---
## MSG-0001
From: ghost
To: wrong
Subject: duplicate ID must be ignored
Time: 2026-12-20 10:00

중복 원문은 계산에서 제외합니다.

---
## MSG-0003
From: code2
To: main-gpt
Reply-To: MSG-9999
Subject: orphan answer
Time: 2026-12-20 10:05

고아 답장은 자체 스레드로 보존합니다.

---
## MSG-0004
From: main-gpt
To: code1
Subject: 잘못된 시각
Time: yesterday

시각이 잘못된 메일입니다.

---
## MSG-0005
From: code1
To: main-gpt
Reply-To: MSG-0004
Subject: Re: 잘못된 시각
Time: 2026-12-20 10:10

부모 시각이 없어 응답시간에서 제외합니다.

---
""")
        (self.maildir / "relay.log").write_text("[2026-12-20 09:01:00] MSG-0001 =team/code1:에게 tmux send-keys 타임아웃 (자동 배달 실패)\n")
        (self.maildir / "NEEDS_ATTN").write_text("MSG-0001: 사람 결정 필요\n알 수 없는 줄\n")
        self.team = (self.tmp, "alpha", self.maildir, None)
        self.repo_sources = {
            "commits": {"items": [{"hash": "abcdef012345", "time": "2026-12-20T10:30:00+09:00", "subject": "dashboard report"}], "error": None},
            "issues": {"issues": [{"number": 14, "title": "보고서 데이터", "url": "https://github.com/a/b/issues/14",
                                     "created_at": "2026-12-20T10:20:00+09:00"}], "error": None},
        }

    def tearDown(self):
        self.tmp_ctx.cleanup()

    def test_builds_nine_real_datasets_and_keeps_partial_waiter(self):
        result = agent_team.report_snapshot(self.team, self.repo_sources, now=agent_team.epoch("2026-12-20 11:00"))
        datasets = result["datasets"]
        self.assertEqual(set(datasets), {"msg_counts_by_agent", "reply_time_by_agent", "daily_activity", "waiting_pairs",
                                         "open_threads", "timeline_events", "delegation_graph", "issue_status", "key_metrics"})
        waiting = datasets["waiting_pairs"]["rows"]
        row = next(r for r in waiting if r["subject"] == "두 사람에게 요청")
        self.assertEqual((row["from"], row["to"]), ("main-gpt", "code2"))
        self.assertEqual(row["minutes"], 120)
        self.assertNotIn("중복 원문은 계산에서 제외합니다.", result["mails"]["MSG-0001"]["body"])
        self.assertIn("MSG-0003", result["mails"])
        self.assertEqual(datasets["reply_time_by_agent"]["labels"], ["code1"])
        self.assertEqual(datasets["reply_time_by_agent"]["series"][0]["data"], [30])
        self.assertEqual(len(datasets["timeline_events"]["items"]), 9)
        self.assertEqual(datasets["issue_status"]["rows"][0]["num"], "#14")
        self.assertEqual(datasets["daily_activity"]["series"][-1]["name"], "커밋")

    def test_missing_repo_sources_are_unavailable_not_zero_rows(self):
        result = agent_team.report_snapshot(self.team, {
            "commits": {"items": [], "error": "git unavailable"},
            "issues": {"issues": [], "error": "gh unavailable"},
        }, now=0)
        self.assertEqual(result["availability"]["commits"]["state"], "unavailable")
        self.assertEqual(result["availability"]["issues"]["state"], "unavailable")
        self.assertNotIn("커밋", [x["name"] for x in result["datasets"]["daily_activity"]["series"]])
        self.assertFalse(result["datasets"]["issue_status"]["available"])
        self.assertFalse(any(x["type"].startswith("issue_") or x["type"] == "commit"
                             for x in result["datasets"]["timeline_events"]["items"]))

    def activity(self, times, now, truncated=False):
        commits = {"items": [{"hash": "abcdef0", "time": t, "subject": t} for t in times], "error": None, "truncated": truncated}
        datasets = agent_team.report_snapshot(self.team, {"commits": commits}, now=datetime.fromisoformat(now).timestamp())["datasets"]
        daily = datasets["daily_activity"]
        return daily["labels"], daily["series"][0]["data"], daily["series"][1]["data"], datasets["timeline_events"]["items"]

    def test_daily_activity_starts_at_first_mail_in_kst_without_gaps(self):
        days, mail, commits, events = self.activity(
            ["2026-10-01T10:00:00+09:00", "2026-12-19T14:59:00Z", "2026-12-21T15:30:00Z"], "2026-12-23T01:00+09:00")
        self.assertEqual(days, ["2026-12-20", "2026-12-21", "2026-12-22", "2026-12-23"])   # 23일 01시(KST)는 UTC로 아직 22일이다
        self.assertEqual((sum(mail) > 0, mail[1:], commits), (True, [0, 0, 0], [0, 0, 1, 0]))
        commit, = [e for e in events if e["type"] == "commit"]   # 첫 메일 전의 커밋은 타임라인에도 없다
        self.assertEqual(commit["ts"], "2026-12-22T00:30+09:00")

    def test_daily_activity_marks_unread_commit_days(self):
        _, _, commits, _ = self.activity(["2026-12-21T10:00:00+09:00", "2026-12-22T10:00:00+09:00"], "2026-12-22T12:00+09:00", truncated=True)
        self.assertEqual(commits, [None, None, 1])

    def test_daily_activity_defaults_to_fourteen_days(self):
        (self.maildir / "inbox.md").write_text("## MSG-0001\nFrom: a\nTo: b\nSubject: s\nTime: yesterday\n\nb\n\n---\n")
        days, _, commits, _ = self.activity(["2026-12-10T10:00:00+09:00", "2026-12-01T10:00:00+09:00"], "2026-12-23T12:00+09:00")
        self.assertEqual((len(days), days[0], days[-1], sum(commits)), (14, "2026-12-10", "2026-12-23", 1))

    def test_disconnected_github_is_not_zero_issues(self):
        for status in ("no_repo", "no_remote", "not_connected"):
            result = agent_team.report_snapshot(self.team, {"issues": {"issues": [], "error": None, "status": status}}, now=0)
            self.assertEqual(result["availability"]["issues"], {"state": "none", "count": None, "error": None})
            self.assertFalse(result["datasets"]["issue_status"]["available"])

    def test_replaced_request_is_not_waiting(self):
        (self.maildir / "inbox.md").write_text("## MSG-0001\nFrom: main\nTo: code1\nSubject: 옛\nTime: 2026-12-20 10:00\n\nb\n\n---\n"
                                               "## MSG-0002\nFrom: main\nTo: code1\nSubject: 새\nTime: 2026-12-20 11:00\n\n대체: MSG-0001\n\n---\n")
        rows = agent_team.report_snapshot(self.team, {}, now=0)["datasets"]["open_threads"]["rows"]
        self.assertEqual([r["subject"] for r in rows], ["새"])

    def test_missing_repository_has_no_commit_series(self):
        result = agent_team.report_snapshot(self.team, {"commits": {"items": [], "error": None, "status": "no_repo"}}, now=0)
        self.assertEqual(result["availability"]["commits"], {"state": "none", "count": None, "error": None})
        self.assertEqual([s["name"] for s in result["datasets"]["daily_activity"]["series"]], ["메일"])

    def test_empty_team_returns_empty_datasets(self):
        (self.maildir / "inbox.md").write_text("")
        (self.maildir / "agents.conf").write_text("")
        result = agent_team.report_snapshot(self.team, {"commits": {"items": [], "error": "missing"},
                                                        "issues": {"issues": [], "error": "missing"}}, now=1)
        self.assertEqual(result["mails"], {})
        self.assertEqual(result["datasets"]["msg_counts_by_agent"]["labels"], [])
        self.assertEqual(result["datasets"]["waiting_pairs"]["rows"], [])


class ReportValidatorTests(unittest.TestCase):
    def setUp(self):
        base = Path(__file__).resolve().parent / "design-ref" / "report-samples"
        self.invalid = json.loads((base / "report-invalid.json").read_text())
        self.datasets = json.loads((base / "datasets.json").read_text())
        self.mails = json.loads((base / "mails.json").read_text())
        self.agents = ["main-claude", "main-gpt", "code1", "code2"]

    def test_report_invalid_server_blocks_and_warnings(self):
        result = validate_report(self.invalid["blocks"], self.datasets, self.mails, self.agents)
        accepted = {block["id"]: block for block in result["blocks"]}
        self.assertNotIn("x4", accepted)
        self.assertNotIn("x5", accepted)
        self.assertNotIn("x6", accepted)
        self.assertNotIn("x7", accepted)
        self.assertIn("x5", result["rejected"])
        self.assertRegex(" ".join(result["warnings"].get("x4", [])), r"경로|토큰")
        self.assertRegex(" ".join(result["rejected"].get("x4", [])), r"근거")
        self.assertRegex(" ".join(result["warnings"].get("x5", [])), r"숫자")
        self.assertRegex(" ".join(result["rejected"].get("x5", [])), r"인용")
        self.assertRegex(" ".join(result["rejected"].get("x6", [])), r"없는 근거")
        self.assertRegex(" ".join(result["rejected"].get("x7", [])), r"상태|담당")
        self.assertNotIn("/home/", json.dumps(result["blocks"]))
        self.assertNotIn("sk-ant-", json.dumps(result["blocks"]))

    def test_rejects_unknown_fields_missing_data_ref_and_oversized_diagram(self):
        bad = [
            {"type": "text", "id": "a", "md": "safe", "onclick": "alert(1)"},
            {"type": "bar_chart", "id": "b", "data_ref": "missing"},
            {"type": "diagram", "id": "c", "nodes": [{"id": str(i), "label": "n"} for i in range(41)], "edges": []},
        ]
        result = validate_report(bad, self.datasets, self.mails, self.agents)
        self.assertEqual(result["blocks"], [])
        self.assertEqual(set(result["rejected"]), {"a", "b", "c"})

    def test_replaces_only_server_metrics_and_accepts_mail_ref_prefix(self):
        block = {"type": "text", "id": "metric", "md": "{{m:key_metrics.longest_wait_min}}", "refs": ["mail:MSG-0034"]}
        result = validate_report([block], self.datasets, self.mails, self.agents)
        got = result["blocks"][0]
        self.assertEqual(got["id"], "metric")
        self.assertIn("395", got["md"])
        self.assertIn("MSG-0034", got["refs"])

    def test_typed_mail_refs_match_waiting_state_and_output_quotes_are_cleaned(self):
        task = {"type": "task_list", "id": "done", "items": [{"text": "요청이 끝났습니다.", "owner": "code1",
                "status": "done", "refs": ["mail:MSG-0001"],
                "evidence": [{"ref": "mail:MSG-0001", "quote": "원본 요청 내용입니다."}]}]}
        datasets = dict(self.datasets)
        datasets["waiting_pairs"] = {**datasets["waiting_pairs"], "row_refs": [["MSG-0001"]]}
        mails = {**self.mails, "MSG-0001": {"body": "원본 요청 내용입니다."}}
        result = validate_report([task], datasets, mails, self.agents)
        self.assertIn("done", result["rejected"])
        self.assertRegex(" ".join(result["rejected"]["done"]), r"열린 답장 대기")

        quote = "원본 문장은 /home/demo/private.txt 경로를 알려줍니다."
        mail = {"MSG-0001": {"body": quote}}
        block = {"type": "text", "id": "quote", "md": quote, "refs": ["MSG-0001"],
                 "evidence": [{"ref": "MSG-0001", "quote": quote}]}
        clean = validate_report([block], self.datasets, mail, self.agents)
        self.assertEqual(len(clean["blocks"]), 1)
        self.assertNotIn("/home/demo/", json.dumps(clean["blocks"]))
        self.assertNotIn("/home/demo/", json.dumps(clean["blocks"][0]["evidence"]))

    def test_sanitizes_url_html_path_and_token_in_matched_quote(self):
        quote = "원문에 https://example.com/private, <b>비공개</b>, /home/demo/private.txt, sk-ant-abcdefghijklmnopqrstuvwxyz가 있습니다."
        mail = {"MSG-0001": {"body": quote}}
        block = {"type": "text", "id": "safe-quote", "md": "원문 인용을 확인했습니다.", "refs": ["MSG-0001"],
                 "evidence": [{"ref": "MSG-0001", "quote": quote}]}
        result = validate_report([block], self.datasets, mail, self.agents)
        self.assertEqual(len(result["blocks"]), 1)
        output = json.dumps(result["blocks"], ensure_ascii=False)
        for forbidden in ("https://", "example.com", "<b>", "/home/demo/", "sk-ant-"):
            self.assertNotIn(forbidden, output)

    def test_rejects_unavailable_metric_reference_after_server_replacement(self):
        datasets = dict(self.datasets)
        datasets["key_metrics"] = {"kind": "metrics", "values": {
            "secret": {"value": 3, "unit": "건", "refs": ["MSG-9999"]}}}
        block = {"type": "text", "id": "bad-metric", "md": "{{m:key_metrics.secret}}"}
        result = validate_report([block], datasets, self.mails, self.agents)
        self.assertIn("bad-metric", result["rejected"])
        self.assertRegex(" ".join(result["rejected"]["bad-metric"]), r"근거가 없습니다")

    def test_accepts_all_ten_whitelisted_schemas_with_grounded_claims(self):
        quote = "결정 전까지 단어장 저장은 멈춘다."
        evidence = [{"ref": "MSG-0034", "quote": quote}]
        ref = ["MSG-0034"]
        blocks = [
            {"type": "text", "id": "text", "md": "저장이 멈췄습니다.", "refs": ref, "evidence": evidence},
            {"type": "summary", "id": "summary", "lead": "저장이 멈췄습니다.", "refs": ref, "evidence": evidence,
             "points": [{"text": "결정을 기다립니다.", "refs": ref, "evidence": evidence}]},
            {"type": "table", "id": "table", "data_ref": "waiting_pairs"},
            {"type": "bar_chart", "id": "bar", "data_ref": "msg_counts_by_agent"},
            {"type": "line_chart", "id": "line", "data_ref": "daily_activity"},
            {"type": "timeline", "id": "timeline", "data_ref": "timeline_events"},
            {"type": "task_list", "id": "tasks", "items": [{"text": "플래시카드 진행", "owner": "code2", "status": "todo",
                  "refs": ["MSG-0040"], "evidence": [{"ref": "MSG-0040", "quote": "틀린 단어가 더 자주 나오게"}]}]},
            {"type": "alert", "id": "alert", "level": "info", "text": "저장이 멈췄습니다.", "refs": ref, "evidence": evidence},
            {"type": "dependency_graph", "id": "graph", "data_ref": "delegation_graph"},
            {"type": "diagram", "id": "diagram", "layout": "lr", "nodes": [
                {"id": "a", "label": "저장 결정", "refs": ref, "evidence": evidence},
                {"id": "b", "label": "단어장", "refs": ref, "evidence": evidence}],
             "edges": [{"from": "a", "to": "b", "label": "대기", "refs": ref, "evidence": evidence}]},
        ]
        result = validate_report(blocks, self.datasets, self.mails, self.agents)
        self.assertEqual([block["type"] for block in result["blocks"]],
                         ["text", "summary", "table", "bar_chart", "line_chart", "timeline", "task_list", "alert",
                          "dependency_graph", "diagram"])
        self.assertEqual(result["rejected"], {})

    def test_rejects_unknown_owner_and_unmatched_waiting_alert(self):
        owner = {"type": "task_list", "id": "owner", "items": [{"text": "플래시카드 담당", "owner": "intern", "status": "todo",
                 "refs": ["MSG-0040"], "evidence": [{"ref": "MSG-0040", "quote": "틀린 단어가 더 자주 나오게"}]}]}
        alert = {"type": "alert", "id": "alert", "level": "warn", "text": "main-gpt 대기 중입니다.",
                 "refs": ["MSG-0040"], "evidence": [{"ref": "MSG-0040", "quote": "틀린 단어가 더 자주 나오게"}]}
        result = validate_report([owner, alert], self.datasets, self.mails, self.agents)
        self.assertRegex(" ".join(result["rejected"]["owner"]), r"담당자")
        self.assertRegex(" ".join(result["rejected"]["alert"]), r"waiting_pairs")


class ValidationTests(unittest.TestCase):
    def test_default_still_strips_relative_paths(self):
        block = {"type": "text", "id": "a", "md": "dashboard/server.py", "refs": ["file:a.py"],
                 "evidence": [{"ref": "file:a.py", "quote": "0123456789"}]}
        sources = {"file:a.py": "0123456789"}
        self.assertEqual(validate_report([block], {}, {}, [], sources)["blocks"][0]["md"], "[경로 제거]")
        out = validate_report([{**block, "md": "a/b.py ~/x ../y /etc/passwd C:\\z"}], {}, {}, [], sources, keep_relative=True)
        self.assertEqual(out["blocks"][0]["md"], "a/b.py ~/x [경로 제거] [경로 제거] [경로 제거]")
        out = validate_report([{**block, "md": "`bash ~/a/run.sh` `/home/me/x`"}], {}, {}, [], sources, keep_relative=True)
        self.assertEqual(out["blocks"][0]["md"], "`bash ~/a/run.sh` `[경로 제거]`")
        metrics = {"key_metrics": {"kind": "metrics", "values": {"open": {"value": 33, "unit": "개", "refs": []}}}}
        for text in ("{{m:key_metrics.open}}개입니다", "{{m:key_metrics.open}}입니다"):
            out = validate_report([{**block, "md": text}], metrics, {}, [], sources)
            self.assertEqual(out["blocks"][0]["md"], "33개입니다")
        path = "dashboard/design/reference/screens/round/one"
        out = validate_report([{**block, "md": f"{path} {'aB3' * 7}/{'xY9' * 8}=="}], {}, {}, [], sources, keep_relative=True)
        self.assertEqual(out["blocks"][0]["md"], f"{path} [토큰 제거]")


if __name__ == "__main__":
    unittest.main()
