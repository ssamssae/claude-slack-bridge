"""Public-package tests. Fake Slack values stay in the T_TEST / U_TEST / xoxb-test shape."""
from __future__ import annotations

import ast
import importlib.util
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from claude_slack_bridge import __version__, card_press, cli
from claude_slack_bridge.approval_press import load_vibe
from claude_slack_bridge.cli import (
    FAIL_EN,
    FAIL_KO,
    NEXT_KO,
    OK_KO,
    VERSION,
    Runtime,
    main,
)


ROOT = Path(__file__).resolve().parents[1]
# The maintainer tree keeps the reference helper next to this package; public clones do not.
INTERNAL_REF = Path(__file__).resolve().parents[3] / "scripts" / "vibe-approve-pending.py"
INTERNAL_SKIP = "maintainer tree only: the internal reference helper is not published"


def _parts(*parts: str) -> str:
    return "".join(parts)


def _completed(code: int, stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, stdout, "")


def _response_body(data: dict[str, object], headers: dict[str, str] | None = None) -> object:
    """Real SlackResponse when slack_sdk is installed. Otherwise a non-dict with get and __getitem__."""
    try:
        from slack_sdk.web.slack_response import SlackResponse
    except ImportError:
        class Body:
            def __init__(self, payload: dict[str, object]) -> None:
                self.data = payload
                self.headers = headers or {}

            def get(self, key: str, default: object = None) -> object:
                return self.data.get(key, default)

            def __getitem__(self, key: str) -> object:
                return self.data[key]

        body: object = Body(data)
    else:
        body = SlackResponse(
            client=None,
            http_verb="POST",
            api_url="https://slack.example/api",
            req_args={},
            data=data,
            headers=headers or {},
            status_code=200,
        )
    if isinstance(body, dict):
        raise AssertionError("slack response double must not be a dict")
    return body


class _ResponseWeb:
    def __init__(self, auth: dict[str, object], opened: dict[str, object],
                 headers: dict[str, str] | None = None) -> None:
        self.headers = headers
        self.auth_body = auth
        self.open_body = opened
        self.made: list[object] = []

    def __call__(self, token: str | None = None) -> "_ResponseWeb":
        return self

    def auth_test(self) -> object:
        item = _response_body(self.auth_body, self.headers)
        self.made.append(item)
        return item

    def apps_connections_open(self, app_token: str | None = None) -> object:
        item = _response_body(self.open_body)
        self.made.append(item)
        return item


class Web:
    def __init__(self, *, auth_error: bool = False, open_error: bool = False) -> None:
        self.auth_error = auth_error
        self.open_error = open_error
        self.calls: list[object] = []

    def __call__(self, token: str | None = None) -> "Web":
        self.calls.append(token)
        return self

    def auth_test(self) -> dict[str, str]:
        if self.auth_error:
            raise RuntimeError("auth-failed")
        return {"team_id": "T_TEST", "user_id": "U_TEST", "ok": "1"}

    def apps_connections_open(self, app_token: str | None = None) -> dict[str, object]:
        self.calls.append(("open", app_token))
        if self.open_error:
            raise RuntimeError("wss://example.invalid/hidden")
        return {"ok": True, "url": "wss://example.invalid/hidden"}


class PublicPackageTest(unittest.TestCase):
    def setUp(self) -> None:
        self._home = tempfile.TemporaryDirectory()
        self.home = Path(self._home.name)
        self._old = {key: os.environ.get(key) for key in ("HOME", "LANG", "LC_ALL", "LC_MESSAGES")}
        os.environ["HOME"] = str(self.home)
        os.environ["LANG"] = "ko_KR.UTF-8"
        os.environ.pop("LC_ALL", None)
        os.environ.pop("LC_MESSAGES", None)

    def tearDown(self) -> None:
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._home.cleanup()

    def _runtime(self) -> Runtime:
        runtime = Runtime()
        runtime.install_hook = lambda: None
        runtime.hook_registered = lambda: False
        runtime.which = lambda _name: None
        runtime.version_of = lambda _name: None
        runtime.sidecar_path = lambda: self.home / "missing-sidecar.json"
        runtime.web_client = Web()
        return runtime

    def test_version_matches_package(self) -> None:
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('version = "0.2.0"', text)
        self.assertEqual(VERSION, "0.2.0")
        self.assertEqual(__version__, "0.2.0")
        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(SystemExit) as caught:
                main(["--version"])
        self.assertEqual(caught.exception.code, 0)
        self.assertIn("0.2.0", buf.getvalue())

    def test_package_links_to_public_repository(self) -> None:
        # The PyPI page shows these links; without them a reader cannot find the source or issues.
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        repo = "https://github.com/" + "ssamssae/claude-slack-bridge"
        self.assertIn("[project.urls]", text)
        for key, url in (("Homepage", repo), ("Repository", repo),
                         ("Releases", repo + "/releases"), ("Issues", repo + "/issues")):
            self.assertIn(f'{key} = "{url}"', text)

    def test_readme_failure_lines_match_doctor(self) -> None:
        korean = (ROOT / "README.ko.md").read_text(encoding="utf-8")
        english = (ROOT / "README.md").read_text(encoding="utf-8")
        for line in FAIL_KO.values():
            self.assertIn(line, korean)
        for line in FAIL_EN.values():
            self.assertIn(line, english)
        for banned in (
            _parts("아", "테나"),
            _parts("볼", "칸"),
            _parts("제", "우스"),
            _parts("아", "폴론"),
            _parts("찰", "떡이"),
            "회의실",
            _parts("ath", "ena"),
            _parts("vol", "can"),
        ):
            self.assertNotIn(banned, korean)
            self.assertNotIn(banned, english)

    def test_manifest_is_direct_message_only(self) -> None:
        text = (ROOT / "slack-app-manifest.yaml").read_text(encoding="utf-8")
        self.assertIn("Claude Code", text)
        self.assertIn("message.im", text)
        self.assertIn("im:history", text)
        self.assertIn("chat:write", text)
        self.assertIn("reactions:write", text)
        self.assertIn("files:read", text)
        for dropped in ("channels:history", "channels:read", "app_mentions:read", "message.channels", "app_mention"):
            self.assertNotIn(dropped, text)

    def test_setup_writes_private_files(self) -> None:
        runtime = self._runtime()
        answers = iter(["xoxb-test", "xapp-test"])
        runtime.getpass = lambda _prompt: next(answers)
        runtime.ask = lambda _prompt: "U_TEST"
        installed: list[int] = []
        runtime.install_hook = lambda: installed.append(1)
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["setup"], runtime=runtime)
        self.assertEqual(code, 0)
        self.assertEqual(installed, [1])
        folder = self.home / ".config" / "claude-slack-bridge"
        config = folder / "config.json"
        tokens = folder / "tokens.json"
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(tokens.stat().st_mode), 0o600)
        body = json.loads(config.read_text(encoding="utf-8"))
        self.assertEqual(body["team_id"], "T_TEST")
        self.assertEqual(body["allowed_user_ids"], ["U_TEST"])
        self.assertEqual(list(body["bots"]), ["claude"])
        self.assertEqual(body["bots"]["claude"]["display_name"], "Claude Code")
        secret = json.loads(tokens.read_text(encoding="utf-8"))
        self.assertEqual(secret["bot_token"], "xoxb-test")
        self.assertEqual(secret["app_token"], "xapp-test")
        self.assertEqual(secret["bot_user_id"], "U_TEST")
        self.assertEqual(buf.getvalue().strip().splitlines()[-3:], list(NEXT_KO))
        self.assertNotIn("xoxb-test", buf.getvalue())

    def test_setup_again_keeps_saved_values_on_enter(self) -> None:
        self._write_ready_config()
        folder = self.home / ".config" / "claude-slack-bridge"
        before = json.loads((folder / "tokens.json").read_text(encoding="utf-8"))
        runtime = self._runtime()
        runtime.getpass = lambda _prompt: ""
        runtime.ask = lambda _prompt: ""
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["setup"], runtime=runtime), 0)
        after = json.loads((folder / "tokens.json").read_text(encoding="utf-8"))
        self.assertEqual((after["bot_token"], after["app_token"]), (before["bot_token"], before["app_token"]))
        self.assertEqual(json.loads((folder / "config.json").read_text(encoding="utf-8"))["allowed_user_ids"], ["U_TEST"])

    @unittest.skipUnless(importlib.util.find_spec("bridge_setup"), "needs claude-telegram-bridge")
    def test_setup_registers_both_hooks_once(self) -> None:
        for _ in range(2):
            cli._install_hook()
        self.assertTrue(cli._hook_registered())
        hooks = json.loads((self.home / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual([len(hooks["SessionStart"]), len(hooks["PreToolUse"])], [1, 1])
        self.assertEqual(hooks["PreToolUse"][0]["matcher"], "AskUserQuestion")
        script = Path(hooks["PreToolUse"][0]["hooks"][0]["command"].strip("'\""))
        self.assertTrue(os.access(script, os.X_OK), script)

    def test_setup_rejects_bad_token_without_writing(self) -> None:
        runtime = self._runtime()
        answers = iter(["nope", "nope"])
        runtime.getpass = lambda _prompt: next(answers)
        runtime.ask = lambda _prompt: (_ for _ in ()).throw(AssertionError("asked"))
        with redirect_stdout(io.StringIO()):
            code = main(["setup"], runtime=runtime)
        self.assertEqual(code, 1)
        self.assertFalse((self.home / ".config" / "claude-slack-bridge").exists())

    def test_doctor_emits_every_failure_line(self) -> None:
        runtime = self._runtime()
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["doctor", "--lang", "ko"], runtime=runtime)
        self.assertEqual(code, 1)
        output = buf.getvalue()
        for line in FAIL_KO.values():
            self.assertIn(line, output)
        self.assertNotIn("wss://", output)
        self.assertNotIn("xoxb-test", output)

    def test_doctor_rejects_open_permissions(self) -> None:
        folder = self.home / ".config" / "claude-slack-bridge"
        folder.mkdir(parents=True)
        os.chmod(folder, 0o755)
        config = {
            "team_id": "T_TEST",
            "allowed_user_ids": ["U_TEST"],
            "bots": {"claude": {"node": "local", "display_name": "Claude Code", "secret_file": "tokens.json"}},
        }
        (folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
        (folder / "tokens.json").write_text(
            json.dumps({"bot_token": "xoxb-test", "app_token": "xapp-test", "bot_user_id": "U_TEST"}),
            encoding="utf-8",
        )
        os.chmod(folder / "config.json", 0o644)
        os.chmod(folder / "tokens.json", 0o644)
        runtime = self._runtime()
        runtime.web_client = Web()
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["doctor", "--lang", "ko"], runtime=runtime)
        self.assertEqual(code, 1)
        output = buf.getvalue()
        self.assertIn(FAIL_KO["perms"], output)
        self.assertIn(OK_KO["auth"], output)
        self.assertIn(OK_KO["socket"], output)
        self.assertNotIn("xoxb-test", output)
        self.assertNotIn("wss://", output)

    def test_doctor_capture_pane_uses_session_colon(self) -> None:
        runtime = self._runtime()
        runtime.which = lambda _name: "/usr/bin/tmux"
        recorded: list[list[str]] = []

        def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            recorded.append(list(cmd))
            if cmd[:2] == ["tmux", "has-session"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:2] == ["tmux", "capture-pane"]:
                target = cmd[cmd.index("-t") + 1] if "-t" in cmd else ""
                if target == "=claude:":
                    return subprocess.CompletedProcess(cmd, 0, "Claude Code\n❯\n", "")
                if target == "=claude":
                    return subprocess.CompletedProcess(cmd, 1, "", "can't find pane")
                return subprocess.CompletedProcess(cmd, 1, "", "can't find pane")
            return subprocess.CompletedProcess(cmd, 1, "", "")

        runtime.run = run
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["doctor", "--lang", "ko"], runtime=runtime)
        self.assertIn(OK_KO["screen"], buf.getvalue())
        captures = [cmd for cmd in recorded if "capture-pane" in cmd]
        self.assertEqual(len(captures), 1)
        argv = captures[0]
        pair = next(
            (argv[i], argv[i + 1]) for i in range(len(argv) - 1) if argv[i] == "-t"
        )
        self.assertEqual(pair, ("-t", "=claude:"))

    def test_doctor_reads_the_file_scope_from_slack(self) -> None:
        self._write_ready_config()
        for header, line in (
            ({"x-oauth-scopes": "chat:write,im:history,files:read"}, OK_KO["files"]),
            ({"X-OAuth-Scopes": "chat:write, files:read"}, OK_KO["files"]),
            ({"x-oauth-scopes": "chat:write,im:history,remote_files:read"}, FAIL_KO["files"]),
            ({}, FAIL_KO["files"]),
        ):
            with self.subTest(header=header):
                runtime = self._runtime()
                runtime.web_client = _ResponseWeb(
                    {"ok": True, "team_id": "T_TEST", "user_id": "U_TEST"}, {"ok": True}, headers=header)
                buf = io.StringIO()
                with redirect_stdout(buf):
                    main(["doctor", "--lang", "ko"], runtime=runtime)
                lines = buf.getvalue().splitlines()
                self.assertIn(OK_KO["auth"], lines)
                self.assertIn(line, lines)
        self.assertIn("files:read", FAIL_KO["files"])
        self.assertIn("files:read", FAIL_EN["files"])

    def test_readmes_say_this_is_the_last_feature_update(self) -> None:
        korean = (ROOT / "README.ko.md").read_text(encoding="utf-8")
        english = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("마지막 기능 업데이트입니다. 앞으로의 새 기능은 통합판에 들어갑니다.", korean)
        self.assertIn("last feature update", english)
        for text in (korean, english):
            self.assertIn("SLACK_BRIDGE_TYPING=0", text)
            self.assertIn("files:read", text)

    def test_doctor_hides_socket_errors(self) -> None:
        self._write_ready_config()
        runtime = self._runtime()
        runtime.web_client = Web(open_error=True)
        runtime.which = lambda _name: "/usr/bin/tmux"
        runtime.run = lambda _cmd: _completed(0, "Claude Code\n❯\n")
        runtime.hook_registered = lambda: True
        sidecar = self.home / "sidecar.json"
        sidecar.write_text("{}", encoding="utf-8")
        runtime.sidecar_path = lambda: sidecar
        runtime.version_of = lambda name: "0.14.29" if "telegram" in name else "3.51.0"
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["doctor", "--lang", "en"], runtime=runtime)
        self.assertEqual(code, 1)
        self.assertIn(FAIL_EN["socket"], buf.getvalue())
        self.assertNotIn("wss://", buf.getvalue())
        self.assertNotIn("hidden", buf.getvalue())

    def test_doctor_accepts_non_dict_slack_response(self) -> None:
        self._write_ready_config()
        runtime = self._runtime()
        web = _ResponseWeb(
            {"ok": True, "team_id": "T_TEST", "user_id": "U_TEST"},
            {"ok": True, "url": "wss://example.invalid/hidden"},
        )
        runtime.web_client = web
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["doctor", "--lang", "ko"], runtime=runtime)
        output = buf.getvalue()
        self.assertIn(OK_KO["auth"], output)
        self.assertIn(OK_KO["socket"], output)
        self.assertNotIn(FAIL_KO["auth"], output)
        self.assertNotIn(FAIL_KO["socket"], output)
        self.assertNotIn("wss://", output)
        self.assertNotIn("hidden", output)
        self.assertNotIn("xoxb-test", output)
        self.assertGreaterEqual(len(web.made), 2)
        for item in web.made:
            self.assertNotIsInstance(item, dict)
            self.assertEqual(item.get("ok"), True)
            self.assertEqual(item["ok"], True)
        try:
            from slack_sdk.web.slack_response import SlackResponse
        except ImportError:
            pass
        else:
            for item in web.made:
                self.assertIsInstance(item, SlackResponse)

        runtime.web_client = _ResponseWeb(
            {"ok": True, "team_id": "", "user_id": "U_TEST"},
            {"ok": False},
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["doctor", "--lang", "ko"], runtime=runtime)
        output = buf.getvalue()
        self.assertIn(FAIL_KO["auth"], output)
        self.assertIn(FAIL_KO["socket"], output)
        self.assertNotIn(OK_KO["auth"], output)
        self.assertNotIn(OK_KO["socket"], output)

    def test_start_without_session_exits_2(self) -> None:
        runtime = self._runtime()
        runtime.which = lambda _name: "/usr/bin/tmux"
        runtime.run = lambda _cmd: _completed(1)
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["start"], runtime=runtime)
        self.assertEqual(code, 2)
        self.assertIn("tmux new -s claude", buf.getvalue())
        self.assertIn("\nclaude\n", buf.getvalue() + "\n")

    def test_once_probe_checks_connection_without_tmux(self) -> None:
        self._write_ready_config()
        runtime = self._runtime()
        web = Web()
        runtime.web_client = web

        def explode(_name: str) -> str:
            raise AssertionError("tmux should not be checked")

        runtime.which = explode
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["start", "--once-probe"], runtime=runtime)
        self.assertEqual(code, 0)
        self.assertIn("probe ok team=T_TEST", buf.getvalue())
        self.assertNotIn("wss://", buf.getvalue())
        self.assertNotIn("xoxb-test", buf.getvalue())
        self.assertTrue(any(item == "xoxb-test" for item in web.calls))

    def test_load_vibe_uses_card_press(self) -> None:
        self.assertIs(load_vibe(), card_press)
        source = Path(card_press.__file__).read_text(encoding="utf-8")
        for banned in ("NODES", "ssh", "notify", _parts("아", "테나"), _parts("mac", "mini")):
            self.assertNotIn(banned, source)

    @unittest.skipUnless(INTERNAL_REF.is_file(), INTERNAL_SKIP)
    def test_card_press_matches_internal_helpers(self) -> None:
        internal = _load_internal()
        question = {
            "kind": "question",
            "signature": "sig",
            "title": "Go?",
            "options": [(1, "Yes"), (2, "No")],
            "multi": False,
            "preview_layout": False,
            "selected": 1,
            "freeform": "Type",
        }
        other = {"kind": "approval", "signature": "sig", "options": [(1, "Yes")]}
        first = _ask(card_press, question, "screen-a")
        self.assertEqual(first, _ask(internal, question, "screen-a"))
        self.assertEqual(first["kind"], "question")
        second = _ask(card_press, other, "screen-b")
        self.assertIsNone(second)
        self.assertIsNone(_ask(internal, other, "screen-b"))
        left = _apply(card_press, question, "screen-c")
        right = _apply(internal, question, "screen-c")
        self.assertEqual(left, right)
        self.assertEqual(left[0], "sent")
        self.assertEqual(left[1], [("send-keys", "-t", "%1", "1")])

    def _write_ready_config(self) -> None:
        folder = self.home / ".config" / "claude-slack-bridge"
        folder.mkdir(parents=True)
        os.chmod(folder, 0o700)
        config = {
            "team_id": "T_TEST",
            "allowed_user_ids": ["U_TEST"],
            "bots": {"claude": {"node": "local", "display_name": "Claude Code", "secret_file": "tokens.json"}},
        }
        (folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
        (folder / "tokens.json").write_text(
            json.dumps({"bot_token": "xoxb-test", "app_token": "xapp-test", "bot_user_id": "U_TEST"}),
            encoding="utf-8",
        )
        os.chmod(folder / "config.json", 0o600)
        os.chmod(folder / "tokens.json", 0o600)


class Bind:
    session_id = "s1"


class Bridge:
    def __init__(self, parsed: dict) -> None:
        self.parsed = parsed

    def read_askq_sidecar(self, session_id: str | None) -> None:
        return None

    def parse_ask_question(self, screen: str, question_tool: object = None, session_id: str | None = None) -> dict:
        return self.parsed


class Transport:
    def __init__(self, screen: str) -> None:
        self.screen = screen
        self.keys: list[tuple[str, ...]] = []

    def capture_pane(self, _lines: int) -> str:
        return self.screen

    def composer_lock(self) -> "Transport":
        return self

    def __enter__(self) -> "Transport":
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def resolve_pane_target(self) -> str:
        return "%1"

    def tmux(self, *args: str) -> None:
        self.keys.append(args)


def _ask(module: object, parsed: dict, screen: str) -> dict | None:
    return module.claude_question(Bridge(parsed), screen, Bind())


def _apply(module: object, parsed: dict, screen: str) -> tuple[str, list[tuple[str, ...]]]:
    transport = Transport(screen)
    status = module.apply_claude_question(Bridge(parsed), transport, Bind(), "sig", 1, False)
    return status, transport.keys


def _load_internal() -> object:
    path = INTERNAL_REF
    spec = importlib.util.spec_from_file_location("vibe_approve_pending_ref", path)
    if spec is None or spec.loader is None:
        raise AssertionError(f"internal reference missing: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SyntaxGuardTest(unittest.TestCase):
    def test_package_files_parse(self) -> None:
        for path in (ROOT / "claude_slack_bridge").glob("*.py"):
            ast.parse(path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
