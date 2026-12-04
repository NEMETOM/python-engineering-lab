# fixflux/services/fix-gateway/tests/unit/test_config.py

import importlib

import pytest
from pydantic import ValidationError

import fix_gateway.config as config_module
from fix_gateway.config import Settings, settings


def test_default_settings():

    s = Settings()

    assert s.host == "0.0.0.0"
    assert s.port == 9878
    assert s.buffer_size == 4096
    assert s.fix_delimiter == "|"


def test_custom_settings():

    s = Settings(host="127.0.0.1", port=5000, buffer_size=1024)

    assert s.host == "127.0.0.1"
    assert s.port == 5000
    assert s.buffer_size == 1024


def test_settings_singleton_has_defaults():

    assert settings.host == "0.0.0.0"
    assert settings.port == 9878


@pytest.mark.parametrize("field", ["port", "buffer_size", "heartbeat_timeout_seconds"])
def test_non_numeric_int_setting_is_rejected(field):

    # Pydantic must refuse it up front: a string port would otherwise only
    # surface later as a confusing TypeError deep inside socket.bind().
    with pytest.raises(ValidationError, match=field) as exc_info:
        Settings(**{field: "not-a-number"})

    assert exc_info.value.errors()[0]["type"] == "int_parsing"


def test_numeric_string_setting_is_coerced_not_rejected():

    # Env vars always arrive as strings; "5000" is valid input, not an error.
    assert Settings(port="5000").port == 5000


def test_bad_heartbeat_env_var_fails_at_import(monkeypatch):

    # The default is int(os.getenv(...)) evaluated at class definition, so a
    # typo in FIX_HEARTBEAT_TIMEOUT_SECONDS must stop the gateway at startup
    # (crash-loop in compose, visible) rather than run with a guessed timeout.
    with monkeypatch.context() as m:
        m.setenv("FIX_HEARTBEAT_TIMEOUT_SECONDS", "sixty")
        with pytest.raises(ValueError, match="invalid literal for int"):
            importlib.reload(config_module)

    importlib.reload(config_module)  # restore a working module for later tests
    assert config_module.Settings().heartbeat_timeout_seconds == 60
