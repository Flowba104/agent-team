"""CLI 화면을 읽어 에이전트의 상태를 판단한다. 대시보드와 watchdog이 같은 판단을 쓴다."""

import re

# 에이전트 CLI가 일하는 중일 때 화면 하단에 찍는 문구
BUSY_RE = re.compile(r"esc to interrupt|esc to cancel|working \(|thinking…|thinking\.\.\.", re.I)
WORK_RE = re.compile(r"esc to interrupt|working \(|thinking…|thinking\.\.\.", re.I)
ACTIVE_SEC = 8          # 마지막 출력이 이 안이면 "작업 중"으로 본다
TAIL_LINES = 40         # 카드에 실어 보낼 화면 줄 수


def agent_state(a, sess_act, lines, pending, limits, now):
    if sess_act is None:
        return "off", "꺼짐"
    lim = limits.get({"antigravity": "agy"}.get(a["cli"], a["cli"])) or {}
    # 초기화가 지난 100%는 지금 소진됐다는 뜻이 아니다
    if any(w.get("pct", 0) >= 100 and not (w.get("resets") and w["resets"] <= now) for w in lim.get("windows", [])):
        return "limit", "한도 소진"
    tail_txt = "\n".join(lines[-6:])
    if a["cli"] == "codex" and codex_approval(lines):
        return "waiting", "직접 확인 필요"
    if a["cli"] == "antigravity":
        seen = agy_screen(lines)
        if seen == "approval":
            return "waiting", "직접 확인 필요"
        if seen == "busy":
            return "busy", "작업 중"
        if seen == "limit":
            return "limit", "한도 소진"
        if seen == "idle":
            return ("waiting", "처리할 메일 있음") if pending else ("idle", "쉬는 중")
    if a["cli"] == "claude":
        if WORK_RE.search(tail_txt):
            return "busy", "작업 중"
        screen = lines[-TAIL_LINES:]
        title_at = next((i for i in range(len(screen) - 1, -1, -1)
                         if re.fullmatch(r"[ \t\xa0]*(?:Trust this folder\?|Do you want to proceed\?)[ \t\xa0]*", screen[i], re.I)), None)
        selection_at = next((i for i, line in enumerate(screen) if title_at is not None and i > title_at
                             and re.match(r"^[ \t\xa0]*❯[ \t\xa0]*\S", line)), None)
        footer_at = next((i for i, line in enumerate(screen) if selection_at is not None and i > selection_at
                          and re.search(r"\b(?:enter to confirm|esc to cancel)\b", line, re.I)), None)
        if footer_at is not None and not any(line.strip() for line in screen[footer_at + 1:]):
            return "waiting", "직접 확인 필요"
        prompt = re.search(r"(?m)^[ \t\xa0]*❯[ \t\xa0]*$", tail_txt)
        if prompt:
            return ("waiting", "처리할 메일 있음") if pending else ("idle", "쉬는 중")
    if BUSY_RE.search(tail_txt) or now - sess_act < ACTIVE_SEC:
        return "busy", "작업 중"
    if pending:
        return "waiting", "처리할 메일 있음"
    return "idle", "쉬는 중"


def codex_approval(lines):
    """Recognize Codex's explicit command approval screen, not a bare input prompt."""
    screen = lines[-TAIL_LINES:]
    title_at = next((i for i in range(len(screen) - 1, -1, -1)
                     if re.search(r"(?:Would you like to run (?:the following )?command|Do you want to allow this command|Allow this command\?)", screen[i], re.I)), None)
    if title_at is None:
        return False
    tail = screen[title_at + 1:]
    option_at = next((i for i, line in enumerate(tail)
                      if re.match(r"^[ \t ]*(?:❯[ \t ]*)?\d+[.)][ \t ]*(?:yes|allow|no|reject)\b", line, re.I)), None)
    footer_at = next((i for i, line in enumerate(tail) if re.search(r"(?:esc to cancel|enter to confirm|press enter.*confirm)", line, re.I)), None)
    return (option_at is not None and footer_at is not None and footer_at > option_at
            and not any(line.strip() for line in tail[footer_at + 1:]))


AGY_ASK_RE = re.compile(r"^\W*(?:Do you trust the contents of this project\?|Do you want to proceed\?|Run this command\?"
                        r"|Allow (?:access to|creation of|calling) this \w+\?|Requesting permission for:.*)\W*$", re.I)
AGY_OPTION_RE = re.compile(r"^\W*>\s*(?:\d+[.)]\s*)?(?:yes|no)\b", re.I)
AGY_LIMIT_RE = re.compile(r"^\W*(?:error:\s*)?(?:You've reached your (?:.+ )?quota limit\.|(?:individual|third-party|model) quota (?:reached|exhausted)\b"
                          r"|Your AI credits balance is too low to continue|Quota limit reached\W*$|Out of AI credits\W*$)", re.I)


def agy_screen(lines):
    """agy 화면 -> approval / busy / limit / idle. 아는 문구가 없으면 None. 문구별 근거는 test_agy_state.py에 있다."""
    screen = [line for line in lines[-TAIL_LINES:] if line.strip()]
    idle = any("? for shortcuts" in line for line in screen[-2:])   # 맨 아래 상태줄은 쉴 때만 이 안내를 보인다
    option_at = next((i for i in range(len(screen) - 1, max(len(screen) - 13, -1), -1) if AGY_OPTION_RE.match(screen[i])), None)
    if not idle and option_at is not None and any(AGY_ASK_RE.match(line) for line in screen[:option_at]):
        return "approval"
    if not idle and BUSY_RE.search("\n".join(screen[-6:])):
        return "busy"
    limit_at = next((i for i in range(len(screen) - 1, -1, -1) if AGY_LIMIT_RE.match(screen[i])), None)
    # 오류 뒤에 새 요청을 보냈으면 지난 오류다. 맨 아래 두 가로줄 사이는 입력창이고, 입력창이 없으면 선택 메뉴다
    rules = [i for i, line in enumerate(screen) if re.fullmatch(r"\s*─{10,}\s*", line)]
    sent = screen[:rules[-2]] if len(rules) > 1 else []
    if limit_at is not None and not any(re.match(r"\s*>\s+\S", line) for line in sent[limit_at + 1:]):
        return "limit"
    return "idle" if idle else None


def screen_block(cli, state, screen):
    """글을 넣으면 안 되는 화면: "approval" / "typed" / "unknown", 넣어도 되면 None. screen은 색이 든 화면 글."""
    if state == "waiting":   # 보낼 메일 없이 부른 agent_state의 waiting은 승인 창뿐이다
        return "approval"
    seen = composer(cli, screen)
    return None if seen == "empty" else seen


BLOCK_TEXT = {"approval": "승인을 기다리는 창이 떠 있습니다", "unknown": "빈 입력창이 보이지 않습니다. 선택 창일 수 있습니다",
              "typed": "입력창에 쓰던 글이 남아 있습니다"}


def input_block(cli, state, label, sess_act, lines, screen, now):
    """화면에 보일 막힘 {kind, text} 또는 None. screen은 색이 든 화면을 읽어 주는 함수다(필요할 때만 읽는다).

    입력창이 안 보이는 것은 일하는 중에도 흔하므로, 조용하고 작업 중 표시가 없을 때만 막혔다고 본다.
    """
    if sess_act is None:
        return None
    if state == "waiting" and label == "직접 확인 필요":
        kind = "approval"
    else:
        if now - sess_act < ACTIVE_SEC or WORK_RE.search("\n".join(lines[-6:])) or cli == "antigravity" and agy_screen(lines) == "busy":
            return None
        text = screen() if lines else None
        if not text:
            return {"kind": "unknown", "text": "화면을 읽지 못해 확인 불가"}
        kind = screen_block(cli, "idle", text)
    return {"kind": kind, "text": BLOCK_TEXT[kind]} if kind else None


# ── 입력창 ───────────────────────────────────────────────────────────────────

SGR_RE = re.compile(r"\x1b\[([0-9;:]*)m")
OTHER_ESC_RE = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-9;?]*[A-Za-ln-z]|[()][A-Z0-9])")
RULE_RE = re.compile(r"\s*─{10,}.*")
AGY_HINT_RE = re.compile(r"\w+mode:.*\(shift\+tabtocycle\)", re.I)   # agy는 빈 입력창에 권한 모드 안내를 흐리지 않게 적는다 (공백을 뺀 글)
PROMPTS = {"claude": "❯", "codex": "›", "antigravity": ">"}


def styled(screen):
    """`tmux capture-pane -e` 출력 -> 줄마다 [(글자, 흐림, 반전)]. 모양은 다음 줄로 이어진다."""
    dim = inverse = False
    out = []
    for line in screen.split("\n"):
        chars = []
        for i, part in enumerate(SGR_RE.split(OTHER_ESC_RE.sub("", line))):
            if i % 2 == 0:
                chars += [(c, dim, inverse) for c in part]
                continue
            codes = [int(x) if x.isdigit() else 0 for x in re.split("[;:]", part)]
            while codes:
                code = codes.pop(0)
                if code in (38, 48, 58) and codes:   # 색 번호의 2와 5를 흐림으로 읽지 않는다
                    del codes[:2 if codes[0] == 5 else 4]
                elif code == 0:
                    dim = inverse = False
                elif code in (2, 22):
                    dim = code == 2
                elif code in (7, 27):
                    inverse = code == 7
        out.append(chars)
    return out


def composer(cli, screen):
    """입력창이 "empty" / "typed"(쓰던 글이 있음) / "unknown". screen은 색이 든 화면 글.

    모양을 확실히 알아볼 때만 empty다. 흐린 글자는 안내 문구로 보고, 흐리지 않은 안내 문구는 typed가 된다(안 보내는 쪽).
    """
    text = composer_text(cli, screen)
    return "unknown" if text is None else "typed" if text else "empty"


def composer_text(cli, screen):
    """입력창에 쓰인 글(공백 제외). 비었으면 "", 입력창을 알아보지 못하면 None."""
    mark = PROMPTS.get(cli)
    rows = styled(screen)
    text = ["".join(c for c, _, _ in row) for row in rows]
    if not mark:
        return None
    if cli == "codex":   # 가로줄 없이 `›` 줄, 빈 줄, 상태줄 순서다
        at = next((i for i in range(len(text) - 1, -1, -1) if text[i].startswith(mark)), None)
        if at is None or not any("for shortcuts" in x or " · " in x for x in text[at + 1:]):
            return None
        box = [rows[at]]
        for row, line in zip(rows[at + 1:], text[at + 1:]):
            if not line.strip():
                break
            box.append(row)
        else:
            return None
    else:
        rules = [i for i, line in enumerate(text) if RULE_RE.fullmatch(line)]
        if len(rules) < 2:
            return None
        box = rows[rules[-2] + 1:rules[-1]]
        if not box or not "".join(c for c, _, _ in box[0]).startswith(mark):
            return None
    box = [box[0][1:], *box[1:]]
    chars = [c for row in box for c in row]
    typed = [(c, inv) for c, dim, inv in chars if not dim and c.strip()]
    # 안내 문구 위의 커서는 첫 글자 하나만 반전된다
    if len(typed) == 1 and typed[0][1] and any(dim and c.strip() for c, dim, _ in chars):
        return ""
    text = "".join(c for c, _ in typed)
    return "" if cli == "antigravity" and AGY_HINT_RE.fullmatch(text) else text
