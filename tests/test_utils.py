import asyncio

import pytest
from pyrogram.errors import FloodWait

from tgvault import utils
from tgvault.utils import ChatRef, chunk, human_size, parse_chat_ref, safe_filename, with_floodwait


@pytest.mark.parametrize(
    "text, expected",
    [
        ("https://t.me/c/1234567890/42", ChatRef("id", -1001234567890)),
        ("t.me/c/1234567890", ChatRef("id", -1001234567890)),
        ("-1001234567890", ChatRef("id", -1001234567890)),
        ("1234567890", ChatRef("id", -1001234567890)),
        ("https://t.me/+AbC_dEf-123", ChatRef("invite", "AbC_dEf-123")),
        ("https://t.me/joinchat/AbCdEf", ChatRef("invite", "AbCdEf")),
        ("https://t.me/my_channel", ChatRef("username", "my_channel")),
        ("https://t.me/my_channel/99", ChatRef("username", "my_channel")),
        ("@my_channel", ChatRef("username", "my_channel")),
        ("  https://telegram.me/my_channel  ", ChatRef("username", "my_channel")),
    ],
)
def test_parse_chat_ref_accepts_common_forms(text, expected):
    assert parse_chat_ref(text) == expected


@pytest.mark.parametrize("text", ["", "   ", "hello world", "https://example.com/x", "t.me/ab", "!!!"])
def test_parse_chat_ref_rejects_junk(text):
    assert parse_chat_ref(text) is None


def test_invite_ref_maps_to_plus_url():
    assert ChatRef("invite", "abc").as_pyrogram_target() == "https://t.me/+abc"


@pytest.mark.parametrize(
    "value, expected",
    [(None, "0 B"), (0, "0 B"), (512, "512 B"), (1024, "1.0 KB"), (1536, "1.5 KB"),
     (5 * 1024**2, "5.0 MB"), (3 * 1024**3, "3.0 GB"), (2 * 1024**4, "2.0 TB")],
)
def test_human_size(value, expected):
    assert human_size(value) == expected


def test_safe_filename_strips_path_tricks():
    assert safe_filename("../../etc/passwd") == "etc_passwd"
    assert safe_filename("my video (final).mp4") == "my_video_final_.mp4"
    assert safe_filename("???") == "file"
    assert len(safe_filename("a" * 500)) == 120


def test_chunk():
    assert chunk([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]
    with pytest.raises(ValueError):
        chunk([1], 0)


def test_with_floodwait_retries_then_succeeds(monkeypatch):
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(utils, "_sleep", fake_sleep)
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise FloodWait(value=4)
        return "ok"

    assert asyncio.run(with_floodwait(flaky)) == "ok"
    assert calls["n"] == 3
    assert slept == [5, 5]


def test_with_floodwait_gives_up(monkeypatch):
    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(utils, "_sleep", fake_sleep)

    async def always_flood():
        raise FloodWait(value=1)

    with pytest.raises(FloodWait):
        asyncio.run(with_floodwait(always_flood, max_attempts=2))


def test_with_floodwait_passes_other_errors_through():
    async def boom():
        raise ValueError("nope")

    with pytest.raises(ValueError):
        asyncio.run(with_floodwait(boom))
