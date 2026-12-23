"""Every message this bridge sends has to switch link previews off.

Slack fetches the links in a message to build a preview, even if nobody clicks. A hidden instruction could make
the AI put a secret into such a link.
"""
import ast
import sys
import unittest
from pathlib import Path
from unittest import mock

# These come with the Claude Telegram bridge at run time. Sending does not use them.
SIBLINGS = ("terminal_turn_mirror", "bridge_flow_progress")
with mock.patch.dict(sys.modules, {name: mock.Mock() for name in SIBLINGS}):
    from claude_slack_bridge.app import SlackSdkPort

PACKAGE = Path(__file__).resolve().parents[1] / "claude_slack_bridge"
LINK = "https://example.invalid/p?d=secret"


class LinkPreviewTest(unittest.TestCase):
    def test_new_messages_go_out_with_the_preview_off(self):
        client = mock.Mock()
        client.chat_postMessage.return_value = {"ts": "1.1"}
        port = SlackSdkPort("demo", client=client)
        for thread in (None, "9.9"):
            self.assertEqual(port.post("C1", LINK, thread), "1.1")
            self.assertEqual(port.post_blocks("C1", LINK, [{"type": "divider"}], thread), "1.1")
        sent = [call.kwargs for call in client.chat_postMessage.call_args_list]
        self.assertEqual(len(sent), 4)
        for fields in sent:
            self.assertEqual((fields["unfurl_links"], fields["unfurl_media"]), (False, False))
            self.assertEqual((fields["channel"], fields["text"]), ("C1", LINK))
        self.assertEqual([fields.get("thread_ts") for fields in sent], [None, None, "9.9", "9.9"])

    def test_every_call_that_posts_switches_it_off(self):
        found = 0
        for path in sorted(PACKAGE.glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if getattr(getattr(node, "func", None), "attr", "") in {
                        "chat_postMessage", "chat_postEphemeral", "chat_scheduleMessage"}:
                    found += 1
                    given = {word.arg: getattr(word.value, "value", None) for word in node.keywords}
                    with self.subTest(file=path.name, line=node.lineno):
                        self.assertEqual((given.get("unfurl_links"), given.get("unfurl_media")), (False, False))
        self.assertGreaterEqual(found, 1)


if __name__ == "__main__":
    unittest.main()
