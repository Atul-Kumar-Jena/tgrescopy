"""Background download jobs. One job runs at a time so the userbot never floods Telegram."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from pyrogram.errors import RPCError

from tgvault.channels import ChannelService
from tgvault.config import Settings
from tgvault.db import Database
from tgvault.media import media_kind, media_object, media_size, message_text
from tgvault.utils import human_size, safe_filename, with_floodwait

log = logging.getLogger(__name__)

PROGRESS_INTERVAL_S = 3.0
PER_ITEM_PAUSE_S = 0.5  # gap between items so the userbot stays under rate limits
SAFETY_MARGIN_BYTES = 200 * 1024 * 1024  # keep 200 MB free on the disk
EXTENSIONS = {
    "photo": ".jpg",
    "video": ".mp4",
    "animation": ".mp4",
    "video_note": ".mp4",
    "audio": ".mp3",
    "voice": ".ogg",
    "sticker": ".webp",
}
TERMINAL_STATUSES = ("done", "failed", "cancelled")


@dataclass
class JobState:
    job_id: int
    chat_row_id: int
    chat_id: int
    chat_title: str
    direction: str
    requested: int
    filter_code: str
    status: str = "queued"
    total: int = 0
    done: int = 0
    failed: int = 0
    skipped: int = 0
    bytes_done: int = 0
    bytes_expected: int = 0
    error: str | None = None
    output_dir: Path | None = None
    owner_chat_id: int | None = None
    notice_message_id: int | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


Notifier = Callable[[JobState], Awaitable[None]]


class JobRunner:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        channels: ChannelService,
        userbot_client: Callable[[], object],
        notifier: Notifier,
    ) -> None:
        self._settings = settings
        self._db = db
        self._channels = channels
        self._client = userbot_client
        self._notify = notifier
        self._queue: asyncio.Queue[int] = asyncio.Queue()
        self._states: dict[int, JobState] = {}
        self._cancel_requested: set[int] = set()
        self._worker: asyncio.Task[None] | None = None
        self._last_notify = 0.0

    # ----- public API ----------------------------------------------------

    def start(self) -> None:
        if self._worker is None:
            self._worker = asyncio.create_task(self._run_forever(), name="job-runner")

    async def stop(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass
            self._worker = None

    async def submit(
        self,
        *,
        chat_row_id: int,
        chat_id: int,
        chat_title: str,
        direction: str,
        requested: int,
        filter_code: str,
        owner_chat_id: int,
    ) -> JobState:
        job_id = await self._db.create_job(chat_row_id, direction, requested, filter_code)
        state = JobState(
            job_id=job_id,
            chat_row_id=chat_row_id,
            chat_id=chat_id,
            chat_title=chat_title,
            direction=direction,
            requested=requested,
            filter_code=filter_code,
            owner_chat_id=owner_chat_id,
        )
        self._states[job_id] = state
        await self._queue.put(job_id)
        await self._notify(state)  # shows "queued" right away
        return state

    def get_state(self, job_id: int) -> JobState | None:
        return self._states.get(job_id)

    def cancel(self, job_id: int) -> bool:
        state = self._states.get(job_id)
        if state is None or state.is_terminal:
            return False
        self._cancel_requested.add(job_id)
        return True

    def queue_size(self) -> int:
        return self._queue.qsize()

    # ----- worker --------------------------------------------------------

    async def _run_forever(self) -> None:
        while True:
            job_id = await self._queue.get()
            try:
                await self._run(job_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a broken job must not kill the worker
                log.exception("Job %s crashed", job_id)
                state = self._states.get(job_id)
                if state is not None:
                    await self._finish(state, "failed", error=str(exc) or exc.__class__.__name__)
            finally:
                self._queue.task_done()

    async def _run(self, job_id: int) -> None:
        state = self._states[job_id]
        if job_id in self._cancel_requested:
            await self._finish(state, "cancelled")
            return

        state.status = "running"
        await self._db.update_job(job_id, status="running")

        messages = await self._channels.selection(
            state.chat_id, state.direction, state.requested, state.filter_code
        )
        state.total = len(messages)
        state.bytes_expected = sum(media_size(m) for m in messages)
        await self._db.update_job(job_id, total=state.total)

        if not self._has_disk_space(state.bytes_expected):
            await self._finish(
                state,
                "failed",
                error=f"Not enough free disk space for about {human_size(state.bytes_expected)}.",
            )
            return

        out_dir = self._settings.download_dir / str(state.chat_id) / f"job-{job_id}"
        out_dir.mkdir(parents=True, exist_ok=True)
        state.output_dir = out_dir
        await self._maybe_notify(state, force=True)

        client = self._client()
        meta_path = out_dir / "messages.jsonl"
        with meta_path.open("w", encoding="utf-8") as meta:
            for message in messages:
                if job_id in self._cancel_requested:
                    break
                record = await self._handle_message(client, state, out_dir, message)
                meta.write(json.dumps(record, ensure_ascii=False) + "\n")
                state.done += 1
                await self._db.update_job(
                    job_id, done=state.done, failed=state.failed, bytes_done=state.bytes_done
                )
                await self._maybe_notify(state)
                await asyncio.sleep(PER_ITEM_PAUSE_S)

        if job_id in self._cancel_requested:
            await self._finish(state, "cancelled")
        elif state.failed and state.failed == state.total - state.skipped:
            await self._finish(state, "failed", error="Every item failed. See the output folder logs.")
        else:
            await self._finish(state, "done")

    async def _handle_message(self, client: object, state: JobState, out_dir: Path, message: object) -> dict:
        kind = media_kind(message)
        record: dict[str, object] = {
            "id": message.id,  # type: ignore[attr-defined]
            "date": message.date.isoformat() if message.date else None,  # type: ignore[attr-defined]
            "kind": kind,
            "text": message_text(message),
            "file": None,
        }
        obj = media_object(message)
        if obj is None:
            return record

        size = media_size(message)
        if size > self._settings.max_file_size_bytes:
            state.skipped += 1
            record["skipped"] = f"larger than {self._settings.max_file_size_mb} MB"
            return record

        original = getattr(obj, "file_name", None)
        if original:
            name = f"{message.id}_{safe_filename(original)}"  # type: ignore[attr-defined]
        else:
            name = f"{message.id}{EXTENSIONS.get(kind, '')}"  # type: ignore[attr-defined]
        target = out_dir / name

        try:
            path = await with_floodwait(
                lambda: client.download_media(message, file_name=str(target))  # type: ignore[attr-defined]
            )
        except RPCError as exc:
            state.failed += 1
            record["error"] = str(exc.MESSAGE or exc)
            log.warning("Download failed for message %s: %s", message.id, exc)  # type: ignore[attr-defined]
            return record

        if path:
            state.bytes_done += size
            record["file"] = Path(str(path)).name
        else:
            state.failed += 1
            record["error"] = "Telegram returned no file"
        return record

    async def _finish(self, state: JobState, status: str, error: str | None = None) -> None:
        state.status = status
        state.error = error
        await self._db.update_job(
            state.job_id,
            status=status,
            done=state.done,
            failed=state.failed,
            bytes_done=state.bytes_done,
            error=error,
            finished_at=time.time(),
        )
        self._cancel_requested.discard(state.job_id)
        await self._notify(state)
        # Keep finished states for lookups, but cap memory for long-running bots.
        if len(self._states) > 200:
            for old_id in sorted(self._states):
                if self._states[old_id].is_terminal:
                    del self._states[old_id]
                    break

    async def _maybe_notify(self, state: JobState, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._last_notify >= PROGRESS_INTERVAL_S:
            self._last_notify = now
            await self._notify(state)

    def _has_disk_space(self, needed: int) -> bool:
        target = self._settings.download_dir
        target.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(target).free
        return free > needed + SAFETY_MARGIN_BYTES
