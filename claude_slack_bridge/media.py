"""슬랙 1:1 에 올린 사진·파일·음성을 이 컴퓨터에 받고, 클로드 창에 넣을 줄을 만든다.

통합 브릿지의 슬랙 부품과 같은 규칙이다. 봇 토큰은 슬랙의 파일 주소에만 보내고, 다른 곳으로 돌려보내도 따라가지
않는다. 파일 주소·파일 이름·예외 글은 로그에 넣지 않는다. 표준 라이브러리만 쓴다.
"""
from __future__ import annotations

from .words import say

import http.client
import os
import re
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, NamedTuple, Sequence

FILES_BASE = "https://files.slack.com"  # 슬랙이 갖고 있는 파일은 여기 있다. 토큰은 여기에만 보낸다
MAX_DOWNLOAD = 20 * 1024 * 1024  # 파일 하나
MAX_FILE_NAME = 100
# 받는 동안 브릿지의 다른 일(답 올리기)이 기다린다 — 오래 붙잡지 않는다.
TIMEOUT = 15.0
RETRIES = 2  # 처음 한 번 말고 더 해 보는 횟수
RETRY_WAIT = 1.0

LOST = "lost"  # 받지 못했다. 다시 보내면 될 수 있다
TOO_BIG = "too_big"
REFUSED = "refused"  # 파일 서버가 우리에게는 주지 않는다 — 앱에 files:read 가 없다
ELSEWHERE = "elsewhere"  # 슬랙이 갖고 있는 파일이 아니다

NOTICES = {
    "ko": {
        LOST: "보낸 파일을 내려받지 못했어요. 이 메시지는 전달하지 않았어요. 다시 보내 주세요. "
              "계속 안 되면 슬랙 앱의 Bot Token Scopes 에 files:read 가 있는지 봐 주세요.",
        TOO_BIG: "20MB 가 넘는 파일은 받을 수 없어요. 같이 보낸 것도 전달하지 않았어요. 줄이거나 나눠서 보내 주세요.",
        REFUSED: "이 슬랙 앱에는 파일을 읽는 권한(files:read)이 없어서 받지 못했어요. 이 메시지는 전달하지 않았어요.\n"
                 "컴퓨터에서 api.slack.com/apps → 내 앱 → OAuth & Permissions → Bot Token Scopes 에 files:read 를 넣고, "
                 "같은 화면의 Reinstall to 를 눌러 주세요. 그다음 파일을 다시 보내 주세요.",
        ELSEWHERE: "슬랙에 직접 올린 파일만 받을 수 있어요. 이 메시지는 전달하지 않았어요. 파일을 내려받아서 올려 주세요.",
    },
    "en": {
        LOST: "The file could not be downloaded, and this message was not delivered. Send it again. "
              "If it keeps failing, check that the Slack app has files:read under Bot Token Scopes.",
        TOO_BIG: "Files over 20MB cannot be received. Nothing you sent with it was delivered. Make it smaller or split it.",
        REFUSED: "This Slack app is not allowed to read files (files:read). This message was not delivered.\n"
                 "On the computer, open api.slack.com/apps → your app → OAuth & Permissions → Bot Token Scopes, add "
                 "files:read, and press Reinstall to on the same page. Then send the file again.",
        ELSEWHERE: "Only files uploaded to Slack work. This message was not delivered. "
                   "Download the file, then upload it here.",
    },
}

# 클로드가 사진으로 읽는 것. svg 나 heic 는 파일로 넘긴다.
_PHOTO_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")
_PHOTO_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
_VOICE_SUFFIXES = (".aac", ".amr", ".flac", ".m4a", ".mp3", ".oga", ".ogg", ".opus", ".wav")
_SUFFIX = re.compile(r"\.[a-z0-9]{1,8}")
_LABELS = {"photo": say("사진",
    "photo"), "file": say("파일",
    "file"), "voice": say("음성",
    "voice")}
# 제어 문자, 보이지 않는 글자(글자 방향을 뒤집는 것 포함), 짝 잃은 서로게이트, 줄·문단 나눔
_NOT_IN_FILE_NAME = ("Cc", "Cf", "Cs", "Zl", "Zp")


class FileNotReceived(Exception):
    """why 는 위의 넷 가운데 하나다. 주소도 이름도 담지 않는다."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


class Received(NamedTuple):
    kind: str  # photo | file | voice
    path: str
    name: str  # 보낸 사람이 붙인 이름. 보여 주기만 하고 경로로 쓰지 않는다


class _TooBig(Exception):
    pass


def kind_of(shared: dict) -> str:
    """슬랙 files 한 칸의 종류."""
    if shared.get("media_display_type") == "audio":  # 슬랙에서 녹음한 것은 형식이 영상으로 적히기도 한다
        return "voice"
    mime = str(shared.get("mimetype") or "").split(";")[0].strip().lower()
    suffix = _safe_suffix(str(shared.get("name") or ""))
    if mime in _PHOTO_TYPES or (not mime and suffix in _PHOTO_SUFFIXES):
        return "photo"
    return "voice" if mime.startswith("audio/") or suffix in _VOICE_SUFFIXES else "file"


def prompt_lines(files: Sequence[Received]) -> list[str]:
    """클로드 창에 넣을 글 — 파일마다 경로 한 줄."""
    lines = []
    for item in files:
        name = _clean_name(item.name).replace('"', "'")
        lines.append('[%s: "%s"%s]' % (_LABELS[item.kind], item.path, '%s: "%s"' % (say(", 이름", ", name"), name) if name else ""))
    return lines


class FileFetcher:
    """슬랙 파일 서버에서 받아 folder 에 0600 으로 둔다."""

    def __init__(self, token: str, base: str = FILES_BASE, sleep: Callable[[float], None] = time.sleep) -> None:
        self._token = token
        self._origin = _origin(base)
        self._sleep = sleep
        self._opener = urllib.request.build_opener(NoRedirect)

    def receive(self, shared: Sequence[dict], folder: Path, number: str) -> list[Received]:
        """한 글에 같이 온 파일을 모두 저장한다. 하나라도 못 받으면 하나도 남기지 않고 FileNotReceived.

        number 는 그 글의 번호(ts)다. 저장하는 이름은 번호로 새로 짓고, 보낸 이름에서는 확장자만 가려 쓴다.
        """
        if any(_size(item) > MAX_DOWNLOAD for item in shared):
            raise FileNotReceived(TOO_BIG)
        urls = [str(item.get("url_private_download") or item.get("url_private") or "") for item in shared]
        for url in urls:
            if not url:
                raise FileNotReceived(LOST)
            if _origin(url) != self._origin:
                raise FileNotReceived(ELSEWHERE)
        stem = re.sub(r"[^A-Za-z0-9]", "", number)[:40]
        saved: list[Received] = []
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(folder, 0o700)
            for order, (item, url) in enumerate(zip(shared, urls), 1):
                name = str(item.get("name") or "")
                target = folder / f"{stem}-{order}{_safe_suffix(name)}"
                self._download(url, target)
                saved.append(Received(kind_of(item), str(target), name))
        except BaseException as exc:  # 브릿지를 끄는 중이어도 받다 만 묶음을 남기지 않는다
            for item in saved:
                os.unlink(item.path)
            if isinstance(exc, OSError):
                raise FileNotReceived(LOST) from None
            raise
        return saved

    def _download(self, url: str, target: Path) -> None:
        retries = RETRIES
        while True:
            why, again = self._download_once(url, target)
            if not why:
                return
            if not again or retries <= 0:
                raise FileNotReceived(why)
            retries -= 1
            self._sleep(RETRY_WAIT)

    def _download_once(self, url: str, target: Path) -> tuple[str, bool]:
        """(못 받은 까닭, 다시 해 볼 만한지). 받았으면 까닭이 비어 있다."""
        request = urllib.request.Request(url, headers={"Authorization": "Bearer " + self._token})
        try:
            with self._opener.open(request, timeout=TIMEOUT) as response:
                _save(response, target)
            return "", False
        except _TooBig:
            return TOO_BIG, False
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code in (301, 302, 303, 307, 308, 401, 403):  # 권한이 없으면 로그인 화면으로 돌려보내기도 한다
                return REFUSED, False
            return LOST, exc.code == 429 or exc.code >= 500
        except Exception:
            return LOST, True


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib 은 다른 곳으로 옮겨 갈 때 토큰이 든 머리글도 넘긴다. 따라가지 않는다."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _save(response: Any, target: Path) -> None:
    """0600 임시 파일에 다 쓴 뒤 제자리에 놓는다. 쓰다 실패하면 남기지 않는다."""
    expected = response.headers["Content-Length"]
    size = 0
    fd, temp = tempfile.mkstemp(dir=str(target.parent), prefix=".part-")
    try:
        with os.fdopen(fd, "wb") as handle:
            for chunk in iter(lambda: response.read(65536), b""):
                size += len(chunk)
                if size > MAX_DOWNLOAD:
                    raise _TooBig
                handle.write(chunk)
        # 나눠 읽으면 http.client 는 중간에 끊긴 것을 알려 주지 않는다.
        if expected is not None and size != int(expected):
            raise http.client.IncompleteRead(b"")
        os.replace(temp, target)
    except BaseException:
        os.unlink(temp)
        raise


def _size(shared: dict) -> int:
    size = shared.get("size")
    return size if isinstance(size, int) else 0


def _safe_suffix(name: str) -> str:
    """이름의 확장자. 짧은 영문자와 숫자가 아니면 빈 문자열."""
    suffix = os.path.splitext(name)[1].lower()
    return suffix if _SUFFIX.fullmatch(suffix) else ""


def _clean_name(name: str) -> str:
    """남이 지은 이름에서 폴더 나눔과 보이지 않는 글자를 뺀다."""
    kept = [ch for ch in name if ch not in "/\\" and unicodedata.category(ch) not in _NOT_IN_FILE_NAME]
    return "".join(kept).strip()[:MAX_FILE_NAME].rstrip()


def _origin(url: str) -> tuple[str, str, int | None] | None:
    """어느 서버인지. 계정이 붙은 주소와 읽을 수 없는 주소는 None 이라 어느 서버와도 같지 않다."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("https", "http") or not parts.hostname or "@" in parts.netloc:
        return None
    return parts.scheme, parts.hostname, port
