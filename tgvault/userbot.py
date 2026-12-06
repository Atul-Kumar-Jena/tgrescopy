"""Owns the userbot (your own Telegram account): login via phone/OTP/2FA, session persistence, logout."""

from __future__ import annotations

import logging
import re

from pyrogram import Client
from pyrogram.errors import (
    AuthKeyUnregistered,
    FloodWait,
    PasswordHashInvalid,
    PhoneCodeExpired,
    PhoneCodeInvalid,
    PhoneNumberInvalid,
    RPCError,
    SessionPasswordNeeded,
    SessionRevoked,
    UserDeactivated,
)

from tgvault.config import Settings
from tgvault.crypto import DecryptionError, SecretBox
from tgvault.db import Database

log = logging.getLogger(__name__)

_PHONE = re.compile(r"\+?\d{7,15}")


class LoginError(RuntimeError):
    """A user-facing login problem. The message is safe to show in chat."""


class UserbotManager:
    def __init__(self, settings: Settings, db: Database, box: SecretBox) -> None:
        self._settings = settings
        self._db = db
        self._box = box
        self._client: Client | None = None
        self._pending: Client | None = None
        self._phone: str | None = None
        self._phone_code_hash: str | None = None
        self.account_name: str | None = None

    # ----- state ---------------------------------------------------------

    @property
    def is_logged_in(self) -> bool:
        return self._client is not None

    @property
    def is_login_in_progress(self) -> bool:
        return self._pending is not None

    def client(self) -> Client:
        if self._client is None:
            raise LoginError("The userbot is not logged in. Use /login first.")
        return self._client

    # ----- startup / shutdown -------------------------------------------

    def _new_client(self, session_string: str | None = None, name: str = "userbot") -> Client:
        return Client(
            name,
            api_id=self._settings.api_id,
            api_hash=self._settings.api_hash,
            session_string=session_string,
            in_memory=True,
            no_updates=True,
        )

    async def restore(self) -> None:
        """Load the saved session, if any. Called once at startup."""
        row = await self._db.get_account()
        if row is None:
            log.info("No userbot account saved yet. Use /login.")
            return
        try:
            session = self._box.decrypt(row.session_enc)
        except DecryptionError:
            log.error("Saved userbot session cannot be decrypted; removing it. Log in again.")
            await self._db.delete_account()
            return

        client = self._new_client(session_string=session)
        try:
            await client.start()
        except (AuthKeyUnregistered, SessionRevoked, UserDeactivated):
            log.error("Saved userbot session was revoked; removing it. Log in again.")
            await self._db.delete_account()
            return
        self._client = client
        await self._refresh_name()
        log.info("Userbot restored as %s", self.account_name)

    async def stop(self) -> None:
        await self.cancel_login()
        if self._client is not None:
            await self._client.stop()
            self._client = None

    async def _refresh_name(self) -> None:
        if self._client is None:
            return
        me = await self._client.get_me()
        self.account_name = me.first_name or me.username or str(me.id)

    # ----- login flow ----------------------------------------------------

    async def begin_login(self, phone: str) -> None:
        phone = phone.replace(" ", "").replace("-", "")
        if not _PHONE.fullmatch(phone):
            raise LoginError("That does not look like a phone number. Send it with country code, e.g. +15551234567.")

        await self.cancel_login()
        client = self._new_client(name="login")
        await client.connect()
        try:
            sent = await client.send_code(phone)
        except PhoneNumberInvalid as exc:
            await client.disconnect()
            raise LoginError("Telegram rejected that phone number.") from exc
        except FloodWait as exc:
            await client.disconnect()
            raise LoginError(f"Too many attempts. Try again in {exc.value} seconds.") from exc
        except RPCError as exc:
            await client.disconnect()
            raise LoginError(f"Could not send the code: {exc.MESSAGE or exc}") from exc

        self._pending = client
        self._phone = phone
        self._phone_code_hash = sent.phone_code_hash

    async def submit_code(self, code: str) -> bool:
        """Returns True when logged in, False when a 2FA password is required next."""
        pending = self._require_pending()
        code = re.sub(r"\D", "", code)
        if not code:
            raise LoginError("Send the numeric code Telegram sent you.")
        try:
            await pending.sign_in(self._phone, self._phone_code_hash, code)  # type: ignore[arg-type]
        except SessionPasswordNeeded:
            return False
        except PhoneCodeInvalid as exc:
            raise LoginError("Wrong code. Send the code again.") from exc
        except PhoneCodeExpired as exc:
            await self.cancel_login()
            raise LoginError("That code expired. Start again with /login.") from exc
        except RPCError as exc:
            raise LoginError(f"Login failed: {exc.MESSAGE or exc}") from exc
        await self._finalize()
        return True

    async def submit_password(self, password: str) -> None:
        pending = self._require_pending()
        try:
            await pending.check_password(password)
        except PasswordHashInvalid as exc:
            raise LoginError("Wrong 2FA password. Send it again.") from exc
        except RPCError as exc:
            raise LoginError(f"2FA failed: {exc.MESSAGE or exc}") from exc
        await self._finalize()

    async def cancel_login(self) -> None:
        if self._pending is not None:
            try:
                await self._pending.disconnect()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                log.debug("Ignoring error while cancelling login", exc_info=True)
        self._pending = None
        self._phone = None
        self._phone_code_hash = None

    async def logout(self) -> None:
        """Revoke the userbot session on Telegram and forget it locally."""
        await self.cancel_login()
        if self._client is not None:
            try:
                await self._client.log_out()
            except RPCError:
                log.warning("log_out failed; stopping client anyway", exc_info=True)
                await self._client.stop()
            self._client = None
        await self._db.delete_account()
        self.account_name = None

    def _require_pending(self) -> Client:
        if self._pending is None or self._phone is None or self._phone_code_hash is None:
            raise LoginError("No login in progress. Start with /login.")
        return self._pending

    async def _finalize(self) -> None:
        pending = self._require_pending()
        me = await pending.get_me()
        session = await pending.export_session_string()
        await self._db.save_account(self._box.encrypt(session), None, me.id)

        if self._client is not None:
            await self._client.stop()
        self._client = pending
        self._pending = None
        self._phone = None
        self._phone_code_hash = None
        self.account_name = me.first_name or me.username or str(me.id)
        log.info("Userbot logged in")
