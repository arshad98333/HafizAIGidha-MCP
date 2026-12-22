from __future__ import annotations

import json
import sys
import tomllib

import pytest

from ghidha_mcp import installer
from ghidha_mcp.installer import InstallError, Launch, clients, local_launch, snippet

LOCAL = Launch("C:\\Tools\\python.exe", ("-m", "ghidha_mcp", "serve"))
REMOTE = Launch(url="https://host/mcp")


@pytest.fixture(autouse=True)
def _no_real_claude(monkeypatch) -> None:
    monkeypatch.setattr(installer.shutil, "which", lambda _: None)


def by_key(home, platform="linux") -> dict:
    return {c.key: c for c in clients(home, {}, platform)}


@pytest.mark.parametrize("key", ["claude-code", "claude-desktop", "cursor", "vscode", "windsurf", "gemini"])
def test_json_clients_keep_other_servers_and_settings(tmp_path, key) -> None:
    c = by_key(tmp_path)[key]
    root = "servers" if key == "vscode" else "mcpServers"
    c.path.parent.mkdir(parents=True, exist_ok=True)
    before = {"theme": "داكن", root: {"other": {"command": "x"}}}
    c.path.write_text(json.dumps(before), encoding="utf-8")
    c.install(c.path, LOCAL)
    c.install(c.path, LOCAL)  # running it twice changes nothing more
    data = json.loads(c.path.read_text(encoding="utf-8"))
    assert data["theme"] == "داكن" and data[root]["other"] == {"command": "x"}
    assert data[root]["ghidha"]["command"] == LOCAL.command and data[root]["ghidha"]["args"] == list(LOCAL.args)
    assert c.remove(c.path) is True and c.remove(c.path) is False
    assert json.loads(c.path.read_text(encoding="utf-8")) == before


def test_codex_keeps_comments_and_other_servers(tmp_path) -> None:
    c = by_key(tmp_path)["codex"]
    c.path.parent.mkdir()
    c.path.write_text('model = "gpt"  # mine\n\n[mcp_servers.docs]\nurl = "https://d"\n', encoding="utf-8")
    c.install(c.path, LOCAL)
    text = c.path.read_text(encoding="utf-8")
    data = tomllib.loads(text)
    assert "# mine" in text and data["mcp_servers"]["docs"]["url"] == "https://d"
    assert data["mcp_servers"]["ghidha"]["command"] == LOCAL.command
    c.install(c.path, REMOTE)
    assert tomllib.loads(c.path.read_text(encoding="utf-8"))["mcp_servers"]["ghidha"]["url"] == REMOTE.url
    assert c.remove(c.path) and "ghidha" not in c.path.read_text(encoding="utf-8")


def test_new_files_are_created(tmp_path) -> None:
    for c in by_key(tmp_path).values():
        c.install(c.path, LOCAL)
        assert "ghidha" in c.path.read_text(encoding="utf-8")


def test_files_with_comments_are_left_alone(tmp_path) -> None:
    c = by_key(tmp_path)["vscode"]
    c.path.parent.mkdir(parents=True)
    c.path.write_text("{ // my servers\n}", encoding="utf-8")
    with pytest.raises(InstallError, match="left alone"):
        c.install(c.path, LOCAL)
    assert c.path.read_text(encoding="utf-8") == "{ // my servers\n}"


def test_url_field_name_per_client(tmp_path) -> None:
    cs = by_key(tmp_path)
    for key, field in (("cursor", "url"), ("windsurf", "serverUrl"), ("gemini", "httpUrl"), ("claude-code", "url")):
        cs[key].install(cs[key].path, REMOTE)
        assert json.loads(cs[key].path.read_text())["mcpServers"]["ghidha"][field] == REMOTE.url


def test_windows_paths(tmp_path) -> None:
    store = tmp_path / "AppData" / "Local" / "Packages" / "Claude_abc"
    store.mkdir(parents=True)
    cs = by_key(tmp_path, "win32")
    assert cs["claude-desktop"].path == store / "LocalCache" / "Roaming" / "Claude" / "claude_desktop_config.json"
    assert cs["vscode"].path == tmp_path / "AppData" / "Roaming" / "Code" / "User" / "mcp.json"
    (tmp_path / "AppData" / "Roaming" / "Claude").mkdir(parents=True)
    assert "Packages" not in str(by_key(tmp_path, "win32")["claude-desktop"].path)


def test_claude_code_cli_is_used_when_present(tmp_path, monkeypatch) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr(installer.shutil, "which", lambda n: "/bin/claude" if n == "claude" else None)
    monkeypatch.setattr(installer, "_run", lambda cmd, check=True: ran.append(cmd) or True)
    c = by_key(tmp_path)["claude-code"]
    c.install(c.path, LOCAL)
    assert ran[-1] == ["/bin/claude", "mcp", "add", "--scope", "user", "ghidha", "--", LOCAL.command, *LOCAL.args]


def test_launch_command_outlives_uvx(monkeypatch) -> None:
    assert local_launch().command == sys.executable
    monkeypatch.setattr(installer.sys, "executable", "/home/u/.cache/uv/archive-v0/abc/bin/python")
    monkeypatch.setattr(installer, "_install_source", lambda: "git+https://x/y@abc")
    assert local_launch().args == ("--from", "git+https://x/y@abc", "ghidha-mcp", "serve")
    assert "ghidha" in json.loads(snippet(LOCAL))["mcpServers"]
