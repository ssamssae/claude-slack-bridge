"""The answer must reach Slack on a computer that has only this package and its settings.

Claude Code writes what you type to a transcript file. The bridge finds its own message there and sends the
answer that follows. Our own computers also run a hook that adds a number to each message, and earlier versions
only looked for that number, so the answer never came for anyone else.
"""
import contextlib
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

SIBLINGS = ("terminal_turn_mirror", "bridge_flow_progress")
with mock.patch.dict(sys.modules, {name: mock.Mock() for name in SIBLINGS}):
    from claude_slack_bridge import approval, session


def fake_bridge(transcript, typed):
    """The parts of claude-telegram-bridge that typing and reading use. No hook: no number in the transcript."""
    transport = types.SimpleNamespace(
        composer_lock=contextlib.nullcontext, _clear_composer_unlocked=lambda interrupt: None,
        _require_composer_unlocked=lambda: None, _paste_prompt_unlocked=typed.append)
    return types.SimpleNamespace(
        TmuxClaudeTransport=lambda config: transport,
        SessionBinder=lambda config, _: types.SimpleNamespace(
            resolve=lambda: types.SimpleNamespace(transcript_path=str(transcript))),
        sanitize_text=str, collapse_repeated_variation_selectors=str, escape_unsafe_slash=str,
        bridge_nonce=lambda: "clb-0011223344556677", prompt_sha256=str, append_jsonl_locked=lambda path, record: None,
        SubmitBlocked=type("SubmitBlocked", (RuntimeError,), {}), ENVELOPE_SIDECAR_SCHEMA="v1", DEFAULT_ENVELOPE_SIDECAR_TTL_SECONDS=120.0,
        content_text=lambda content: content if isinstance(content, str) else "\n".join(
            part["text"] for part in content or () if part.get("type") == "text"),
        attachment_body_candidates=lambda value: [value["prompt"]] if value and "prompt" in value else [],
        record_contains_nonce=lambda record: None, record_attachment_nonce=lambda record: None,
        is_native_interruption=lambda record: False)


class AnswerWithoutHookTest(unittest.TestCase):
    def ask(self, body, records):
        with tempfile.TemporaryDirectory() as folder:
            transcript, typed = Path(folder) / "chat.jsonl", []
            transcript.write_text('{"type": "user", "uuid": "old"}\n', encoding="utf-8")
            here = session.SlackSession(fake_bridge(transcript, typed),
                                        types.SimpleNamespace(envelope_sidecar_path=Path(folder) / "side.jsonl"))
            here.inject("D1:1", body, "context")
            self.assertEqual(typed, [body])
            with transcript.open("a", encoding="utf-8") as file:
                file.writelines(json.dumps(record) + "\n" for record in records)
            return here.poll_answer()

    @staticmethod
    def answer(parent, text):
        return {"type": "assistant", "uuid": "a-" + parent, "parentUuid": parent, "isSidechain": False,
                "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}}

    def test_the_answer_comes_back(self):
        body = "What is in\nthis file?"
        wrapped = '<pasted_content id="x1">\n%s\n</pasted_content id="x1">' % body
        for name, record in (
                ("as typed", {"type": "user", "message": {"content": body}}),
                ("long text", {"type": "user", "message": {"content": [{"type": "text", "text": wrapped}]}}),
                ("typed while busy", {"type": "attachment", "attachment": {"type": "queued_command", "prompt": body}})):
            with self.subTest(name):
                self.assertEqual(self.ask(body, [{"uuid": "q", "isSidechain": False, **record},
                                                 self.answer("q", "42")]), "42")

    def test_an_answer_to_someone_else_is_not_sent(self):
        other = {"type": "user", "uuid": "q", "isSidechain": False, "message": {"content": "typed in the terminal"}}
        self.assertIsNone(self.ask("hello", [other, self.answer("q", "42")]))


class QuestionButtonsTest(unittest.TestCase):
    def test_buttons_are_on_until_turned_off(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "slack-approval-buttons.on"
            self.assertTrue(approval.buttons_enabled(path))
            path.with_suffix(".off").touch()
            self.assertFalse(approval.buttons_enabled(path))

    def test_a_slack_only_user_is_not_sent_to_telegram(self):
        for name, text in vars(approval).items():
            if name.endswith(("_HINT", "_NOTE")):
                self.assertNotIn("텔레그램", text, name)


if __name__ == "__main__":
    unittest.main()
