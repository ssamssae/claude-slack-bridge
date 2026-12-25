"""Durable bridge state: seen-store, job queue, outbox (JSONL + flock)."""
from __future__ import annotations

import fcntl
import json
import os
import stat
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from .trigger import Trigger


def _heal_tail(path: Path) -> str:
    """Return "\n" if the file ends with a torn (newline-less) line."""
    try:
        with open(path, "rb") as r:
            r.seek(0, os.SEEK_END)
            if r.tell() == 0:
                return ""
            r.seek(-1, os.SEEK_END)
            return "" if r.read(1) == b"\n" else "\n"
    except FileNotFoundError:
        return ""


def _append(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.write(_heal_tail(path) + line)
            f.flush()
            os.fsync(f.fileno())
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out: list[dict] = []
    with open(path, "r", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_SH)
        try:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue  # torn/garbled line: skip
                if isinstance(rec, dict):
                    out.append(rec)
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
    return out


def _check_and_append(path: Path, record: dict, is_new) -> bool:
    """Atomically (under one exclusive lock) decide and append."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.seek(0)
            rows = []
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    rows.append(rec)
            if not is_new(rows):
                return False
            f.seek(0, os.SEEK_END)
            f.write(_heal_tail(path) + json.dumps(record, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
            return True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _rewrite_locked(path: Path, locked_file, records: list[dict]) -> None:
    """Replace ``path`` with ``records`` (one JSON line each) by temp file + rename, keeping its mode.

    The caller holds the exclusive flock on ``locked_file`` (an open handle of ``path``).
    """
    mode = stat.S_IMODE(os.fstat(locked_file.fileno()).st_mode)
    tmp = path.with_name(f".{path.name}.compact.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            for rec in records:
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, mode)  # umask 가 깎은 권한도 원래대로
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class SeenStore:
    def __init__(self, path: Path, ttl_seconds: int = 604800):
        self.path = Path(path)
        self.ttl = ttl_seconds

    def first_time(self, key: str, now: float) -> bool:
        def is_new(rows: list[dict]) -> bool:
            last = None
            for r in rows:
                if r.get("key") == key:
                    last = r.get("at")
            return last is None or now - float(last) > self.ttl

        return _check_and_append(self.path, {"key": key, "at": now}, is_new)

    def compact(self, now: float) -> tuple[int, int]:
        """Drop records past the TTL; keep the newest record of each fresh key (검수 4번).

        Runs under the same exclusive flock as first_time and swaps the file by temp
        file + rename, keeping its mode. Returns (lines before, lines after); leaves
        the file untouched when nothing would change.
        """
        if not self.path.exists():
            return (0, 0)
        with open(self.path, "a+", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.seek(0)
                lines = [line for line in f if line.strip()]
                latest: dict[str, dict] = {}
                for line in lines:
                    try:
                        rec = json.loads(line)
                        float(rec["at"])
                    except (ValueError, KeyError, TypeError):
                        continue
                    if isinstance(rec, dict) and isinstance(rec.get("key"), str):
                        latest.pop(rec["key"], None)  # 마지막 기록 순서를 지킨다
                        latest[rec["key"]] = rec
                kept = [r for r in latest.values() if now - float(r["at"]) <= self.ttl]
                if len(kept) == len(lines):
                    return (len(lines), len(lines))
                _rewrite_locked(self.path, f, kept)
                return (len(lines), len(kept))
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)


@dataclass
class Job:
    key: str
    channel: str
    ts: str
    reply_thread_ts: str | None
    text: str
    reason: str
    enqueued_at: float
    status: str = "queued"
    nonce: str | None = None
    # 회의실 중계 일: room="meeting", source="slack"|"telegram", 텔레그램 글 번호. 옛 줄은 None.
    room: str | None = None
    source: str | None = None
    tg_message_id: int | None = None
    # 「작업 중」을 켤 자리: 사람이 1:1 에 보낸 글, 스레드 안이면 그 스레드. 그 밖의 일·옛 줄은 None.
    asked_ts: str | None = None


def job_from_trigger(t: Trigger, now: float) -> Job:
    return Job(
        key=f"{t.channel}:{t.ts}",
        channel=t.channel,
        ts=t.ts,
        reply_thread_ts=None if t.is_dm else (t.thread_ts or t.ts),
        text=t.text,
        reason=t.reason,
        enqueued_at=now,
        asked_ts=(t.thread_ts or t.ts) if t.is_dm else None,
    )


_JOB_FIELDS = {f.name for f in fields(Job)}
_PENDING = ("queued", "injected")
# 시작 때 줄일 때 남기는 끝난 일(answered·failed 등) 수 (Ruling 18).
KEEP_TERMINAL_JOBS = 200


def _latest_jobs(rows: list[dict]) -> dict[str, Job]:
    # dict preserves first-insertion order = original enqueue order
    jobs: dict[str, Job] = {}
    for r in rows:
        if "key" not in r:
            continue
        try:
            jobs[r["key"]] = Job(**{k: v for k, v in r.items() if k in _JOB_FIELDS})
        except TypeError:
            continue  # record lacks required fields: ignore
    return jobs


class JobQueue:
    def __init__(self, path: Path):
        self.path = Path(path)

    def _latest(self) -> dict[str, Job]:
        return _latest_jobs(_read(self.path))

    def compact(self, keep_terminal: int = KEEP_TERMINAL_JOBS) -> tuple[int, int]:
        """Rewrite the file as one line per kept job: every pending job + the newest finished ones.

        Enqueue order is kept. Runs under the same exclusive flock as enqueue/update and
        swaps the file by temp file + rename, keeping its mode. Returns (lines before,
        lines after); leaves the file untouched when nothing would change.
        """
        if not self.path.exists():
            return (0, 0)
        with open(self.path, "a+", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.seek(0)
                lines = [line for line in f if line.strip()]
                rows = []
                for line in lines:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(rec, dict):
                        rows.append(rec)
                jobs = _latest_jobs(rows)
                done = [key for key, job in jobs.items() if job.status not in _PENDING]
                keep = {key for key, job in jobs.items() if job.status in _PENDING}
                if keep_terminal > 0:
                    keep.update(done[-keep_terminal:])
                kept = [job for key, job in jobs.items() if key in keep]
                if len(kept) == len(lines):
                    return (len(lines), len(lines))
                mode = stat.S_IMODE(os.fstat(f.fileno()).st_mode)
                tmp = self.path.with_name(f".{self.path.name}.compact.tmp")
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as out:
                        for job in kept:
                            out.write(json.dumps(asdict(job), ensure_ascii=False) + "\n")
                        out.flush()
                        os.fsync(out.fileno())
                    os.chmod(tmp, mode)  # umask 가 깎은 권한도 원래대로
                    os.replace(tmp, self.path)
                except BaseException:
                    tmp.unlink(missing_ok=True)
                    raise
                return (len(lines), len(kept))
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def enqueue(self, job: Job) -> bool:
        return _check_and_append(
            self.path, asdict(job),
            lambda rows: all(r.get("key") != job.key for r in rows),
        )

    def update(self, key: str, **changes) -> None:
        bad = set(changes) - _JOB_FIELDS
        if bad or "key" in changes:
            raise ValueError(f"invalid job fields: {sorted(bad | ({'key'} & set(changes)))}")
        jobs = self._latest()
        if key not in jobs:
            raise KeyError(key)
        data = asdict(jobs[key])
        data.update(changes)
        _append(self.path, data)

    def jobs(self) -> list[Job]:
        """Every job's latest record (pending and finished), in enqueue order."""
        return list(self._latest().values())

    def pending(self) -> list[Job]:
        return [j for j in self._latest().values() if j.status in _PENDING]

    def next_queued(self) -> Job | None:
        for j in self._latest().values():
            if j.status == "queued":
                return j
        return None

    def active(self) -> Job | None:
        for j in self._latest().values():
            if j.status == "injected":
                return j
        return None


def blank_muse_watch() -> dict:
    """muse_watch.json 처음 모양. primed 가 아니면 아직 기준점을 안 잡았다.

    ids 는 지켜보기가 읽어 적은 id 다. relay_ids 는 전달 답을 올리지 않는 목록이고 커서가 아니다.
    """
    return {"primed": False, "ids": [], "relay_ids": [], "watched_at": None, "retry": None, "queue": []}


class MuseWatchState:
    """본 뮤즈 메시지 id · 전달 답 id(올리지 않음) · 마지막 읽은 시각 · 못 올린 글 하나 · 대기 글.

    글 본문은 재시도·대기 동안에만 있고, 올린 뒤에는 id 만 남긴다. 권한은 0600.
    """

    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> dict:
        blank = blank_muse_watch()
        if not self.path.exists():
            return blank
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                fcntl.flock(f, fcntl.LOCK_SH)
                try:
                    raw = f.read()
                finally:
                    fcntl.flock(f, fcntl.LOCK_UN)
            data = json.loads(raw or "{}")
        except (OSError, ValueError):
            return blank
        if not isinstance(data, dict):
            return blank
        ids = [x for x in data.get("ids") or [] if isinstance(x, str) and x]
        relay_ids = [x for x in data.get("relay_ids") or [] if isinstance(x, str) and x]
        try:
            watched = data.get("watched_at")
            watched_at = float(watched) if watched is not None else None
        except (TypeError, ValueError):
            watched_at = None
        retry = _watch_retry(data.get("retry"))
        queue = []
        for item in data.get("queue") or []:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"] and isinstance(item.get("text"), str):
                queue.append(_watch_item(item))
        return {
            "primed": bool(data.get("primed")),
            "ids": ids,
            "relay_ids": relay_ids,
            "watched_at": watched_at,
            "retry": retry,
            "queue": queue,
        }

    def save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        payload = {
            "primed": bool(data.get("primed")),
            "ids": sorted({x for x in data.get("ids") or [] if isinstance(x, str) and x}),
            "relay_ids": sorted({x for x in data.get("relay_ids") or [] if isinstance(x, str) and x}),
            "watched_at": data.get("watched_at"),
            "retry": _watch_retry(data.get("retry")),
            "queue": [
                _watch_item(item)
                for item in data.get("queue") or []
                if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("text"), str)
            ],
        }
        line = json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n"
        if not self.path.exists():
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT, 0o600)
            os.close(fd)
        else:
            os.chmod(self.path, 0o600)
        with open(self.path, "r+", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.seek(0)
                f.truncate()
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)


def _watch_retry(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    mid = raw.get("id")
    text = raw.get("text")
    if not isinstance(mid, str) or not mid or not isinstance(text, str):
        return None
    try:
        attempts = int(raw.get("attempts") or 0)
    except (TypeError, ValueError):
        attempts = 0
    out = _watch_item(raw)
    out["attempts"] = attempts
    return out


def _watch_item(raw: dict) -> dict:
    """대기·재시도 글 한 칸: id·글 + 있으면 선택지 글자들. 글자가 아닌 선택지는 버린다."""
    out = {"id": raw["id"], "text": raw["text"]}
    choices = raw.get("choices")
    if isinstance(choices, list):
        picks = [c for c in choices if isinstance(c, str) and c]
        if picks:
            out["choices"] = picks
    return out


class Outbox:
    def __init__(self, path: Path):
        self.path = Path(path)

    def claim(self, key: str) -> bool:
        return _check_and_append(
            self.path, {"key": key},
            lambda rows: all(r.get("key") != key for r in rows),
        )
