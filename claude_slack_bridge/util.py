"""슬랙 브릿지 공용 작은 도우미: 오류 코드·공개 채널 확인·스레드 머리 글 판정 (app 과 회의실 중계가 같이 쓴다)."""
from __future__ import annotations

from typing import Any, Callable

from .config import BotConfig, SlackConfig
from .trigger import Trigger, judge


def error_code(exc: BaseException) -> str:
    """Slack error code (e.g. invalid_auth) or the exception type — never its message."""
    resp = getattr(exc, "response", None)
    try:
        code = resp["error"]  # SlackResponse and dict both support []
    except Exception:
        code = None
    return str(code) if code else type(exc).__name__


def confirm_public(port: Any, channel: str, ts: str, log: Callable[..., None]) -> bool:
    """공개 채널이 확실할 때만 True. 비공개거나 확인 못 하면 기록하고 False (설계 §7.3, 검수 2번)."""
    try:
        private = port.is_private(channel)
    except Exception as exc:
        private = None  # 확인 못 함 = 비공개일 수 있다
        log("channel_info_failed", channel=channel, ts=ts, error=error_code(exc))
    if private is not False:
        if private:
            log("private_channel_skipped", channel=channel, ts=ts)
        return False
    return True


def judge_with_root(event: dict, bot_user_id: str, bot: BotConfig, cfg: SlackConfig, port: Any,
                    log: Callable[..., None]) -> tuple[Trigger | None, str | None]:
    """judge(); 스레드 답글이고 첫 판정이 없으면 머리 글을 물어 한 번 더. (판정, 가져온 머리 글 또는 None)."""
    trigger = judge(event, bot_user_id, bot, cfg, None)
    thread_ts, ts = event.get("thread_ts"), event.get("ts")
    root = None
    if trigger is None and thread_ts and thread_ts != ts:
        try:
            root = port.thread_root_text(event.get("channel", ""), thread_ts)
        except Exception as exc:
            log("thread_root_failed", channel=event.get("channel"), ts=ts, error=error_code(exc))
            root = None
        trigger = judge(event, bot_user_id, bot, cfg, root)
    return trigger, root
