from datetime import datetime
from types import SimpleNamespace

import pytest
from pyrogram import enums

from tgvault import ui
from tgvault.db import ChatRow, JobRow
from tgvault.media import FILTER_LABELS, FILTERS, media_kind, media_size, preview_line, selection_summary
from tgvault.ui import decode, encode

CHAT = ChatRow(id=7, chat_id=-100555, title="My <Channel>", username="mine", chat_type="channel")


def msg(id_, text=None, document=None, photo=None, video=None, date=None):
    return SimpleNamespace(
        id=id_,
        text=text,
        caption=None,
        date=date or datetime(2026, 1, 3, 10, 30),
        document=document,
        photo=photo,
        video=video,
        audio=None,
        voice=None,
        animation=None,
        video_note=None,
        sticker=None,
    )


# ----- callback data -----------------------------------------------------

def test_encode_decode_roundtrip():
    data = encode("ok", 7, "vi", "n", 20)
    assert data == "ok:7:vi:n:20"
    cb = decode(data)
    assert cb.name == "ok" and cb.args == ("7", "vi", "n", "20")


def test_encode_rejects_oversized_callback():
    with pytest.raises(ValueError):
        encode("x", "a" * 80)


def test_every_keyboard_button_fits_telegram_limit():
    rows = [
        ui.main_menu(True),
        ui.main_menu(False),
        ui.channels_kb([CHAT]),
        ui.channel_panel_kb(7),
        ui.browse_kb(7, "all", 20, 20, True),
        ui.browse_kb(7, "vi", 0, 10, False),
        ui.size_picker_kb(7, "ph"),
        ui.confirm_kb(7, "all", "o", 500),
        ui.job_kb(123456, True),
        ui.jobs_list_kb([]),
        ui.logout_confirm_kb(),
    ]
    for markup in rows:
        for row in markup.inline_keyboard:
            for button in row:
                assert len(button.callback_data.encode()) <= 64, button.callback_data


def test_browse_navigation_offsets():
    markup = ui.browse_kb(7, "all", 20, 10, True)
    nav = [b.callback_data for b in markup.inline_keyboard[2]]
    assert nav == ["l:7:all:10:10", "l:7:all:30:10"]

    first_page = ui.browse_kb(7, "all", 0, 10, True)
    assert all("l:7:all:-" not in b.callback_data for row in first_page.inline_keyboard for b in row)
    assert not any("Newer" in b.text for row in first_page.inline_keyboard for b in row)


def test_size_picker_offers_newest_and_oldest():
    markup = ui.size_picker_kb(7, "all")
    texts = [b.text for row in markup.inline_keyboard for b in row]
    assert "Newest 10" in texts and "Oldest 50" in texts and "✏ Custom number…" in texts


# ----- media helpers -----------------------------------------------------

def test_media_kind_and_size():
    doc = SimpleNamespace(file_size=2048, file_name="a.pdf")
    m = msg(1, document=doc)
    assert media_kind(m) == "document"
    assert media_size(m) == 2048
    assert media_kind(msg(2, text="hi")) == "text"
    assert media_size(msg(3, text="hi")) == 0


def test_preview_line_truncates_and_labels():
    long_text = "word " * 40
    line = preview_line(msg(812, text=long_text))
    assert line.startswith("#812 · 03 Jan 26 · text")
    assert line.endswith("…")
    assert len(line) < 140


def test_selection_summary_counts():
    doc = SimpleNamespace(file_size=100)
    photo = SimpleNamespace(file_size=50)
    messages = [msg(1, document=doc), msg(2, photo=photo), msg(3, text="plain")]
    assert selection_summary(messages) == {"messages": 3, "media": 2, "text_only": 1, "bytes": 150}


def test_filter_tables_are_consistent():
    assert set(FILTERS) == set(FILTER_LABELS)
    assert FILTERS["vi"] == enums.MessagesFilter.VIDEO


# ----- formatting --------------------------------------------------------

def test_channel_panel_escapes_html_and_shows_stats():
    from tgvault.channels import ChannelStats

    stats = ChannelStats(total_messages=1200, by_kind={"photos": 30, "videos": 4}, newest=datetime(2026, 2, 1, 9, 0))
    text = ui.format_channel_panel(CHAT, stats, members=900, is_admin=True)
    assert "My &lt;Channel&gt;" in text
    assert "Total messages:</b> 1,200" in text
    assert "Photos: 30" in text and "Members: 900" in text
    assert "owner/admin" in text


def test_format_job_progress_and_error():
    from tgvault.jobs import JobState

    state = JobState(
        job_id=9, chat_row_id=7, chat_id=-100555, chat_title="Chan", direction="o",
        requested=10, filter_code="all", status="failed", total=10, done=4, failed=2,
        bytes_done=1024, bytes_expected=4096, error="disk <full>",
    )
    text = ui.format_job(state)
    assert "Job #9" in text and "4/10" in text and "disk &lt;full&gt;" in text
    assert "Failed items: 2" in text


def test_format_jobs_list_empty_and_filled():
    assert ui.format_jobs_list([]) == "No jobs yet."
    job = JobRow(1, 7, "n", 10, "all", "done", 10, 10, 0, 0, None)
    assert "#1 · done · 10/10" in ui.format_jobs_list([job])


def test_progress_bar_bounds():
    assert ui.progress_bar(0, 0) == "░" * 12
    assert ui.progress_bar(50, 10) == "█" * 12
    assert ui.progress_bar(5, 10).count("█") == 6
