"""Configuration and secret handling."""

import pytest

from app import config


@pytest.fixture(autouse=True)
def clear_cache():
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


def test_missing_key_refuses_to_start(monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("API_KEY_FILE", raising=False)
    with pytest.raises(config.ConfigError, match="No API key"):
        config.get_settings()


def test_short_key_rejected(monkeypatch):
    monkeypatch.delenv("API_KEY_FILE", raising=False)
    monkeypatch.setenv("API_KEY", "short")
    with pytest.raises(config.ConfigError, match="too short"):
        config.get_settings()


def test_key_file_preferred_and_supports_rotation(monkeypatch, tmp_path):
    f = tmp_path / "api_key"
    f.write_text("old-key-aaaaaaaaaaaaaaaaaaaaaa\nnew-key-bbbbbbbbbbbbbbbbbbbbbb\n")
    monkeypatch.setenv("API_KEY_FILE", str(f))
    monkeypatch.setenv("API_KEY", "ignored-env-key-cccccccccccccccc")
    s = config.get_settings()
    assert s.api_keys == ("old-key-aaaaaaaaaaaaaaaaaaaaaa", "new-key-bbbbbbbbbbbbbbbbbbbbbb")


def test_missing_key_file_is_an_error(monkeypatch, tmp_path):
    monkeypatch.setenv("API_KEY_FILE", str(tmp_path / "nope"))
    with pytest.raises(config.ConfigError, match="missing file"):
        config.get_settings()


def test_invalid_env_rejected(monkeypatch):
    monkeypatch.setenv("APP_ENV", "prod-ish")
    with pytest.raises(config.ConfigError, match="APP_ENV"):
        config.get_settings()


def test_both_rotation_keys_accepted(client, frame, monkeypatch):
    from app.main import app

    rotated = config.Settings(
        **{**config.get_settings().__dict__, "api_keys": ("k-old-" + "a" * 20, "k-new-" + "b" * 20)}
    )
    app.dependency_overrides[config.get_settings] = lambda: rotated
    try:
        for key in rotated.api_keys:
            r = client.post("/telemetry", json=frame, headers={"X-API-Key": key})
            assert r.status_code == 201
    finally:
        app.dependency_overrides.clear()
