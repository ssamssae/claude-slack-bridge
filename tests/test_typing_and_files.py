"""The working status and the files a user uploads, run on the published package only.

Slack is faked: the Web API is a recording client, and the file comes from a real HTTP server on 127.0.0.1.
"""
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

# These come with the Claude Telegram bridge at run time. This test does not use them.
SIBLINGS = ("terminal_turn_mirror", "bridge_flow_progress")
with mock.patch.dict(sys.modules, {name: mock.Mock() for name in SIBLINGS}):
    from claude_slack_bridge.app import TYPING_ENV, BridgeApp, SlackSdkPort
    from claude_slack_bridge.config import BotConfig, SlackConfig

TS = "1700000000.000100"
PHOTO = b"\x89PNG\r\n\x1a\n" + bytes(32)


class FakeSession:
    def __init__(self):
        self.prompts, self.answers, self.active = [], [], False

    def busy(self, own_turn=True):
        return "generating" if self.active else "idle"

    def inject(self, job_key, body, context):
        self.prompts.append(body)
        self.active = True
        return "nonce"

    def poll_answer(self):
        if self.active and self.answers:
            self.active = False
            return self.answers.pop()
        return None


class FileHandler(BaseHTTPRequestHandler):
    status = 200

    def do_GET(self):  # noqa: N802
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(PHOTO)))
        self.end_headers()
        self.wfile.write(PHOTO)

    def log_message(self, *_args):
        pass


class TypingAndFilesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        self.server = HTTPServer(("127.0.0.1", 0), FileHandler)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop(TYPING_ENV, None)
        self.client, self.session = mock.Mock(), FakeSession()
        self.client.chat_postMessage.return_value = {"ts": "1.1"}

    def app(self, lang="en"):
        bot = BotConfig("claude", "local", "Claude Code", (), (), "tokens.json")
        config = SlackConfig("T_TEST", frozenset({"U_TEST"}), {"claude": bot})
        base = "http://127.0.0.1:%d" % self.server.server_port
        port = SlackSdkPort("demo", client=self.client, files_base=base, sleep=lambda _seconds: None)
        return BridgeApp(config, "claude", "U_BOT", port, self.session, self.state, main_window=True, lang=lang)

    def message(self, **more):
        return {"type": "message", "channel_type": "im", "channel": "D_TEST", "user": "U_TEST", "text": "look",
                "ts": TS, **more}

    def photo(self):
        url = "http://127.0.0.1:%d/a.png" % self.server.server_port
        return self.message(subtype="file_share", files=[
            {"name": "a.png", "mimetype": "image/png", "size": len(PHOTO), "url_private_download": url}])

    def statuses(self):
        return [call.kwargs["status"] for call in self.client.assistant_threads_setStatus.call_args_list]

    def run_turn(self, app, event):
        app.on_event(event)
        app.tick()
        app.tick()
        self.session.answers.append("done")
        app.tick()

    def test_status_shows_during_the_turn_only(self):
        self.run_turn(self.app(), self.message())
        self.assertEqual(self.statuses(), ["Working", ""])
        self.assertEqual(self.client.chat_postMessage.call_args.kwargs["text"], "done")

    def test_failing_status_does_not_block_the_answer(self):
        self.client.assistant_threads_setStatus.side_effect = RuntimeError("down")
        self.run_turn(self.app(), self.message())
        self.assertEqual(self.client.chat_postMessage.call_args.kwargs["text"], "done")

    def test_status_can_be_turned_off(self):
        os.environ[TYPING_ENV] = "0"
        self.run_turn(self.app(), self.message())
        self.assertEqual(self.statuses(), [])

    def test_photo_reaches_claude_code(self):
        self.run_turn(self.app(), self.photo())
        saved = self.state / "files" / (TS.replace(".", "") + "-1.png")
        self.assertEqual(saved.read_bytes(), PHOTO)
        self.assertEqual(len(self.session.prompts), 1)
        self.assertIn(str(saved), self.session.prompts[0])
        self.assertIn("look", self.session.prompts[0])

    def test_missing_scope_is_explained(self):
        with mock.patch.object(FileHandler, "status", 403):
            self.app().on_event(self.photo())
        self.assertIn("files:read", self.client.chat_postMessage.call_args.kwargs["text"])
        self.assertEqual(self.session.prompts, [])


if __name__ == "__main__":
    unittest.main()
