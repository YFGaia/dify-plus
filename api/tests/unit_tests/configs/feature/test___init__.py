import pytest

from configs.feature import AuthConfig


def test_invalid_oauth_settings_are_normalized_without_logging_supplied_values(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("OAUTH_TTL_DAYS", "private-input")
    monkeypatch.setenv("OAUTH_REFRESH_TOKEN_IDLE_DAYS", "987654321")

    config = AuthConfig()

    assert config.OAUTH_TTL_DAYS == 14
    assert config.OAUTH_REFRESH_TOKEN_IDLE_DAYS == 365
    assert "OAUTH_TTL_DAYS" in caplog.text
    assert "OAUTH_REFRESH_TOKEN_IDLE_DAYS" in caplog.text
    assert "private-input" not in caplog.text
    assert "987654321" not in caplog.text
