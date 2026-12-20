import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from mirea_sdo_mcp import __version__, server, updater


def test_stdio_is_the_default_and_stays_quiet(monkeypatch, capsys):
    run = Mock()
    monkeypatch.setattr(server.mcp, "run", run)
    server.main([])
    run.assert_called_once_with()
    assert capsys.readouterr().out == ""


def test_version_and_help_do_not_start_stdio(monkeypatch, capsys):
    run = Mock()
    monkeypatch.setattr(server.mcp, "run", run)
    for flag, text in [("--version", __version__), ("--help", "--install-firefox")]:
        with pytest.raises(SystemExit) as result:
            server.main([flag])
        assert result.value.code == 0
        assert text in capsys.readouterr().out
    run.assert_not_called()


def test_install_firefox_uses_current_python(monkeypatch):
    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(server.subprocess, "run", run)
    server.main(["--install-firefox"])
    run.assert_called_once_with(
        [sys.executable, "-m", "playwright", "install", "firefox"]
    )
    run.return_value.returncode = 17
    with pytest.raises(SystemExit) as result:
        server.main(["--install-firefox"])
    assert result.value.code == 17


def test_firefox_check_and_trace_are_separate(monkeypatch):
    from mirea_sdo_mcp.moodle import quiz_trace

    check, trace = AsyncMock(), AsyncMock()
    monkeypatch.setattr(server, "_check_firefox", check)
    monkeypatch.setattr(quiz_trace, "observe", trace)
    server.main(["--check-firefox"])
    check.assert_awaited_once_with()
    trace.assert_not_awaited()
    with pytest.raises(SystemExit):
        server.main(["--trace-quiz", "0"])
    server.main(["--trace-quiz", "123"])
    trace.assert_awaited_once_with(123)


async def test_custom_tool_dir_and_update(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    (tmp_path / "uv-receipt.toml").touch()
    monkeypatch.setattr(updater.config, "UPDATE_REPO", "owner/project")
    monkeypatch.setattr(updater.config, "UPDATE_CACHE_FILE", tmp_path / "check.json")
    run = Mock(return_value=(0, ""))
    monkeypatch.setattr(updater, "_run", run)
    result = await updater.apply_update("v0.3.0")
    assert result["ok"] and result["install_kind"] == "uv-tool"
    run.assert_called_once_with(
        [
            "uv",
            "tool",
            "install",
            "--force",
            "--refresh",
            "git+https://github.com/owner/project@v0.3.0",
        ],
        None,
    )


async def test_update_clone_never_switches_branch(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "install_kind", lambda: ("git", Path(tmp_path)))
    monkeypatch.setattr(updater.config, "UPDATE_CACHE_FILE", tmp_path / "check.json")
    run = Mock(return_value=(0, ""))
    monkeypatch.setattr(updater, "_run", run)
    assert not (await updater.apply_update("other"))["ok"]
    run.assert_not_called()
    assert (await updater.apply_update())["ok"]
    assert [c.args for c in run.call_args_list] == [
        (["git", "pull", "--ff-only"], tmp_path),
        (["uv", "sync", "--locked"], tmp_path),
    ]
