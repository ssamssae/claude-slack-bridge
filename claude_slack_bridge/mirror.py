"""거울 — 본 창 대화 기록을 사용자 슬랙 1:1 에 옮긴다 (설계 §7.6).

본 창(텔레그램 브릿지와 같은 클로드 창)의 대화 기록(transcript JSONL)을 이어 읽고, 턴마다
입력과 최종 답·중간 글·승인 카드를 슬랙 1:1 에 올릴 글로 만든다.

- 텔레그램 턴: ``📱 텔레그램:`` + 입력, 그 아래 최종 답(그대로).
- 터미널 턴: 텔레그램 ambient 카드(``_format_directive_card``·🔔 알림 카드)와 같은 글. 머리
  ``⌨️ 터미널 입력`` 만 ``⌨️ 터미널:`` 로 바꾼다. 최종 답은 텔레그램 ambient 최종 답과 같은 다듬기.
- 슬랙 채널 턴: ``💬 슬랙 #<채널>:`` + 입력, 그 아래 최종 답.
- 슬랙 1:1 턴: 올리지 않는다(슬랙 브릿지가 그 글에 답한다). 그 일이 대기열에서 사라졌으면
  (재시작으로 잃은 일) 최종 답만 올린다.

올릴 글은 ``mirror.json`` 의 대기 줄에 두고, ``poll`` 이 부를 때마다 한 글씩 내준다(슬랙 속도
제한). 키는 ``mirror:<기록 uuid>`` (긴 글의 둘째 조각부터 ``#<n>``) — 앱이 outbox 로 한 번만 올린다.
"""
from __future__ import annotations

from .words import say

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Literal

import terminal_turn_mirror  # 텔레그램 터미널 입력 카드와 같은 비밀값 가리기 — scripts/ 가 sys.path 에 있다
from bridge_flow_progress import public_progress_text

from . import approval
from .text import ROOM_HEADER_RE, is_stop_record, redact, split_message

Origin = Literal["telegram", "slack_dm", "slack_channel", "terminal", "meeting_room"]
_ORIGINS = ("telegram", "slack_dm", "slack_channel", "terminal", "meeting_room")

# 이 파일이 있으면 거울만 멈춘다(설계 §7.13). 꺼진 동안의 기록은 다시 켜도 올리지 않는다.
MIRROR_OFF_PATH = Path.home() / ".claude" / "state" / "slack-mirror.off"
TELEGRAM_HEADER = say("📱 텔레그램:",
    "📱 Telegram:")
TERMINAL_HEADER = say("⌨️ 터미널:",
    "⌨️ Terminal:")
ROOM_MIRROR_HEADER = "🏛 회의실:"
ASKED_KEEP = 50  # 질문 글감으로 내준 tool_use id 를 기억하는 개수(답함 글감을 가려내는 데 쓴다)
PHOTO_LINE = say("(사진)",
    "(photo)")
# 텔레그램 브릿지 사이드카 첨부(UserPromptSubmit 훅)의 표시 글.
TELEGRAM_ORIGIN_MARK = "Telegram-origin prompt"
# 입력 기록 뒤 훅 첨부(텔레그램 표시)를 기다리는 시간. 실측: 첨부는 입력 0.2초 뒤, 첫 답 기록은 중앙값 10초 뒤.
INPUT_SETTLE_SECONDS = 5.0
# 이보다 오래된 기록은 따라 읽기만 하고 올리지 않는다 — 오래 꺼져 있던 동안 밀린 기록, 되살린(--resume) 옛 대화.
STALE_SECONDS = 600.0
# slack_bridge/text.py prompt_header 가 만드는 첫 줄 `[슬랙 · <채널> · <ts>]`.
_SLACK_HEADER_RE = re.compile(r"^\[(?:슬랙|Slack) · (?P<where>[^·\]]+) · (?P<ts>[0-9.]+)\]$")
# 봉투 모드(사이드카 꺼짐) 텔레그램 프롬프트의 첫 줄 — clb envelope_prompt 의 `<clb-…/>` 표시.
_ENVELOPE_RE = re.compile(r"<clb-[0-9a-f]{8,64}/>")
# Claude Code 붙여넣기 포장 — 텔레그램 브릿지 transcript_prompt_hashes 와 같은 식(앞뒤 id 가 같을 때만).
_PASTED_RE = re.compile(r'\s*<pasted_content id="([A-Za-z0-9_-]+)">\r?\n(.*?)\r?\n</pasted_content id="\1">\s*', re.DOTALL)
# claude-telegram-bridge.py TELEGRAM_MEDIA_PROMPT_PREFIXES 의 첫 줄 넷 → 슬랙에 보일 라벨.
_MEDIA_LABELS = {
    "[Telegram image received]": PHOTO_LINE,
    "[Telegram audio received]": say("(음성)",
    "(voice)"),
    "[Telegram video received]": say("(동영상)",
    "(video)"),
    "[Telegram file received]": say("(파일)",
    "(file)"),
}
_MEDIA_KEY_RE = re.compile(r"(local_path|media_kind|thumbnail_path|metadata):")
_TRANSCRIPT_RE = re.compile(r"(?:audio_)?transcript:[ \t]*\n(.*)\Z", re.DOTALL)
# 슬래시 명령 입력 기록(스킬 /ctx·/todo, 로컬 /model)의 첫 태그. clb is_local_command_record 는
# 그 출력(<local-command-stdout>·caveat)도 같이 잡는다 — 출력은 입력이 아니다.
_SLASH_INPUT_PREFIXES = ("<command-name>", "<command-message>")
_COMMAND_NAME_RE = re.compile(r"<command-name>\s*(.*?)\s*</command-name>", re.DOTALL)
_COMMAND_ARGS_RE = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)


@dataclass
class MirrorPost:
    """kind: "text" 일반 글 · "question" 단추 대상 질문 카드 · "answered" 그 질문의 답(text 는 빈 글)."""
    key: str
    text: str
    kind: str = "text"
    tool_use_id: str | None = None
    question: dict | None = None
    answer: str | None = None
    is_error: bool = False


# ── 기록 읽기 도우미 (clb 없이) ─────────────────────────────────────────────
def _input_content(record: dict) -> Any:
    if record.get("type") == "attachment":
        attachment = record.get("attachment")
        return attachment.get("prompt") if isinstance(attachment, dict) else None
    message = record.get("message")
    return message.get("content") if isinstance(message, dict) else None


def _input_parts(record: dict) -> tuple[str, bool]:
    """(text, has_image) of a user record or a queued_command attachment."""
    content = _input_content(record)
    if isinstance(content, str):
        return content, False
    if not isinstance(content, list):
        return "", False
    blocks = [b for b in content if isinstance(b, dict)]
    text = "\n".join(b["text"] for b in blocks if b.get("type") == "text" and isinstance(b.get("text"), str))
    return text, any(b.get("type") == "image" for b in blocks)


def _first_line(text: str) -> str:
    return text.split("\n", 1)[0].strip()


def _slack_header(text: str) -> tuple[str, str] | None:
    match = _SLACK_HEADER_RE.match(_first_line(text))
    return (match["where"].strip(), match["ts"]) if match else None


def _telegram_mark(record: dict) -> bool:
    attachment = record.get("attachment")
    if record.get("type") != "attachment" or not isinstance(attachment, dict):
        return False
    if attachment.get("hookEvent") == "SessionStart":
        return False  # 세션 시작 훅 안내문에도 같은 글이 있다(실측)
    return TELEGRAM_ORIGIN_MARK in json.dumps(attachment, ensure_ascii=False)


def _is_queued_prompt(record: dict) -> bool:
    # 바쁜 턴에 들어온 사람 입력은 user 기록이 아니라 queued_command 첨부로 남는다(clb ).
    attachment = record.get("attachment")
    return (record.get("type") == "attachment" and not record.get("isMeta") and isinstance(attachment, dict)
            and attachment.get("type") == "queued_command" and attachment.get("commandMode") == "prompt")


def classify_origin(user_record: dict, attachments: list[dict]) -> Origin:
    """Where a turn's input came from: telegram, slack_dm, slack_channel or terminal.

    telegram = an attachment of the same turn carries the Telegram sidecar mark (or the
    prompt carries the envelope marker when the sidecar is off); slack = first line is the
    Slack prompt header (``1:1`` → slack_dm); anything else = terminal.
    """
    if any(_telegram_mark(record) for record in attachments):
        return "telegram"
    text, _ = _input_parts(user_record)
    text = _unwrap_pasted(text)  # 여러 줄·긴 글은 싸여서 남는다. 안 벗기면 슬랙 글을 터미널 글로 본다
    if _ENVELOPE_RE.fullmatch(_first_line(text)):
        return "telegram"
    if ROOM_HEADER_RE.match(_first_line(text)):
        return "meeting_room"  # 슬랙 머리보다 먼저 — 회의실 머리는 슬랙 입구와 모양이 다르다
    header = _slack_header(text)
    if header:
        return "slack_dm" if header[0] == "1:1" else "slack_channel"
    return "terminal"


def _slash_command_text(text: str) -> str:
    """`/name args` that was typed for a slash command record, or "" for any other text."""
    if not text.lstrip().startswith(_SLASH_INPUT_PREFIXES):
        return ""
    name = _COMMAND_NAME_RE.search(text)
    if not name:
        return ""
    args = _COMMAND_ARGS_RE.search(text)
    return f"{name.group(1)} {args.group(1).strip() if args else ''}".strip()


def _strip_envelope(text: str) -> str:
    """봉투 모드 텔레그램 프롬프트에서 브릿지가 붙인 줄(표시·[USER-REQUEST] 안내)을 뺀다."""
    lines = text.split("\n")
    if not _ENVELOPE_RE.fullmatch(lines[0].strip()):
        return text
    rest = lines[1:]
    for index, line in enumerate(rest):
        if not line.strip():  # 안내와 사용자 글 사이 빈 줄 (clb envelope_prompt)
            return "\n".join(rest[index + 1:])
    return "\n".join(rest)


def _unwrap_pasted(text: str) -> str:
    """Claude Code 가 여러 줄 붙여넣기에 씌운 `<pasted_content id=X>…</pasted_content id=X>` 한 겹을 벗긴다."""
    match = _PASTED_RE.fullmatch(text)
    return match.group(2) if match else text


def _telegram_media_text(text: str) -> str | None:
    """텔레그램 브릿지 미디어 프롬프트를 「(라벨)\n캡션\n받아쓰기」로 줄인다. 미디어 프롬프트가 아니면 None."""
    first, _, rest = text.lstrip().partition("\n")
    label = _MEDIA_LABELS.get(first.strip())
    if label is None:
        return None
    head, _, tail = rest.partition("\n\n")
    caption: list[str] = []
    collecting = False
    for line in head.split("\n"):
        if line.startswith("caption:"):
            caption, collecting = [line[len("caption:"):].strip()], True
        elif _MEDIA_KEY_RE.match(line):
            collecting = False
        elif collecting:
            caption.append(line)
    transcript = ""
    marker = _TRANSCRIPT_RE.match(tail)
    if marker:
        # 끝의 빈 줄 뒤 한 덩이는 영문 안내문이다. 받아쓰기 글 속 빈 줄은 살린다.
        body = marker.group(1).rsplit("\n\n", 1)[0] if "\n\n" in marker.group(1) else marker.group(1)
        transcript = body.strip()
    return "\n".join(part for part in (label, "\n".join(caption).strip(), transcript) if part)


def _question_text(tool_input: Any) -> str:
    """단추 대상이 아닌 AskUserQuestion(질문 여럿·multiSelect)을 한 글로 — 설명·원문 포함."""
    questions = tool_input.get("questions") if isinstance(tool_input, dict) else None
    return "\n\n".join(approval.card_text(q, buttons=False) for q in questions if isinstance(q, dict)
                       and str(q.get("question") or "").strip()) if isinstance(questions, list) else ""


# ── 상태 파일 ───────────────────────────────────────────────────────────────
def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_json(path: Path, data: dict) -> None:
    """Atomic 0600 write (temp file + rename)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n")
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def load_owner_dm(path: Path) -> str | None:
    """사용자 1:1 방 ID (owner_dm.json). 아직 모르면 None."""
    channel = (_read_json(path) or {}).get("channel")
    return channel if isinstance(channel, str) and channel else None


def save_owner_dm(path: Path, channel: str) -> None:
    _write_json(path, {"channel": channel})


def _fresh(transcript: Path, offset: int, queue: list | None = None, asked: list | None = None) -> dict:
    return {"transcript": str(transcript), "offset": offset, "turn": None, "queue": list(queue or []),
            "asked": list(asked or [])}


def _valid_state(data: dict | None) -> dict | None:
    if not data or not isinstance(data.get("transcript"), str):
        return None
    offset = data.get("offset")
    if not isinstance(offset, int) or offset < 0:
        return None
    turn = data.get("turn")
    if not (isinstance(turn, dict) and turn.get("origin") in _ORIGINS):
        turn = None
    queue = [p for p in data.get("queue") or []
             if isinstance(p, dict) and isinstance(p.get("key"), str) and isinstance(p.get("text"), str)]
    asked = [t for t in data.get("asked") or [] if isinstance(t, str)][-ASKED_KEEP:]
    return {"transcript": data["transcript"], "offset": offset, "turn": turn, "queue": queue, "asked": asked}


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0  # 새 세션: 첫 말이 들어가야 기록 파일이 생긴다


# ── 거울 ────────────────────────────────────────────────────────────────────
class TranscriptMirror:
    """Follows the main window transcript and hands out one Slack 1:1 post per poll.

    State (``state_path``, 0600): transcript path, read offset, the current turn's origin
    and the posts not yet handed out. A record still waiting for what follows it (an input
    waiting for its hook attachment, a progress text waiting for the next record) is read
    again on the next poll — the offset stays at its start.
    """

    def __init__(self, state_path: Path, clb: ModuleType, *, off_path: Path = MIRROR_OFF_PATH,
                 clock: Callable[[], float] = time.time) -> None:
        self.state_path = Path(state_path)
        self.clb = clb
        self.off_path = Path(off_path)
        self.clock = clock
        state = _valid_state(_read_json(self.state_path))
        self._saved = json.dumps(state, ensure_ascii=False, sort_keys=True) if state else None

    def poll(self, transcript: Path, *, live_slack_dm_keys: set[str]) -> list[MirrorPost]:
        """Read new transcript lines; return at most one post (the oldest not yet handed out).

        ``live_slack_dm_keys``: Slack ts of 1:1 jobs whose answer the Slack bridge posts
        itself — a 1:1 turn whose ts is not in it lost its job, so its final answer is posted.
        """
        transcript = Path(transcript)
        if self.off_path.exists():
            # 위치·대기 글을 잊는다(한 번만 쓴다) — 다시 켜면 처음 켤 때처럼 파일 끝부터, 밀린 기록을 올리지 않는다.
            if self._saved is not None:
                _write_json(self.state_path, {})
                self._saved = None
            return []
        size = _file_size(transcript)
        state = json.loads(self._saved) if self._saved else None
        if state is None:
            state = _fresh(transcript, size)  # 처음 켬: 파일 끝부터(밀린 기록을 올리지 않는다)
        elif state["transcript"] != str(transcript):
            state = _fresh(transcript, 0, state["queue"], state["asked"])  # 새 세션 기록은 처음부터
        elif size < state["offset"]:
            state["offset"] = 0  # 파일이 줄었다(바뀜) — 처음부터
        self._read(transcript, state, set(live_slack_dm_keys))
        out, state["queue"] = state["queue"][:1], state["queue"][1:]
        self._store(state)
        return [MirrorPost(post["key"], post["text"], post.get("kind") or "text", post.get("tool_use_id"),
                           post.get("question"), post.get("answer"), bool(post.get("is_error")))
                for post in out]

    def open_question(self, tool_use_id: str, questions: list) -> MirrorPost | None:
        """아직 답하지 않은 질문의 카드 글감. 한 질문에 한 번만 준다 — 답한 뒤 기록에 나타나도 다시 올리지 않는다."""
        state = json.loads(self._saved) if self._saved else None
        if state is None or tool_use_id in state["asked"] or self.off_path.exists():
            return None
        if not approval.card_eligible({"questions": questions}) or not str(questions[0].get("question") or "").strip():
            return None
        state["asked"] = (state["asked"] + [tool_use_id])[-ASKED_KEEP:]
        self._store(state)
        return MirrorPost(f"mirror-ask:{tool_use_id}", approval.card_text(questions[0], buttons=False), "question",
                          tool_use_id, questions[0])

    def _store(self, state: dict) -> None:
        saved = json.dumps(state, ensure_ascii=False, sort_keys=True)
        if saved != self._saved:
            _write_json(self.state_path, state)
            self._saved = saved

    # ── 기록 따라 읽기 ──────────────────────────────────────────────────
    def _read(self, transcript: Path, state: dict, live: set[str]) -> None:
        pending: list | None = None  # [start, 입력 기록, 뒤따른 첨부들] — 텔레그램 표시를 기다린다
        held: list | None = None     # [start, 기록, 글] — 끝 이유가 없는 글, 다음 기록이 정한다
        pos = state["offset"]
        try:
            handle = transcript.open("rb")
        except OSError:
            return
        with handle:
            handle.seek(pos)
            for raw in handle:
                if not raw.endswith(b"\n"):
                    break  # 아직 쓰는 마지막 줄은 다음에 읽는다
                start, pos = pos, pos + len(raw)
                try:
                    record = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(record, dict) or record.get("isSidechain"):
                    continue
                if pending is not None and record.get("type") == "attachment" and not _is_queued_prompt(record):
                    pending[2].append(record)
                    if _telegram_mark(record):
                        self._emit_input(state, pending)
                        pending = None
                    continue
                if not self._is_boundary(record):
                    continue
                if pending is not None:
                    self._emit_input(state, pending)
                    pending = None
                if held is not None:
                    self._settle(state, held, record)
                    held = None
                if self._is_input(record):
                    pending = [start, record, []]
                else:
                    held = self._observe(state, start, record, live)
        if pending is not None and self._settled(pending[1]):
            self._emit_input(state, pending)
            pending = None
        waiting = pending or held
        state["offset"] = waiting[0] if waiting else pos

    @staticmethod
    def _is_boundary(record: dict) -> bool:
        if record.get("type") == "attachment":
            return _is_queued_prompt(record)
        return record.get("type") in ("user", "assistant") and not record.get("isMeta")

    def _is_input(self, record: dict) -> bool:
        if record.get("type") == "attachment":
            return _is_queued_prompt(record)
        message = record.get("message")
        if record.get("type") != "user" or not isinstance(message, dict) or message.get("role") != "user":
            return False
        if record.get("isCompactSummary"):
            return False
        if self.clb.is_native_interruption(record) or is_stop_record(record):
            return False
        text, image = _input_parts(record)
        if self.clb.is_local_command_record(record) and not text.lstrip().startswith(_SLASH_INPUT_PREFIXES):
            return False  # 슬래시 명령 출력·안내(<local-command-stdout>·caveat)는 입력이 아니다
        return bool(text.strip()) or image

    def _settled(self, record: dict) -> bool:
        created = self.clb.record_timestamp_seconds(record)
        return created is not None and self.clock() - created >= INPUT_SETTLE_SECONDS

    def _emit_input(self, state: dict, pending: list) -> None:
        _, record, attachments = pending
        origin = classify_origin(record, attachments)
        text, image = _input_parts(record)
        if origin != "terminal":
            text = _unwrap_pasted(text)
        if record.get("type") == "user":  # 바쁜 턴에 끼어든 입력(queued_command)은 턴 출처를 바꾸지 않는다
            header = _slack_header(text) if origin == "slack_dm" else None
            state["turn"] = {"origin": origin, "slack_ts": header[1] if header else None}
        if origin == "slack_dm":
            return  # 사용자가 슬랙 1:1 에 직접 쓴 글이다
        card = self._input_card(origin, text, image)
        if card:
            self._queue(state, record, [terminal_turn_mirror.mask_secrets(card)])

    def _input_card(self, origin: str, text: str, image: bool) -> str:
        clb = self.clb
        where = ""
        if origin == "telegram":
            text = _slash_command_text(text) or _strip_envelope(_unwrap_pasted(text))
            text = _unwrap_pasted(text)
            media = _telegram_media_text(text)
            if media is not None:
                text, image = media, False  # 라벨 줄이 이미 사진 표시다
        elif origin == "slack_channel":
            where = (_slack_header(text) or ("", ""))[0]
            text = text.split("\n", 1)[1] if "\n" in text else ""
        elif origin == "meeting_room":
            text = text.split("\n", 1)[1] if "\n" in text else ""
        body = "\n".join(part for part in (PHOTO_LINE if image else "", text.strip()) if part)
        if not body:
            return ""
        if origin == "telegram":
            return f"{TELEGRAM_HEADER}\n{body}"
        if origin == "slack_channel":
            return f"💬 슬랙 #{where}:\n{body}"
        if origin == "meeting_room":
            return f"{ROOM_MIRROR_HEADER}\n{body}"
        card = clb.format_task_notification_card(body) or clb._format_directive_card(
            body, header=clb.AMBIENT_DIRECTIVE_HEADER)
        head, _, rest = card.partition("\n")
        return f"{TERMINAL_HEADER}\n{rest}" if head == clb.TERMINAL_INPUT_HEADER else card

    def _observe(self, state: dict, start: int, record: dict, live: set[str]) -> list | None:
        """Posts for one non-input user/assistant record. Returns a held progress text, if any."""
        clb = self.clb
        if record.get("type") == "user":
            self._observe_answers(state, record)
            return None
        message = record.get("message")
        turn = state.get("turn")
        if not isinstance(message, dict) or turn is None:
            return None  # 출처를 모르는 턴(처음 켬·끄기 뒤)은 다음 입력까지 올리지 않는다
        origin = turn["origin"]
        content = message.get("content")
        text = clb.content_text(content).strip()
        stop = message.get("stop_reason")
        if origin == "slack_dm":
            if stop == "end_turn" and text and turn.get("slack_ts") not in live:
                self._queue(state, record, [self._final(origin, text)])  # 재시작으로 잃은 일(Review Focus 3)
            self._queue(state, record, self._question_items(content))  # 슬랙 1:1 턴도 질문 카드는 올린다
            return None
        cards = self._question_items(content)
        posts: list = []
        if text and stop == "end_turn":
            posts.append(self._final(origin, text))
        elif text and stop != "tool_use" and not cards:
            return [start, record, text]  # 최종 답일 수도 있다 — 다음 기록이 정한다
        elif text:
            posts.append(self._progress(text))
        self._queue(state, record, posts + cards)
        return None

    @staticmethod
    def _question_items(content: Any) -> list:
        """AskUserQuestion tool_use 마다: 단추 대상이면 질문 dict(글감), 아니면 글 한 덩이."""
        items: list = []
        for block in content if isinstance(content, list) else []:
            if not (isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "AskUserQuestion"):
                continue
            if approval.card_eligible(block.get("input")):
                question = block["input"]["questions"][0]
                if str(question.get("question") or "").strip() and isinstance(block.get("id"), str):
                    items.append({"question": question, "tool_use_id": block["id"]})
                    continue
            text = _question_text(block.get("input"))
            if text:
                items.append(text)
        return items

    def _observe_answers(self, state: dict, record: dict) -> None:
        content = _input_content(record)
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                if block.get("tool_use_id") in state["asked"]:
                    answer, is_error = approval.answer_from_tool_result(block)
                    tid = block["tool_use_id"]
                    if self._postable_uuid(record):
                        state["queue"].append({"key": f"mirror-answer:{tid}", "text": "", "kind": "answered",
                                               "tool_use_id": tid, "answer": answer, "is_error": is_error})

    def _settle(self, state: dict, held: list, record: dict) -> None:
        _, held_record, text = held
        message = record.get("message") if isinstance(record.get("message"), dict) else {}
        if (record.get("type") == "assistant" and message.get("stop_reason") == "end_turn"
                and self.clb.content_text(message.get("content")).strip() == text):
            return  # 최종 답과 같은 글 — 최종 답으로만 올린다
        self._queue(state, held_record, [self._progress(text)])

    def _final(self, origin: str, text: str) -> str:
        return text if origin == "telegram" else self.clb.clean_ambient_final_text(text)

    def _progress(self, text: str) -> str:
        return public_progress_text(self.clb.sanitize_text(text))  # 텔레그램 중간 글처럼 두 문장까지

    def _stale(self, record: dict) -> bool:
        created = self.clb.record_timestamp_seconds(record)
        return created is not None and self.clock() - created > STALE_SECONDS

    def _postable_uuid(self, record: dict) -> str | None:
        uuid = record.get("uuid")
        if not isinstance(uuid, str) or not uuid or self._stale(record):
            return None
        return uuid

    @staticmethod
    def _post_key(uuid: str, n: int) -> str:
        return f"mirror:{uuid}" if n == 1 else f"mirror:{uuid}#{n}"

    def _queue(self, state: dict, record: dict, texts: list) -> None:
        """texts: 글(나눠 올린다) 또는 질문 dict(나누지 않는 한 항목 — 글은 approval.card_text 가 이미 가렸다)."""
        uuid = self._postable_uuid(record)
        if uuid is None:
            return
        n = 0
        for text in texts:
            if isinstance(text, dict):
                n += 1
                if text["tool_use_id"] in state["asked"]:
                    continue  # 떠 있을 때 이미 올렸다(open_question)
                state["queue"].append({"key": self._post_key(uuid, n), "text": approval.card_text(text["question"], buttons=False),
                                       "kind": "question", "tool_use_id": text["tool_use_id"], "question": text["question"]})
                state["asked"] = (state["asked"] + [text["tool_use_id"]])[-ASKED_KEEP:]
                continue
            for piece in split_message(redact(text)) if text else []:
                n += 1
                state["queue"].append({"key": self._post_key(uuid, n), "text": piece})
