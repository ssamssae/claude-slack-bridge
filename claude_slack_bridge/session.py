"""Slack session adapter: the second input door (본 창의 둘째 입구) into the main Claude window.

Reuses the Telegram bridge (``scripts/claude-telegram-bridge.py``, "clb") by
loading it with importlib — tmux pasting, composer lock, session binding,
screen detection and transcript helpers. The Telegram bridge file is never
modified; only the names listed in ``REQUIRED_CLB_NAMES`` are used. ``Bridge``,
``DurableQueue`` and ``replace_prompt`` are deliberately not used.

The Slack door types into the same tmux session as the Telegram bridge (clb
defaults: ``default`` socket, ``claude`` session) under the same composer lock
file, so the two doors never type at once. It never sends Escape to the main
window and never kills or restarts its tmux session.
"""
from __future__ import annotations

from .words import say

import importlib.util
import json
import re
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, MutableMapping

from . import session_turn_state  # 열린 턴·막 넣은 표시 공용 판정 — scripts/ 가 sys.path 에 있다

from .text import is_stop_record

DEFAULT_CLB_PATH = Path(__file__).resolve().parents[1] / "claude-telegram-bridge.py"
CLB_MODULE_NAME = "claude_telegram_bridge_for_slack"

# 막 넣은 표시(session_turn_state)의 who. clb 붙여 넣기가 환경값 CLB_INJECTOR 로 읽는다.
SLACK_INJECTOR = "slack"
# 옛 슬랙 전용 창 유닛이 주던 값. 값의 마지막 이름으로 본다(소켓·세션 이름, 잠금·사이드카 파일 이름).
# 남아 있으면 본 창이 아니라 옛 창·다른 잠금을 쓰게 되므로 거부한다.
LEFTOVER_SLACK_VALUES: dict[str, str] = {
    "CLB_TMUX_SOCKET": "slack",
    "CLB_TMUX_SESSION": "slack",
    "CLB_COMPOSER_LOCK": "slack-composer.lock",
    "CLB_ENVELOPE_SIDECAR_PATH": "slack-envelope-sidecar.jsonl",
}

REQUIRED_CLB_NAMES = (
    "Config", "TmuxClaudeTransport", "SessionBinder",
    "screen_has_question_wait", "screen_has_feedback_dialog", "screen_has_compaction",
    "screen_has_approval_wait", "screen_has_hook_block", "screen_has_active_work",
    "screen_has_usage_limit", "parse_ask_question",
    "read_askq_sidecar", "askq_settled_in_transcript", "question_title_matches",
    "bridge_nonce", "prompt_sha256", "append_jsonl_locked",
    "ENVELOPE_SIDECAR_SCHEMA", "DEFAULT_ENVELOPE_SIDECAR_TTL_SECONDS",
    "sanitize_text", "collapse_repeated_variation_selectors", "escape_unsafe_slash",
    "content_text", "attachment_body_candidates", "record_attachment_nonce", "record_contains_nonce", "is_native_interruption",
    "inject_marker_path",
    # 입력창이 비었는지(설계 §7.3 ③) — 흐린 자리표시·제안은 사람 초안이 아니다.
    "composer_input_line", "composer_suggestion_text",
    # 거울(slack_bridge/mirror.py)이 텔레그램 ambient 카드·최종 답과 같은 글을 만들 때 쓴다.
    "_format_directive_card", "AMBIENT_DIRECTIVE_HEADER", "TERMINAL_INPUT_HEADER", "clean_ambient_final_text",
    "format_task_notification_card", "is_local_command_record", "record_timestamp_seconds",
    # 클래스 메서드는 점 이름으로 본다.
    "SessionBinder.resolve", "SessionBinder._resolve_fresh_sidecar_metadata",
    "TmuxClaudeTransport.composer_lock", "TmuxClaudeTransport._clear_composer_unlocked",
    "SubmitBlocked", "TmuxClaudeTransport._paste_prompt_unlocked", "TmuxClaudeTransport.capture_pane",
    "TmuxClaudeTransport.capture_question_pane", "TmuxClaudeTransport.pane_pid",
)

# 텔레그램은 24시간이지만 슬랙 브릿지는 첫 말 전 SessionStart 기록을 30일 믿는다(Ruling 17).
SESSION_TTL_SECONDS = 30 * 24 * 3600
# 본 창 입력줄에 사람이 친 글이 있다(설계 §7.3 ③). 넣으면 그 글을 지우거나 같이 보내므로 기다린다.
COMPOSER_DRAFT = "composer_draft"
# clb SessionBinder.resolve 가 세션 기록을 못 찾을 때 내는 RuntimeError 글.
NO_SESSION_ENTRY = "no SessionStart sidecar entry"


class SessionUnbound(RuntimeError):
    """Raised by inject when no SessionStart entry binds the main window. Nothing was pasted.

    The main window is not the Slack bridge's own session, so it is never killed or
    restarted to get a fresh entry — only this Slack message fails.
    """


class InjectBlocked(RuntimeError):
    """Raised by inject when a dialog covered the input line, so no submit key was sent.

    ``pasted`` False: nothing reached the window — inject the same job again later. True: the text may
    still sit in the input line, so the job must not be retried on its own.
    """

    def __init__(self, reason: str, *, pasted: bool) -> None:
        super().__init__(reason)
        self.pasted = pasted


INTERRUPTED_NOTICE = say("클로드 창에서 멈췄어요. 이어서 시킬 일을 보내 주세요.",
    "This was stopped in the Claude Code window. Send what to do next.")


class TurnFailed(RuntimeError):
    """Raised by poll_answer when the session gave up on the injected turn ( 전달, ).

    ``code`` goes to the log; ``notice`` is one line the bridge posts to the thread before ⚠️.
    """

    def __init__(self, code: str, notice: str) -> None:
        super().__init__(code)
        self.code = code
        self.notice = notice


def _has_clb_name(module: ModuleType, dotted: str) -> bool:
    target: Any = module
    for part in dotted.split("."):
        if not hasattr(target, part):
            return False
        target = getattr(target, part)
    return True

# tmux 실패는 clb 가 RuntimeError 로 올리고, 실행 파일 문제·시간 초과는 OSError·SubprocessError 다.
TMUX_ERRORS = (RuntimeError, OSError, subprocess.SubprocessError)


def ensure_main_env(environ: MutableMapping[str, str]) -> None:
    """Mark this process's pastes as the Slack door; refuse old Slack-only env values.

    Call before load_clb and before any paste: clb reads some env values at import,
    composer_lock_path() reads CLB_COMPOSER_LOCK on every call, and the paste reads
    CLB_INJECTOR for the inject marker's ``who``.
    """
    for name, leftover in LEFTOVER_SLACK_VALUES.items():
        value = environ.get(name)
        if value and Path(value).name == leftover:
            raise RuntimeError(f"slack env left over: {name}")
    environ["CLB_INJECTOR"] = SLACK_INJECTOR


def load_clb(path: Path = DEFAULT_CLB_PATH) -> ModuleType:
    """Load the Telegram bridge as a module (grok-telegram-bridge.py precedent)."""
    spec = importlib.util.spec_from_file_location(CLB_MODULE_NAME, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load clb: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[CLB_MODULE_NAME] = module
    try:
        spec.loader.exec_module(module)
        missing = [name for name in REQUIRED_CLB_NAMES if not _has_clb_name(module, name)]
        if missing:
            raise ImportError(f"clb is missing: {', '.join(missing)}")
    except BaseException:
        sys.modules.pop(CLB_MODULE_NAME, None)
        raise
    return module


def make_config(clb: ModuleType, state_dir: Path):
    # 본 창: tmux 소켓·세션·입력 잠금·사이드카는 clb 기본값 그대로 둔다 — 텔레그램 브릿지와 같은 창,
    # 같은 잠금 파일(clb composer_lock_path), 같은 사이드카다. 잠금이 같아야 텔레그램의 잠금 안 다시
    # 보기가 슬랙 입구도 막는다. CLB_STATE_DIR·session_sidecar_path 도 그대로 둔다 — SessionStart 훅이
    # 공용 ~/.claude/state/claude-telegram-bridge-sessions.json 에 쓰고 SessionBinder 가 그걸 읽는다.
    state_dir = Path(state_dir)
    return replace(
        clb.Config.from_env(),
        state_path=state_dir / "clb.state.json",
        queue_path=state_dir / "clb.queue.jsonl",
        outbox_path=state_dir / "clb.outbox.json",
        session_ttl_seconds=SESSION_TTL_SECONDS,
    )


_WRAPPED_PASTE_RE = re.compile(r'\s*<pasted_content id="([^"]+)">\r?\n(.*?)\r?\n</pasted_content id="\1">\s*', re.DOTALL)


def _same_words(text: str) -> str:
    """넣은 글과 기록의 글을 견줄 모양. 긴 글을 싸는 껍데기와 빈칸·줄바꿈 차이는 없는 셈 친다."""
    wrapped = _WRAPPED_PASTE_RE.fullmatch(text)
    return " ".join((wrapped.group(2) if wrapped else text).split())


class SlackSession:
    """One Slack turn at a time: paste a prompt, then read its final answer."""

    def __init__(self, clb: ModuleType, config, *, clock: Callable[[], float] = time.time) -> None:
        self.clb = clb
        self.config = config
        self.clock = clock
        self.transport = clb.TmuxClaudeTransport(config)
        self.binder = clb.SessionBinder(config, self.transport)
        self.active_nonce: str | None = None
        self._transcript: Path | None = None
        self._offset = 0
        self._parents: dict[str, str | None] = {}
        self._anchor: str | None = None
        # 번호표(nonce)를 기록에 싣는 훅이 없을 때 쓴다. 공개 꾸러미에는 그 훅이 없다.
        self._sent_words = ""
        self._words_anchor: str | None = None
        # 창에 막혀 못 넣은 일의 (일 열쇠, nonce). 훅은 글이 같은 첫 봉투를 쓰므로 다시 넣을 때 같은 nonce 를 쓴다.
        self._blocked: tuple[str, str] | None = None
        # 화면에 진행 중 작업이 안 보이기 시작한 시각. turn_open 의 30초 닫힘 규칙에 넘긴다.
        self._screen_idle_since: float | None = None

    # ── 바쁜지 ───────────────────────────────────────────────────────────
    def busy(self, own_turn: bool = True) -> str:
        """Same order as the Telegram Bridge.busy_state, limited to what this adapter tracks.

        own_turn=False skips the "own turn not yet answered" step and judges only the
        screen and transcript signals (Task 5 uses it to time out a stuck turn).
        A turn any door opened (Telegram, terminal, Slack) is "generating" too: a fresh
        inject marker, or an unfinished transcript tail until the screen has looked
        idle for 30 s (session_turn_state.turn_open). An idle screen whose input line holds
        typed text is "composer_draft" (설계 §7.3 ③): the Slack door waits until it is empty.
        """
        clb = self.clb
        try:
            screen = self.transport.capture_pane(80)
        except TMUX_ERRORS:
            return "unavailable"
        now = self.clock()
        working = clb.screen_has_active_work(screen)
        if working:
            self._screen_idle_since = None
        elif self._screen_idle_since is None:
            self._screen_idle_since = now
        if clb.screen_has_question_wait(screen):
            return "question"
        if clb.screen_has_feedback_dialog(screen):
            return "approval_wait"
        if clb.screen_has_compaction(screen):
            return "compacting"
        if own_turn and self.active_nonce:
            return "generating"
        transcript = self._bound_transcript()
        if self._transcript_recently_written(transcript, now):
            return "generating"
        if clb.screen_has_approval_wait(screen):
            return "approval_wait"
        if clb.screen_has_hook_block(screen):
            return "hook_blocked"
        if self._turn_open(transcript, now):
            return "generating"
        if working:
            return "generating"
        if clb.screen_has_usage_limit(screen):
            return "usage_limited"
        if self._composer_has_draft(screen):
            return COMPOSER_DRAFT
        return "idle"

    def _composer_has_draft(self, screen: str) -> bool:
        """True when the main window's input line holds text a person typed or pasted.

        Claude Code draws the first-screen hint (Try "…") and the prompt suggestion dim in an
        empty input line; a plain capture shows them like typed text. As in
        agent_control_adapters, the line is empty only when the ANSI capture
        shows it all dim and equal to the plain text. A failed ANSI capture counts as a draft.
        """
        typed, _menu = self.clb.composer_input_line(screen)
        if not typed:
            return False
        try:
            ghost = self.clb.composer_suggestion_text(self.transport.capture_pane(80, ansi=True))
        except TMUX_ERRORS:
            return True  # 모르면 사람 초안으로 본다(초안 보호 우선)
        return not (ghost and " ".join(ghost.split()) == " ".join(typed.split()))

    def _bound_transcript(self) -> Path | None:
        try:
            return Path(self._resolve_binding().transcript_path)
        except TMUX_ERRORS:  # 바인딩 없음·tmux 실패면 기록 없이 판정한다
            return None

    def _transcript_recently_written(self, transcript: Path | None, now: float) -> bool:
        if transcript is None:
            return False
        try:
            age = now - transcript.stat().st_mtime
        except OSError:  # 기록 파일이 아직 없으면(새 세션) 이 단계는 건너뛴다
            return False
        return age < self.config.transcript_stable_seconds

    def _turn_open(self, transcript: Path | None, now: float) -> bool:
        # ignore_who 를 주지 않는다 — 어느 입구의 막 넣은 표시든(슬랙 자기 것 포함) 막 시작한 턴이다.
        return session_turn_state.turn_open(
            transcript,
            now=now,
            screen_idle_since=self._screen_idle_since,
            marker_path=self.clb.inject_marker_path(),
        )

    def _resolve_binding(self):
        """SessionBinder.resolve, plus Telegram's fresh-session fallback.

        Mirrors clb Bridge.ensure_session_binding: Claude Code
        creates the transcript only when the first prompt is submitted, so a
        freshly started session has a SessionStart entry whose file does not
        exist yet and resolve() finds nothing. Then use the single fresh
        SessionStart entry for this pane; anything else re-raises.
        """
        try:
            return self.binder.resolve()
        except RuntimeError as exc:
            if NO_SESSION_ENTRY not in str(exc):
                raise
            pending = self.binder._resolve_fresh_sidecar_metadata(self.transport.pane_pid())
            if len(pending) != 1:
                raise
            return pending[0]

    # ── 넣기 ─────────────────────────────────────────────────────────────
    def inject(self, job_key: str, body: str, context: str) -> str:
        clb = self.clb
        visible = clb.escape_unsafe_slash(clb.sanitize_text(clb.collapse_repeated_variation_selectors(body)))
        if not visible.strip():
            raise ValueError("empty slack prompt")
        try:
            binding = self._resolve_binding()
        except RuntimeError as exc:
            if NO_SESSION_ENTRY in str(exc):
                # 본 창은 끄지도 다시 띄우지도 않는다 — 이 슬랙 말만 실패한다.
                raise SessionUnbound(str(exc)) from exc
            raise
        transcript = Path(binding.transcript_path)
        nonce = self._blocked[1] if self._blocked and self._blocked[0] == job_key else clb.bridge_nonce()
        self._blocked = None
        now = self.clock()
        clb.append_jsonl_locked(self.config.envelope_sidecar_path, {
            "schema": clb.ENVELOPE_SIDECAR_SCHEMA,
            "status": "pending",
            "created_at": now,
            "expires_at": now + clb.DEFAULT_ENVELOPE_SIDECAR_TTL_SECONDS,
            "nonce": nonce,
            "queue_id": job_key,
            "update_id": 0,
            "message_id": 0,
            "prompt_sha256": clb.prompt_sha256(visible),
            "additional_context": context + "\nnonce: " + nonce,
        })
        with self.transport.composer_lock():
            try:
                start = transcript.stat().st_size
            except FileNotFoundError:
                start = 0  # 새 세션: 이 말이 제출돼야 기록 파일이 생긴다 — 처음부터 읽는다
            try:
                self.transport._require_composer_unlocked()  # 창이 떠 있으면 지우기 키도 보내지 않는다
                # interrupt=False: Escape 없이 입력줄만 비운다 — 진행 중 턴을 끊지 않는다.
                self.transport._clear_composer_unlocked(interrupt=False)
                self.transport._paste_prompt_unlocked(visible)
            except clb.SubmitBlocked as exc:
                self._blocked = (job_key, nonce)
                raise InjectBlocked(exc.reason, pasted=exc.pasted) from exc
        self.active_nonce = nonce
        self._transcript = transcript
        self._offset = start
        self._parents = {}
        self._anchor = None
        self._sent_words = _same_words(visible)
        self._words_anchor = None
        return nonce

    # ── 답 읽기 ──────────────────────────────────────────────────────────
    def poll_answer(self) -> str | None:
        if not self.active_nonce or self._transcript is None:
            return None
        try:
            with self._transcript.open("rb") as handle:
                handle.seek(self._offset)
                data = handle.read()
        except OSError:
            return None
        end = data.rfind(b"\n")
        if end < 0:
            return None  # 아직 쓰는 중인 마지막 줄은 다음에 읽는다
        self._offset += end + 1
        for raw in data[: end + 1].splitlines():
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            parent = self._remember(record)
            if self._is_own_interruption(record, parent):
                # 질문·허가 창의 「No」나 Escape. 답이 올 일이 없으므로 바로 알린다 — 전에는 2분을 기다려 뒷글이 막혔다.
                self.abandon_turn()
                raise TurnFailed("interrupted", INTERRUPTED_NOTICE)
            answer = self._own_answer(record, parent)
            if answer is not None:
                self.abandon_turn()
                return answer
        return None

    def _remember(self, record: dict[str, Any]) -> str | None:
        """Record uuid → parent, and our turn's first record carrying our nonce."""
        uuid = record.get("uuid")
        parent = record.get("parentUuid") or record.get("logicalParentUuid")
        parent = parent if isinstance(parent, str) and parent else None
        if isinstance(uuid, str) and uuid:
            self._parents[uuid] = parent
            # 훅 additionalContext 는 attachment 기록으로, 본문 안 nonce 는 user 기록으로 온다.
            if (self._anchor is None and record.get("type") in ("user", "attachment")
                    and not record.get("isSidechain")):
                found = self.clb.record_contains_nonce(record) or self.clb.record_attachment_nonce(record)
                if found == self.active_nonce:
                    self._anchor = uuid
                elif found is None and self._words_anchor is None and self._holds_sent_words(record):
                    self._words_anchor = uuid
        return parent

    def _holds_sent_words(self, record: dict[str, Any]) -> bool:
        """내가 넣은 글 그대로인 기록인가. 일하는 중에 넣은 글은 attachment(queued_command)로 남는다."""
        if record.get("isMeta") or not self._sent_words:
            return False
        if record.get("type") == "user":
            texts = [self.clb.content_text((record.get("message") or {}).get("content"))]
        else:
            texts = self.clb.attachment_body_candidates(record.get("attachment"))
        return any(_same_words(text) == self._sent_words for text in texts)

    def _is_own_interruption(self, record: dict[str, Any], parent: str | None) -> bool:
        # 텔레그램처럼 내 턴 사슬 안의 중단만 본다 — 다른 턴의 중단이 내 턴을 버리지 않게.
        return (self.clb.is_native_interruption(record) or is_stop_record(record)) and self._reaches_anchor(parent)

    def _own_answer(self, record: dict[str, Any], parent: str | None) -> str | None:
        clb = self.clb
        kind = record.get("type")
        if kind != "assistant" or record.get("isSidechain") is not False:
            return None
        message = record.get("message")
        if not isinstance(message, dict) or message.get("stop_reason") != "end_turn":
            return None
        if not self._reaches_anchor(parent):
            return None
        text = clb.content_text(message.get("content"))
        # 생각만 든 end_turn 기록이 글 기록보다 먼저 온다 — 빈 글이면 다음 기록을 기다린다.
        return text if text.strip() else None

    def _reaches_anchor(self, node: str | None) -> bool:
        anchor = self._anchor or self._words_anchor  # 번호표가 먼저다
        seen: set[str] = set()
        while node and node not in seen:
            if node == anchor:
                return True
            seen.add(node)
            node = self._parents.get(node)
        return False

    def abandon_turn(self) -> None:
        """Forget our turn (nonce, anchor uuid, read start) so busy() stops reporting it."""
        self.active_nonce = None
        self._transcript = None
        self._offset = 0
        self._parents = {}
        self._anchor = None
        self._sent_words = ""
        self._words_anchor = None

    # ── 질문 창 ──────────────────────────────────────────────────────────
    # 읽기만 한다. 질문 창·승인 카드는 텔레그램 브릿지와 사용자 몫이라 닫거나 Escape 를 보내지 않는다
    #.
    def question(self) -> dict[str, Any] | None:
        # fresh=False: 작은 화면이 그대로면 직전에 늘려 읽은 화면을 다시 쓴다(텔레그램 감시와 같은 방식).
        # 질문 창이 떠 있는 동안 0.5초마다 본 창 높이를 바꾸면 텔레그램 브릿지의 카드 읽기를 흔든다.
        return self.clb.parse_ask_question(self.transport.capture_question_pane(fresh=False))

    def open_question(self) -> tuple[str, list] | None:
        """지금 떠 있는 질문의 (tool_use_id, 질문 원본). 클로드 코드는 질문을 답한 뒤에야 기록에 쓴다.

        질문이 뜨는 순간 PreToolUse 훅(claude-askq-sidecar.sh)이 남긴 원본을 읽는다. 앞서 답한 질문의 원본일 수
        있으므로 기록에 답이 없고 화면의 제목과 맞을 때만 돌려준다.
        """
        binding = self._resolve_binding()
        saved = self.clb.read_askq_sidecar(getattr(binding, "session_id", None))
        if not saved or self.clb.askq_settled_in_transcript(binding.transcript_path, saved["tool_id"])[0]:
            return None
        title = (self.question() or {}).get("title", "")
        if not self.clb.question_title_matches(saved["questions"][0].get("question", ""), title):
            return None
        return saved["tool_id"], saved["questions"]
