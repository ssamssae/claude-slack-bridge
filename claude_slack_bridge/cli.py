"""Beginner command line for the public Slack bridge."""
from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import warnings
from pathlib import Path
from typing import Any

from .words import system_lang

VERSION = "0.2.0"
APP = "claude-slack-bridge"
BOT_KEY = "claude"
TG_MIN = "0.14.29"
SDK_MIN = "3.51"
SESSION_FRESH_SECONDS = 24 * 3600
CLAUDE_MARKERS = ("Claude Code", "Welcome to Claude", "❯")

# Doctor failure lines. README tables copy these strings exactly.
FAIL_KO = {
    "config": "❌ 설정 없음. 고치기: claude-slack-bridge setup",
    "perms": "❌ 설정 폴더 권한은 0700, 설정 파일과 토큰 파일 권한은 0600이어야 합니다. 고치기: chmod 700 ~/.config/claude-slack-bridge && chmod 600 ~/.config/claude-slack-bridge/config.json ~/.config/claude-slack-bridge/tokens.json",
    "token": "❌ 토큰 꼴이 아닙니다. 고치기: claude-slack-bridge setup",
    "auth": "❌ 슬랙 인증에 실패했습니다. 고치기: claude-slack-bridge setup",
    "files": "❌ 사진·파일·음성을 받는 권한(files:read)이 없습니다. 글은 그대로 됩니다. 고치기: api.slack.com/apps → 내 앱 → OAuth & Permissions → Bot Token Scopes에 files:read를 넣고 같은 화면의 Reinstall to를 누르세요",
    "socket": "❌ 소켓 모드 연결을 열지 못했습니다. 고치기: 앱 토큰에 connections:write 권한을 넣고 claude-slack-bridge setup",
    "tmux": "❌ tmux가 없습니다. 고치기: tmux를 설치하세요",
    "session": "❌ tmux 세션 claude가 없습니다. 고치기: tmux new -s claude",
    "screen": "❌ 그 창에 Claude Code 화면이 없습니다. 고치기: 그 세션 안에서 claude를 실행하세요",
    "hook": "❌ Claude Code 훅(세션·질문)이 등록되지 않았습니다. 고치기: claude-slack-bridge setup",
    "sidecar": "❌ 세션 파일이 최근 24시간 안에 갱신되지 않았습니다. 고치기: tmux 세션에서 claude를 다시 시작하세요",
    "telegram": "❌ claude-telegram-bridge 버전이 0.14.29 이상이 아닙니다. 고치기: pip install 'claude-telegram-bridge>=0.14.29'",
    "slack_sdk": "❌ slack_sdk 버전이 3.51 이상이 아닙니다. 고치기: pip install 'slack_sdk>=3.51,<4'",
}
FAIL_EN = {
    "config": "❌ Config file is missing. Fix: claude-slack-bridge setup",
    "perms": "❌ The config directory must be mode 0700, and the config and token files must be mode 0600. Fix: chmod 700 ~/.config/claude-slack-bridge && chmod 600 ~/.config/claude-slack-bridge/config.json ~/.config/claude-slack-bridge/tokens.json",
    "token": "❌ Token shape is wrong. Fix: claude-slack-bridge setup",
    "auth": "❌ Slack auth.test failed. Fix: claude-slack-bridge setup",
    "files": "❌ The Slack app has no files:read scope, so photos, files, and voice cannot be received. Text still works. Fix: open api.slack.com/apps → your app → OAuth & Permissions → Bot Token Scopes, add files:read, and press Reinstall to on the same page",
    "socket": "❌ Could not open a Socket Mode connection. Fix: create an app token with connections:write and run claude-slack-bridge setup",
    "tmux": "❌ tmux is not installed. Fix: install tmux",
    "session": "❌ tmux session claude is missing. Fix: tmux new -s claude",
    "screen": "❌ That window is not a Claude Code screen. Fix: run claude inside that session",
    "hook": "❌ The Claude Code hooks (session and question) are not registered. Fix: claude-slack-bridge setup",
    "sidecar": "❌ The session file was not updated in the last 24 hours. Fix: start claude again inside the tmux session",
    "telegram": "❌ claude-telegram-bridge is older than 0.14.29. Fix: pip install 'claude-telegram-bridge>=0.14.29'",
    "slack_sdk": "❌ slack_sdk is older than 3.51 or missing. Fix: pip install 'slack_sdk>=3.51,<4'",
}
OK_KO = {
    "config": "✅ 설정 파일이 있습니다.",
    "perms": "✅ 설정 폴더 권한은 0700이고 토큰 파일 권한은 0600입니다.",
    "token": "✅ 토큰 꼴이 맞습니다.",
    "auth": "✅ 슬랙 인증에 성공했습니다.",
    "files": "✅ 사진·파일·음성을 받는 권한(files:read)이 있습니다.",
    "socket": "✅ 소켓 모드 연결을 열었습니다.",
    "tmux": "✅ tmux가 있습니다.",
    "session": "✅ tmux 세션 claude가 있습니다.",
    "screen": "✅ 그 창에 Claude Code 화면이 있습니다.",
    "hook": "✅ Claude Code 훅(세션·질문)이 등록되어 있습니다.",
    "sidecar": "✅ 세션 파일이 최근 24시간 안에 갱신되었습니다.",
    "telegram": "✅ claude-telegram-bridge 버전이 0.14.29 이상입니다.",
    "slack_sdk": "✅ slack_sdk 버전이 3.51 이상입니다.",
}
OK_EN = {
    "config": "✅ Config file is present.",
    "perms": "✅ Config directory is mode 0700 and the token file is mode 0600.",
    "token": "✅ Token shape is valid.",
    "auth": "✅ Slack auth.test succeeded.",
    "files": "✅ The Slack app can receive photos, files, and voice (files:read).",
    "socket": "✅ Socket Mode connection opened.",
    "tmux": "✅ tmux is installed.",
    "session": "✅ tmux session claude exists.",
    "screen": "✅ That window shows Claude Code.",
    "hook": "✅ The Claude Code hooks (session and question) are registered.",
    "sidecar": "✅ The session file was updated in the last 24 hours.",
    "telegram": "✅ claude-telegram-bridge is 0.14.29 or newer.",
    "slack_sdk": "✅ slack_sdk is 3.51 or newer.",
}
NEXT_KO = (
    "다음: tmux new -s claude",
    "다음: 그 창에서 claude",
    "다음: 다른 창에서 claude-slack-bridge start",
)
NEXT_EN = (
    "Next: tmux new -s claude",
    "Next: run claude in that window",
    "Next: run claude-slack-bridge start in another window",
)
CHECK_ORDER = (
    "config", "perms", "token", "auth", "files", "socket", "tmux", "session",
    "screen", "hook", "sidecar", "telegram", "slack_sdk",
)


def detect_lang(explicit: str | None) -> str:
    if explicit in ("ko", "en"):
        return explicit
    return system_lang()


def fail_text(lang: str, key: str) -> str:
    return (FAIL_KO if lang == "ko" else FAIL_EN)[key]


def config_dir() -> Path:
    return Path.home() / ".config" / APP


def config_file() -> Path:
    return config_dir() / "config.json"


def tokens_file() -> Path:
    return config_dir() / "tokens.json"


def state_dir() -> Path:
    return config_dir() / "state"


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, 0o600)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def _bot_shape(value: object) -> bool:
    return isinstance(value, str) and value.startswith("xoxb-") and len(value) > len("xoxb-")


def _app_shape(value: object) -> bool:
    return isinstance(value, str) and value.startswith("xapp-") and len(value) > len("xapp-")


def _token_shape(data: Any) -> bool:
    return isinstance(data, dict) and _bot_shape(data.get("bot_token")) and _app_shape(data.get("app_token"))


def _config_shape(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    allowed = data.get("allowed_user_ids")
    bots = data.get("bots")
    team = data.get("team_id")
    return (
        isinstance(team, str) and team.startswith("T")
        and isinstance(allowed, list) and len(allowed) > 0
        and isinstance(bots, dict) and len(bots) > 0
    )


def _parse_version(value: str) -> tuple[int, ...]:
    nums: list[int] = []
    for part in value.split("."):
        digits = ""
        for char in part:
            if char.isdigit():
                digits += char
            else:
                break
        if not digits:
            break
        nums.append(int(digits))
    return tuple(nums)


def _at_least(found: str | None, minimum: str) -> bool:
    if not found:
        return False
    left, right = _parse_version(found), _parse_version(minimum)
    width = max(len(left), len(right))
    left = left + (0,) * (width - len(left))
    right = right + (0,) * (width - len(right))
    return left >= right


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(cmd, capture_output=True, text=True)
    except OSError as exc:
        return subprocess.CompletedProcess(cmd, 127, "", type(exc).__name__)


def _web_client(token: str | None = None) -> Any:
    from slack_sdk import WebClient
    return WebClient(token=token) if token else WebClient()


def _version_of(name: str) -> str | None:
    from importlib.metadata import PackageNotFoundError, version
    for candidate in (name, name.replace("_", "-"), name.replace("-", "_")):
        try:
            return version(candidate)
        except PackageNotFoundError:
            continue
        except Exception:
            return None
    return None


def _import_bridge_setup() -> Any:
    import bridge_setup
    return bridge_setup


QUESTION_HOOK = "claude-askq-sidecar.sh"


def _install_question_hook(bridge_setup: Any, hook_file: Path, settings_file: Path) -> None:
    """Claude Code writes a question to its transcript only after it is answered. This hook saves it when it opens."""
    question_hook = hook_file.with_name(QUESTION_HOOK)
    if not question_hook.exists():
        bridge_setup.install_session_start_hook(question_hook, lambda: bridge_setup.packaged_hook(QUESTION_HOOK))
    bridge_setup.merge_hook(settings_file, question_hook, event="PreToolUse", matcher="AskUserQuestion", timeout=5)


def _install_hook() -> None:
    """Install the two Claude Code hooks. Skip a hook that is already registered."""
    bridge_setup = _import_bridge_setup()
    install_session_start_hook = bridge_setup.install_session_start_hook
    hook_registered = bridge_setup.hook_registered
    write_settings_with_backup = bridge_setup.write_settings_with_backup
    hook_file = bridge_setup.default_hook_file()
    settings_file = bridge_setup.default_settings_file()
    if not hook_file.exists():
        install_session_start_hook(hook_file)
    _install_question_hook(bridge_setup, hook_file, settings_file)
    settings, mode = bridge_setup.load_settings(settings_file)
    if hook_registered(settings, hook_file):
        return
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise RuntimeError("hooks")
    entries = hooks.setdefault("SessionStart", [])
    if not isinstance(entries, list):
        raise RuntimeError("SessionStart")
    entries.append({
        "hooks": [{
            "type": "command",
            "command": bridge_setup.normalized_hook_path(hook_file)[1],
        }]
    })
    write_settings_with_backup(settings_file, settings, mode=mode)


def _hook_registered() -> bool:
    bridge_setup = _import_bridge_setup()
    hook_file = bridge_setup.default_hook_file()
    if not hook_file.is_file():
        return False
    settings, _mode = bridge_setup.load_settings(bridge_setup.default_settings_file())
    return bool(bridge_setup.hook_registered(settings, hook_file)
                and bridge_setup.hook_registered(settings, hook_file.with_name(QUESTION_HOOK), "PreToolUse"))


def _sidecar_path() -> Path:
    bridge_setup = _import_bridge_setup()
    hook_session_sidecar_file = bridge_setup.hook_session_sidecar_file
    override = os.environ.get("CLB_SESSION_SIDECAR", "").strip()
    if override:
        return Path(override).expanduser()
    return hook_session_sidecar_file()


class Runtime:
    """Seams tests replace. The real command line uses the defaults."""

    def __init__(self) -> None:
        self.getpass = getpass.getpass
        self.ask = input
        self.web_client = _web_client
        self.run = _run
        self.which = shutil.which
        self.version_of = _version_of
        self.clock = time.time
        self.install_hook = _install_hook
        self.hook_registered = _hook_registered
        self.sidecar_path = _sidecar_path


def _emit(ok: bool, lang: str, key: str) -> bool:
    table = (OK_KO if lang == "ko" else OK_EN) if ok else (FAIL_KO if lang == "ko" else FAIL_EN)
    print(table[key])
    return ok


def _prompts(lang: str) -> tuple[str, str, str, str]:
    if lang == "ko":
        return (
            "봇 토큰 (xoxb-로 시작, 입력은 숨김): ",
            "앱 토큰 (xapp-로 시작, connections:write, 입력은 숨김): ",
            "슬랙에서 프로필을 열고, ⋮ 를 누르고, 멤버 ID 복사를 누르세요.",
            "내 슬랙 사용자 ID (U로 시작): ",
        )
    return (
        "Bot token (starts with xoxb-, input hidden): ",
        "App token (starts with xapp-, connections:write, input hidden): ",
        "Open your Slack profile, click the three dots, then Copy member ID.",
        "Your Slack user ID (starts with U): ",
    )


def cmd_setup(runtime: Runtime, lang: str) -> int:
    bot_prompt, app_prompt, guide, user_prompt = _prompts(lang)
    saved = _read_json(tokens_file()) or {}
    if saved:
        print("이미 저장한 값을 그대로 쓰려면 Enter만 누르세요." if lang == "ko" else "Press Enter to keep a saved value.")
    bot = runtime.getpass(bot_prompt).strip() or str(saved.get("bot_token") or "")
    app = runtime.getpass(app_prompt).strip() or str(saved.get("app_token") or "")
    if not (_bot_shape(bot) and _app_shape(app)):
        print(fail_text(lang, "token"))
        return 1
    try:
        auth = runtime.web_client(token=bot).auth_test()
        team = str(auth["team_id"])
        bot_user = str(auth["user_id"])
    except Exception:
        print(fail_text(lang, "auth"))
        return 1
    if not (team.startswith("T") and bot_user.startswith("U")):
        print(fail_text(lang, "auth"))
        return 1
    print(guide)
    known = (_read_json(config_file()) or {}).get("allowed_user_ids") or [""]
    user = runtime.ask(user_prompt).strip() or str(known[0])
    if not (user.startswith("U") and len(user) > 1):
        print(fail_text(lang, "config"))
        return 1
    config = {
        "team_id": team,
        "allowed_user_ids": [user],
        "bots": {
            BOT_KEY: {
                "node": "local",
                "display_name": "Claude Code",
                "name_tags": [],
                "title_tags": [],
                "secret_file": "tokens.json",
            }
        },
    }
    tokens = {"bot_token": bot, "app_token": app, "bot_user_id": bot_user}
    _write_private(config_file(), json.dumps(config, ensure_ascii=False, indent=2) + "\n")
    _write_private(tokens_file(), json.dumps(tokens, ensure_ascii=False, indent=2) + "\n")
    try:
        runtime.install_hook()
    except Exception:
        print(fail_text(lang, "hook"))
        return 1
    for line in NEXT_KO if lang == "ko" else NEXT_EN:
        print(line)
    return 0


def _session_up(runtime: Runtime) -> bool:
    if not runtime.which("tmux"):
        return False
    proc = runtime.run(["tmux", "has-session", "-t", "=claude"])
    return proc.returncode == 0


def _capture(runtime: Runtime) -> str:
    # Pane targets need a trailing colon. "=claude" alone is "can't find pane" on tmux 3.6.
    proc = runtime.run(["tmux", "capture-pane", "-p", "-t", "=claude:"])
    if proc.returncode != 0:
        return ""
    return proc.stdout or ""


def _perms_ok() -> bool:
    root = config_dir()
    cfg = config_file()
    tokens = tokens_file()
    try:
        return (
            root.is_dir() and _mode(root) == 0o700
            and cfg.is_file() and _mode(cfg) == 0o600
            and tokens.is_file() and _mode(tokens) == 0o600
        )
    except OSError:
        return False


def _try_auth(runtime: Runtime, tokens: Any) -> tuple[bool, bool]:
    """(auth.test succeeded, the bot token has files:read). Slack lists the scopes in a response header."""
    if not _token_shape(tokens):
        return False, False
    try:
        auth = runtime.web_client(token=tokens["bot_token"]).auth_test()
        team = auth.get("team_id")
    except Exception:
        return False, False
    if not (team and str(team).startswith("T")):
        return False, False
    headers = getattr(auth, "headers", None) or {}
    granted = next((value for name, value in headers.items() if name.lower() == "x-oauth-scopes"), "")
    return True, "files:read" in [scope.strip() for scope in str(granted).split(",")]


def _try_socket(runtime: Runtime, tokens: Any) -> bool:
    """Open a Socket Mode connection. The URL in the response is never printed."""
    if not _token_shape(tokens):
        return False
    try:
        opened = runtime.web_client().apps_connections_open(app_token=tokens["app_token"])
        if opened.get("ok") is False:
            return False
    except Exception:
        return False
    return True


def _sidecar_fresh(runtime: Runtime) -> bool:
    try:
        path = runtime.sidecar_path()
        if not path.is_file():
            return False
        return runtime.clock() - path.stat().st_mtime <= SESSION_FRESH_SECONDS
    except Exception:
        return False


def cmd_doctor(runtime: Runtime, lang: str) -> int:
    tokens = _read_json(tokens_file())
    tmux_ok = bool(runtime.which("tmux"))
    session_ok = _session_up(runtime) if tmux_ok else False
    screen_ok = session_ok and any(marker in _capture(runtime) for marker in CLAUDE_MARKERS)
    try:
        hook_ok = bool(runtime.hook_registered())
    except Exception:
        hook_ok = False
    auth_ok, files_ok = _try_auth(runtime, tokens)
    results = {
        "config": _config_shape(_read_json(config_file())),
        "perms": _perms_ok(),
        "token": _token_shape(tokens),
        "auth": auth_ok,
        "files": files_ok,
        "socket": _try_socket(runtime, tokens),
        "tmux": tmux_ok,
        "session": session_ok,
        "screen": screen_ok,
        "hook": hook_ok,
        "sidecar": _sidecar_fresh(runtime),
        "telegram": _at_least(runtime.version_of("claude-telegram-bridge"), TG_MIN),
        "slack_sdk": _at_least(runtime.version_of("slack_sdk"), SDK_MIN),
    }
    failed = 0
    for key in CHECK_ORDER:
        if not _emit(results[key], lang, key):
            failed += 1
    return 1 if failed else 0


def _print_session_help(lang: str) -> None:
    if lang == "ko":
        print("tmux 세션 claude가 없습니다.")
    else:
        print("tmux session claude is missing.")
    print("tmux new -s claude")
    print("claude")


def _lock(directory: Path) -> int | None:
    import fcntl
    fd = os.open(directory / "bridge.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def _probe(runtime: Runtime, lang: str) -> int:
    tokens = _read_json(tokens_file())
    if not _config_shape(_read_json(config_file())):
        print(fail_text(lang, "config"))
        return 1
    if not _token_shape(tokens):
        print(fail_text(lang, "token"))
        return 1
    from .app import probe
    return probe(tokens, web_client=runtime.web_client)


def _foreground(runtime: Runtime, lang: str) -> int:
    from .app import BridgeApp, SlackSdkPort, load_secret, run_socket_mode
    from .config import load_config
    from .session import SlackSession, ensure_main_env, load_clb, make_config

    try:
        ensure_main_env(os.environ)
    except RuntimeError:
        print(fail_text(lang, "session"))
        return 1
    try:
        import claude_telegram_bridge
        clb = load_clb(Path(claude_telegram_bridge.__file__))
    except Exception:
        print(fail_text(lang, "telegram"))
        return 1
    folder = state_dir()
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    try:
        clb_config = make_config(clb, folder)
        cfg = load_config(config_file())
        secret = load_secret(tokens_file())
    except PermissionError:
        print(fail_text(lang, "perms"))
        return 1
    except ValueError:
        print(fail_text(lang, "config"))
        return 1
    except OSError:
        print(fail_text(lang, "config"))
        return 1
    if not _token_shape(secret) or not str(secret.get("bot_user_id", "")).startswith("U"):
        print(fail_text(lang, "token"))
        return 1
    if BOT_KEY not in cfg.bots:
        print(fail_text(lang, "config"))
        return 1
    if _lock(folder) is None:
        print("이미 실행 중입니다." if lang == "ko" else "The bridge is already running.")
        return 1
    port = SlackSdkPort(secret["bot_token"])
    session = SlackSession(clb, clb_config)
    app = BridgeApp(cfg, BOT_KEY, secret["bot_user_id"], port, session, folder, lang=lang)
    # slack_sdk 가 「작업 중」을 켤 때마다 이 경고를 찍는다. 동작에는 문제가 없고 손님에게는 고장으로 보인다.
    warnings.filterwarnings("ignore", message=r"assistant\.threads\.setStatus is deprecated")
    print("브릿지를 켰습니다. 슬랙에서 앱에 1:1 글을 보내 보세요. 끄려면 Ctrl+C를 누르세요." if lang == "ko"
          else "The bridge is running. Send the app a direct message in Slack. Press Ctrl+C to stop.", flush=True)
    try:
        run_socket_mode(app, secret["app_token"], secret["bot_token"])
    except KeyboardInterrupt:
        print("브릿지를 껐습니다." if lang == "ko" else "The bridge stopped.")
    return 0


def cmd_start(runtime: Runtime, lang: str, once_probe: bool) -> int:
    if once_probe:
        return _probe(runtime, lang)
    if not _session_up(runtime):
        _print_session_help(lang)
        return 2
    return _foreground(runtime, lang)


def main(argv: list[str] | None = None, runtime: Runtime | None = None) -> int:
    runtime = runtime or Runtime()
    parser = argparse.ArgumentParser(prog=APP, description="Slack direct messages for one Claude Code terminal.")
    parser.add_argument("--version", action="version", version=VERSION)
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("setup", help="save tokens and install the Claude Code session hook")
    doctor = commands.add_parser("doctor", help="print one line per check")
    doctor.add_argument("--lang", choices=("ko", "en"))
    start = commands.add_parser("start", help="run the bridge in the foreground")
    start.add_argument("--once-probe", action="store_true", help="check the Slack connection and exit")
    args = parser.parse_args(argv)
    if args.cmd == "setup":
        return cmd_setup(runtime, detect_lang(None))
    if args.cmd == "doctor":
        return cmd_doctor(runtime, detect_lang(args.lang))
    if args.cmd == "start":
        return cmd_start(runtime, detect_lang(None), args.once_probe)
    return 2


if __name__ == "__main__":
    sys.exit(main())
