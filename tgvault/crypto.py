"""Symmetric encryption for secrets stored at rest (the userbot session string)."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class DecryptionError(RuntimeError):
    pass


class SecretBox:
    def __init__(self, key: str) -> None:
        self._fernet = Fernet(key.encode())

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken as exc:
            raise DecryptionError(
                "Could not decrypt stored secret. SESSION_ENCRYPTION_KEY may have changed."
            ) from exc
