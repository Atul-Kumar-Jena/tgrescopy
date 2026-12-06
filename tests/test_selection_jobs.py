"""Selection math and the download job, exercised against an in-memory fake of the Pyrogram client."""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from tgvault.channels import ChannelService
from tgvault.config import Settings
from tgvault.db import Database
from tgvault.jobs import JobRunner

MB = 1024 * 1024


class FakeClient:
    """Holds messages newest-first, like Telegram's search endpoint."""

    def __init__(self, messages):
        self.messages = messages
        self.downloads = []

    def search_messages(self, chat_id, filter, offset, limit):
        window = self.messages[offset : offset + limit]

        async def gen():
            for m in window:
                yield m

        return gen()

    async def search_messages_count(self, chat_id, filter):
        return len(self.messages)

    async def download_media(self, message, file_name):
        with open(file_name, "wb") as fh:
            fh.write(b"x" * 10)
        self.downloads.append(file_name)
        return file_name


class FakeUserbot:
    def __init__(self, client):
        self._client = client

    def client(self):
        return self._client


def make_settings(tmp_path, **overrides):
    base = dict(
        bot_token="t",
        api_id=1,
        api_hash="h",
        owner_ids=frozenset({1}),
        session_key=Fernet.generate_key().decode(),
        data_dir=tmp_path / "data",
        download_dir=tmp_path / "dl",
        max_selection=50,
        max_file_size_mb=1,
    )
    base.update(overrides)
    return Settings(**base)


def msg(id_, document=None, text=None):
    return SimpleNamespace(
        id=id_, text=text, caption=None, date=datetime(2026, 1, id_ % 28 + 1),
        document=document, photo=None, video=None, audio=None, voice=None,
        animation=None, video_note=None, sticker=None,
    )


def test_selection_newest_and_oldest_are_both_oldest_first(tmp_path):
    client = FakeClient([msg(i) for i in range(5, 0, -1)])  # ids 5..1, newest first
    settings = make_settings(tmp_path)
    channels = ChannelService(settings, FakeUserbot(client))

    async def scenario():
        newest = await channels.selection(-100, "n", 3, "all")
        oldest = await channels.selection(-100, "o", 2, "all")
        return [m.id for m in newest], [m.id for m in oldest]

    newest_ids, oldest_ids = asyncio.run(scenario())
    assert newest_ids == [3, 4, 5]
    assert oldest_ids == [1, 2]


def test_selection_is_capped_by_max_selection(tmp_path):
    client = FakeClient([msg(i) for i in range(100, 0, -1)])
    channels = ChannelService(make_settings(tmp_path, max_selection=10), FakeUserbot(client))
    result = asyncio.run(channels.selection(-100, "n", 500, "all"))
    assert len(result) == 10


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr("tgvault.jobs.PER_ITEM_PAUSE_S", 0)


def test_job_downloads_media_writes_metadata_and_skips_huge_files(tmp_path):
    small = SimpleNamespace(file_size=10, file_name="a.pdf")
    huge = SimpleNamespace(file_size=5 * MB, file_name="big.iso")
    client = FakeClient([
        msg(3, document=huge),
        msg(2, text="just text"),
        msg(1, document=small),
    ])
    settings = make_settings(tmp_path)
    db = Database(tmp_path / "db.sqlite3")
    channels = ChannelService(settings, FakeUserbot(client))
    notices: list[str] = []  # snapshots: JobState is mutated in place

    async def notifier(state):
        notices.append(state.status)

    async def scenario():
        await db.connect()
        chat = await db.upsert_chat(-100777, "Mine", None, "channel")
        runner = JobRunner(settings, db, channels, lambda: client, notifier)
        runner.start()
        state = await runner.submit(
            chat_row_id=chat.id, chat_id=-100777, chat_title="Mine",
            direction="n", requested=10, filter_code="all", owner_chat_id=1,
        )
        for _ in range(400):
            if state.is_terminal:
                break
            await asyncio.sleep(0.01)
        await runner.stop()
        await db.close()
        return state

    state = asyncio.run(scenario())

    assert state.status == "done", state.error
    assert state.total == 3 and state.done == 3
    assert state.failed == 0
    assert len(client.downloads) == 1  # only the small file is fetched
    out = state.output_dir
    assert (out / "1_a.pdf").exists()

    rows = [json.loads(line) for line in (out / "messages.jsonl").read_text().splitlines()]
    assert len(rows) == 3
    by_id = {r["id"]: r for r in rows}
    assert by_id[2]["text"] == "just text" and by_id[2]["file"] is None
    assert by_id[1]["file"] == "1_a.pdf"
    assert "skipped" in by_id[3]

    assert notices[0] == "queued"
    assert notices[-1] == "done"


def test_job_cancel_before_work_marks_cancelled(tmp_path):
    client = FakeClient([msg(2, document=SimpleNamespace(file_size=1, file_name="x")), msg(1, text="t")])
    settings = make_settings(tmp_path)
    db = Database(tmp_path / "db.sqlite3")
    channels = ChannelService(settings, FakeUserbot(client))

    async def notifier(state):
        return None

    async def scenario():
        await db.connect()
        chat = await db.upsert_chat(-100888, "Mine", None, "channel")
        runner = JobRunner(settings, db, channels, lambda: client, notifier)
        runner.start()
        state = await runner.submit(
            chat_row_id=chat.id, chat_id=-100888, chat_title="Mine",
            direction="n", requested=10, filter_code="all", owner_chat_id=1,
        )
        assert runner.cancel(state.job_id) is True
        for _ in range(400):
            if state.is_terminal:
                break
            await asyncio.sleep(0.01)
        await runner.stop()
        await db.close()
        return state

    state = asyncio.run(scenario())
    assert state.status == "cancelled"


def test_job_fails_cleanly_without_disk_space(tmp_path, monkeypatch):
    client = FakeClient([msg(1, document=SimpleNamespace(file_size=MB, file_name="a"))])
    settings = make_settings(tmp_path)
    db = Database(tmp_path / "db.sqlite3")
    channels = ChannelService(settings, FakeUserbot(client))

    async def notifier(state):
        return None

    async def scenario():
        await db.connect()
        chat = await db.upsert_chat(-100999, "Mine", None, "channel")
        runner = JobRunner(settings, db, channels, lambda: client, notifier)
        monkeypatch.setattr(runner, "_has_disk_space", lambda needed: False)
        runner.start()
        state = await runner.submit(
            chat_row_id=chat.id, chat_id=-100999, chat_title="Mine",
            direction="n", requested=5, filter_code="all", owner_chat_id=1,
        )
        for _ in range(400):
            if state.is_terminal:
                break
            await asyncio.sleep(0.01)
        await runner.stop()
        await db.close()
        return state

    state = asyncio.run(scenario())
    assert state.status == "failed"
    assert "disk space" in state.error
    assert client.downloads == []
