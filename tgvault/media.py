"""Helpers for describing Pyrogram messages (kind, size, preview). Duck-typed so tests can pass stand-ins."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pyrogram import enums

from tgvault.utils import human_size

# Callback-safe short codes -> Telegram server-side filter.
FILTERS: dict[str, enums.MessagesFilter] = {
    "all": enums.MessagesFilter.EMPTY,
    "ph": enums.MessagesFilter.PHOTO,
    "vi": enums.MessagesFilter.VIDEO,
    "do": enums.MessagesFilter.DOCUMENT,
    "au": enums.MessagesFilter.AUDIO,
    "vo": enums.MessagesFilter.VOICE_NOTE,
    "gi": enums.MessagesFilter.ANIMATION,
}

FILTER_LABELS: dict[str, str] = {
    "all": "All",
    "ph": "Photos",
    "vi": "Videos",
    "do": "Documents",
    "au": "Audio",
    "vo": "Voice",
    "gi": "GIFs",
}

# Attributes on a Pyrogram Message that carry a media object, in priority order.
_MEDIA_ATTRS = (
    "photo",
    "video",
    "document",
    "audio",
    "voice",
    "animation",
    "video_note",
    "sticker",
)


def media_object(message: Any) -> Any | None:
    for attr in _MEDIA_ATTRS:
        obj = getattr(message, attr, None)
        if obj is not None:
            return obj
    return None


def media_kind(message: Any) -> str:
    """Short human label: photo, video, document, audio, voice, gif, sticker, video note, text."""
    labels = {
        "photo": "photo",
        "video": "video",
        "document": "document",
        "audio": "audio",
        "voice": "voice",
        "animation": "gif",
        "video_note": "video note",
        "sticker": "sticker",
    }
    for attr in _MEDIA_ATTRS:
        if getattr(message, attr, None) is not None:
            return labels[attr]
    return "text"


def media_size(message: Any) -> int:
    obj = media_object(message)
    size = getattr(obj, "file_size", None) if obj is not None else None
    return int(size) if size else 0


def message_text(message: Any) -> str:
    return (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()


def message_date(message: Any) -> datetime | None:
    value = getattr(message, "date", None)
    return value if isinstance(value, datetime) else None


def preview_line(message: Any, snippet_len: int = 48) -> str:
    """One compact line used in browse pages, e.g. '#812 · 03 Jan · video · 14.2 MB · intro…'."""
    date = message_date(message)
    date_text = date.strftime("%d %b %y") if date else "?"
    kind = media_kind(message)
    size_text = human_size(media_size(message)) if media_size(message) else "-"
    snippet = message_text(message).replace("\n", " ")
    if len(snippet) > snippet_len:
        snippet = snippet[: snippet_len - 1] + "…"
    tail = f" · {snippet}" if snippet else ""
    return f"#{message.id} · {date_text} · {kind} · {size_text}{tail}"


def selection_summary(messages: list[Any]) -> dict[str, int]:
    """Totals used on the confirm screen."""
    media_count = sum(1 for m in messages if media_object(m) is not None)
    return {
        "messages": len(messages),
        "media": media_count,
        "text_only": len(messages) - media_count,
        "bytes": sum(media_size(m) for m in messages),
    }
