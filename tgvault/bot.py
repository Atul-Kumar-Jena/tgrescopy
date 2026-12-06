"""The control bot: owner-only handlers, the login conversation and inline-button routing."""

from __future__ import annotations

import functools
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from pyrogram import Client, enums, filters
from pyrogram.errors import FloodWait, MessageNotModified, RPCError
from pyrogram.handlers import CallbackQueryHandler, MessageHandler
from pyrogram.types import CallbackQuery, Message

from tgvault import ui
from tgvault.channels import ChannelError, ChannelService
from tgvault.config import Settings
from tgvault.db import Database
from tgvault.jobs import JobRunner, JobState
from tgvault.media import FILTERS, selection_summary
from tgvault.userbot import LoginError, UserbotManager
from tgvault.utils import parse_chat_ref

log = logging.getLogger(__name__)
HTML = enums.ParseMode.HTML


@dataclass
class App:
    settings: Settings
    db: Database
    userbot: UserbotManager
    channels: ChannelService
    jobs: JobRunner


def make_job_notifier(bot: Client) -> Callable[[JobState], Awaitable[None]]:
    """Sends one status message per job to the owner, then edits it as the job progresses."""

    async def notify(state: JobState) -> None:
        if state.owner_chat_id is None:
            return
        text = ui.format_job(state)
        markup = ui.job_kb(state.job_id, active=not state.is_terminal)
        try:
            if state.notice_message_id is None:
                sent = await bot.send_message(state.owner_chat_id, text, parse_mode=HTML, reply_markup=markup)
                state.notice_message_id = sent.id
            else:
                await bot.edit_message_text(
                    state.owner_chat_id, state.notice_message_id, text, parse_mode=HTML, reply_markup=markup
                )
        except MessageNotModified:
            pass
        except RPCError:
            log.warning("Could not update job #%s status message", state.job_id, exc_info=True)

    return notify


def guarded(method: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    """Turns exceptions into short chat replies so one bad input never kills the bot."""

    @functools.wraps(method)
    async def wrapper(self: "Handlers", client: Client, update: Message | CallbackQuery) -> None:
        try:
            await method(self, client, update)
        except (LoginError, ChannelError) as exc:
            await self._report(update, str(exc))
        except FloodWait as exc:
            await self._report(update, f"Telegram is rate-limiting. Try again in {exc.value} seconds.")
        except Exception:  # noqa: BLE001 - last line of defence, logged with traceback
            log.exception("Handler failed")
            await self._report(update, "Something went wrong. The details are in the logs.")

    return wrapper


class Handlers:
    def __init__(self, app: App) -> None:
        self.app = app
        self.conversations: dict[int, dict[str, Any]] = {}
        self._routes: dict[str, Callable[[CallbackQuery, tuple[str, ...]], Awaitable[None]]] = {
            "m": self._cb_menu,
            "cs": self._cb_channels,
            "c": self._cb_channel,
            "l": self._cb_browse,
            "s": self._cb_size_picker,
            "cu": self._cb_custom,
            "p": self._cb_preview,
            "ok": self._cb_confirm,
            "j": self._cb_job,
            "x": self._cb_cancel_job,
            "js": self._cb_jobs,
            "st": self._cb_status,
            "li": self._cb_login,
            "lo": self._cb_logout,
            "lok": self._cb_logout_ok,
            "rm": self._cb_remove,
        }

    # ----- registration --------------------------------------------------

    def register(self, bot: Client) -> None:
        owners = filters.user(sorted(self.app.settings.owner_ids))
        commands = ["start", "menu", "login", "logout", "channels", "jobs", "status", "cancel"]
        bot.add_handler(MessageHandler(self.on_command, filters.private & owners & filters.command(commands)))
        bot.add_handler(MessageHandler(self.on_text, filters.private & owners & filters.text & ~filters.command(commands)))
        bot.add_handler(CallbackQueryHandler(self.on_callback, owners))

    # ----- helpers -------------------------------------------------------

    async def _report(self, update: Message | CallbackQuery, text: str) -> None:
        # Callback queries are already acknowledged by on_callback, so errors go into the chat.
        target = update.message if isinstance(update, CallbackQuery) else update
        try:
            await target.reply_text(f"⚠ {ui.esc(text)}", parse_mode=HTML)
        except RPCError:
            log.warning("Could not deliver error message to owner", exc_info=True)

    def _require_login(self) -> None:
        if not self.app.userbot.is_logged_in:
            raise LoginError("The userbot is not logged in. Send /login first.")

    async def _home(self, message: Message) -> None:
        ub = self.app.userbot
        await message.reply_text(
            ui.format_home(ub.is_logged_in, ub.account_name),
            parse_mode=HTML,
            reply_markup=ui.main_menu(ub.is_logged_in),
        )

    async def _edit(self, query: CallbackQuery, text: str, markup: Any) -> None:
        try:
            await query.message.edit_text(text, parse_mode=HTML, reply_markup=markup)
        except MessageNotModified:
            pass

    async def _chat_or_raise(self, row_id: int):
        row = await self.app.db.get_chat(row_id)
        if row is None:
            raise ChannelError("That channel is no longer tracked. Open /channels again.")
        return row

    async def _delete_quietly(self, message: Message) -> None:
        """Remove sensitive input (phone, code, password) from the chat when Telegram allows it."""
        try:
            await message.delete()
        except RPCError:
            log.debug("Could not delete sensitive message", exc_info=True)

    # ----- commands ------------------------------------------------------

    @guarded
    async def on_command(self, client: Client, message: Message) -> None:
        command = (message.command or [""])[0].lower()
        if command in {"start", "menu"}:
            await self._home(message)
        elif command == "login":
            await self._start_login(message.from_user.id, message)
        elif command == "logout":
            if not self.app.userbot.is_logged_in:
                raise LoginError("The userbot is not logged in.")
            await message.reply_text(
                "This revokes the userbot session on Telegram. Continue?",
                reply_markup=ui.logout_confirm_kb(),
            )
        elif command == "channels":
            await self._send_channels(message)
        elif command == "jobs":
            jobs = await self.app.db.list_recent_jobs()
            await message.reply_text(ui.format_jobs_list(jobs), parse_mode=HTML, reply_markup=ui.jobs_list_kb(jobs))
        elif command == "status":
            await self._send_status(message)
        elif command == "cancel":
            self.conversations.pop(message.from_user.id, None)
            await self.app.userbot.cancel_login()
            await message.reply_text("Cancelled.", reply_markup=ui.back_to_menu_kb())

    # ----- free text -----------------------------------------------------

    @guarded
    async def on_text(self, client: Client, message: Message) -> None:
        user_id = message.from_user.id
        if user_id in self.conversations:
            await self._continue_conversation(message, user_id)
            return

        ref = parse_chat_ref(message.text)
        if ref is None:
            await self._home(message)
            return

        self._require_login()
        status = await message.reply_text("🔍 Checking the channel…")
        try:
            info = await self.app.channels.resolve(ref)
        except Exception:
            await status.edit_text("❌ Could not add that channel.")
            raise
        row = await self.app.db.upsert_chat(info.chat_id, info.title, info.username, info.chat_type)
        stats = await self._safe_stats(row.chat_id)
        await status.edit_text(
            ui.format_channel_panel(row, stats, info.members, info.is_admin),
            parse_mode=HTML,
            reply_markup=ui.channel_panel_kb(row.id),
        )

    async def _continue_conversation(self, message: Message, user_id: int) -> None:
        state = self.conversations[user_id]
        step = state["step"]
        text = message.text.strip()
        userbot = self.app.userbot

        if step == "phone":
            await self._delete_quietly(message)
            await userbot.begin_login(text)
            state["step"] = "code"
            await message.reply_text(
                "📨 Telegram sent a login code to your account. Send it here.\n"
                "(Spaces are fine.)"
            )
            return

        if step == "code":
            await self._delete_quietly(message)
            try:
                needs_password = await userbot.submit_code(text)
            except LoginError:
                if not userbot.is_login_in_progress:
                    self.conversations.pop(user_id, None)
                raise
            if needs_password:
                state["step"] = "password"
                await message.reply_text(
                    "🔒 This account has two-step verification. Send your 2FA password.\n"
                    "Delete your password message from this chat if it is still visible."
                )
            else:
                self.conversations.pop(user_id, None)
                await message.reply_text(f"✅ Userbot logged in as {ui.esc(userbot.account_name)}.", parse_mode=HTML,
                                         reply_markup=ui.back_to_menu_kb())
            return

        if step == "password":
            await self._delete_quietly(message)
            try:
                await userbot.submit_password(text)
            except LoginError:
                if not userbot.is_login_in_progress:
                    self.conversations.pop(user_id, None)
                raise
            self.conversations.pop(user_id, None)
            await message.reply_text(f"✅ Userbot logged in as {ui.esc(userbot.account_name)}.", parse_mode=HTML,
                                     reply_markup=ui.back_to_menu_kb())
            return

        if step == "custom":
            limit = self.app.settings.max_selection
            if not text.isdigit() or not 1 <= int(text) <= limit:
                await message.reply_text(f"Send a whole number between 1 and {limit}.")
                return
            self.conversations.pop(user_id, None)
            row = await self._chat_or_raise(state["row_id"])
            body, markup = await self._preview(row, state["filter"], state["direction"], int(text))
            await message.reply_text(body, parse_mode=HTML, reply_markup=markup)
            return

        self.conversations.pop(user_id, None)
        await self._home(message)

    # ----- login / logout ------------------------------------------------

    async def _start_login(self, user_id: int, message: Message) -> None:
        if self.app.userbot.is_logged_in:
            await message.reply_text(
                f"Already logged in as {ui.esc(self.app.userbot.account_name)}. Log out first to switch accounts.",
                parse_mode=HTML,
                reply_markup=ui.back_to_menu_kb(),
            )
            return
        await self.app.userbot.cancel_login()
        self.conversations[user_id] = {"step": "phone"}
        await message.reply_text(
            "📱 Send the phone number of the account to log in, with country code "
            "(for example <code>+15551234567</code>).\n"
            "Send /cancel to stop.",
            parse_mode=HTML,
        )

    async def _send_status(self, message: Message) -> None:
        ub = self.app.userbot
        if ub.is_logged_in:
            text = f"🟢 Userbot: logged in as {ui.esc(ub.account_name)}\nJobs queued: {self.app.jobs.queue_size()}"
        else:
            text = "🔴 Userbot: not logged in"
        await message.reply_text(text, parse_mode=HTML, reply_markup=ui.back_to_menu_kb())

    async def _send_channels(self, message: Message) -> None:
        chats = await self.app.db.list_chats()
        if not chats:
            await message.reply_text("No channels yet. Paste a channel link (public or private) to add one.")
            return
        await message.reply_text("Your channels:", reply_markup=ui.channels_kb(chats))

    # ----- callbacks -----------------------------------------------------

    @guarded
    async def on_callback(self, client: Client, query: CallbackQuery) -> None:
        cb = ui.decode(query.data or "")
        route = self._routes.get(cb.name)
        if route is None:
            await query.answer("Unknown action.")
            return
        await query.answer()
        await route(query, cb.args)

    async def _cb_menu(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        ub = self.app.userbot
        await self._edit(query, ui.format_home(ub.is_logged_in, ub.account_name), ui.main_menu(ub.is_logged_in))

    async def _cb_channels(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        chats = await self.app.db.list_chats()
        if not chats:
            await self._edit(query, "No channels yet. Paste a channel link to add one.", ui.back_to_menu_kb())
            return
        await self._edit(query, "Your channels:", ui.channels_kb(chats))

    async def _cb_channel(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        row = await self._chat_or_raise(int(args[0]))
        stats = await self._safe_stats(row.chat_id)
        await self._edit(query, ui.format_channel_panel(row, stats, None), ui.channel_panel_kb(row.id))

    async def _cb_browse(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        row_id, filter_code, offset, size = int(args[0]), args[1], int(args[2]), int(args[3])
        self._check_filter(filter_code)
        if size not in ui.PAGE_SIZES:
            raise ChannelError("Unsupported page size.")
        self._require_login()
        row = await self._chat_or_raise(row_id)
        total = await self.app.channels.count(row.chat_id, filter_code)
        messages = await self.app.channels.page(row.chat_id, filter_code, offset, size)
        has_next = offset + size < total
        await self._edit(
            query,
            ui.format_page(row, filter_code, offset, total, messages),
            ui.browse_kb(row.id, filter_code, offset, size, has_next),
        )

    async def _cb_size_picker(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        row = await self._chat_or_raise(int(args[0]))
        await self._edit(
            query,
            f"<b>{ui.esc(row.title)}</b>\nHow many messages do you want to download?",
            ui.size_picker_kb(row.id, args[1]),
        )

    async def _cb_custom(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        row = await self._chat_or_raise(int(args[0]))
        self._check_filter(args[1])
        if args[2] not in ("n", "o"):
            raise ChannelError("Unknown direction.")
        self.conversations[query.from_user.id] = {
            "step": "custom",
            "row_id": row.id,
            "filter": args[1],
            "direction": args[2],
        }
        await query.message.reply_text(
            f"Send how many messages to download (1–{self.app.settings.max_selection}). /cancel to stop."
        )

    async def _cb_preview(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        row = await self._chat_or_raise(int(args[0]))
        body, markup = await self._preview(row, args[1], args[2], int(args[3]))
        await self._edit(query, body, markup)

    async def _cb_confirm(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        self._require_login()
        row = await self._chat_or_raise(int(args[0]))
        filter_code, direction, count = args[1], args[2], int(args[3])
        self._check_filter(filter_code)
        state = await self.app.jobs.submit(
            chat_row_id=row.id,
            chat_id=row.chat_id,
            chat_title=row.title,
            direction=direction,
            requested=count,
            filter_code=filter_code,
            owner_chat_id=query.message.chat.id,
        )
        await self._edit(query, f"✅ Queued job #{state.job_id}. Status is shown below.", None)

    async def _cb_job(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        job_id = int(args[0])
        state = self.app.jobs.get_state(job_id)
        if state is not None:
            await self._edit(query, ui.format_job(state), ui.job_kb(job_id, active=not state.is_terminal))
            return
        row = await self.app.db.get_job(job_id)
        if row is None:
            raise ChannelError(f"Job #{job_id} not found.")
        text = f"Job #{row.id} · {ui.esc(row.status)}\nDone {row.done}/{row.total or row.requested}"
        if row.error:
            text += f"\n⚠ {ui.esc(row.error)}"
        await self._edit(query, text, ui.job_kb(job_id, active=False))

    async def _cb_cancel_job(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        job_id = int(args[0])
        if self.app.jobs.cancel(job_id):
            await query.message.reply_text(f"⏹ Cancelling job #{job_id} after the current file finishes.")
        else:
            await query.message.reply_text(f"Job #{job_id} is not running any more.")

    async def _cb_jobs(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        jobs = await self.app.db.list_recent_jobs()
        await self._edit(query, ui.format_jobs_list(jobs), ui.jobs_list_kb(jobs))

    async def _cb_status(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        ub = self.app.userbot
        state = f"🟢 logged in as {ui.esc(ub.account_name)}" if ub.is_logged_in else "🔴 not logged in"
        text = f"Userbot: {state}\nJobs waiting: {self.app.jobs.queue_size()}"
        await self._edit(query, text, ui.back_to_menu_kb())

    async def _cb_login(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        await self._start_login(query.from_user.id, query.message)

    async def _cb_logout(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        await self._edit(query, "This revokes the userbot session on Telegram. Continue?", ui.logout_confirm_kb())

    async def _cb_logout_ok(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        await self.app.userbot.logout()
        await self._edit(query, "🔴 Logged out. Use /login to connect an account again.", ui.back_to_menu_kb())

    async def _cb_remove(self, query: CallbackQuery, args: tuple[str, ...]) -> None:
        row = await self._chat_or_raise(int(args[0]))
        await self.app.db.delete_chat(row.id)
        chats = await self.app.db.list_chats()
        text = f"Stopped tracking {ui.esc(row.title)}."
        await self._edit(query, text + "\n\nYour channels:" if chats else text, ui.channels_kb(chats))

    # ----- shared pieces ------------------------------------------------

    def _check_filter(self, code: str) -> None:
        if code not in FILTERS:
            raise ChannelError("Unknown filter.")

    async def _safe_stats(self, chat_id: int):
        try:
            return await self.app.channels.stats(chat_id)
        except (LoginError, RPCError) as exc:
            log.warning("Stats unavailable: %s", exc)
            return None

    async def _preview(self, row, filter_code: str, direction: str, count: int) -> tuple[str, Any]:
        self._require_login()
        self._check_filter(filter_code)
        if direction not in ("n", "o"):
            raise ChannelError("Unknown direction.")
        messages = await self.app.channels.selection(row.chat_id, direction, count, filter_code)
        if not messages:
            raise ChannelError("No messages matched that selection.")
        summary = selection_summary(messages)
        body = ui.format_preview(row, filter_code, direction, count, summary)
        return body, ui.confirm_kb(row.id, filter_code, direction, count)
