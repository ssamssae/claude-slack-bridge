"""Press the open AskUserQuestion card in this node's Claude terminal for a Slack button tap.

Reuses vibe-approve-pending.py (claude_question / apply_claude_question) with the Slack session's
clb, transport (same tmux pane, same composer lock) and binding. Gates, in order: sidecar tool id,
screen title, option number, not multi/review/free-form. Only then a key goes out.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

VIBE_PATH = Path(__file__).resolve().parents[1] / "vibe-approve-pending.py"


def load_vibe(path: Path = VIBE_PATH) -> ModuleType:
    """Public package presses question cards with the extracted helpers."""
    from . import card_press
    return card_press


@dataclass
class PressResult:
    status: str  # pressed | unresolved | changed | failed
    reason: str = ""


def _option_number(question: dict, label: str) -> int | None:
    names = [o.get("label") if isinstance(o, dict) else None for o in question.get("options") or []]
    return names.index(label) + 1 if label in names else None


class ApprovalPresser:
    def __init__(self, session: Any, vibe: ModuleType, *, sleep: Callable[[float], None] = time.sleep,
                 resolve_seconds: float = 10.0, poll_seconds: float = 1.0) -> None:
        self.session = session
        self.vibe = vibe
        self.sleep = sleep
        self.resolve_seconds = resolve_seconds
        self.poll_seconds = poll_seconds

    def press(self, tool_use_id: str, question: dict, label: str) -> PressResult:
        clb, transport = self.session.clb, self.session.transport
        try:
            bind = self.session._resolve_binding()
            sidecar = clb.read_askq_sidecar(getattr(bind, "session_id", None))
            if not sidecar or sidecar.get("tool_id") != tool_use_id:
                return PressResult("changed")
            parsed = self.vibe.claude_question(clb, transport.capture_pane(80), bind)
            if not parsed:
                return PressResult("changed")
            if not clb.question_title_matches(question.get("question", ""), parsed.get("title", "")):
                return PressResult("changed")
            if parsed.get("multi") or parsed.get("review") or parsed.get("selected") == parsed.get("freeform"):
                return PressResult("failed", "multi_or_freeform")
            number = _option_number(question, label)
            if number is None:
                return PressResult("changed")
            screen_label = dict(parsed.get("options") or []).get(number)
            if screen_label is None:
                return PressResult("changed")
            stripped = screen_label.strip().rstrip("…").rstrip(".").strip()
            if not stripped or not label.startswith(stripped):
                return PressResult("changed")
            signature = parsed["signature"]
            preview = bool(parsed.get("preview_layout"))
        except Exception as exc:  # noqa: BLE001 — nothing was sent yet
            return PressResult("failed", type(exc).__name__)
        try:
            status = self.vibe.apply_claude_question(clb, transport, bind, signature, number, preview)
        except Exception:  # noqa: BLE001 — cannot tell whether a key went out
            return PressResult("unresolved")
        if status in ("changed", "invalid"):
            return PressResult("changed")
        if status != "sent":  # "unconfirmed" (digit sent, cursor unverified) and anything unknown
            return PressResult("unresolved")
        return self._wait_closed(clb, transport, bind, signature)

    def _wait_closed(self, clb: Any, transport: Any, bind: Any, signature: str) -> PressResult:
        waited = 0.0
        closed_reads = 0
        try:
            while waited < self.resolve_seconds:
                self.sleep(self.poll_seconds)
                waited += self.poll_seconds
                after = self.vibe.claude_question(clb, transport.capture_pane(80), bind)
                if not after or after.get("signature") != signature:
                    closed_reads += 1  # 한 번 닫혀 보인 것은 화면이 잠깐 깜빡인 것일 수 있다 — 연속 두 번이어야
                    if closed_reads >= 2:
                        return PressResult("pressed")
                else:
                    closed_reads = 0
        except Exception:  # noqa: BLE001
            return PressResult("unresolved")
        return PressResult("unresolved")
