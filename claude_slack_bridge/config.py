"""Slack bridge config loader (pure logic, standard library only)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


# 가 먼저 남긴 말을 읽는 간격(초). 봇 설정의 muse_watch_seconds 가 있으면 그 값.
MUSE_WATCH_SECONDS = 600


@dataclass(frozen=True)
class BotConfig:
    key: str
    node: str
    display_name: str
    name_tags: tuple[str, ...]
    title_tags: tuple[str, ...]
    secret_file: str
    # 클로드 세션 대신 다른 길로 답하는 봇. "muse" = (뮤즈 전달, 설계 §7.10). 없으면 클로드 슬랙 세션.
    relay: str | None = None
    # 가 먼저 남긴 말을 올리는 슬랙 1:1 방. 없으면 그 기능은 꺼진다(다른 봇).
    muse_dm_channel: str | None = None
    muse_watch_seconds: int = MUSE_WATCH_SECONDS


@dataclass(frozen=True)
class SlackConfig:
    team_id: str
    allowed_user_ids: frozenset[str]
    bots: dict[str, BotConfig]


def load_config(path: Path) -> SlackConfig:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    allowed = frozenset(raw.get("allowed_user_ids") or [])
    if not allowed:
        raise ValueError("allowed_user_ids empty")
    bots = {}
    for key, b in raw["bots"].items():
        if "muse_dm_channel" in b:
            channel = str(b["muse_dm_channel"]) if b["muse_dm_channel"] else None
        else:
            channel = None
        try:
            watch_seconds = int(b.get("muse_watch_seconds", MUSE_WATCH_SECONDS))
        except (TypeError, ValueError):
            watch_seconds = MUSE_WATCH_SECONDS
        if watch_seconds <= 0:
            watch_seconds = MUSE_WATCH_SECONDS
        bots[key] = BotConfig(
            key=key,
            node=b["node"],
            display_name=b["display_name"],
            name_tags=tuple(b.get("name_tags", ())),
            title_tags=tuple(b.get("title_tags", ())),
            secret_file=b["secret_file"],
            relay=b.get("relay"),
            muse_dm_channel=channel,
            muse_watch_seconds=watch_seconds,
        )
    return SlackConfig(team_id=raw["team_id"], allowed_user_ids=allowed, bots=bots)
