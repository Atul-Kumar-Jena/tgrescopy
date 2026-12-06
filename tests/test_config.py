import pytest
from cryptography.fernet import Fernet

from tgvault.config import ConfigError, Settings

KEY = Fernet.generate_key().decode()


def base_env(**overrides):
    env = {
        "BOT_TOKEN": "123:abc",
        "API_ID": "12345",
        "API_HASH": "hash",
        "OWNER_IDS": "111, 222",
        "SESSION_ENCRYPTION_KEY": KEY,
    }
    env.update(overrides)
    return env


def test_loads_valid_settings():
    s = Settings.from_env(base_env(MAX_SELECTION="50", MAX_FILE_SIZE_MB="10"))
    assert s.api_id == 12345
    assert s.owner_ids == frozenset({111, 222})
    assert s.max_selection == 50
    assert s.max_file_size_bytes == 10 * 1024 * 1024
    assert s.allow_non_admin_channels is False
    assert s.db_path.name == "tgvault.sqlite3"


@pytest.mark.parametrize("missing", ["BOT_TOKEN", "API_ID", "API_HASH", "OWNER_IDS", "SESSION_ENCRYPTION_KEY"])
def test_missing_required_variable(missing):
    env = base_env()
    env.pop(missing)
    with pytest.raises(ConfigError, match=missing):
        Settings.from_env(env)


def test_owner_ids_must_be_numeric():
    with pytest.raises(ConfigError, match="OWNER_IDS"):
        Settings.from_env(base_env(OWNER_IDS="me,you"))


def test_bad_fernet_key_is_rejected():
    with pytest.raises(ConfigError, match="Fernet"):
        Settings.from_env(base_env(SESSION_ENCRYPTION_KEY="not-a-key"))


def test_api_id_must_be_int():
    with pytest.raises(ConfigError, match="API_ID"):
        Settings.from_env(base_env(API_ID="abc"))


@pytest.mark.parametrize("raw, value", [("true", True), ("YES", True), ("0", False), ("off", False)])
def test_bool_parsing(raw, value):
    assert Settings.from_env(base_env(ALLOW_NON_ADMIN_CHANNELS=raw)).allow_non_admin_channels is value


def test_bool_parsing_rejects_garbage():
    with pytest.raises(ConfigError):
        Settings.from_env(base_env(ALLOW_NON_ADMIN_CHANNELS="maybe"))


def test_selection_limit_must_be_positive():
    with pytest.raises(ConfigError):
        Settings.from_env(base_env(MAX_SELECTION="0"))
