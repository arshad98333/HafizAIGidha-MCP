from __future__ import annotations

import pytest

from ghidha_mcp import cli, installer
from ghidha_mcp.settings import Settings


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(installer.Path, "home", classmethod(lambda _: tmp_path))
    for name in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(installer.shutil, "which", lambda _: None)
    from ghidha_mcp import settings

    settings.get_settings.cache_clear()
    yield tmp_path
    settings.get_settings.cache_clear()


def run(*args: str) -> int:
    with pytest.raises(SystemExit) as stop:
        cli.main(list(args))
    return int(stop.value.code or 0)


def test_one_command_connects_every_tool_that_is_installed(home, capsys) -> None:
    (home / ".cursor").mkdir()
    (home / ".codex").mkdir()
    assert run("install") == 0
    out = capsys.readouterr().out
    assert "Cursor" in out and "Codex" in out and "Windsurf" not in out
    assert (home / ".cursor" / "mcp.json").exists() and (home / ".codex" / "config.toml").exists()
    assert run("uninstall") == 0


def test_no_tool_found_prints_the_entry(home, capsys) -> None:
    assert run("install") == 1 and '"mcpServers"' in capsys.readouterr().out
    assert run("install", "notepad") == 2
    assert run("install", "cursor", "--url", "http://host/mcp") == 2


def test_key_is_stored_once_and_read_back(home, monkeypatch) -> None:
    path = home / "state" / ".env"
    monkeypatch.setattr("getpass.getpass", lambda _: "fc-new")
    path.parent.mkdir()
    path.write_text("MCP_WEB_CREDITS_DAILY=7\nMCP_FIRECRAWL_API_KEY=fc-old\n")
    assert run("set-key") == 0
    s = Settings(_env_file=path)
    assert s.firecrawl_api_key.get_secret_value() == "fc-new" and s.web_credits_daily == 7


def test_doctor_and_watch_when_the_reader_is_off(home, monkeypatch, capsys) -> None:
    assert run("doctor") == 0
    monkeypatch.setenv("MCP_FIRECRAWL_ENABLED", "false")
    from ghidha_mcp import settings

    settings.get_settings.cache_clear()
    assert run("watch", "SA") == 1  # nothing could be checked: the daily job must fail visibly
    assert "switched off" in capsys.readouterr().out
    assert run("watch", "FR") == 1
