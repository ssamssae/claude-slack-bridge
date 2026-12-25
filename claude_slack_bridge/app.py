"""Slack bridge main loop: Slack I/O port, event/tick loop, Socket Mode wiring.

Threads (Ruling 9): the Socket Mode listener runs on the SDK's thread and only
acknowledges and puts the event dict on a thread-safe queue. ``on_event`` and
``tick`` run only on the main thread (``pump``), so BridgeApp state is never
shared between threads.

``slack_sdk`` is imported inside functions so the tests run without it.
"""
from __future__ import annotations

from .words import say

import datetime as dt
import json
import os
import queue
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol

from .session_turn_state import meeting_turn_hold, read_tail_records  # scripts/ 가 sys.path 에 있다

from . import approval
from .approval_press import ApprovalPresser, load_vibe
from .config import SlackConfig
from .media import FILES_BASE, NOTICES, FileFetcher, FileNotReceived, Received, prompt_lines
from .mirror import (MIRROR_OFF_PATH, STALE_SECONDS, TranscriptMirror, _read_json, _write_json, load_owner_dm,
                     save_owner_dm)
from .session import InjectBlocked, SessionUnbound, SlackSession, TurnFailed
from .state import Job, JobQueue, MuseWatchState, Outbox, SeenStore, job_from_trigger
from .text import prompt_header, redact, session_context, split_message
from .trigger import judge
from .util import confirm_public, error_code, judge_with_root


EYES = "eyes"
DONE = "white_check_mark"
WARN = "warning"
# 본 창이 바빠 줄에서 기다리는 슬랙 글에 단다. 넣을 때 뗀다(설계 §7.4).
WAIT = "hourglass_flowing_sand"
STUCK_SECONDS = 120.0
DEAD_SESSION_SECONDS = 120.0
# 넣은 일의 턴이 아직 열린 상태(설계 §7.2): 일함·압축, 또는 사용자가 텔레그램에서 답할
# 질문 창·승인 창. 이 동안은 멈춤 시계를 세지 않는다 — 승인 카드에서 오래 멈춘 턴도 닫힐 때까지 기다린다.
# 그 밖의 상태(idle = 턴 닫힘·unavailable·hook_blocked·usage_limited·busy_error)는 섞여도 멈춤 연속으로 친다
# (Ruling 14a·15).
_TURN_OPEN_STATES = ("generating", "compacting", "question", "approval_wait")
# 넣은 일이 있는 동안 busy() 가 예외를 내면 이 상태로 본다.
BUSY_ERROR = "busy_error"
QUESTION_NOTICE = say("클로드가 답을 기다려요. 단추가 보이면 누르고, 안 보이면 클로드 창에서 답해 주세요.",
    "Claude Code is waiting for your answer. Press a button if you see one, or answer in the Claude Code window.")  # 단추 켜짐
QUESTION_NOTICE_OFF = say("클로드가 답을 기다려요. 클로드 창에서 답해 주세요.",
    "Claude Code is waiting for your answer. Answer in the Claude Code window.")  # 단추 꺼짐
PERMISSION_NOTICE = say("클로드가 해도 되는지 묻고 있어요. 클로드 창에서 답해 주세요.",
    "Claude Code is asking for permission. Answer in the Claude Code window.")  # 도구를 써도 되는지 묻는 창
# 글이 답 없이 닫힐 때 올릴 안내. 안쪽은 ⚠️ 반응만 단다. 공개판은 내보낼 때 채운다(slack-bridge-oss-export.sh).
FAIL_NOTICES: dict[str, str] = {
    "answer_not_found": say("답을 찾지 못했어요. 클로드 창을 봐 주세요.",
                            "The answer was not found. Look at the Claude Code window."),
    "session_unavailable": say("클로드 창이 없어서 넣지 못했어요. tmux 세션 claude 를 켠 뒤 다시 보내 주세요.",
                               "There is no Claude Code window. Start the tmux session claude, then send it again."),
}
_KST = dt.timezone(dt.timedelta(hours=9))  # zoneinfo 는 tzdata 없는 호스트에서 터진다
# 세션 기록을 못 찾아 본 창에 넣지 못한 글의 스레드에 남기는 한 줄(설계 §7.2).
UNBOUND_NOTICE = say("지금 클로드 창에 넣을 수 없어요. 클로드 창을 다시 켠 뒤 보내 주세요.",
    "This could not be typed into the Claude Code window. Restart Claude Code, then send it again.")
# 붙여 넣는 순간 질문·허가 창이 떠서 보내지 못한 글의 스레드에 남기는 한 줄.
BLOCKED_NOTICE = say("클로드 창에 질문이 떠서 이 글을 보내지 못했어요. 그 질문에 답한 뒤 다시 보내 주세요.",
    "Claude Code opened a question, so this was not sent. Answer it, then send your message again.")
_EVENT_TYPES = ("app_mention", "message")
# 답 조각을 다 못 올렸을 때 스레드에 남기는 한 줄 (검수 3번).
PARTIAL_NOTICE = say("⚠️ 답 {total}조각 중 {posted}조각만 올렸습니다. 나머지는 올리지 못했습니다.",
    "⚠️ Only {posted} of {total} parts of the answer were posted.")
_FORBIDDEN_LOG_FIELDS = ("text", "body")
# 슬랙 1:1 글 밑의 「작업 중」 표시. 이 환경 변수를 0 으로 주면 끈다. 기본은 켬.
TYPING_ENV = "SLACK_BRIDGE_TYPING"
PERMISSION_TICKS = 3  # 화면이 잠깐 그렇게 보인 것은 세지 않는다(틱 0.5초)
TYPING_REFRESH_SECONDS = 60.0  # 슬랙은 2분이 지나면 표시를 스스로 지운다. 그 전에 다시 켠다
TYPING_TIMEOUT = 5  # 이 호출이 늦어도 답 읽기를 오래 붙잡지 않는다
# 슬랙은 이 말 대신 「(앱 이름) 앱이 작업 중」을 보여 준다. 비어 있지 않기만 하면 된다.
TYPING_WORDS = {"ko": "작업 중", "en": "Working"}
# 사람의 답을 기다리는 동안은 일하는 중이 아니다.
_ASKING_STATES = ("question", "approval_wait")
# 슬랙 1:1 일 중 이 브릿지가 답을 그 글에 올리거나 이미 올린 상태. 거울은 이 일들의 최종 답을 다시 올리지
# 않는다 — answered 를 빼면 브릿지가 먼저 답을 올린 뒤 거울이 같은 기록을 읽어 두 번 올린다.
# failed(재시작으로 잃은 일 lost_on_restart·멈춤)는 빠진다: 그 답은 거울이 1:1 에 올린다(Review Focus 3).
MAX_TEXT_CHUNKS = 4  # 단추 없는 카드 글(원문 포함)이 슬랙 1:1 을 도배하지 않게
_DM_ANSWER_OWNED = ("queued", "injected", "answered")


def default_tee_path() -> Path:
    """버스 1:1 사본 파일 — side_channel.slack_tee_path 와 같은 자리(MESH_SLACK_TEE_PATH 우선)."""
    override = os.environ.get("MESH_SLACK_TEE_PATH") or ""
    return Path(override) if override else Path.home() / ".config/claude-slack-bridge" / "slack-dm-tee.jsonl"


def typing_enabled(environ: Mapping[str, str]) -> bool:
    return environ.get(TYPING_ENV, "").strip().lower() not in ("0", "off", "false", "no")


# ── 기록 ────────────────────────────────────────────────────────────────────
def log_event(state_dir: Path, event: str, **fields) -> None:
    """One JSON line in state_dir/bridge.log. No text/body fields; tokens masked."""
    record: dict[str, Any] = {"at": round(time.time(), 3), "event": event}
    for name, value in fields.items():
        if name in _FORBIDDEN_LOG_FIELDS:
            continue
        record[name] = value
    line = redact(json.dumps(record, ensure_ascii=False))
    path = Path(state_dir) / "bridge.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(line + "\n")


_error_code = error_code  # 아래 모든 호출이 쓰는 이름 (정의는 util.py)


# ── 비밀값 ──────────────────────────────────────────────────────────────────
def load_secret(path: Path) -> dict:
    path = Path(path)
    mode = path.stat().st_mode & 0o777
    if mode & ~0o600:
        raise PermissionError(f"secret file too open ({oct(mode)}): {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"secret file is not a JSON object: {path}")
    return data


# ── 슬랙 입출력 ─────────────────────────────────────────────────────────────
class SlackPort(Protocol):
    def post(self, channel: str, text: str, thread_ts: str | None) -> str: ...
    def post_blocks(self, channel: str, text: str, blocks: list[dict], thread_ts: str | None) -> str: ...
    def update(self, channel: str, ts: str, text: str, blocks: list[dict]) -> None: ...
    def react(self, channel: str, ts: str, name: str) -> None: ...
    def unreact(self, channel: str, ts: str, name: str) -> None: ...
    def thread_root_text(self, channel: str, thread_ts: str) -> str | None: ...
    def channel_name(self, channel: str) -> str: ...
    def is_private(self, channel: str) -> bool: ...
    def find_channel(self, name: str) -> str | None: ...
    def set_status(self, channel: str, thread_ts: str, status: str) -> None: ...
    def receive_files(self, shared: list[dict], folder: Path, number: str) -> list[Received]: ...


class SlackSdkPort(SlackPort):
    """SlackPort over ``slack_sdk.WebClient`` (bot token)."""

    def __init__(self, bot_token: str, client: Any = None, files_base: str = FILES_BASE,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._bot_token = bot_token
        self._status_client = client
        self._files = FileFetcher(bot_token, files_base, sleep)
        if client is None:
            from slack_sdk import WebClient
            from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler
            client = WebClient(token=bot_token)
            # 429(속도 제한)면 Retry-After 만큼 기다렸다 두 번까지 다시 보낸다(Ruling 20).
            client.retry_handlers.append(RateLimitErrorRetryHandler(max_retry_count=2))
        self.client = client
        self._infos: dict[str, dict] = {}

    def _post(self, message: dict[str, Any], thread_ts: str | None) -> str:
        """새 글은 모두 여기로 나간다.

        unfurl 두 칸 = 글 속 주소를 슬랙 서버가 미리보기로 열지 않게 한다. 숨은 글에 속은 AI 가
        비밀을 넣은 주소를 적으면, 아무도 누르지 않아도 새어 나간다.
        """
        if thread_ts:
            message = {**message, "thread_ts": thread_ts}
        return self.client.chat_postMessage(**message, unfurl_links=False, unfurl_media=False)["ts"]

    def post(self, channel: str, text: str, thread_ts: str | None) -> str:
        return self._post({"channel": channel, "text": text}, thread_ts)

    def post_blocks(self, channel: str, text: str, blocks: list[dict], thread_ts: str | None) -> str:
        return self._post({"channel": channel, "text": text, "blocks": blocks}, thread_ts)

    def update(self, channel: str, ts: str, text: str, blocks: list[dict]) -> None:
        self.client.chat_update(channel=channel, ts=ts, text=text, blocks=blocks)

    def _reaction(self, call: Callable[..., Any], ignore: str, channel: str, ts: str, name: str) -> None:
        try:
            call(channel=channel, timestamp=ts, name=name)
        except Exception as exc:
            if _error_code(exc) != ignore:
                raise

    def react(self, channel: str, ts: str, name: str) -> None:
        self._reaction(self.client.reactions_add, "already_reacted", channel, ts, name)

    def unreact(self, channel: str, ts: str, name: str) -> None:
        self._reaction(self.client.reactions_remove, "no_reaction", channel, ts, name)

    def thread_root_text(self, channel: str, thread_ts: str) -> str | None:
        resp = self.client.conversations_replies(channel=channel, ts=thread_ts, limit=1)
        messages = resp.get("messages") or []
        if not messages or messages[0].get("ts") != thread_ts:
            return None
        return messages[0].get("text") or ""

    def _info(self, channel: str) -> dict:
        """conversations.info 의 channel 칸. 성공한 답만 기억한다(실패는 다음에 다시 묻는다)."""
        if channel not in self._infos:
            self._infos[channel] = self.client.conversations_info(channel=channel)["channel"]
        return self._infos[channel]

    def channel_name(self, channel: str) -> str:
        try:
            return self._info(channel)["name"]
        except Exception:
            return channel  # 이름을 못 얻으면 ID 로 (다음에 다시 묻는다)

    def find_channel(self, name: str) -> str | None:
        """공개 채널 중 이름이 같은 첫 채널 ID. 없으면 None, 호출 실패는 예외 그대로."""
        cursor = ""
        while True:
            resp = self.client.conversations_list(
                types="public_channel", exclude_archived=True, limit=200, **({"cursor": cursor} if cursor else {}))
            for channel in resp.get("channels") or []:
                if channel.get("name") == name:
                    return channel["id"]
            cursor = ((resp.get("response_metadata") or {}).get("next_cursor") or "").strip()
            if not cursor:
                return None

    def is_private(self, channel: str) -> bool:
        # 실패하면 예외 그대로 — 부르는 쪽이 그 글을 버린다(groups:read 가 없어 비공개는 못 읽는다).
        return bool(self._info(channel).get("is_private"))

    def set_status(self, channel: str, thread_ts: str, status: str) -> None:
        """글 밑에 「작업 중」을 켠다. 빈 글이면 끈다. 새 글이 아니라서 알림이 울리지 않는다."""
        if self._status_client is None:
            from slack_sdk import WebClient
            # 답을 올리는 클라이언트는 429 때 쉬었다 다시 보낸다. 표시는 그럴 값어치가 없다 — 한 번만 해 본다.
            self._status_client = WebClient(token=self._bot_token, timeout=TYPING_TIMEOUT, retry_handlers=[])
        self._status_client.assistant_threads_setStatus(channel_id=channel, thread_ts=thread_ts, status=status)

    def receive_files(self, shared: list[dict], folder: Path, number: str) -> list[Received]:
        return self._files.receive(shared, folder, number)


# ── 본 루프 ─────────────────────────────────────────────────────────────────
class BridgeApp:
    def __init__(self, cfg: SlackConfig, bot_key: str, bot_user_id: str, port: SlackPort,
                 session: Any, state_dir: Path, clock: Callable[[], float] = time.time,
                 mirror: TranscriptMirror | None = None, tee_path: Path | None = None,
                 tee_off_path: Path = MIRROR_OFF_PATH, main_window: bool | None = None,
                 meeting_guard: Callable[[float], bool] | None = None,
                 relay: MeetingRoomRelay | None = None,
                 muse_meeting: MuseMeetingWorker | None = None,
                 presser: Any = None, scheduled_cards: Any = None, muse_choices: Any = None,
                 lang: str = "ko") -> None:
        self.cfg = cfg
        self.bot = cfg.bots[bot_key]
        self.bot_user_id = bot_user_id
        self.port = port
        self.session = session
        self.state_dir = Path(state_dir)
        self.clock = clock
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.seen = SeenStore(self.state_dir / "seen.jsonl")
        self.queue = JobQueue(self.state_dir / "queue.jsonl")
        self.outbox = Outbox(self.state_dir / "outbox.jsonl")
        self.muse_watch = MuseWatchState(self.state_dir / "muse_watch.json")
        self._stuck_since: float | None = None
        self._stuck_saw_unavailable = False
        self._unavailable_since: float | None = None
        # 안내를 올린 (일 key, 질문 서명). 서명에는 세션·턴 id 가 없어 같은 틀의 카드가 다음 일에도 같은 서명이다.
        self._question_notices: set[tuple[str, str]] = set()
        self._question_read_error: str | None = None
        self._waiting: set[str] = set()  # ⏳ 를 단 줄 선 일의 key
        # ⏳ 는 본 창(SlackSession) 입구에만 단다 — (뮤즈 전달)는 지금 동작 그대로 둔다(설계 §3).
        self._marks_waiting = isinstance(session, SlackSession) if main_window is None else main_window
        # 「작업 중」 표시와 파일 받기도 본 창 입구만. lang 은 그 둘의 안내 말이다.
        self._lang = lang
        self._typing = self._marks_waiting and typing_enabled(os.environ)
        self._working: tuple[str, str] | None = None  # 「작업 중」을 켜 둔 (방, 글)
        self._working_until = 0.0  # 이 시각까지 다시 켜지 않는다
        self._typing_error: str | None = None
        # 회의 차례 보호: 본 창 입구만 — 회의 답을 낸 직후 60초는 줄 선 일을 넣지 않는다.
        # 기본 guard 는 본 창(SlackSession) 묶인 기록만 읽는다. 그 밖 세션은 guard 가 없다(항상 False).
        if meeting_guard is None and self._marks_waiting and isinstance(session, SlackSession):
            meeting_guard = self._default_meeting_guard
        self._meeting_guard = meeting_guard
        self._meeting_held: set[str] = set()
        self._inject_blocked: set[str] = set()  # 창에 막힌 일을 로그에 한 번만 적는다
        # 회의실 중계(2단계): 본 창 입구만.  같은 중계 봇·뮤즈 전달은 만들지 않는다.
        # 모듈이 없으면(공개판) 중계만 끄고 1:1 은 그대로 둔다. 로그는 여기서 한 번.
        if relay is None and self._marks_waiting and not self.bot.relay:
            self._log("meeting_room_unavailable")
        self.relay = relay
        self._room_inbox_error: str | None = None
        self._last_state: str | None = None
        self._busy_error: str | None = None
        self._last_error: str | None = None
        # 사용자 1:1 방(거울이 올리는 곳). 허용 사용자의 첫 1:1 글에서 배운다.
        self.owner_dm_path = self.state_dir / "owner_dm.json"
        self._owner_dm = load_owner_dm(self.owner_dm_path)
        if mirror is None and isinstance(session, SlackSession):
            # 본 창(클로드) 세션일 때만 거울을 켠다 — (뮤즈 전달)는 본 창이 없다.
            mirror = TranscriptMirror(self.state_dir / "mirror.json", session.clb, clock=clock)
        self.mirror = mirror
        self._open_question_error: str | None = None
        self._permission_ticks = 0  # 허락을 묻는 창이 이어진 틱 수
        # 승인 카드 저장·누르기: 거울이 있을 때만(본 창이 있는 봇). 누르기 도구를 못 읽으면 단추를 달지 않는다.
        self.cards = approval.ApprovalCards(self.state_dir / "approval_cards.json", clock=clock)
        if presser is None and mirror is not None and isinstance(session, SlackSession):
            try:
                presser = ApprovalPresser(session, load_vibe())
            except Exception as exc:
                self._log("approval_presser_unavailable", error=_error_code(exc))
        self.presser = presser
        # 예약 일이 보낸 승인 카드(대기함) 슬랙 사본 — 진입점이 본 창 봇에만 만들어 넘긴다.
        self.scheduled_cards = scheduled_cards
        self._scheduled_error: str | None = None
        self._mirror_no_dm_logged = False
        self._mirror_error: str | None = None
        # 버스 1:1 사본(side_channel 가 쓴다) — 본 창 세션일 때만 비운다. 는 클로드 봇이 아니다.
        if tee_path is None and isinstance(session, SlackSession):
            tee_path = default_tee_path()
        self.tee_path = Path(tee_path) if tee_path is not None else None
        self.tee_state_path = self.state_dir / "tee.json"
        self.tee_off_path = Path(tee_off_path)  # 거울과 같은 끄기 파일 — 1:1 사본도 멈춘다
        self._tee_no_dm_logged = False
        self._tee_error: str | None = None
        #  회의 차례 일꾼: 진입점이 relay=muse 봇에만 만들어 넘긴다. 그 밖 봇은 None.
        # 앱이 만들어지기 전에 만든 일꾼이라 기록·전달 끝 알림은 여기서 앱 것으로 잇는다.
        if muse_meeting is not None:
            if muse_meeting.on_relay_done is None:
                muse_meeting.on_relay_done = self._note_relay_answer_ids
            if muse_meeting.log is None:
                muse_meeting.log = self._log
        self.muse_meeting = muse_meeting
        #  선택지 단추: 진입점이 relay=muse 봇에만 만들어 넘긴다. 그 밖 봇은 None.
        # 누르면 그 글자를 새 슬랙 말처럼 줄에 세운다.
        self.muse_choices = muse_choices
        self._compact_queue()
        self._compact_seen()
        self._close_lost_jobs()

    def _log(self, event: str, **fields) -> None:
        try:
            log_event(self.state_dir, event, **fields)
        except OSError:
            pass  # 기록 실패로 브릿지를 멈추지 않는다

    # Ruling 18: 끝난 일이 쌓이면 tick 마다 queue.jsonl 전체를 두 번 읽어 점점 느려진다 — 시작 때 한 번 줄인다.
    def _compact_queue(self) -> None:
        try:
            before, after = self.queue.compact()
        except OSError as exc:
            self._log("queue_compact_failed", error=_error_code(exc))
            return
        if after != before:
            self._log("queue_compacted", lines_before=before, lines_after=after)

    # Ruling 6: nonce·읽기 시작점은 메모리에만 있어 다시 켜지면 이어 읽을 수 없다.
    def _compact_seen(self) -> None:
        # 본 글 기록도 시작 때 TTL 이 지난 줄을 지운다(검수 4번). 실패해도 브릿지는 켠다.
        try:
            before, after = self.seen.compact(self.clock())
        except Exception as exc:
            self._log("seen_compact_failed", error=_error_code(exc))
            return
        if before != after:
            self._log("seen_compacted", lines_before=before, lines_after=after)

    def _close_lost_jobs(self) -> None:
        for job in self.queue.pending():
            if job.status == "injected":
                self._fail(job, "lost_on_restart")

    # ── 이벤트 ──────────────────────────────────────────────────────────
    def on_event(self, event: dict) -> None:
        try:
            self._on_event(event)
        except Exception as exc:
            self._log("event_error", channel=event.get("channel"), ts=event.get("ts"),
                      error=_error_code(exc))

    def _on_event(self, event: dict) -> None:
        if event.get("type") == "block_actions":
            self._on_block_action(event.get("payload") or {})
            return
        if event.get("type") not in _EVENT_TYPES:
            return
        # 판정이 어차피 버리는 글(봇·편집·남의 글)에는 슬랙 API 를 부르지 않는다.
        shared = self._shared_files(event)
        if (event.get("subtype") and not shared) or event.get("bot_id"):
            return
        if event.get("user") not in self.cfg.allowed_user_ids:
            return
        if shared:
            event = {name: value for name, value in event.items() if name != "subtype"}  # 아래 판정은 보통 글로 본다
        self._learn_owner_dm(event)
        if self.relay is not None and self.relay.wants_slack_event(event):
            self.relay.on_slack_event(event)
            return
        trigger, _root = judge_with_root(event, self.bot_user_id, self.bot, self.cfg, self.port, self._log)
        if trigger is None:
            return
        if trigger.reason != "dm" and event.get("type") == "app_mention":
            # app_mention 에는 channel_type 이 없다. 근래 비공개 채널 ID 도 C 로 시작할 수 있어
            # 채널 정보로 공개 여부를 확인한다. 비공개거나 확인 못 하면 버린다(설계 §7.3, 검수 2번).
            if not confirm_public(self.port, trigger.channel, trigger.ts, self._log):
                return
        now = self.clock()
        if not self.seen.first_time(f"{trigger.channel}:{trigger.ts}", now):
            self._log("duplicate", channel=trigger.channel, ts=trigger.ts, reason=trigger.reason)
            return
        if shared:
            lines = self._receive_files(trigger.channel, trigger.ts, shared)
            if not lines:
                return
            trigger = replace(trigger, text="\n".join(([trigger.text] if trigger.text.strip() else []) + lines))
        self._enqueue(job_from_trigger(trigger, now), now)

    def _shared_files(self, event: dict) -> list[dict]:
        """본 창 1:1 글에 붙은 파일. 다른 길로 답하는 봇과 채널 글은 받지 않는다."""
        if not self._marks_waiting or event.get("type") != "message" or event.get("channel_type") != "im":
            return []
        subtype, files = event.get("subtype"), event.get("files")
        if subtype not in (None, "file_share"):
            return []
        shared = [item for item in files if isinstance(item, dict)] if isinstance(files, list) else []
        return shared or ([{}] if subtype else [])  # 파일 글인데 칸이 비었으면 못 받았다고 알린다

    def _receive_files(self, channel: str, ts: str, shared: list[dict]) -> list[str]:
        """받은 파일을 가리키는 줄. 못 받았으면 1:1 에 까닭을 알리고 빈 목록 — 글만 따로 넘기지 않는다."""
        try:
            files = self.port.receive_files(shared, self.state_dir / "files", ts)
        except FileNotReceived as exc:
            self._log("files_not_received", channel=channel, ts=ts, count=len(shared), reason=exc.why)
            self.port.post(channel, NOTICES[self._lang][exc.why], None)
            return []
        self._log("files_received", channel=channel, ts=ts, kinds=[item.kind for item in files])
        return prompt_lines(files)

    def _enqueue(self, job: Job, now: float) -> bool:
        if not self.queue.enqueue(job):
            self._log("duplicate", channel=job.channel, ts=job.ts, reason=job.reason)
            return False
        self._log("enqueued", channel=job.channel, ts=job.ts, reason=job.reason)
        self._react(job, EYES)
        return True

    def _learn_owner_dm(self, event: dict) -> None:
        """Remember the channel of the first 1:1 (message.im) event from an allowed user."""
        channel = event.get("channel")
        if self._owner_dm or event.get("channel_type") != "im" or not isinstance(channel, str) or not channel:
            return
        try:
            save_owner_dm(self.owner_dm_path, channel)
        except OSError as exc:
            self._log("owner_dm_save_failed", error=_error_code(exc))
            return
        self._owner_dm = channel
        self._log("owner_dm_learned", channel=channel)

    # ── tick ────────────────────────────────────────────────────────────
    def tick(self) -> None:
        try:
            self._tick()
            self._last_error = None
        except Exception as exc:
            code = _error_code(exc)
            if code != self._last_error:  # 같은 오류가 이어지면 0.5초마다 쓰지 않는다
                self._log("tick_error", error=code)
            self._last_error = code

    def _tick(self) -> None:
        now = self.clock()
        # 못 올린 선제 말은 뮤즈를 다시 열지 않고 다음 틱에 한 번만 다시 보낸다.
        self._drain_unsolicited()
        self._drain_mirror()
        self._drain_scheduled_cards(now)
        self._drain_tee()
        if self.relay is not None:
            self._drain_room_inbox()
        active = self.queue.active()
        state = self._busy(active)
        self._note_state(state)
        self._track_unavailable(state, now)
        if state == "question":
            self._post_open_question()
            self._handle_question(active)
        else:
            self._question_read_error = None  # 다음 질문 창의 첫 읽기 실패는 다시 적는다
        self._notice_permission(active, state)
        if state != "idle":
            self._mark_waiting()
        if active is not None:
            try:
                answer = self.session.poll_answer()
            except TurnFailed as exc:
                # 세션이 이 턴을 포기했다( 전달 실패 등) — 스레드에 안내 한 줄을 남기고 ⚠️.
                self._stuck_since = None
                self._turn_failed(active, exc, now)
                return
            if answer is not None:
                self._stuck_since = None
                self._deliver(active, answer, now)
                return
            self._show_working(active, state, now)
            self._watch_stuck(active, state, now)
            return
        # 회의 차례: 한가하면 줄 선 슬랙 일보다 먼저 맡는다(설계 §7.5). 넣은 때부터 전달이 끝날 때까지
        # True — 그동안 슬랙 일 넣기·세션 죽음 닫기·먼저 남긴 말 읽기는 돌지 않는다.
        if self.muse_meeting is not None and self.muse_meeting.tick(now):
            return
        if state == "idle":
            job = self.queue.next_queued()
            if job is not None:
                if self._meeting_guard is not None and self._meeting_guard(now):
                    if job.key not in self._meeting_held:
                        self._meeting_held.add(job.key)
                        self._log("meeting_turn_hold")
                    return  # 회의 차례 직후 — 다음 틱에 다시
                self._inject(job, now)
                return  # 방금 전달을 열었으면 같은 틱에 뮤즈를 또 열지 않는다
        elif self._session_dead(now):
            self._close_queued(now)
            return
        self._maybe_muse_watch(now)

    def _drain_room_inbox(self) -> None:
        """회의방 받은 글 한 줄. 실패해도 틱의 1단계 줄 일은 멈추지 않는다 — 같은 오류는 한 번만 적는다."""
        try:
            self.relay.drain_inbox()
        except Exception as exc:
            code = _error_code(exc)
            if code != self._room_inbox_error:
                self._log("room_inbox_failed", error=code)
            self._room_inbox_error = code
            return
        self._room_inbox_error = None

    def _default_meeting_guard(self, now: float) -> bool:
        transcript = self.session._bound_transcript()
        if transcript is None:
            return False
        return meeting_turn_hold(read_tail_records(transcript), now=now)

    def _busy(self, active: Job | None) -> str:
        if active is None:
            return self.session.busy()  # 예외는 tick 이 tick_error 로 적는다
        try:
            # 내 턴 nonce 를 빼고 화면·기록만 본다(Ruling 5+10 멈춤 판정).
            return self.session.busy(own_turn=False)
        except Exception as exc:
            # 넣은 일이 있으면 판정 실패도 멈춤 연속에 넣는다(Ruling 15) — 안 그러면 👀 가 영원히 남는다.
            self._busy_error = _error_code(exc)
            return BUSY_ERROR

    def _note_state(self, state: str) -> None:
        if state != self._last_state:
            if state == BUSY_ERROR:
                self._log("session_state", status=state, error=self._busy_error)
            else:
                self._log("session_state", status=state)
            self._last_state = state

    # Ruling 14b: 세션(tmux)이 사라진 채 120초가 넘으면 줄에 선 글을 닫는다.
    def _track_unavailable(self, state: str, now: float) -> None:
        if state != "unavailable":
            self._unavailable_since = None  # 살아남 — 연속을 처음부터
        elif self._unavailable_since is None:
            self._unavailable_since = now

    def _session_dead(self, now: float) -> bool:
        return (self._unavailable_since is not None
                and now - self._unavailable_since >= DEAD_SESSION_SECONDS)

    def _close_queued(self, now: float) -> None:
        for job in self.queue.pending():
            if job.status == "queued":
                self._fail(job, "session_unavailable", elapsed_ms=self._elapsed_ms(job, now))

    def _watch_stuck(self, job: Job, state: str, now: float) -> None:
        if state in _TURN_OPEN_STATES:
            self._stuck_since = None  # 연속이 끊김
            return
        if self._stuck_since is None:
            self._stuck_since = now
            self._stuck_saw_unavailable = False
        if state == "unavailable":
            self._stuck_saw_unavailable = True
        if now - self._stuck_since < STUCK_SECONDS:
            return
        self._stuck_since = None
        event = "session_unavailable" if self._stuck_saw_unavailable else "answer_not_found"
        self.session.abandon_turn()
        self._fail(job, event, reason=state, elapsed_ms=self._elapsed_ms(job, now))

    def _mark_waiting(self) -> None:
        """⏳ once on every queued job while the main window is not idle (설계 §7.4). Main window only."""
        if not self._marks_waiting:
            return
        for job in self.queue.pending():
            if job.status == "queued" and job.key not in self._waiting:
                self._waiting.add(job.key)
                self._react(job, WAIT)

    def _drop_wait(self, job: Job) -> None:
        if job.key in self._waiting:
            self._waiting.discard(job.key)
            self._unreact(job, WAIT)

    def _inject(self, job: Job, now: float) -> None:
        if job.room and self.relay is not None:
            body, context = self.relay.prompt(job)
        else:
            is_dm = job.reply_thread_ts is None
            name = "1:1" if is_dm else self._channel_name(job.channel)
            body = prompt_header(name, job.ts) + "\n" + job.text
            context = session_context(name, is_dm)
        try:
            nonce = self.session.inject(job.key, body, context)
        except SessionUnbound as exc:
            # 본 창은 끄지도 다시 띄우지도 않는다 — 이 글만 안내 한 줄 + ⚠️.
            self._post_notice(job, UNBOUND_NOTICE)
            self._fail(job, "inject_failed", error=_error_code(exc))
            return
        except InjectBlocked as exc:
            # 넣는 순간 질문·허가 창이 떴다. 아직 안 붙였으면 줄에 그대로 두고 창이 닫힌 뒤
            # 다시 넣는다. 붙인 뒤면 글이 입력줄에 남았을 수 있어 스스로 다시 넣지 않고 알린다.
            if not exc.pasted:
                self._mark_waiting()
                if job.key not in self._inject_blocked:
                    self._inject_blocked.add(job.key)
                    self._log("inject_blocked", status="queued")
                return
            self._post_notice(job, BLOCKED_NOTICE)
            self._fail(job, "inject_failed", error=_error_code(exc))
            return
        except Exception as exc:
            self._fail(job, "inject_failed", error=_error_code(exc))
            return
        self.queue.update(job.key, status="injected", nonce=nonce)
        self._drop_wait(job)  # 👀 는 남긴다
        self._stuck_since = None
        self._log("injected", channel=job.channel, ts=job.ts, status="injected",
                  elapsed_ms=self._elapsed_ms(job, now))

    # ── 가 먼저 남긴 말 (1:1) ─────────────────────────────────────
    def _muse_dm(self) -> str | None:
        channel = getattr(self.bot, "muse_dm_channel", None)
        return channel or None

    def _muse_watch_interval(self) -> float:
        raw = getattr(self.bot, "muse_watch_seconds", 600)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return 600.0
        return value if value > 0 else 600.0

    def _maybe_muse_watch(self, now: float) -> None:
        """쉴 때만, 마지막 읽기에서 간격이 지난 뒤에 뮤즈 글 목록을 한 번 읽는다."""
        if not self._muse_dm():
            return
        if self.queue.pending():
            return
        try:
            if self.session.question():
                return
            if self.session.busy() != "idle":
                return
        except Exception:
            return  # 질문 창·바쁨을 모르면 뮤즈를 열지 않는다
        reader = getattr(self.session, "read_unsolicited", None)
        if not callable(reader):
            return
        st = self.muse_watch.load()
        last = st.get("watched_at")
        if last is not None and now - float(last) < self._muse_watch_interval():
            return
        try:
            messages = reader()
        except Exception as exc:
            st["watched_at"] = now
            self.muse_watch.save(st)
            code = getattr(exc, "code", None) or _error_code(exc)
            self._log("muse_watch_failed", error=str(code))
            return
        if not isinstance(messages, list):
            st["watched_at"] = now
            self.muse_watch.save(st)
            self._log("muse_watch_failed", error="watch_bad_messages")
            return
        self._ingest_watch(st, messages, now)

    def _ingest_watch(self, st: dict, messages: list, now: float) -> None:
        if not st.get("primed"):
            ids = [m["id"] for m in messages if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]]
            st["primed"] = True
            st["ids"] = sorted(set(st.get("ids") or []) | set(ids))
            st["watched_at"] = now
            self.muse_watch.save(st)
            return
        held: set[str] = set()
        retry = st.get("retry")
        if isinstance(retry, dict) and isinstance(retry.get("id"), str):
            held.add(retry["id"])
        queued = [item for item in st.get("queue") or [] if isinstance(item, dict)]
        for item in queued:
            if isinstance(item.get("id"), str):
                held.add(item["id"])
        seen = set(st.get("ids") or [])
        skip = set(st.get("relay_ids") or [])
        # muse_dm_channel 이 없으면 _maybe_muse_watch 가 여기까지 오지 않는다.
        self._log("muse_unavailable")
        return
        if reprimed:
            seen.update(mark)
            st["ids"] = sorted(seen)
            st["relay_ids"] = sorted(skip - seen)
            st["watched_at"] = now
            st["primed"] = True
            self.muse_watch.save(st)
            self._log("muse_watch_reprimed")
            return
        seen.update(mark)
        for post in posts:
            if post["id"] in seen or post["id"] in held:
                continue
            queued.append(post)
            held.add(post["id"])
        st["ids"] = sorted(seen)
        st["relay_ids"] = sorted(skip - seen)
        st["queue"] = queued
        st["watched_at"] = now
        st["primed"] = True
        self.muse_watch.save(st)
        self._drain_unsolicited()

    def _drain_unsolicited(self) -> None:
        """대기·재시도 글을 1:1 에 하나 올린다. 실패하면 다음 틱에 한 번만 다시 시도한다."""
        if not self._muse_dm():
            return
        st = self.muse_watch.load()
        if not st.get("primed") and not st.get("retry") and not st.get("queue"):
            return
        retry = st.get("retry")
        if isinstance(retry, dict) and retry.get("id"):
            attempts = int(retry.get("attempts") or 0) + 1
            result = self._post_unsolicited(str(retry["id"]), str(retry.get("text") or ""), attempts,
                                            retry.get("choices"))
            ids = set(st.get("ids") or [])
            if result == "retry":
                retry["attempts"] = attempts
                st["retry"] = retry
                self.muse_watch.save(st)
                return
            ids.add(str(retry["id"]))
            st["ids"] = sorted(ids)
            st["retry"] = None
            self.muse_watch.save(st)
            st = self.muse_watch.load()
        queue = list(st.get("queue") or [])
        if not queue:
            return
        item = queue[0]
        result = self._post_unsolicited(str(item["id"]), str(item.get("text") or ""), 1, item.get("choices"))
        ids = set(st.get("ids") or [])
        if result == "retry":
            st["retry"] = {"id": item["id"], "text": item["text"], "attempts": 1}
            if item.get("choices"):
                st["retry"]["choices"] = item["choices"]
        else:
            ids.add(str(item["id"]))
            st["retry"] = None
        st["ids"] = sorted(ids)
        st["queue"] = queue[1:]
        self.muse_watch.save(st)

    def _post_unsolicited(self, message_id: str, text: str, attempts: int, choices: Any = None) -> str:
        """Returns sent, retry (try once more next tick), or drop (do not post again).

        글이 다 올라간 뒤에만 선택지 단추 글을 하나 더 올린다. 단추 실패는 다시 하지 않는다.
        """
        channel = self._muse_dm()
        if not channel:
            return "drop"
        chunks = split_message(text)
        if not chunks:
            return "drop"
        posted = 0
        try:
            for chunk in chunks:
                self.port.post(channel, chunk, None)
                posted += 1
        except Exception as exc:
            self._log("relay_unsolicited_failed", error=_error_code(exc), message_id=message_id)
            if posted or attempts >= 2:
                return "drop"
            return "retry"
        self._log("relayed_unsolicited", message_id=message_id, channel=channel)
        self._post_choices(channel, None, choices, source="watch")
        return "sent"

    def _post_choices(self, channel: str, thread_ts: str | None, choices: Any, *, source: str) -> None:
        """ 선택지 단추 글. 뮤즈 전달 봇이 아니거나 선택지가 없으면 아무것도 안 한다."""
        if self.muse_choices is None or not choices:
            return
        self.muse_choices.post(self.port, channel, thread_ts, choices, self._log, source=source)

    def _take_choices(self) -> list:
        take = getattr(self.session, "take_choices", None)
        if not callable(take):
            return []
        try:
            raw = take()
        except Exception:
            return []
        return raw if isinstance(raw, list) else []

    def _note_relay_answer_ids(self) -> None:
        """전달이 읽은  글 id 는 올리지 않는 목록에만 둔다. 본 id 커서는 밀지 않는다."""
        if not self._muse_dm():
            return
        take = getattr(self.session, "take_answer_ids", None)
        if not callable(take):
            return
        raw = take()
        if not isinstance(raw, list):
            return
        got = {item for item in raw if isinstance(item, str) and item}
        if not got:
            return
        st = self.muse_watch.load()
        st["relay_ids"] = sorted(set(st.get("relay_ids") or []).union(got))
        retry = st.get("retry")
        if isinstance(retry, dict) and retry.get("id") in got:
            st["retry"] = None
        st["queue"] = [
            item for item in (st.get("queue") or [])
            if not (isinstance(item, dict) and item.get("id") in got)
        ]
        self.muse_watch.save(st)

    # ── 거울: 본 창 대화를 사용자 1:1 에 (설계 §7.6) ───────────────────────
    def _drain_mirror(self) -> None:
        """Post the mirror's next post to the owner's 1:1. At most one post per tick (Slack rate limit)."""
        if self.mirror is None:
            return
        if not self._owner_dm and not self._mirror_no_dm_logged:
            self._mirror_no_dm_logged = True
            self._log("mirror_no_dm")
        try:
            transcript = self.session._bound_transcript()
            if transcript is None:
                return  # 본 창 기록을 아직 모른다 — 다음 틱에 다시
            posts = self.mirror.poll(transcript, live_slack_dm_keys=self._live_slack_dm_keys())
        except Exception as exc:
            code = _error_code(exc)
            if code != self._mirror_error:  # 같은 오류가 이어지면 0.5초마다 쓰지 않는다
                self._log("mirror_failed", error=code)
            self._mirror_error = code
            return
        self._mirror_error = None
        if not self._owner_dm:
            return  # 방을 모르면 올리지 않는다 — 기록은 따라 읽어 지금 턴의 출처는 놓치지 않는다
        for post in posts:
            try:  # 거울 실패가 틱을 끝내면 슬랙 답 올리기가 멈춘다 — 여기서 삼킨다
                if not self.outbox.claim(post.key):
                    continue  # 앞서 올렸다
                if post.kind == "answered":
                    self._close_card_answered(post)  # 답함 글감은 새 슬랙 글이 아니라 카드 고치기
                    continue
                if post.kind == "question" and post.question is not None and post.tool_use_id:
                    self._post_card(post)
                    continue
                self.port.post(self._owner_dm, post.text, None)
            except Exception as exc:
                self._log("mirror_post_failed", key=post.key, chars=len(post.text), error=_error_code(exc))
                continue
            self._log("mirrored", key=post.key, chars=len(post.text))

    def _drain_scheduled_cards(self, now: float) -> None:
        """예약 일 승인 카드를 1:1 에 올리고, 다른 곳에서 답한 카드를 닫는다. 실패가 틱을 끝내지 않는다."""
        if self.scheduled_cards is None:
            return
        try:
            self.scheduled_cards.tick(now, self._owner_dm, self.port, self._log)
        except Exception as exc:
            code = _error_code(exc)
            if code != self._scheduled_error:  # 같은 오류가 이어지면 0.5초마다 쓰지 않는다
                self._log("scheduled_cards_failed", error=code)
            self._scheduled_error = code
            return
        self._scheduled_error = None

    # ── 승인 카드: 단추 올리기·누르기·답함 고치기 ──────────────────────────
    @staticmethod
    def _head_line(q: dict) -> str:
        return approval.card_text(q, buttons=True).splitlines()[0]  # 슬랙 text 한도 — 머리 줄만

    def _post_card(self, post: Any) -> None:
        q, tid = post.question, post.tool_use_id
        buttons = bool(approval.buttons_enabled(approval.BUTTONS_ON_PATH) and self.presser is not None)
        options = len(q.get("options") or [])
        posted = False
        fallback = False
        if buttons:
            try:
                ts = self.port.post_blocks(self._owner_dm, self._head_line(q),
                                           approval.card_blocks(q, tid, buttons=True), None)
            except Exception as exc:  # 카드가 사라지면 안 된다 — 글로 올린다 (카드는 저장하지 않는다)
                self._log("approval_card_blocks_failed", tool_use_id=tid, error=_error_code(exc))
                buttons, fallback = False, True
            else:
                self.cards.add(tid, channel=self._owner_dm, ts=ts, question=q)
                posted = True
        if not posted:
            text = approval.card_text(q, buttons=False) if fallback else post.text
            chunks = split_message(text)
            if len(chunks) > MAX_TEXT_CHUNKS:
                chunks = chunks[:MAX_TEXT_CHUNKS]
                chunks[-1] = chunks[-1] + "\n" + approval.TRUNCATED_NOTE
            for chunk in chunks:
                self.port.post(self._owner_dm, chunk, None)
        self._log("approval_card_posted", tool_use_id=tid, options=options, buttons=buttons)

    def _close_card_answered(self, post: Any) -> None:
        card = self.cards.get(post.tool_use_id or "")
        if not card or card.get("state") not in ("open", "pressing", "pressed_unresolved", "changed"):
            return
        q = card["question"]
        answer = post.answer or ""
        if len(answer) > approval.ANSWER_MAX:
            answer = answer[:approval.ANSWER_MAX] + "…"
        note = approval.CLOSED_NOTE if post.is_error else approval.ANSWERED_NOTE.format(answer=answer)
        self.port.update(card["channel"], card["ts"], self._head_line(q), approval.closed_blocks(q, note))
        self.cards.set_state(post.tool_use_id, "answered")
        self._log("approval_card_closed", tool_use_id=post.tool_use_id, reason="answered_elsewhere")

    def _on_block_action(self, payload: dict) -> None:
        if (payload.get("user") or {}).get("id") not in self.cfg.allowed_user_ids:
            self._log("approval_button_pressed", result="denied")
            return
        actions = payload.get("actions")
        action = actions[0] if isinstance(actions, list) and actions and isinstance(actions[0], dict) else {}
        action_id = str(action.get("action_id") or "")
        if self.scheduled_cards is not None and self.scheduled_cards.wants(action_id):
            self.scheduled_cards.on_action(payload, action, self.port, self._log, self._enqueue)
            return
        if self.muse_choices is not None and self.muse_choices.wants(action_id):
            self.muse_choices.on_action(payload, action, self.port, self._log, self._enqueue)
            return
        if not action_id.startswith(approval.ACTION_PREFIX):
            return
        try:
            tid = json.loads(action.get("value") or "")["t"]
            index = int(action_id[len(approval.ACTION_PREFIX):])
        except (ValueError, KeyError, TypeError):
            self._log("approval_button_pressed", result="unknown_card")
            return
        card = self.cards.get(tid) if isinstance(tid, str) else None
        if (not card or card.get("channel") != (payload.get("channel") or {}).get("id")
                or card.get("ts") != (payload.get("message") or {}).get("ts")):
            self._log("approval_button_pressed", result="unknown_card")
            return
        q = card["question"]
        options = [o for o in (q.get("options") or []) if isinstance(o, dict)]
        if not 1 <= index <= len(options):
            self._log("approval_button_pressed", result="unknown_card")
            return
        label = str(options[index - 1].get("label") or "")
        channel, ts, head = card["channel"], card["ts"], self._head_line(q)
        if card.get("state") != "open":
            self._log("approval_button_pressed", result="not_open")
            return
        if not approval.buttons_enabled(approval.BUTTONS_ON_PATH) or self.presser is None:
            self.port.update(channel, ts, head, approval.closed_blocks(q, approval.OFF_NOTE))
            self.cards.set_state(tid, "closed")
            self._log("approval_button_pressed", result="off")
            return
        self.cards.set_state(tid, "pressing")  # 키를 보내기 전에 잠근다 — 두 번 누름 막기
        res = self.presser.press(tid, q, label)
        try:
            self._apply_press_result(res, tid, q, label, channel, ts, head)
        except Exception:
            if res.status != "failed":  # 키가 갔을 수 있다 — 단추를 다시 살리지 않는다
                self.cards.set_state(tid, "pressed_unresolved")
            raise
        self._log("approval_button_pressed", result=res.status)

    def _apply_press_result(self, res: Any, tid: str, q: dict, label: str, channel: str, ts: str, head: str) -> None:
        if res.status == "pressed":
            hhmm = dt.datetime.fromtimestamp(self.clock(), _KST).strftime("%H:%M")
            self.port.update(channel, ts, head,
                             approval.closed_blocks(q, approval.PRESSED_NOTE.format(label=label, hhmm=hhmm)))
            self.cards.set_state(tid, "pressed")
        elif res.status == "changed":
            self.port.update(channel, ts, head, approval.closed_blocks(q, approval.CHANGED_NOTE))
            self.cards.set_state(tid, "changed")
        elif res.status == "unresolved":
            self.port.update(channel, ts, head, approval.closed_blocks(q, approval.UNRESOLVED_NOTE))
            self.cards.set_state(tid, "pressed_unresolved")
        else:
            self.cards.set_state(tid, "open")  # 단추 그대로
            self.port.post(channel, approval.FAILED_NOTE.format(reason=redact(res.reason)), ts)

    def _live_slack_dm_keys(self) -> set[str]:
        """Slack ts of 1:1 jobs whose answer this bridge posts or posted itself (_DM_ANSWER_OWNED)."""
        return {job.ts for job in self.queue.jobs()
                if job.room is None and job.reply_thread_ts is None and job.status in _DM_ANSWER_OWNED}

    # ── 1:1 사본: 버스로 텔레그램 1:1 에 간 클로드 봇 글을 사용자 슬랙 1:1 에 (설계 §7.6) ──
    def _drain_tee(self) -> None:
        """Post the next complete line of the bus tee file to the owner's 1:1. At most one line per tick.

        The position (``tee.json``: tee file inode and byte offset) moves past a line only after
        the line was posted, found already posted (outbox), found unreadable or found stale
        (older than STALE_SECONDS). A fresh line waits while the owner's 1:1 is unknown.
        """
        if self.tee_path is None:
            return
        if self.tee_off_path.exists():
            return  # 끈 동안은 올리지 않고 위치도 그대로 둔다
        try:
            line = self._read_tee_line()
            if line is not None:
                st, offset, raw = line
                if self._post_tee(raw, offset):
                    _write_json(self.tee_state_path, {"inode": st.st_ino, "offset": offset + len(raw)})
        except Exception as exc:
            code = _error_code(exc)
            if code != self._tee_error:  # 같은 오류가 이어지면 0.5초마다 쓰지 않는다
                self._log("tee_failed", error=code)
            self._tee_error = code
            return
        self._tee_error = None

    def _read_tee_line(self) -> tuple[os.stat_result, int, bytes] | None:
        """The first complete line after the saved position, or None."""
        try:
            st = os.stat(self.tee_path)
        except FileNotFoundError:
            return None  # 아직 클로드 봇 1:1 글이 없었다
        saved = _read_json(self.tee_state_path) or {}
        offset = saved.get("offset")
        offset = offset if isinstance(offset, int) else 0
        if saved.get("inode") != st.st_ino or not 0 <= offset <= st.st_size:
            offset = 0  # 처음 켬, 또는 파일이 줄었거나 바뀌었다 — 처음부터
        with open(self.tee_path, "rb") as f:
            f.seek(offset)
            raw = f.readline()
        if not raw.endswith(b"\n"):
            return None  # 아직 다 안 쓴 줄 — 다음 틱에 다시 읽는다
        return st, offset, raw

    def _post_tee(self, raw: bytes, offset: int) -> bool:
        """Handle one tee line. False = keep the position (fresh line, owner's 1:1 unknown)."""
        try:
            rec = json.loads(raw)
        except ValueError:
            rec = None
        if not (isinstance(rec, dict) and isinstance(rec.get("id"), str) and rec["id"]
                and isinstance(rec.get("text"), str)):
            self._log("tee_bad_line", offset=offset, bytes=len(raw))
            return True
        key, text = f"tee:{rec['id']}", rec["text"]
        age = self._tee_age(rec.get("at"))
        if age is not None and age > STALE_SECONDS:
            # 머지 뒤 비우기가 켜지기 전(적용·첫 1:1 전)에 쌓인 줄 — 첫 1:1 에 한꺼번에 쏟지 않는다(거울과 같은 기준).
            # 방을 모르는 동안에도 넘긴다. 슬랙을 부르지 않으니 밀린 줄이 틱마다 하나씩 빠르게 빠진다.
            self._log("tee_stale", key=key, chars=len(text), age_s=int(age))
            return True
        if not self._owner_dm:
            if not self._tee_no_dm_logged:
                self._tee_no_dm_logged = True
                self._log("tee_no_dm")
            return False  # 방을 모르면 새 줄을 올리지 않는다(위치를 그대로 둬 줄을 잃지 않는다)
        try:  # 올리기 실패가 틱을 끝내면 슬랙 답 올리기가 멈춘다 — 여기서 삼킨다
            if not self.outbox.claim(key):
                return True  # 앞서 올렸다
            for chunk in split_message(redact(text)):
                self.port.post(self._owner_dm, chunk, None)
        except Exception as exc:
            self._log("tee_post_failed", key=key, chars=len(text), error=_error_code(exc))
            return True
        self._log("teed", key=key, chars=len(text))
        return True

    def _tee_age(self, at: Any) -> float | None:
        """Seconds since the tee line's ``at`` (side_channel writes ISO 8601 with offset). None = unknown."""
        if not isinstance(at, str) or not at:
            return None
        try:
            stamp = dt.datetime.fromisoformat(at)
        except ValueError:
            return None
        return self.clock() - stamp.timestamp()

    def _channel_name(self, channel: str) -> str:
        try:
            return self.port.channel_name(channel) or channel
        except Exception:
            return channel

    def _deliver(self, job: Job, answer: str, now: float) -> None:
        self._note_relay_answer_ids()
        choices = self._take_choices()  # 이 답의 선택지 — 다른 길에서는 버린다
        if job.room and self.relay is not None:
            self._deliver_room(job, answer, now)
            return
        if not self.outbox.claim(f"{job.key}:{job.nonce}"):
            # 앞서 올린 뒤 상태를 못 적고 죽었다 — 다시 올리지 않는다.
            self._finish(job, DONE, "answered", "already_posted", now)
            return
        chunks = split_message(answer)
        posted = 0
        try:
            for chunk in chunks:
                self.port.post(job.channel, chunk, job.reply_thread_ts)
                posted += 1
        except Exception as exc:
            if posted:
                # 남은 조각은 다시 갈 길이 없다(outbox 를 이미 잡았다) — 스레드에 한 줄 남긴다.
                try:
                    self.port.post(job.channel, PARTIAL_NOTICE.format(posted=posted, total=len(chunks)),
                                   job.reply_thread_ts)
                except Exception:
                    pass
            self._fail(job, "post_failed", error=_error_code(exc), posted=posted, total=len(chunks))
            return
        self._post_choices(job.channel, job.reply_thread_ts, choices, source="relay")
        self._finish(job, DONE, "answered", "answered", now)

    def _deliver_room(self, job: Job, answer: str, now: float) -> None:
        """회의방 일의 답: 텔레그램 회의방 한 번 + 슬랙 쪽(조각·PARTIAL_NOTICE). 한쪽 실패가 다른 쪽을 막지 않는다."""
        tg_ok = self.relay.send_telegram(job, answer, kind="answer")  # 자기 outbox 키 — 슬랙 쪽 already_posted 와 따로
        slack_ok = False
        target = self.relay.slack_target(job)
        if target is not None:
            channel, thread_ts = target
            if not self.outbox.claim(f"{job.key}:{job.nonce}"):
                slack_ok = True  # 앞서 올린 뒤 상태를 못 적고 죽었다 — 다시 올리지 않는다
            else:
                chunks = split_message(redact(answer))  # 회의방 일만: 텔레그램 쪽처럼 토큰을 가린다
                posted = 0
                try:
                    for chunk in chunks:
                        self.port.post(channel, chunk, thread_ts)
                        posted += 1
                except Exception as exc:
                    if posted:
                        try:
                            self.port.post(channel, PARTIAL_NOTICE.format(posted=posted, total=len(chunks)), thread_ts)
                        except Exception:
                            pass
                    self._log("post_failed", channel=channel, ts=job.ts, error=_error_code(exc), posted=posted,
                              total=len(chunks))
                    slack_ok = posted > 0
                else:
                    slack_ok = True
        if tg_ok or slack_ok:
            self._finish(job, DONE, "answered", "answered", now)
        else:
            self._fail(job, "room_post_failed")

    def _turn_failed(self, job: Job, exc: TurnFailed, now: float) -> None:
        self._note_relay_answer_ids()
        self._post_notice(job, exc.notice)
        self._fail(job, "turn_failed", error=exc.code, elapsed_ms=self._elapsed_ms(job, now))

    def _post_notice(self, job: Job, notice: str) -> None:
        """One line to the job's thread (1:1: no thread). A failed post is logged, never raised."""
        if job.room and self.relay is not None:
            self.relay.notice(job, notice)  # 회의방 일: 받은 방에만
            return
        try:
            self.port.post(job.channel, notice, job.reply_thread_ts)
        except Exception as exc:
            self._log("post_failed", channel=job.channel, ts=job.ts, error=_error_code(exc))

    def _notice_permission(self, active: Job | None, state: str) -> None:
        """허락을 묻는 창은 단추로 안 뜬다. 말하지 않으면 왜 답이 없는지 슬랙에서는 모른다. 창마다 한 번."""
        self._permission_ticks = self._permission_ticks + 1 if state == "approval_wait" else 0
        if active is not None and self._permission_ticks == PERMISSION_TICKS:
            self._post_notice(active, PERMISSION_NOTICE)

    def _post_open_question(self) -> None:
        """질문 창이 떠 있는 동안 카드를 올린다. 기록에는 답한 뒤에야 나타나서 거울만으로는 늦다."""
        read = getattr(self.session, "open_question", None)
        if self.mirror is None or not self._owner_dm or read is None:
            return
        try:
            found = read()
            post = self.mirror.open_question(*found) if found else None
            if post is not None and self.outbox.claim(post.key):
                self._post_card(post)
        except Exception as exc:  # 카드 실패가 틱을 끝내면 답 올리기가 멈춘다
            code = _error_code(exc)
            if code != self._open_question_error:
                self._log("open_question_failed", error=code)
            self._open_question_error = code
            return
        self._open_question_error = None

    def _handle_question(self, active: Job | None) -> None:
        """While our injected job waits on a question window, post QUESTION_NOTICE once per job and signature.

        Never closes the window and never sends Escape: the question window / approval card
        belongs to the Telegram bridge and the owner. The job keeps waiting.
        """
        if active is None:  # 넣은 일이 없으면 질문 창을 읽지도 않는다
            return
        try:
            q = self.session.question()
        except Exception as exc:
            # 읽기가 실패해도 tick 을 끝내지 않는다 — 그러면 답 읽기가 안 돈다.
            self._note_question_unreadable(_error_code(exc))
            return
        if not q:
            return  # 창을 아직 못 읽음 — 다음 tick 에 다시
        notice_key = (active.key, q.get("signature") or "")
        if notice_key in self._question_notices:
            return
        self._question_notices.add(notice_key)
        live = bool(approval.buttons_enabled(approval.BUTTONS_ON_PATH) and self.presser is not None)
        self._post_notice(active, QUESTION_NOTICE if live else QUESTION_NOTICE_OFF)

    def _note_question_unreadable(self, code: str) -> None:
        # 질문 창이 이어지는 동안 오류 코드가 바뀔 때만 적는다 — 0.5초마다 적으면 하루 17만 줄이다.
        if code != self._question_read_error:
            self._log("question_read_failed", status="question", error=code)
            self._question_read_error = code

    # ── 「작업 중」 표시 ─────────────────────────────────────────────────
    def _show_working(self, job: Job, state: str, now: float) -> None:
        """넣은 1:1 글 밑에 「작업 중」을 켠다. 답·질문 창을 기다리는 동안은 끈다."""
        if not self._typing or job.asked_ts is None:
            return
        if state in _ASKING_STATES:
            self._hide_working()
            return
        if self._working is not None and now < self._working_until:
            return
        self._working, self._working_until = (job.channel, job.asked_ts), now + TYPING_REFRESH_SECONDS
        self._set_status(self._working, TYPING_WORDS[self._lang])

    def _hide_working(self) -> None:
        """슬랙은 1:1 에 답을 올려도 표시를 지우지 않는다. 못 지우면 2분 뒤에 스스로 사라진다."""
        target, self._working = self._working, None
        if target is not None:
            self._set_status(target, "")

    def _set_status(self, target: tuple[str, str], status: str) -> None:
        try:
            self.port.set_status(*target, status)
        except Exception as exc:  # 「작업 중」 실패는 기록만 한다
            code = _error_code(exc)
            if code != self._typing_error:  # 같은 오류가 이어지면 다시 적지 않는다
                self._log("typing_failed", error=code)
            self._typing_error = code

    # ── 상태·반응 ───────────────────────────────────────────────────────
    def _elapsed_ms(self, job: Job, now: float) -> int:
        return int((now - job.enqueued_at) * 1000)

    def _finish(self, job: Job, reaction: str, status: str, event: str, now: float) -> None:
        self.queue.update(job.key, status=status)
        self._swap(job, reaction)
        self._log(event, channel=job.channel, ts=job.ts, status=status,
                  elapsed_ms=self._elapsed_ms(job, now))

    def _fail(self, job: Job, event: str, **fields) -> None:
        self.queue.update(job.key, status="failed")
        self._swap(job, WARN)
        self._log(event, channel=job.channel, ts=job.ts, status="failed", **fields)
        if event in FAIL_NOTICES:
            self._post_notice(job, FAIL_NOTICES[event])

    def _swap(self, job: Job, reaction: str) -> None:
        self._hide_working()  # 답·실패 어느 쪽으로 닫혀도 끈다
        self._drop_wait(job)  # 줄에서 닫힌 글(세션 죽음 등)에 ⏳ 를 남기지 않는다
        self._unreact(job, EYES)
        self._react(job, reaction)

    def _unreact(self, job: Job, reaction: str) -> None:
        if job.source == "telegram":
            return  # 텔레그램 회의방 일은 슬랙 글이 없다 — 반응을 달지도 떼지도 않는다
        try:
            self.port.unreact(job.channel, job.ts, reaction)
        except Exception as exc:
            self._log("reaction_failed", channel=job.channel, ts=job.ts, error=_error_code(exc))

    def _react(self, job: Job, reaction: str) -> None:
        if job.source == "telegram":
            return
        try:
            self.port.react(job.channel, job.ts, reaction)
        except Exception as exc:
            self._log("reaction_failed", channel=job.channel, ts=job.ts, error=_error_code(exc))


# ── 소켓 모드 ───────────────────────────────────────────────────────────────
def handle_socket_request(client: Any, req: Any, inbox: "queue.Queue[dict]",
                          make_response: Callable[[str], Any]) -> None:
    """SDK thread: acknowledge first, then hand the event to the main loop."""
    client.send_socket_mode_response(make_response(req.envelope_id))
    if req.type == "events_api":
        event = (req.payload or {}).get("event")
        if isinstance(event, dict):
            inbox.put(event)
    elif req.type == "interactive":
        payload = req.payload or {}
        if isinstance(payload, dict) and payload.get("type") == "block_actions":
            inbox.put({"type": "block_actions", "payload": payload})


def pump(app: Any, inbox: "queue.Queue[dict]", tick_seconds: float) -> None:
    """Main thread, one round: wait up to tick_seconds, hand over every event, tick once."""
    try:
        event = inbox.get(timeout=tick_seconds)
    except queue.Empty:
        event = None
    while event is not None:
        app.on_event(event)
        try:
            event = inbox.get_nowait()
        except queue.Empty:
            event = None
    app.tick()


def run_socket_mode(app: BridgeApp, app_token: str, bot_token: str, tick_seconds: float = 0.5) -> None:
    from slack_sdk import WebClient
    from slack_sdk.socket_mode.builtin import SocketModeClient
    from slack_sdk.socket_mode.response import SocketModeResponse

    inbox: "queue.Queue[dict]" = queue.Queue()

    def make_response(envelope_id: str) -> Any:
        return SocketModeResponse(envelope_id=envelope_id)

    client = SocketModeClient(app_token=app_token, web_client=WebClient(token=bot_token))
    client.socket_mode_request_listeners.append(
        lambda c, req: handle_socket_request(c, req, inbox, make_response)
    )
    client.connect()
    log_event(app.state_dir, "connected")
    try:
        while True:
            pump(app, inbox, tick_seconds)
    finally:
        client.close()


# ── 연결 확인 ───────────────────────────────────────────────────────────────
def probe(secret: dict, web_client: Any = None) -> int:
    """auth.test + apps.connections.open only. Prints ids; never URL or tokens; posts nothing."""
    if web_client is None:
        from slack_sdk import WebClient as web_client
    try:
        auth = web_client(token=secret["bot_token"]).auth_test()
        web_client().apps_connections_open(app_token=secret["app_token"])
    except Exception as exc:
        print(f"probe failed: {_error_code(exc)}")
        return 1
    print(f"probe ok team={auth['team_id']} bot_user={auth['user_id']}")
    return 0
