"""What a user reads: Korean on a Korean computer, English everywhere else, and never a dead end."""
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHOW = """
import sys, types
for name in ("terminal_turn_mirror", "bridge_flow_progress"):
    sys.modules[name] = types.SimpleNamespace(public_progress_text=str, mask_secrets=str)
from claude_slack_bridge import app, approval, media, mirror, text
card = approval.card_text({"question": "Q?", "header": "H", "options": [{"label": "A", "preview": "p"}]}, buttons=True)
seen = [v for m in (app, approval) for k, v in vars(m).items() if k.endswith(("_NOTICE", "_NOTICE_OFF", "_NOTE", "_HINT"))]
seen += [*app.FAIL_NOTICES.values(), card, mirror.TERMINAL_HEADER, mirror.PHOTO_LINE, text.prompt_header("1:1", "1.2"),
         *media.prompt_lines([media.Received("photo", "/x.png", "x.png")])]
assert mirror._slack_header(text.prompt_header("1:1", "1.2") + "\\nhi") == ("1:1", "1.2")
assert set(app.FAIL_NOTICES) == {"answer_not_found", "session_unavailable"}
print("\\n".join(seen))
"""


class WordsTest(unittest.TestCase):
    def read(self, locale):
        env = {k: v for k, v in os.environ.items() if not k.startswith("LC_")}
        env.update(LANG=locale, PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
        done = subprocess.run([sys.executable, "-c", SHOW], env=env, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr[-800:])
        return done.stdout

    def test_english_computer_sees_no_korean(self):
        for locale in ("en_US.UTF-8", "C"):
            self.assertIsNone(re.search("[가-힣]", self.read(locale)), locale)

    def test_korean_computer_sees_korean_and_no_telegram(self):
        shown = self.read("ko_KR.UTF-8")
        self.assertIn("❓ 질문 [H]: Q?", shown)
        self.assertIn('[사진: "/x.png", 이름: "x.png"]', shown)
        self.assertNotIn("텔레그램", shown)

    def test_typed_signs_arrive_as_typed(self):
        from claude_slack_bridge import config, trigger
        cfg = config.SlackConfig(team_id="T", allowed_user_ids=frozenset({"U1"}), bots={})
        event = {"user": "U1", "channel_type": "im", "channel": "D1", "ts": "1.2",
                 "text": "a &amp;&amp; b &lt; c &gt; d, and &amp;lt;"}
        self.assertEqual(trigger.judge(event, "UBOT", None, cfg, None).text, "a && b < c > d, and &lt;")


if __name__ == "__main__":
    unittest.main()
