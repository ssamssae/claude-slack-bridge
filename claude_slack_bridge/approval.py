"""슬랙 1:1 승인 카드 — 글·블록·저장 (순수, 의존 없음)."""
from __future__ import annotations

from .words import say

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

from .text import redact

BUTTONS_ON_PATH = Path.home() / ".claude" / "state" / "slack-approval-buttons.on"
ACTION_PREFIX = "approval:"

QUESTION_HEADER = say("❓ 질문",
    "❓ Question")
QUESTION_HINT = say("클로드 창에서 답해 주세요.",
    "Answer in the Claude Code window.")
BUTTON_HINT = say("여기서 누르거나 클로드 창에서 답해 주세요.",
    "Press here, or answer in the Claude Code window.")
TRUNCATED_NOTE = say("…(길어서 여기까지 보여요. 전체는 클로드 창에 있어요.)",
    "…(Cut here. The rest is in the Claude Code window.)")
PRESSED_NOTE = say("✅ 슬랙에서 고름: {label} · {hhmm}",
    "✅ Chosen in Slack: {label} · {hhmm}")
CHANGED_NOTE = say("이 질문은 이미 답했거나 바뀌었어요. 클로드 창을 봐 주세요.",
    "This question was already answered or has changed. Look at the Claude Code window.")
UNRESOLVED_NOTE = say("눌렀지만 질문이 아직 열려 있어요. 클로드 창을 봐 주세요.",
    "Pressed, but the question is still open. Look at the Claude Code window.")
FAILED_NOTE = say("못 눌렀어요({reason}). 클로드 창에서 답해 주세요.",
    "Could not press it ({reason}). Answer in the Claude Code window.")
ANSWERED_NOTE = say("✅ 답함: {answer}",
    "✅ Answered: {answer}")
CLOSED_NOTE = say("✖ 질문이 닫혔어요.",
    "✖ The question was closed.")
OFF_NOTE = say("단추가 꺼져 있어요. 클로드 창에서 답해 주세요.",
    "Buttons are off. Answer in the Claude Code window.")

SECTION_CHUNK = 2900   # 글 3,000자 한도 안에서 나누는 단위
BODY_CHUNK = 2800      # 코드 펜스·머리·끝 안내가 붙어도 3,000자 안
MAX_BLOCKS = 50
MAX_CARDS = 200
VALUE_MAX = 2000      # 단추 값 한도
ZWSP = "\u200b"
TITLE_LABEL_MAX = 500  # 원문 머리의 이름이 글 한도를 다 쓰지 못하게
ANSWER_MAX = 200
# 「승인 안 함」「승인 취소」처럼 승인으로 시작해도 승인이 아닌 보기 (괄호 안 설명은 뺀다)
_NEGATION_RE = re.compile(r"안\s*함|안\s*해|안\s*할|않|취소|거절|거부|아니|보류|반려|금지|말고")


def buttons_enabled(path: Path = BUTTONS_ON_PATH) -> bool:
    """Buttons are on unless the user creates slack-approval-buttons.off next to the state files."""
    return not path.with_suffix(".off").exists()


def card_eligible(tool_input: Any) -> bool:
    if not isinstance(tool_input, dict):
        return False
    qs = tool_input.get("questions")
    if not isinstance(qs, list) or len(qs) != 1 or not isinstance(qs[0], dict):
        return False
    return qs[0].get("multiSelect") is not True


def _plain(s: Any) -> str:
    return redact(str(s or ""))


def _mrkdwn(s: Any) -> str:
    s = _plain(s)
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"`(?=`)", "`" + ZWSP, s)  # 백틱 2개 이상 연속이 남지 않게 — 4개 이상도 코드 블록을 못 닫는다


def _options(question: dict) -> list[dict]:
    return [o for o in (question.get("options") or []) if isinstance(o, dict)]


def _head_lines(question: dict, conv: Callable[[Any], str]) -> list[str]:
    header = str(question.get("header") or "").strip()
    title = f"{QUESTION_HEADER} [{conv(header)}]" if header else QUESTION_HEADER
    lines = [f"{title}: {conv(question.get('question'))}"]
    for o in _options(question):
        desc = str(o.get("description") or "").strip()
        label = conv(o.get("label"))
        lines.append(f"• {label} — {conv(desc)}" if desc else f"• {label}")
    return lines


def card_text(question: dict, *, buttons: bool) -> str:
    lines = _head_lines(question, _mrkdwn)
    for o in _options(question):
        preview = str(o.get("preview") or "")
        if preview.strip():
            lines += [f"{_mrkdwn(o.get('label'))}:", "```", _mrkdwn(preview), "```"]
    lines.append(BUTTON_HINT if buttons else QUESTION_HINT)
    return "\n".join(lines)


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def _context(text: str) -> dict:
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": text}]}


def _is_approve(label: str) -> bool:
    if not label.startswith("승인"):
        return False
    return not _NEGATION_RE.search(re.sub(r"\(.*?\)", "", label))


def _chunks(s: str, n: int) -> list[str]:
    return [s[i:i + n] for i in range(0, len(s), n)] or [""]


def _button_value(tool_use_id: str, label: str) -> str:
    value = json.dumps({"t": tool_use_id, "l": label}, ensure_ascii=False)
    while len(value) > VALUE_MAX and label:
        label = label[:max(len(label) - (len(value) - VALUE_MAX), 0)]
        value = json.dumps({"t": tool_use_id, "l": label}, ensure_ascii=False)
    return value


def _preview_sections(label: str, body: str) -> list[dict]:
    if len(label) > TITLE_LABEL_MAX:
        label = label[:TITLE_LABEL_MAX] + "…"
    title = f"{label}:\n"
    room_first = max(SECTION_CHUNK - len(title) - len("```\n\n```"), 1)  # 머리·펜스까지 3,000자 안
    first, rest = body[:room_first], body[room_first:]
    out = [_section(f"{title}```\n{first}\n```")]
    if rest:
        out += [_section(f"```\n{part}\n```") for part in _chunks(rest, BODY_CHUNK)]
    return out


def card_blocks(question: dict, tool_use_id: str, *, buttons: bool) -> list[dict]:
    head = [_section(c) for c in _chunks("\n".join(_head_lines(question, _mrkdwn)), SECTION_CHUNK)]
    previews: list[dict] = []
    for o in _options(question):
        raw = str(o.get("preview") or "")
        if not raw.strip():
            continue
        previews += _preview_sections(_mrkdwn(o.get("label")), _mrkdwn(raw))
    actions: list[dict] = []
    if buttons:
        indexed = [(i, str(o.get("label") or "")) for i, o in enumerate(_options(question), 1)]
        order = [o for o in indexed if not _is_approve(o[1])] + [o for o in indexed if _is_approve(o[1])]
        elements = []
        for i, label in order:
            el = {"type": "button", "action_id": f"{ACTION_PREFIX}{i}",
                  "text": {"type": "plain_text", "text": _plain(label)[:75] or "-"},
                  "value": _button_value(tool_use_id, _plain(label))}
            if _is_approve(label):
                el["style"] = "primary"
            elements.append(el)
        if elements:
            actions = [{"type": "actions", "block_id": "approval", "elements": elements}]
    tail = [_context(BUTTON_HINT if buttons else QUESTION_HINT)]
    fixed = len(head) + len(actions) + len(tail)
    room = max(MAX_BLOCKS - fixed, 1)
    if len(previews) > room:
        previews = previews[:room]
        last = previews[-1]["text"]
        last["text"] = last["text"] + "\n" + TRUNCATED_NOTE
    return head + previews + actions + tail


def closed_blocks(question: dict, note: str) -> list[dict]:
    blocks = card_blocks(question, "", buttons=False)[:-1]
    return blocks + [_context(_mrkdwn(note))]


_ANSWER_RE = re.compile(r'"="(.*?)"(?=[.,]|\s|$)')


def answer_from_tool_result(block: dict) -> tuple[str, bool]:
    if block.get("is_error"):
        return "", True
    content = block.get("content")
    if isinstance(content, list):
        content = "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
    m = _ANSWER_RE.search(content) if isinstance(content, str) else None
    return (m.group(1), False) if m else ("", False)


class ApprovalCards:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.clock = clock

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        cards = data.get("cards") if isinstance(data, dict) else None
        if not isinstance(cards, dict):
            return {}
        return {k: v for k, v in cards.items() if isinstance(v, dict)}

    def _save(self, cards: dict) -> None:
        if len(cards) > MAX_CARDS:
            keep = sorted(cards, key=lambda k: cards[k].get("created_at", 0))[-MAX_CARDS:]
            cards = {k: cards[k] for k in keep}
        tmp = self.path.with_name(self.path.name + ".tmp")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"cards": cards}, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def add(self, tool_use_id: str, *, channel: str, ts: str, question: dict) -> None:
        cards = self._load()
        cards[tool_use_id] = {"channel": channel, "ts": ts, "question": question,
                              "state": "open", "created_at": self.clock()}
        self._save(cards)

    def get(self, tool_use_id: str) -> dict | None:
        return self._load().get(tool_use_id)

    def set_state(self, tool_use_id: str, state: str) -> None:
        cards = self._load()
        if tool_use_id in cards:
            cards[tool_use_id]["state"] = state
            self._save(cards)
