"""Trigger judgement for Slack events (pure logic, no network)."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .config import BotConfig, SlackConfig

_MENTION_RE = re.compile(r"<@([A-Z0-9_]+)(?:\|[^>]*)?>")
# '@' + run of Hangul/Latin/digit/underscore. The greedy run guarantees that
# a letter or digit right after a tag means a different (longer) word.
_TAG_RE = re.compile(r"(?<![<\w])@([0-9A-Za-z_가-힣]+)")


@dataclass(frozen=True)
class Trigger:
    channel: str
    ts: str
    thread_ts: str | None
    user: str
    text: str
    is_dm: bool
    reason: str  # mention | dm | name_tag | title_tag | thread_followup


def _as_typed(text: str) -> str:
    """슬랙은 사람이 친 & < > 셋을 바꿔서 보낸다. 되돌리지 않으면 `a && b` 가 `a &amp;&amp; b` 로 들어간다."""
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def _mention_ids(text: str) -> set[str]:
    return set(_MENTION_RE.findall(text))


def text_tags(text: str) -> set[str]:
    """Literal tags: '@tag' or '@tag님' followed by end/space/punctuation."""
    tags: set[str] = set()
    for word in _TAG_RE.findall(text):
        if word.endswith("님") and len(word) > 1:
            word = word[:-1]
        tags.add(word)
    return tags


def _thread_root_is_only_this_bot(
    root_text: str, bot_user_id: str, bot: BotConfig, cfg: SlackConfig
) -> bool:
    mentions = _mention_ids(root_text)
    if mentions - {bot_user_id}:
        return False
    tags = text_tags(root_text)
    mine = set(bot.name_tags) | set(bot.title_tags)
    if bot_user_id not in mentions and not (tags & mine):
        return False
    for other in cfg.bots.values():
        if other.key == bot.key:
            continue
        if tags & set(other.name_tags):
            return False
    for tag in tags:
        owners = {b.key for b in cfg.bots.values() if tag in b.title_tags}
        if owners and owners != {bot.key}:
            return False
    return True


def judge(
    event: dict,
    bot_user_id: str,
    bot: BotConfig,
    cfg: SlackConfig,
    thread_root_text: str | None,
) -> Trigger | None:
    if event.get("subtype") or event.get("bot_id"):
        return None
    user = event.get("user")
    if not user or user not in cfg.allowed_user_ids:
        return None
    channel_type = event.get("channel_type")
    if not channel_type:
        # app_mention payloads carry no channel_type; infer from channel ID prefix.
        channel_type = {"C": "channel", "D": "im", "G": "group"}.get(
            (event.get("channel") or "")[:1]
        )
    if channel_type not in ("channel", "im"):
        return None
    text = event.get("text") or ""
    channel = event.get("channel", "")
    ts = event.get("ts", "")
    thread_ts = event.get("thread_ts")
    is_dm = channel_type == "im"

    mentions = _mention_ids(text)
    tags = text_tags(text)

    reason: str | None = None
    if is_dm:
        reason = "dm"
    elif bot_user_id in mentions:
        reason = "mention"
    elif tags & set(bot.name_tags):
        reason = "name_tag"
    elif tags & set(bot.title_tags):
        reason = "title_tag"
    elif (
        thread_ts
        and thread_ts != ts
        and thread_root_text is not None
        and not mentions
        and not any(
            tags & (set(b.name_tags) | set(b.title_tags)) for b in cfg.bots.values()
        )
        and _thread_root_is_only_this_bot(thread_root_text, bot_user_id, bot, cfg)
    ):
        reason = "thread_followup"

    if reason is None:
        return None
    return Trigger(channel, ts, thread_ts, user, _as_typed(text), is_dm, reason)
