"""Whitelist and verify report blocks against a single data snapshot."""

import math
import re

TYPES = {"text", "summary", "table", "bar_chart", "line_chart", "timeline", "task_list",
         "alert", "dependency_graph", "diagram"}
EVENTS = {"delegate", "reply", "fail", "attn", "commit", "issue_open", "issue_close"}
STATUSES = {"todo", "doing", "blocked", "done"}
TONES = {"neutral", "info", "ok", "warn", "bad"}
SHAPES = {"rect", "round", "pill", "circle", "diamond"}
LAYOUTS = {"lr", "tb", "radial", "grid"}
MSG = re.compile(r"^MSG-\d{4,6}$")
REF = re.compile(r"^(?:MSG-\d{4,6}|mail:MSG-\d{4,6}|issue:#\d{1,8}|commit:[0-9a-fA-F]{7,40}|file:[^\x00-\x1f]{1,300}|project:[A-Za-z0-9_-]{1,40})$")
NUMBER = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:[.,]\d+)*(?![A-Za-z0-9_.])")
PROTECTED_NUMBERS = re.compile(r"(?:mail:)?MSG-\d{4,6}|(?:issue:)?#\d{1,8}|\b[\w.-]+\.[A-Za-z]{1,10}\b|\b[0-9a-fA-F]{7,40}\b")
PATH = re.compile(r"(?<![\w:])(?:/(?:[^/\s,;]+/)*[^/\s,;]+|~/[^\s,;]+|[A-Za-z]:\\[^\s,;]+|(?:\.\.?/)+[^\s,;]+|(?:[\w.-]+/)+[\w.-]+)")
TOKEN = re.compile(r"(?i)(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{20,}|[A-Za-z0-9+/]{40,}={0,2})")
# 브리핑은 저장소 안의 상대 경로를 설명해야 한다. 이 PC를 드러내는 경로만 지운다. ~/는 사용자 이름이 없어 남긴다
LOCAL_PATH = re.compile(r"(?<![\w.:/-])/(?:home|Users|root|etc|var|usr|opt|tmp|mnt|srv|proc|private|run|media|Volumes|workspace)(?![\w-])(?:/[^\s,;`]*)?"
                        r"|[A-Za-z]:\\[^\s,;`]+|(?:\.\./)+[^\s,;`]*")
# 빗금이 든 긴 글자는 16자 넘는 토막과 대문자·숫자가 있으면 경로가 아니라 Base64로 본다
LOCAL_TOKEN = re.compile(r"(?i)(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{20,}|[A-Za-z0-9+]{40,}={0,2}"
                         r"|(?<![A-Za-z0-9+/])(?=[A-Za-z0-9+/]*(?-i:[A-Z0-9]))(?=[A-Za-z0-9+/]*[A-Za-z0-9+]{16})[A-Za-z0-9+/]{40,}={0,2})")
URL = re.compile(r"\b(?:https?|ftp|file)://[^\s<>()]+|\bmailto:[^\s<>()]+", re.I)
HTML_BLOCK = re.compile(r"<(script|style)\b[^>]*>[\s\S]*?(?:</\1\s*>|$)", re.I)
HTML_TAG = re.compile(r"</?[A-Za-z][^>]*>")


def _normal(value):
    return " ".join(str(value or "").split())


def _known_source(ref, mails, sources):
    ref = _canonical(ref)
    if MSG.fullmatch(ref):
        value = mails.get(ref)
        return value.get("body", "") if isinstance(value, dict) else None
    if ref.startswith("mail:"):
        value = mails.get(ref[5:])
        return value.get("body", "") if isinstance(value, dict) else None
    return sources.get(ref)


def _ref_exists(ref, mails, sources):
    return isinstance(ref, str) and REF.fullmatch(ref) is not None and _known_source(ref, mails, sources) is not None


def _canonical(ref):
    return ref[5:] if isinstance(ref, str) and ref.startswith("mail:") else ref


def _safe_diagnostic(value, path=PATH):
    text = HTML_BLOCK.sub(" ", str(value))
    text = HTML_TAG.sub("", text)
    text = URL.sub("[URL 제거]", text)
    text = path.sub("[경로 제거]", text)
    return TOKEN.sub("[토큰 제거]", text)[:160]


def _metrics(text, datasets, refs, warn):
    pattern = re.compile(r"\{\{m:([A-Za-z0-9_.]+)\}\}")

    def replace(match):
        key = match.group(1)
        parts = key.split(".")
        value = None
        if len(parts) == 2:
            dataset = datasets.get(parts[0])
            if isinstance(dataset, dict) and dataset.get("kind") == "metrics":
                value = (dataset.get("values") or {}).get(parts[1])
        if not isinstance(value, dict) or not isinstance(value.get("value"), (int, float)) or not math.isfinite(value["value"]):
            warn(f"없는 수치: {key}")
            return "(값 없음)"
        unit = value.get("unit", "")
        if isinstance(unit, str) and unit and match.string.startswith(unit, match.end()):
            unit = ""   # 뒤에 단위를 또 적었다. "33개개"가 되지 않게
        refs.extend(ref for ref in value.get("refs", []) if isinstance(ref, str))
        number = int(value["value"]) if int(value["value"]) == value["value"] else value["value"]
        return f"{number}{unit if isinstance(unit, str) else ''}"

    return pattern.sub(replace, text)


def validate_report(raw_blocks, datasets, mails, agents, sources=None, keep_relative=False):
    """Return only whitelisted blocks plus rejection and mismatch summaries."""
    path_re, token_re = (LOCAL_PATH, LOCAL_TOKEN) if keep_relative else (PATH, TOKEN)
    datasets, mails, sources = datasets or {}, mails or {}, sources or {}
    agents = set(agents or [])
    waiting_refs = {_canonical(ref) for refs in (datasets.get("waiting_pairs", {}).get("row_refs", []) or []) for ref in refs}
    open_issue_refs = {_canonical(refs[0]) for refs, row in zip(datasets.get("issue_status", {}).get("row_refs", []) or [],
                                                     datasets.get("issue_status", {}).get("rows", []) or [])
                       if refs and row.get("state") == "열림"}

    # Derive quoteable text only from source rows present in this snapshot.
    source_text = {}
    for row in (datasets.get("issue_status", {}).get("rows", []) or []):
        ref = f"issue:{row.get('num', '')}"
        if re.fullmatch(r"issue:#\d{1,8}", ref):
            source_text[ref] = str(row.get("title") or "")
    for item in (datasets.get("timeline_events", {}).get("items", []) or []):
        ref = item.get("ref")
        if isinstance(ref, str) and ref.startswith("commit:"):
            source_text[ref] = str(item.get("label") or "")
    source_text.update(sources)

    allowed_common = {"type", "id", "refs", "evidence", "caption"}
    required_fields = {"text": {"md"}, "summary": {"lead"}, "table": {"data_ref"},
                       "bar_chart": {"data_ref"}, "line_chart": {"data_ref"}, "timeline": {"data_ref"},
                       "task_list": {"items"}, "alert": {"text"}, "dependency_graph": {"data_ref"},
                       "diagram": {"nodes", "edges"}}
    fields = {"text": {"md"}, "summary": {"lead", "points"}, "table": {"data_ref", "columns", "filter", "top"},
              "bar_chart": {"data_ref", "series", "highlight"}, "line_chart": {"data_ref", "series", "highlight"},
              "timeline": {"data_ref", "filter", "top"}, "task_list": {"items"}, "alert": {"level", "text"},
              "dependency_graph": {"data_ref", "highlight"}, "diagram": {"layout", "groups", "nodes", "edges"}}
    accepted, rejected, warnings, mismatch_count = [], {}, {}, 0
    evidence_total = evidence_bad_total = 0
    seen_ids = set()

    def normalize_refs(value, block_warnings):
        if value is None:
            return []
        if not isinstance(value, list) or len(value) > 20:
            raise ValueError("refs는 20개 이하의 배열이어야 합니다")
        result = []
        for ref in value:
            if not _ref_exists(ref, mails, source_text):
                raise ValueError(f"없는 근거: {str(ref)[:80]}")
            canonical = _canonical(ref)
            if canonical not in result:
                result.append(canonical)
        return result

    def plain_text(value, limit, block_warnings, refs):
        if not isinstance(value, str):
            raise ValueError("문자열 필드가 아닙니다")
        raw = value[:limit]
        if NUMBER.search(PROTECTED_NUMBERS.sub("", raw)):
            block_warnings.append("숫자를 직접 사용했습니다")
        raw = _metrics(raw, datasets, refs, block_warnings.append)
        original = raw
        raw = HTML_BLOCK.sub(" ", raw)
        raw = HTML_TAG.sub("", raw)
        raw = URL.sub("[URL 제거]", raw)
        raw = path_re.sub("[경로 제거]", raw)
        raw = token_re.sub("[토큰 제거]", raw)
        if raw != original:
            block_warnings.append("경로·토큰·HTML·URL을 제거했습니다")
        return raw[:limit]

    def clean_quote(quote, block_warnings):
        clean = HTML_BLOCK.sub(" ", quote)
        clean = HTML_TAG.sub("", clean)
        clean = URL.sub("[URL 제거]", clean)
        clean = path_re.sub("[경로 제거]", clean)
        clean = token_re.sub("[토큰 제거]", clean)
        if clean != quote:
            block_warnings.append("인용문의 경로·토큰·HTML·URL을 제거했습니다")
        return clean[:120]

    def require_grounding(raw_text, evidence, block_warnings):
        nonlocal mismatch_count
        if not isinstance(raw_text, str) or not raw_text.strip() or evidence:
            return
        without_metrics = re.sub(r"\{\{m:[A-Za-z0-9_.]+\}\}", "", raw_text).strip()
        if not raw_text.strip().startswith("{{m:") or without_metrics:
            mismatch_count += 1
            block_warnings.append("근거 인용이 없습니다")
            raise ValueError("근거 없는 분석 문장")

    def check_evidence(value, refs, block_warnings):
        nonlocal mismatch_count, evidence_total, evidence_bad_total
        if value is None:
            return []
        if not isinstance(value, list) or len(value) > 40:
            raise ValueError("evidence는 40개 이하의 배열이어야 합니다")
        checked = []
        bad = 0
        for item in value:
            if not isinstance(item, dict) or set(item) - {"ref", "quote"}:
                raise ValueError("evidence 필드가 올바르지 않습니다")
            ref, quote = item.get("ref"), item.get("quote")
            ref = _canonical(ref)
            if ref not in refs or not isinstance(quote, str):
                raise ValueError("evidence ref가 refs에 없습니다")
            evidence_total += 1
            source = _known_source(ref, mails, source_text)
            needle = _normal(quote)
            if not 10 <= len(needle) <= 120 or needle not in _normal(source):
                mismatch_count += 1
                evidence_bad_total += 1
                bad += 1
                checked.append({"ref": ref, "quote": clean_quote(needle, block_warnings)})
            else:
                checked.append({"ref": ref, "quote": clean_quote(needle, block_warnings)})
        if bad:
            block_warnings.append(f"인용 불일치 {bad}건")
        return checked

    block_list = raw_blocks if isinstance(raw_blocks, list) else []
    if len(block_list) > 30:
        rejected["(report limit)"] = ["블록은 30개 이하여야 합니다"]
        block_list = block_list[:30]
    for raw in block_list:
        if not isinstance(raw, dict):
            rejected["(블록 없음)"] = ["블록이 객체가 아닙니다"]
            continue
        candidate_id = raw.get("id") if isinstance(raw.get("id"), str) else "(id 없음)"
        candidate_id = candidate_id[:40]
        block_id = candidate_id if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", candidate_id) and not TOKEN.search(candidate_id) else "(invalid id)"
        block_warnings = []
        evidence_total_before, evidence_bad_before = evidence_total, evidence_bad_total
        try:
            kind = raw.get("type")
            if kind not in TYPES:
                raise ValueError("모르는 type")
            if block_id == "(invalid id)":
                raise ValueError("id 형식이 올바르지 않습니다")
            if block_id in seen_ids:
                raise ValueError("중복 id")
            unknown = set(raw) - allowed_common - fields[kind]
            if unknown:
                raise ValueError(f"허용되지 않은 필드: {', '.join(sorted(unknown)[:8])}")
            missing = required_fields[kind] - set(raw)
            if missing:
                raise ValueError(f"필수 필드가 없습니다: {', '.join(sorted(missing))}")
            refs = normalize_refs(raw.get("refs", []), block_warnings)
            common = {"type": kind, "id": block_id, "refs": refs}
            if "caption" in raw:
                common["caption"] = plain_text(raw["caption"], 120, block_warnings, refs)
            if "evidence" in raw:
                common["evidence"] = check_evidence(raw["evidence"], refs, block_warnings)

            if kind == "text":
                raw_text = raw.get("md", "")
                clean_evidence = common.get("evidence", [])
                common["md"] = plain_text(raw_text, 1500, block_warnings, refs)
                require_grounding(raw_text, clean_evidence, block_warnings)
            elif kind == "summary":
                lead_evidence = common.get("evidence", [])
                common["lead"] = plain_text(raw.get("lead", ""), 300, block_warnings, refs)
                require_grounding(raw.get("lead", ""), lead_evidence, block_warnings)
                points = raw.get("points", [])
                if not isinstance(points, list) or len(points) > 10:
                    raise ValueError("summary points는 10개 이하여야 합니다")
                common["points"] = []
                for point in points:
                    if not isinstance(point, dict) or set(point) - {"text", "refs", "evidence"}:
                        raise ValueError("summary point 필드가 올바르지 않습니다")
                    if not isinstance(point.get("text"), str):
                        raise ValueError("summary point text가 없습니다")
                    point_refs = normalize_refs(point.get("refs", []), block_warnings)
                    point_evidence = check_evidence(point.get("evidence", []), point_refs, block_warnings) if "evidence" in point else []
                    require_grounding(point.get("text", ""), point_evidence, block_warnings)
                    item = {"text": plain_text(point.get("text", ""), 300, block_warnings, point_refs), "refs": point_refs}
                    if "evidence" in point:
                        item["evidence"] = point_evidence
                    common["points"].append(item)
            elif kind == "alert":
                level = raw.get("level", "info")
                if level not in {"info", "warn", "bad"}:
                    raise ValueError("alert level이 올바르지 않습니다")
                common["level"] = level
                alert_evidence = common.get("evidence", [])
                common["text"] = plain_text(raw.get("text", ""), 400, block_warnings, refs)
                require_grounding(raw.get("text", ""), alert_evidence, block_warnings)
                if re.search(r"대기|기다리|응답이 없|waiting", common["text"], re.I):
                    mentioned = [agent for agent in agents if agent in common["text"]]
                    wait_rows = datasets.get("waiting_pairs", {}).get("rows", []) or []
                    for agent in mentioned:
                        if not any(row.get("to") == agent or row.get("from") == agent for row in wait_rows):
                            raise ValueError(f"{agent} 대기 사실이 waiting_pairs와 맞지 않습니다")
            elif kind == "task_list":
                items = raw.get("items", [])
                if not isinstance(items, list) or len(items) > 20:
                    raise ValueError("task_list items는 20개 이하여야 합니다")
                common["items"] = []
                for item in items:
                    if not isinstance(item, dict) or set(item) - {"text", "owner", "status", "refs", "evidence"}:
                        raise ValueError("task 항목 필드가 올바르지 않습니다")
                    if not isinstance(item.get("text"), str):
                        raise ValueError("task 항목 text가 없습니다")
                    item_refs = normalize_refs(item.get("refs", []), block_warnings)
                    owner, status = item.get("owner", ""), item.get("status", "todo")
                    if owner and owner not in agents:
                        raise ValueError(f"등록되지 않은 담당자: {str(owner)[:40]}")
                    if status not in STATUSES:
                        raise ValueError("task 상태가 올바르지 않습니다")
                    if status == "done" and set(item_refs) & (waiting_refs | open_issue_refs):
                        raise ValueError("완료 상태가 열린 답장 대기 또는 이슈와 충돌합니다")
                    item_evidence = check_evidence(item["evidence"], item_refs, block_warnings) if "evidence" in item else []
                    item_text = plain_text(item.get("text", ""), 200, block_warnings, item_refs)
                    require_grounding(item.get("text", ""), item_evidence, block_warnings)
                    clean = {"text": item_text,
                             "owner": owner, "status": status, "refs": item_refs}
                    if "evidence" in item:
                        clean["evidence"] = item_evidence
                    common["items"].append(clean)
            elif kind in {"table", "bar_chart", "line_chart", "timeline", "dependency_graph"}:
                data_ref = raw.get("data_ref")
                dataset = datasets.get(data_ref) if isinstance(data_ref, str) else None
                expected = "table" if kind == "table" else "series" if kind in {"bar_chart", "line_chart"} else "events" if kind == "timeline" else "graph"
                if not isinstance(dataset, dict) or dataset.get("kind") != expected:
                    raise ValueError("없는 data_ref 또는 kind 불일치")
                if dataset.get("available") is False:
                    raise ValueError("data_ref 조회 불가")
                common["data_ref"] = data_ref
                if kind == "table":
                    if "columns" in raw:
                        cols = raw["columns"]
                        if not isinstance(cols, list) or any(not isinstance(x, str) for x in cols):
                            raise ValueError("columns 필드가 올바르지 않습니다")
                        known = {column.get("key") for column in dataset.get("columns", [])}
                        common["columns"] = [column for column in cols if column in known]
                        if len(common["columns"]) != len(cols):
                            block_warnings.append("모르는 table column을 무시했습니다")
                    if "filter" in raw:
                        filt = raw["filter"]
                        if not isinstance(filt, dict) or set(filt) - {"actor"}:
                            raise ValueError("table filter 필드가 올바르지 않습니다")
                        actor = filt.get("actor")
                        if actor not in agents:
                            block_warnings.append("모르는 actor 필터 무시")
                        else:
                            common["filter"] = {"actor": actor}
                    if "top" in raw:
                        top = raw["top"]
                        if not isinstance(top, int) or isinstance(top, bool):
                            raise ValueError("top은 1~20의 정수여야 합니다")
                        common["top"] = min(20, max(1, top))
                        if common["top"] != top:
                            block_warnings.append(f"top을 {common['top']}로 제한했습니다")
                elif kind in {"bar_chart", "line_chart"}:
                    if "series" in raw:
                        requested = raw["series"]
                        if not isinstance(requested, list) or any(not isinstance(x, str) for x in requested):
                            raise ValueError("series 필드가 올바르지 않습니다")
                        known = {series.get("name") for series in dataset.get("series", [])}
                        common["series"] = [name for name in requested if name in known]
                        if len(common["series"]) != len(requested):
                            block_warnings.append("모르는 series 이름을 무시했습니다")
                    if "highlight" in raw:
                        labels = set(dataset.get("labels", []))
                        if not isinstance(raw["highlight"], list):
                            raise ValueError("highlight 필드가 올바르지 않습니다")
                        common["highlight"] = [label for label in raw["highlight"] if label in labels]
                elif kind == "timeline":
                    if "filter" in raw:
                        filt = raw["filter"]
                        if not isinstance(filt, dict) or set(filt) - {"actor", "type", "since"}:
                            raise ValueError("timeline filter 필드가 올바르지 않습니다")
                        clean_filter = {}
                        actor = filt.get("actor")
                        if actor is not None:
                            if actor in agents:
                                clean_filter["actor"] = actor
                            else:
                                block_warnings.append("모르는 actor 필터 무시")
                        event_type = filt.get("type")
                        if event_type is not None:
                            if event_type not in EVENTS:
                                raise ValueError("timeline type 필터가 올바르지 않습니다")
                            clean_filter["type"] = event_type
                        since = filt.get("since")
                        if since is not None:
                            if not isinstance(since, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d", since):
                                raise ValueError("timeline since 형식이 올바르지 않습니다")
                            clean_filter["since"] = since
                        if clean_filter:
                            common["filter"] = clean_filter
                    if "top" in raw:
                        if not isinstance(raw["top"], int) or isinstance(raw["top"], bool):
                            raise ValueError("top은 정수여야 합니다")
                        common["top"] = min(60, max(1, raw["top"]))
                        if common["top"] != raw["top"]:
                            block_warnings.append(f"timeline top을 {common['top']}로 제한했습니다")
                elif kind == "dependency_graph":
                    if "highlight" in raw:
                        if not isinstance(raw["highlight"], list):
                            raise ValueError("highlight 필드가 올바르지 않습니다")
                        node_ids = {node.get("id") for node in dataset.get("nodes", [])}
                        common["highlight"] = [value for value in raw["highlight"] if value in node_ids]
            elif kind == "diagram":
                layout = raw.get("layout", "lr")
                groups, nodes, edges = raw.get("groups", []), raw.get("nodes", []), raw.get("edges", [])
                if layout not in LAYOUTS:
                    raise ValueError("diagram layout이 올바르지 않습니다")
                if not isinstance(groups, list) or len(groups) > 8:
                    raise ValueError("diagram groups는 8개 이하여야 합니다")
                if not isinstance(nodes, list) or len(nodes) > 40:
                    raise ValueError("diagram nodes는 40개 이하여야 합니다")
                if not isinstance(edges, list) or len(edges) > 80:
                    raise ValueError("diagram edges는 80개 이하여야 합니다")
                common["layout"] = layout
                clean_groups, group_ids = [], set()
                for group in groups:
                    if not isinstance(group, dict) or set(group) - {"id", "label"}:
                        raise ValueError("diagram group 필드가 올바르지 않습니다")
                    gid = group.get("id")
                    if not isinstance(gid, str) or not gid or gid in group_ids or not isinstance(group.get("label"), str):
                        raise ValueError("diagram group id가 올바르지 않습니다")
                    group_ids.add(gid)
                    clean_groups.append({"id": gid[:40], "label": plain_text(group.get("label", gid), 40, block_warnings, refs)})
                clean_nodes, node_ids = [], set()
                for node in nodes:
                    if not isinstance(node, dict) or set(node) - {"id", "label", "shape", "tone", "group", "refs", "evidence"}:
                        raise ValueError("diagram node 필드가 올바르지 않습니다")
                    nid = node.get("id")
                    if not isinstance(nid, str) or not nid or nid in node_ids or not isinstance(node.get("label"), str):
                        raise ValueError("diagram node id가 올바르지 않습니다")
                    shape, tone, group = node.get("shape", "rect"), node.get("tone", "neutral"), node.get("group")
                    if shape not in SHAPES or tone not in TONES or (group is not None and group not in group_ids):
                        raise ValueError("diagram node option이 올바르지 않습니다")
                    node_refs = normalize_refs(node.get("refs", []), block_warnings)
                    node_evidence = check_evidence(node["evidence"], node_refs, block_warnings) if "evidence" in node else []
                    label_text = node.get("label", nid)
                    clean_label = plain_text(label_text, 40, block_warnings, node_refs)
                    if node_refs:
                        require_grounding(label_text, node_evidence, block_warnings)
                    clean = {"id": nid[:40], "label": clean_label,
                             "shape": shape, "tone": tone, "refs": node_refs}
                    if group is not None:
                        clean["group"] = group
                    if "evidence" in node:
                        clean["evidence"] = node_evidence
                    clean_nodes.append(clean)
                    node_ids.add(nid)
                if not clean_nodes:
                    raise ValueError("diagram node가 없습니다")
                clean_edges, unsupported = [], 0
                unsupported += sum(not node.get("refs") for node in clean_nodes)
                for edge in edges:
                    if not isinstance(edge, dict) or set(edge) - {"from", "to", "label", "style", "tone", "refs", "evidence"}:
                        raise ValueError("diagram edge 필드가 올바르지 않습니다")
                    source, target = edge.get("from"), edge.get("to")
                    style, tone = edge.get("style", "solid"), edge.get("tone", "neutral")
                    if source not in node_ids or target not in node_ids or source == target:
                        raise ValueError("diagram edge node가 올바르지 않습니다")
                    if style not in {"solid", "dashed"} or tone not in TONES:
                        raise ValueError("diagram edge option이 올바르지 않습니다")
                    edge_refs = normalize_refs(edge.get("refs", []), block_warnings)
                    clean = {"from": source, "to": target, "style": style, "tone": tone, "refs": edge_refs}
                    if "label" in edge:
                        edge_evidence = check_evidence(edge["evidence"], edge_refs, block_warnings) if "evidence" in edge else []
                        if edge_refs:
                            require_grounding(edge["label"], edge_evidence, block_warnings)
                        elif not edge_evidence:
                            unsupported += 1
                        clean["label"] = plain_text(edge["label"], 20, block_warnings, edge_refs)
                        if "evidence" in edge:
                            clean["evidence"] = edge_evidence
                    clean_edges.append(clean)
                if unsupported * 2 > len(clean_nodes) + len(clean_edges):
                    raise ValueError("근거 없는 노드·연결선이 절반을 넘습니다")
                common["groups"], common["nodes"], common["edges"] = clean_groups, clean_nodes, clean_edges

            # Metric references added during text rendering must be real too.
            common["refs"] = list(dict.fromkeys(refs))[:20]
            for ref in common["refs"]:
                if not _ref_exists(ref, mails, source_text):
                    raise ValueError(f"서버 metric의 근거가 없습니다: {ref}")
            current_evidence_total = evidence_total - evidence_total_before
            current_evidence_bad = evidence_bad_total - evidence_bad_before
            if current_evidence_total and current_evidence_bad * 2 >= current_evidence_total:
                raise ValueError("인용 불일치가 절반 이상입니다")
            if block_warnings:
                warnings[block_id] = list(dict.fromkeys(block_warnings))
            accepted.append(common)
            seen_ids.add(block_id)
        except (ValueError, TypeError, AttributeError) as error:
            rejected[block_id] = [_safe_diagnostic(error, path_re)]
            if block_warnings:
                warnings[block_id] = list(dict.fromkeys(block_warnings))

    return {"blocks": accepted, "rejected": rejected, "warnings": warnings,
            "verification": {"accepted": len(accepted), "rejected": len(rejected), "mismatches": mismatch_count}}
