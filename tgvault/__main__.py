"""Entry point: `python -m tgvault`."""

from __future__ import annotations

import asyncio
import logging
import sys

from dotenv import load_dotenv
from pyrogram import Client, idle

from tgvault.bot import App, Handlers, make_job_notifier
from tgvault.channels import ChannelService
from tgvault.config import ConfigError, Settings
from tgvault.crypto import SecretBox
from tgvault.db import Database
from tgvault.jobs import JobRunner
from tgvault.userbot import UserbotManager

log = logging.getLogger("tgvault")


async def run(settings: Settings) -> None:
    db = Database(settings.db_path)
    await db.connect()

    userbot = UserbotManager(settings, db, SecretBox(settings.session_key))
    channels = ChannelService(settings, userbot)
    bot = Client(
        "tgvault-control",
        api_id=settings.api_id,
        api_hash=settings.api_hash,
        bot_token=settings.bot_token,
        in_memory=True,
    )
    jobs = JobRunner(settings, db, channels, userbot.client, make_job_notifier(bot))
    app = App(settings=settings, db=db, userbot=userbot, channels=channels, jobs=jobs)
    Handlers(app).register(bot)

    try:
        await userbot.restore()
        await bot.start()
        jobs.start()
        log.info("Control bot is running for %d owner(s).", len(settings.owner_ids))
        await idle()
    finally:
        log.info("Shutting down…")
        await jobs.stop()
        await bot.stop()
        await userbot.stop()
        await db.close()


def main() -> int:
    load_dotenv()
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    # Pyrogram is chatty at INFO; keep warnings and errors only.
    logging.getLogger("pyrogram").setLevel(logging.WARNING)

    try:
        asyncio.run(run(settings))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
