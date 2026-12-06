"""Inline keyboards, callback encoding and message formatting. Pure functions, easy to test."""

from __future__ import annotations

import html
from dataclasses import dataclass

from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from tgvault.channels import ChannelStats
from tgvault.db import ChatRow, JobRow
from tgvault.jobs import JobState
from tgvault.media import FILTER_LABELS, preview_line
from tgvault.utils import human_size

CALLBACK_MAX_BYTES = 64
PAGE_SIZES = (10, 20)
DOWNLOAD_COUNTS = (10, 20, 50)
DOWNLOAD_DIRECTIONS = {"n": "Newest", "o": "Oldest"}


# ----- callback data -----------------------------------------------------

@dataclass(frozen=True)
class Callback:
    name: str
    args: tuple[str, ...]


def encode(name: str, *args: object) -> str:
    data = ":".join([name, *(str(a) for a in args)])
    if len(data.encode()) > CALLBACK_MAX_BYTES:
        raise ValueError(f"Callback data too long: {data!r}")
    return data


def decode(data: str) -> Callback:
    parts = data.split(":")
    return Callback(parts[0], tuple(parts[1:]))


# ----- keyboards ---------------------------------------------------------

def _btn(text: str, name: str, *args: object) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=encode(name, *args))


def main_menu(logged_in: bool) -> InlineKeyboardMarkup:
    rows = [
        [_btn("📡 My channels", "cs"), _btn("📥 Jobs", "js")],
        [_btn("🔐 Userbot status", "st")],
    ]
    if logged_in:
        rows.append([_btn("🚪 Log out userbot", "lo")])
    else:
        rows.append([_btn("🔑 Log in userbot", "li")])
    return InlineKeyboardMarkup(rows)


def channels_kb(chats: list[ChatRow]) -> InlineKeyboardMarkup:
    rows = [[_btn(_clip(c.title, 40), "c", c.id)] for c in chats]
    rows.append([_btn("⬅ Menu", "m")])
    return InlineKeyboardMarkup(rows)


def channel_panel_kb(row_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [_btn("🗂 Browse messages", "l", row_id, "all", 0, PAGE_SIZES[0])],
            [_btn("⬇ Download…", "s", row_id, "all")],
            [_btn("🔄 Refresh stats", "c", row_id), _btn("🗑 Stop tracking", "rm", row_id)],
            [_btn("⬅ Channels", "cs")],
        ]
    )


def browse_kb(
    row_id: int, filter_code: str, offset: int, page_size: int, has_next: bool
) -> InlineKeyboardMarkup:
    filter_row = [
        _btn(("● " if code == filter_code else "") + label, "l", row_id, code, 0, page_size)
        for code, label in FILTER_LABELS.items()
    ]
    rows = [filter_row[:4], filter_row[4:]]

    nav: list[InlineKeyboardButton] = []
    if offset > 0:
        nav.append(_btn("◀ Newer", "l", row_id, filter_code, max(0, offset - page_size), page_size))
    if has_next:
        nav.append(_btn("Older ▶", "l", row_id, filter_code, offset + page_size, page_size))
    if nav:
        rows.append(nav)

    rows.append(
        [_btn(("● " if s == page_size else "") + f"Show {s}", "l", row_id, filter_code, offset, s)
         for s in PAGE_SIZES]
    )
    rows.append([_btn("⬇ Download…", "s", row_id, filter_code)])
    rows.append([_btn("⬅ Channel", "c", row_id)])
    return InlineKeyboardMarkup(rows)


def size_picker_kb(row_id: int, filter_code: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for direction, label in DOWNLOAD_DIRECTIONS.items():
        rows.append([_btn(f"{label} {n}", "p", row_id, filter_code, direction, n) for n in DOWNLOAD_COUNTS])
    rows.append([_btn("✏ Custom number…", "cu", row_id, filter_code, "n")])
    rows.append([_btn("✏ Custom (oldest)…", "cu", row_id, filter_code, "o")])
    rows.append([_btn("⬅ Back", "l", row_id, filter_code, 0, PAGE_SIZES[0])])
    return InlineKeyboardMarkup(rows)


def confirm_kb(row_id: int, filter_code: str, direction: str, count: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [_btn("✅ Confirm download", "ok", row_id, filter_code, direction, count)],
            [_btn("✖ Cancel", "c", row_id)],
        ]
    )


def job_kb(job_id: int, active: bool) -> InlineKeyboardMarkup:
    rows = []
    if active:
        rows.append([_btn("⏹ Cancel job", "x", job_id)])
    rows.append([_btn("🔄 Refresh", "j", job_id), _btn("📥 All jobs", "js")])
    rows.append([_btn("⬅ Menu", "m")])
    return InlineKeyboardMarkup(rows)


def jobs_list_kb(jobs: list[JobRow]) -> InlineKeyboardMarkup:
    rows = [[_btn(f"#{j.id} {j.status}", "j", j.id)] for j in jobs]
    rows.append([_btn("⬅ Menu", "m")])
    return InlineKeyboardMarkup(rows)


def logout_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[_btn("⚠ Yes, log out", "lok")], [_btn("✖ Cancel", "m")]]
    )


def back_to_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_btn("⬅ Menu", "m")]])


# ----- text --------------------------------------------------------------

def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def esc(value: object) -> str:
    return html.escape(str(value), quote=False)


def format_home(logged_in: bool, account_name: str | None) -> str:
    if logged_in:
        return f"🟢 Userbot logged in as <b>{esc(account_name or 'unknown')}</b>.\nChoose an action or paste a channel link."
    return "🔴 Userbot is not logged in yet. Tap <b>Log in userbot</b> first, then paste a channel link."


def format_channel_panel(chat: ChatRow, stats: ChannelStats | None, members: int | None,
                         is_admin: bool | None = None) -> str:
    lines = [f"<b>{esc(chat.title)}</b>"]
    handle = f"@{chat.username}" if chat.username else "private"
    lines.append(f"Type: {esc(chat.chat_type)} · {esc(handle)}")
    if members is not None:
        lines.append(f"Members: {members:,}")
    if is_admin is not None:
        lines.append("Access: owner/admin ✅" if is_admin else "Access: follower only ⚠")
    if stats is None:
        lines.append("\nStats unavailable right now. Tap Refresh.")
        return "\n".join(lines)

    lines.append("")
    lines.append(f"<b>Total messages:</b> {stats.total_messages:,}")
    for label, value in stats.by_kind.items():
        lines.append(f"• {label.capitalize()}: {value:,}")
    if stats.newest:
        lines.append(f"\nLatest post: {stats.newest:%d %b %Y, %H:%M}")
    return "\n".join(lines)


def format_page(chat: ChatRow, filter_code: str, offset: int, total: int, messages: list) -> str:
    label = FILTER_LABELS[filter_code]
    head = f"<b>{esc(chat.title)}</b> · {label}\nShowing {offset + 1 if total else 0}–{offset + len(messages)} of {total:,}"
    if not messages:
        return head + "\n\nNothing here."
    body = "\n".join(esc(preview_line(m)) for m in messages)
    return f"{head}\n\n<code>{body}</code>" if body else head


def format_preview(chat: ChatRow, filter_code: str, direction: str, count: int,
                   summary: dict[str, int], filter_label: str | None = None) -> str:
    lines = [
        "<b>Download preview</b>",
        f"Channel: {esc(chat.title)}",
        f"Selection: {DOWNLOAD_DIRECTIONS.get(direction, direction)} {count}",
        f"Filter: {filter_label or FILTER_LABELS[filter_code]}",
        "",
        f"Messages: {summary['messages']} ({summary['media']} with media, {summary['text_only']} text)",
        f"Estimated size: {human_size(summary['bytes'])}",
        "",
        "Each message's text is saved to <code>messages.jsonl</code> next to the media.",
        "Confirm to start the download.",
    ]
    return "\n".join(lines)


def progress_bar(done: int, total: int, width: int = 12) -> str:
    if total <= 0:
        return "░" * width
    filled = min(width, int(width * done / total))
    return "█" * filled + "░" * (width - filled)


def format_job(state: JobState) -> str:
    icon = {"queued": "⏳", "running": "⚙", "done": "✅", "failed": "❌", "cancelled": "⏹"}.get(state.status, "•")
    lines = [
        f"{icon} <b>Job #{state.job_id}</b> · {esc(state.status)}",
        f"Channel: {esc(state.chat_title)}",
        f"Selection: {DOWNLOAD_DIRECTIONS.get(state.direction, state.direction)} {state.requested} · {FILTER_LABELS[state.filter_code]}",
    ]
    if state.total:
        lines.append(f"<code>{progress_bar(state.done, state.total)}</code> {state.done}/{state.total}")
        lines.append(f"Downloaded: {human_size(state.bytes_done)} of ~{human_size(state.bytes_expected)}")
    if state.failed:
        lines.append(f"Failed items: {state.failed}")
    if state.skipped:
        lines.append(f"Skipped (too large): {state.skipped}")
    if state.error:
        lines.append(f"\n⚠ {esc(state.error)}")
    if state.output_dir and state.is_terminal:
        lines.append(f"\nSaved to: <code>{esc(state.output_dir)}</code>")
    return "\n".join(lines)


def format_job_row(job: JobRow) -> str:
    return f"#{job.id} · {job.status} · {job.done}/{job.total or job.requested}"


def format_jobs_list(jobs: list[JobRow]) -> str:
    if not jobs:
        return "No jobs yet."
    return "<b>Recent jobs</b>\n" + "\n".join(esc(format_job_row(j)) for j in jobs)


