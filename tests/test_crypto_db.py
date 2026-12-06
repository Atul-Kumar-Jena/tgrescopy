import asyncio

import pytest
from cryptography.fernet import Fernet

from tgvault.crypto import DecryptionError, SecretBox
from tgvault.db import Database


def test_secretbox_roundtrip_and_wrong_key():
    key = Fernet.generate_key().decode()
    box = SecretBox(key)
    token = box.encrypt("session-string")
    assert "session-string" not in token
    assert box.decrypt(token) == "session-string"

    other = SecretBox(Fernet.generate_key().decode())
    with pytest.raises(DecryptionError):
        other.decrypt(token)


def test_database_account_and_chats(tmp_path):
    async def scenario():
        db = Database(tmp_path / "t.sqlite3")
        await db.connect()
        try:
            assert await db.get_account() is None
            await db.save_account("enc1", None, 42)
            await db.save_account("enc2", None, 42)  # upsert, not duplicate
            account = await db.get_account()
            assert account.session_enc == "enc2" and account.user_id == 42

            first = await db.upsert_chat(-100111, "News", "news", "channel")
            again = await db.upsert_chat(-100111, "News renamed", "news", "channel")
            assert first.id == again.id
            assert (await db.get_chat(first.id)).title == "News renamed"
            assert len(await db.list_chats()) == 1

            await db.delete_chat(first.id)
            assert await db.get_chat(first.id) is None
            await db.delete_account()
            assert await db.get_account() is None
        finally:
            await db.close()

    asyncio.run(scenario())


def test_jobs_interrupted_on_restart(tmp_path):
    async def scenario():
        db = Database(tmp_path / "t.sqlite3")
        await db.connect()
        chat = await db.upsert_chat(-100222, "Stuff", None, "channel")
        job_id = await db.create_job(chat.id, "n", 10, "all")
        await db.update_job(job_id, status="running")
        await db.close()

        # Reconnecting simulates a restart: the running job must not look alive any more.
        db = Database(tmp_path / "t.sqlite3")
        await db.connect()
        job = await db.get_job(job_id)
        await db.close()
        assert job.status == "failed"
        assert job.error == "interrupted by restart"

    asyncio.run(scenario())


def test_update_job_rejects_unknown_fields(tmp_path):
    async def scenario():
        db = Database(tmp_path / "t.sqlite3")
        await db.connect()
        try:
            with pytest.raises(ValueError):
                await db.update_job(1, chat_row_id=5)
        finally:
            await db.close()

    asyncio.run(scenario())
