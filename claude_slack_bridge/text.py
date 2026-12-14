"""슬랙 브릿지 글 다듬기: 나누기·머리 줄·세션 안내·토큰 가리기."""
from __future__ import annotations

import re

MEETING_PROMPT_HEADER_RE = re.compile('^\\[회의실 · (?P<source>텔레그램|슬랙) · (?P<ref>[0-9.]+)\\]$')

_FENCE = "```"
_TOKEN_RES = (
    re.compile(r"xox[a-z]-[A-Za-z0-9-]+"),  # xoxb·xoxp·xoxe·xoxa·xoxr (검수 6번)
    re.compile(r"xapp-[A-Za-z0-9-]+"),
)


def _fence_after(body: str, open_fence: str | None) -> str | None:
    """body 를 훑은 뒤 열려 있는 코드 펜스 줄(없으면 None)."""
    state = open_fence
    for line in body.split("\n"):
        if line.startswith(_FENCE):
            state = None if state is not None else line
    return state


def split_message(text: str, limit: int = 3500) -> list[str]:
    """limit 자 이하 조각으로 나눈다. 빈·공백뿐인 글은 [] (올릴 글 없음).

    마지막 줄바꿈에서 자르고, 줄이 limit 보다 길면 강제로 자른다.
    코드 펜스가 열린 채 끊기면 조각 끝에 닫고 다음 조각 첫 줄에 다시 연다.
    """
    if not text.strip():
        return []
    chunks: list[str] = []
    rest = text
    open_fence: str | None = None
    while rest:
        prefix = open_fence + "\n" if open_fence else ""
        reserve = 0
        while True:
            budget = max(1, limit - len(prefix) - reserve)
            if len(rest) <= budget:
                body, remainder = rest, ""
            else:
                cut = rest[: budget + 1].rfind("\n")
                if cut > 0:
                    body, remainder = rest[:cut], rest[cut + 1:]
                else:
                    body, remainder = rest[:budget], rest[budget:]
            state = _fence_after(body, open_fence)
            if state is not None and remainder:
                if reserve == 0:
                    reserve = len(_FENCE) + 1  # "\n```"
                    continue
                chunk = prefix + body + "\n" + _FENCE
            else:
                chunk = prefix + body
            break
        chunks.append(chunk)
        open_fence = state if remainder else None
        rest = remainder
    return chunks


def prompt_header(channel_name: str, ts: str) -> str:
    return f"[슬랙 · {channel_name} · {ts}]"


ROOM_SOURCES = {"telegram": "텔레그램", "slack": "슬랙"}
ROOM_HEADER_RE = MEETING_PROMPT_HEADER_RE


def room_prompt_header(source: str, ref: str) -> str:
    return f"[회의실 · {ROOM_SOURCES[source]} · {ref}]"


def room_context(source: str) -> str:
    return (
        "[claude-slack-bridge]\n"
        f"이 말은 회의실({ROOM_SOURCES[source]} 쪽)에서 사용자가 불렀다. 회의실 = 텔레그램 「에이전트 회의」 방 = 슬랙 #회의실.\n"
        "마지막 답 글은 브릿지가 두 방에 올린다. 같은 턴은 텔레그램 1:1 에도 보인다. "
        "답 글을 side-channel·side-channel 로 따로 보내지 마라.\n"
        "승인이 필요하면 평소처럼 승인 카드를 써라 — 카드는 텔레그램 1:1 에 뜨고 사용자가 텔레그램에서 누른다."
    )


def session_context(channel_name: str, is_dm: bool) -> str:
    where = "1:1 대화" if is_dm else f"#{channel_name}"
    return (
        "[claude-slack-bridge]\n"
        f"이 말은 슬랙 {where}에서 사용자가 보냈다.\n"
        "마지막 답 글은 브릿지가 슬랙에 올린다. 슬랙에 직접 올리지 마라.\n"
        "승인이 필요하면 평소처럼 질문 카드를 써라. 카드는 슬랙 1:1에 단추로 뜬다.\n"
    )


def redact(s: str) -> str:
    for pat in _TOKEN_RES:
        s = pat.sub("<redacted>", s)
    return s
