"""API credentials configure the adapter without defeating explicit disable."""
import os
from unittest.mock import patch

import pytest
import yaml

from gateway.config import Platform, PlatformConfig, load_gateway_config


YAML_CASES = [
    pytest.param(None, None, id="missing"),
    pytest.param(False, False, id="false"),
    pytest.param(0, False, id="zero"),
    pytest.param("false", False, id="string-false"),
    pytest.param("0", False, id="string-zero"),
    pytest.param(True, True, id="true"),
    pytest.param("true", True, id="string-true"),
]
ENV_CASES = [
    pytest.param(None, None, False, id="absent"),
    pytest.param("", "false", False, id="empty-key-false"),
    pytest.param(None, "false", False, id="false-flag"),
    pytest.param(None, "0", False, id="zero-flag"),
    pytest.param(None, "true", True, id="true-flag"),
    pytest.param("synthetic-fixture-key", "false", True, id="key-false-flag"),
    pytest.param("synthetic-fixture-key", None, True, id="key-only"),
    pytest.param("synthetic-fixture-key", "true", True, id="key-true-flag"),
]


def load_fixture(tmp_path, config, extra_env):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(config))
    env = {"HOME": str(tmp_path), "HERMES_HOME": str(tmp_path),
           "HERMES_DISABLE_LAZY_INSTALLS": "1", **extra_env}
    with patch.dict(os.environ, env, clear=True):
        return load_gateway_config()


@pytest.mark.parametrize("shape", ["top", "platforms", "gateway-platforms"])
@pytest.mark.parametrize(("yaml_value", "yaml_expected"), YAML_CASES)
@pytest.mark.parametrize(("key", "enabled", "implicit_expected"), ENV_CASES)
def test_explicit_policy_precedes_environment(tmp_path, shape, yaml_value,
                                              yaml_expected, key, enabled,
                                              implicit_expected):
    block = {} if yaml_value is None else {"enabled": yaml_value}
    if shape == "top":
        data = {"api_server": block}
    elif shape == "platforms":
        data = {"platforms": {"api_server": block}}
    else:
        data = {"gateway": {"platforms": {"api_server": block}}}
    env = {}
    if key is not None:
        env["API_SERVER_KEY"] = key
    if enabled is not None:
        env["API_SERVER_ENABLED"] = enabled
    cfg = load_fixture(tmp_path, data, env)
    api = cfg.platforms.get(Platform.API_SERVER, PlatformConfig())
    expected = implicit_expected if yaml_expected is None else yaml_expected
    assert api.enabled is expected
    if key:
        assert bool(api.extra.get("key"))


@pytest.mark.parametrize("enabled", [False, True])
def test_extra_settings_and_telegram_survive_api_policy(tmp_path, enabled):
    cfg = load_fixture(tmp_path, {"api_server": {"enabled": enabled},
                                 "telegram": {"enabled": True}}, {
        "API_SERVER_KEY": "synthetic-api-fixture-key",
        "API_SERVER_ENABLED": "true",
        "API_SERVER_PORT": "18642", "API_SERVER_HOST": "127.0.0.1",
        "API_SERVER_MODEL_NAME": "fixture-model",
        "API_SERVER_CORS_ORIGINS": "https://example.test, https://other.test",
        "TELEGRAM_BOT_TOKEN": "synthetic-telegram-fixture",
    })
    api = cfg.platforms[Platform.API_SERVER]
    assert api.enabled is enabled
    assert api.extra["key"] == "synthetic-api-fixture-key"
    assert api.extra["port"] == 18642
    assert api.extra["host"] == "127.0.0.1"
    assert api.extra["model_name"] == "fixture-model"
    assert api.extra["cors_origins"] == ["https://example.test", "https://other.test"]
    assert cfg.platforms[Platform.TELEGRAM].enabled is True
    assert cfg.platforms[Platform.TELEGRAM].token == "synthetic-telegram-fixture"


def test_implicit_api_without_yaml_section_remains_supported(tmp_path):
    cfg = load_fixture(tmp_path, {}, {"API_SERVER_KEY": "synthetic-fixture-key"})
    assert cfg.platforms[Platform.API_SERVER].enabled is True
