"""Pending user requests, kept out of planner-visible tasks and history."""

import hashlib
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path


def open_queue_store(directory: str, key: str) -> sqlite3.Connection:
    """Hold a SQLite exclusive lock until disconnect, including between tasks."""
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("invalid queue key")
    folder = Path(directory) / "queues"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        info = folder.stat()
        if not hasattr(os, "getuid") or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("queue directory must be private")
    name = hashlib.sha256(key.encode()).hexdigest()
    db = sqlite3.connect(folder / f"{name}.sqlite", timeout=0)
    try:
        db.execute("PRAGMA locking_mode=EXCLUSIVE")
        db.execute("BEGIN EXCLUSIVE")
        db.commit()
        db.execute("PRAGMA secure_delete=ON")
    except sqlite3.Error:
        db.close()
        raise
    return db


def follow_up(text: str) -> str | None:
    match = re.match(r"\s*(?:then|after\s+that)(?:\s*[:,]\s*|\s+)", text, re.I)
    if not match:
        return None
    return text[match.end() :].strip() or None


@dataclass(frozen=True)
class Request:
    id: int
    text: str
    mode: str
    target: str | None
    capture: str
    policy: str


class RequestQueue:
    """One owner per private store. Only pending requests survive a restart."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS pending_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT, position INTEGER NOT NULL,
                text TEXT NOT NULL, mode TEXT NOT NULL, target TEXT, capture TEXT NOT NULL,
                policy TEXT NOT NULL
            )"""
        )
        self.paused = bool(self.pending())

    def pending(self) -> list[Request]:
        rows = self.db.execute("SELECT id,text,mode,target,capture,policy FROM pending_requests ORDER BY position")
        return [Request(*row) for row in rows]

    def append(self, text: str, mode: str, target: str | None, capture: str, policy: str) -> None:
        if not isinstance(text, str) or not text.strip() or len(text) > 4096:
            raise ValueError("invalid queued task")
        if len(self.pending()) >= 32:
            raise ValueError("queue full")
        with self.db:
            self.db.execute(
                """INSERT INTO pending_requests (position,text,mode,target,capture,policy)
                   SELECT COALESCE(MAX(position),0)+1,?,?,?,?,? FROM pending_requests""",
                (text, mode, target, capture, policy),
            )

    def remove(self, key: int) -> None:
        with self.db:
            if not self.db.execute("DELETE FROM pending_requests WHERE id=?", (key,)).rowcount:
                raise ValueError("unknown request")

    def reorder(self, keys: list[int]) -> None:
        with self.db:
            if sorted(keys) != sorted(r.id for r in self.pending()):
                raise ValueError("expected every pending request exactly once")
            self.db.executemany("UPDATE pending_requests SET position=? WHERE id=?", enumerate(keys, 1))
