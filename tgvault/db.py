"""SQLite persistence: the single userbot account, tracked channels and download jobs."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS account (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    session_enc   TEXT NOT NULL,
    phone         TEXT,
    user_id       INTEGER,
    updated_at    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS chats (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id     INTEGER NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    username    TEXT,
    chat_type   TEXT NOT NULL,
    added_at    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_row_id  INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    direction    TEXT NOT NULL,
    requested    INTEGER NOT NULL,
    filter_code  TEXT NOT NULL,
    status       TEXT NOT NULL,
    total        INTEGER NOT NULL DEFAULT 0,
    done         INTEGER NOT NULL DEFAULT 0,
    failed       INTEGER NOT NULL DEFAULT 0,
    bytes_done   INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    created_at   REAL NOT NULL,
    finished_at  REAL
);
"""

ACTIVE_JOB_STATES = ("queued", "running")


@dataclass(frozen=True)
class AccountRow:
    session_enc: str
    phone: str | None
    user_id: int | None


@dataclass(frozen=True)
class ChatRow:
    id: int
    chat_id: int
    title: str
    username: str | None
    chat_type: str


@dataclass(frozen=True)
class JobRow:
    id: int
    chat_row_id: int
    direction: str
    requested: int
    filter_code: str
    status: str
    total: int
    done: int
    failed: int
    bytes_done: int
    error: str | None


class Database:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self._path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA foreign_keys = ON")
        await self._conn.executescript(SCHEMA)
        await self._conn.commit()
        # Jobs cannot survive a restart (their asyncio task is gone), so mark them.
        await self._conn.execute(
            "UPDATE jobs SET status='failed', error='interrupted by restart', finished_at=? "
            "WHERE status IN (?, ?)",
            (time.time(), *ACTIVE_JOB_STATES),
        )
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database not connected")
        return self._conn

    # ----- account -------------------------------------------------------

    async def get_account(self) -> AccountRow | None:
        async with self.conn.execute(
            "SELECT session_enc, phone, user_id FROM account WHERE id = 1"
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        return AccountRow(row["session_enc"], row["phone"], row["user_id"])

    async def save_account(self, session_enc: str, phone: str | None, user_id: int | None) -> None:
        await self.conn.execute(
            "INSERT INTO account (id, session_enc, phone, user_id, updated_at) VALUES (1, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET session_enc=excluded.session_enc, phone=excluded.phone, "
            "user_id=excluded.user_id, updated_at=excluded.updated_at",
            (session_enc, phone, user_id, time.time()),
        )
        await self.conn.commit()

    async def delete_account(self) -> None:
        await self.conn.execute("DELETE FROM account WHERE id = 1")
        await self.conn.commit()

    # ----- chats ---------------------------------------------------------

    async def upsert_chat(
        self, chat_id: int, title: str, username: str | None, chat_type: str
    ) -> ChatRow:
        await self.conn.execute(
            "INSERT INTO chats (chat_id, title, username, chat_type, added_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, username=excluded.username, "
            "chat_type=excluded.chat_type",
            (chat_id, title, username, chat_type, time.time()),
        )
        await self.conn.commit()
        row = await self.get_chat_by_telegram_id(chat_id)
        assert row is not None
        return row

    async def get_chat(self, row_id: int) -> ChatRow | None:
        async with self.conn.execute(
            "SELECT id, chat_id, title, username, chat_type FROM chats WHERE id = ?", (row_id,)
        ) as cur:
            row = await cur.fetchone()
        return _chat(row) if row else None

    async def get_chat_by_telegram_id(self, chat_id: int) -> ChatRow | None:
        async with self.conn.execute(
            "SELECT id, chat_id, title, username, chat_type FROM chats WHERE chat_id = ?", (chat_id,)
        ) as cur:
            row = await cur.fetchone()
        return _chat(row) if row else None

    async def list_chats(self) -> list[ChatRow]:
        async with self.conn.execute(
            "SELECT id, chat_id, title, username, chat_type FROM chats ORDER BY title COLLATE NOCASE"
        ) as cur:
            rows = await cur.fetchall()
        return [_chat(r) for r in rows]

    async def delete_chat(self, row_id: int) -> None:
        await self.conn.execute("DELETE FROM chats WHERE id = ?", (row_id,))
        await self.conn.commit()

    # ----- jobs ----------------------------------------------------------

    async def create_job(
        self, chat_row_id: int, direction: str, requested: int, filter_code: str
    ) -> int:
        cur = await self.conn.execute(
            "INSERT INTO jobs (chat_row_id, direction, requested, filter_code, status, created_at) "
            "VALUES (?, ?, ?, ?, 'queued', ?)",
            (chat_row_id, direction, requested, filter_code, time.time()),
        )
        await self.conn.commit()
        assert cur.lastrowid is not None
        return int(cur.lastrowid)

    async def update_job(self, job_id: int, **fields: object) -> None:
        allowed = {"status", "total", "done", "failed", "bytes_done", "error", "finished_at"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"Unknown job fields: {unknown}")
        if not fields:
            return
        assignments = ", ".join(f"{name} = ?" for name in fields)
        await self.conn.execute(
            f"UPDATE jobs SET {assignments} WHERE id = ?", (*fields.values(), job_id)
        )
        await self.conn.commit()

    async def get_job(self, job_id: int) -> JobRow | None:
        async with self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)) as cur:
            row = await cur.fetchone()
        return _job(row) if row else None

    async def list_recent_jobs(self, limit: int = 10) -> list[JobRow]:
        async with self.conn.execute(
            "SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)
        ) as cur:
            rows = await cur.fetchall()
        return [_job(r) for r in rows]


def _chat(row: aiosqlite.Row) -> ChatRow:
    return ChatRow(row["id"], row["chat_id"], row["title"], row["username"], row["chat_type"])


def _job(row: aiosqlite.Row) -> JobRow:
    return JobRow(
        id=row["id"],
        chat_row_id=row["chat_row_id"],
        direction=row["direction"],
        requested=row["requested"],
        filter_code=row["filter_code"],
        status=row["status"],
        total=row["total"],
        done=row["done"],
        failed=row["failed"],
        bytes_done=row["bytes_done"],
        error=row["error"],
    )
