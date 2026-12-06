"""Channel resolution, access checks, stats and message windows, all performed through the userbot."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from pyrogram import enums
from pyrogram.errors import (
    ChannelPrivate,
    InviteHashExpired,
    InviteHashInvalid,
    PeerIdInvalid,
    RPCError,
    UserAlreadyParticipant,
    UserNotParticipant,
    UsernameInvalid,
    UsernameNotOccupied,
)
from pyrogram.types import Message

from tgvault.config import Settings
from tgvault.media import FILTERS
from tgvault.userbot import UserbotManager
from tgvault.utils import ChatRef, with_floodwait

log = logging.getLogger(__name__)

# Filters counted separately on the stats screen (kind label, Telegram filter).
STAT_FILTERS: list[tuple[str, enums.MessagesFilter]] = [
    ("photos", enums.MessagesFilter.PHOTO),
    ("videos", enums.MessagesFilter.VIDEO),
    ("documents", enums.MessagesFilter.DOCUMENT),
    ("audio", enums.MessagesFilter.AUDIO),
    ("voice", enums.MessagesFilter.VOICE_NOTE),
    ("gifs", enums.MessagesFilter.ANIMATION),
]


class ChannelError(RuntimeError):
    """A user-facing problem with a channel (bad link, no access, not admin...)."""


@dataclass(frozen=True)
class ChannelInfo:
    chat_id: int
    title: str
    username: str | None
    chat_type: str
    members: int | None
    is_admin: bool


@dataclass(frozen=True)
class ChannelStats:
    total_messages: int
    by_kind: dict[str, int] = field(default_factory=dict)
    newest: datetime | None = None


class ChannelService:
    def __init__(self, settings: Settings, userbot: UserbotManager) -> None:
        self._settings = settings
        self._userbot = userbot

    # ----- resolving & access -------------------------------------------

    async def resolve(self, ref: ChatRef) -> ChannelInfo:
        client = self._userbot.client()
        target = ref.as_pyrogram_target()
        try:
            if ref.kind == "invite":
                try:
                    chat = await client.join_chat(target)  # type: ignore[arg-type]
                except UserAlreadyParticipant:
                    chat = await client.get_chat(target)  # type: ignore[arg-type]
            else:
                chat = await client.get_chat(target)  # type: ignore[arg-type]
        except (UsernameNotOccupied, UsernameInvalid) as exc:
            raise ChannelError("That username does not exist.") from exc
        except (InviteHashExpired, InviteHashInvalid) as exc:
            raise ChannelError("That invite link is invalid or has expired.") from exc
        except (PeerIdInvalid, ChannelPrivate) as exc:
            raise ChannelError(
                "The userbot cannot see that chat. Make sure the logged-in account is a member."
            ) from exc
        except RPCError as exc:
            raise ChannelError(f"Telegram refused the request: {exc.MESSAGE or exc}") from exc

        if chat.type not in (enums.ChatType.CHANNEL, enums.ChatType.SUPERGROUP, enums.ChatType.GROUP):
            raise ChannelError("That is a private chat or a bot, not a channel or group.")

        is_admin = await self._is_owner_or_admin(chat.id)
        if not is_admin and not self._settings.allow_non_admin_channels:
            raise ChannelError(
                "The logged-in account is not an owner or admin of that chat, so it is refused. "
                "Set ALLOW_NON_ADMIN_CHANNELS=true if you want to read chats you only follow."
            )

        return ChannelInfo(
            chat_id=chat.id,
            title=chat.title or chat.first_name or str(chat.id),
            username=chat.username,
            chat_type=chat.type.name.lower(),
            members=getattr(chat, "members_count", None),
            is_admin=is_admin,
        )

    async def _is_owner_or_admin(self, chat_id: int) -> bool:
        client = self._userbot.client()
        try:
            member = await with_floodwait(lambda: client.get_chat_member(chat_id, "me"))
        except UserNotParticipant as exc:
            raise ChannelError("The logged-in account is not a member of that chat.") from exc
        except RPCError as exc:
            raise ChannelError(f"Could not read membership: {exc.MESSAGE or exc}") from exc
        return member.status in (enums.ChatMemberStatus.OWNER, enums.ChatMemberStatus.ADMINISTRATOR)

    # ----- stats ---------------------------------------------------------

    async def stats(self, chat_id: int) -> ChannelStats:
        client = self._userbot.client()
        total = await with_floodwait(lambda: client.get_chat_history_count(chat_id))
        by_kind: dict[str, int] = {}
        for label, telegram_filter in STAT_FILTERS:
            count = await with_floodwait(
                lambda f=telegram_filter: client.search_messages_count(chat_id, filter=f)
            )
            by_kind[label] = count

        newest: datetime | None = None
        async for message in client.get_chat_history(chat_id, limit=1):  # type: ignore[union-attr]
            newest = message.date
        return ChannelStats(total_messages=total, by_kind=by_kind, newest=newest)

    # ----- message windows ----------------------------------------------

    async def count(self, chat_id: int, filter_code: str) -> int:
        client = self._userbot.client()
        telegram_filter = FILTERS[filter_code]
        return await with_floodwait(
            lambda: client.search_messages_count(chat_id, filter=telegram_filter)
        )

    async def page(
        self, chat_id: int, filter_code: str, offset: int, limit: int
    ) -> list[Message]:
        """Newest-first messages starting at `offset` (0 = newest)."""
        client = self._userbot.client()
        telegram_filter = FILTERS[filter_code]

        async def fetch() -> list[Message]:
            result: list[Message] = []
            async for message in client.search_messages(  # type: ignore[union-attr]
                chat_id, filter=telegram_filter, offset=offset, limit=limit
            ):
                result.append(message)
            return result

        return await with_floodwait(fetch)

    async def selection(
        self, chat_id: int, direction: str, count: int, filter_code: str
    ) -> list[Message]:
        """Messages for a download request, returned oldest-first.

        direction "n" = newest `count` messages, "o" = oldest `count` messages.
        """
        count = max(1, min(count, self._settings.max_selection))
        if direction == "n":
            messages = await self.page(chat_id, filter_code, offset=0, limit=count)
            return list(reversed(messages))
        if direction == "o":
            total = await self.count(chat_id, filter_code)
            offset = max(0, total - count)
            messages = await self.page(chat_id, filter_code, offset=offset, limit=count)
            return list(reversed(messages))
        raise ValueError(f"Unknown direction: {direction!r}")
