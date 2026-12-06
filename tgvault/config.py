"""Runtime configuration, loaded and validated from environment variables (or a .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from cryptography.fernet import Fernet, InvalidToken


class ConfigError(RuntimeError):
    """Raised when the configuration is missing or invalid."""


def _required(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise ConfigError(f"Missing required environment variable: {name}")
    return value


def _parse_bool(value: str, name: str) -> bool:
    lowered = value.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off", ""}:
        return False
    raise ConfigError(f"{name} must be true/false, got {value!r}")


def _parse_int(value: str, name: str, minimum: int = 1) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {value!r}") from exc
    if number < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {number}")
    return number


@dataclass(frozen=True)
class Settings:
    bot_token: str
    api_id: int
    api_hash: str
    owner_ids: frozenset[int]
    session_key: str
    data_dir: Path = Path("data")
    download_dir: Path = Path("downloads")
    max_selection: int = 500
    max_file_size_mb: int = 2000
    allow_non_admin_channels: bool = False
    log_level: str = "INFO"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "tgvault.sqlite3"

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env

        owner_raw = _required(env, "OWNER_IDS")
        try:
            owner_ids = frozenset(int(x) for x in owner_raw.replace(" ", "").split(",") if x)
        except ValueError as exc:
            raise ConfigError("OWNER_IDS must be comma-separated numeric Telegram user IDs") from exc
        if not owner_ids:
            raise ConfigError("OWNER_IDS must contain at least one Telegram user ID")

        session_key = _required(env, "SESSION_ENCRYPTION_KEY")
        try:
            Fernet(session_key.encode())
        except (ValueError, TypeError) as exc:
            raise ConfigError(
                "SESSION_ENCRYPTION_KEY is not a valid Fernet key. Generate one with: "
                "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
            ) from exc

        return cls(
            bot_token=_required(env, "BOT_TOKEN"),
            api_id=_parse_int(_required(env, "API_ID"), "API_ID"),
            api_hash=_required(env, "API_HASH"),
            owner_ids=owner_ids,
            session_key=session_key,
            data_dir=Path(env.get("DATA_DIR", "data")),
            download_dir=Path(env.get("DOWNLOAD_DIR", "downloads")),
            max_selection=_parse_int(env.get("MAX_SELECTION", "500"), "MAX_SELECTION"),
            max_file_size_mb=_parse_int(env.get("MAX_FILE_SIZE_MB", "2000"), "MAX_FILE_SIZE_MB"),
            allow_non_admin_channels=_parse_bool(
                env.get("ALLOW_NON_ADMIN_CHANNELS", "false"), "ALLOW_NON_ADMIN_CHANNELS"
            ),
            log_level=env.get("LOG_LEVEL", "INFO").upper(),
        )


def check_fernet_roundtrip(key: str) -> None:
    """Sanity check used by tests and the CLI to make sure a key actually works."""
    box = Fernet(key.encode())
    token = box.encrypt(b"ok")
    try:
        assert box.decrypt(token) == b"ok"
    except InvalidToken as exc:  # pragma: no cover - defensive
        raise ConfigError("Encryption key round-trip failed") from exc
