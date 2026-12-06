"""Pure helpers: link parsing, formatting, retry logic. No Telegram I/O happens here."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Awaitable, Callable, TypeVar

from pyrogram.errors import FloodWait

log = logging.getLogger(__name__)
T = TypeVar("T")
_sleep = asyncio.sleep  # indirection so tests can stub the retry delay without touching asyncio globally


@dataclass(frozen=True)
class ChatRef:
    """A reference to a chat extracted from user text.

    kind is one of: "id" (value is int), "username" (str), "invite" (invite hash str).
    """

    kind: str
    value: int | str

    def as_pyrogram_target(self) -> int | str:
        if self.kind == "invite":
            return f"https://t.me/+{self.value}"
        return self.value  # type: ignore[return-value]


_NUMERIC_ID = re.compile(r"-?\d{6,}")
_PRIVATE_LINK = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/c/(\d+)(?:/\d+)?/?$", re.IGNORECASE
)
_INVITE_LINK = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/(?:\+|joinchat/)([A-Za-z0-9_-]+)/?$",
    re.IGNORECASE,
)
_USERNAME_LINK = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/([A-Za-z][A-Za-z0-9_]{3,31})(?:/\d+)?/?$",
    re.IGNORECASE,
)
_USERNAME = re.compile(r"@?([A-Za-z][A-Za-z0-9_]{3,31})$")


def parse_chat_ref(text: str) -> ChatRef | None:
    """Turn a pasted link, @username or numeric ID into a ChatRef. Returns None if unrecognised."""
    value = text.strip()
    if not value:
        return None

    if _NUMERIC_ID.fullmatch(value):
        number = int(value)
        # Bare positive channel IDs are converted to the supergroup/channel form.
        if number > 0:
            number = int(f"-100{number}")
        return ChatRef("id", number)

    match = _PRIVATE_LINK.match(value)
    if match:
        return ChatRef("id", int(f"-100{match.group(1)}"))

    match = _INVITE_LINK.match(value)
    if match:
        return ChatRef("invite", match.group(1))

    match = _USERNAME_LINK.match(value)
    if match:
        return ChatRef("username", match.group(1))

    match = _USERNAME.match(value)
    if match:
        return ChatRef("username", match.group(1))

    return None


def human_size(num_bytes: int | None) -> str:
    if not num_bytes or num_bytes < 0:
        return "0 B"
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    raise AssertionError("unreachable")


_UNSAFE_FILENAME = re.compile(r"[^\w.\-]+", re.UNICODE)


def safe_filename(name: str, max_length: int = 120) -> str:
    cleaned = _UNSAFE_FILENAME.sub("_", name).strip("._")
    return (cleaned or "file")[:max_length]


def chunk(items: list[T], size: int) -> list[list[T]]:
    if size < 1:
        raise ValueError("size must be >= 1")
    return [items[i : i + size] for i in range(0, len(items), size)]


async def with_floodwait(
    make_call: Callable[[], Awaitable[T]],
    *,
    max_attempts: int = 5,
    on_wait: Callable[[int], None] | None = None,
) -> T:
    """Run a Telegram call, sleeping through FloodWait errors. Gives up after max_attempts waits."""
    attempts = 0
    while True:
        try:
            return await make_call()
        except FloodWait as exc:
            attempts += 1
            if attempts >= max_attempts:
                raise
            wait = int(exc.value) + 1
            log.warning("FloodWait: sleeping %ss (attempt %d/%d)", wait, attempts, max_attempts)
            if on_wait:
                on_wait(wait)
            await _sleep(wait)
