from unittest.mock import AsyncMock

import pytest

from mirea_sdo_mcp import auth, config
from mirea_sdo_mcp.moodle import quiz_window


def test_quiz_runs_in_background_by_default(monkeypatch):
    monkeypatch.delenv("SDO_QUIZ_HEADLESS", raising=False)
    assert quiz_window.QuizWindow().headless is True
    monkeypatch.setenv("SDO_QUIZ_HEADLESS", "0")
    assert quiz_window.QuizWindow().headless is False
    assert quiz_window.QuizWindow(headless=True).headless is True


async def test_login_firefox_without_chromium(monkeypatch, tmp_path):
    from playwright.async_api import BrowserType

    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    monkeypatch.setattr(config, "BROWSER_PROFILE_DIR", tmp_path / "browser-profile")
    monkeypatch.setattr(config, "BROWSER_CHANNELS", ("firefox",))
    mock = AsyncMock()
    mock.pages = []
    mock.new_page.return_value = AsyncMock()

    async def launch(browser, *args, **kwargs):
        assert browser.name == "firefox"
        assert kwargs["user_data_dir"] == str(tmp_path / "login-firefox")
        assert "user_agent" not in kwargs
        return mock

    monkeypatch.setattr(BrowserType, "launch_persistent_context", launch)
    with pytest.raises(auth.AuthError, match="Вход не завершён"):
        await auth.login_interactive(timeout_sec=0)
    mock.close.assert_awaited_once()
