"""Registers this server with AI coding tools by editing their own configuration files.

Rules: touch only our entry, keep a backup, never write a secret, and leave a file alone if it cannot
be parsed (for example JSON with comments) rather than reformat it.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomlkit
import tomlkit.exceptions

NAME = "ghidha"


class InstallError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Launch:
    """How a client starts the local server, or where the deployed one lives."""

    command: str = ""
    args: tuple[str, ...] = ()
    url: str | None = None


def local_launch() -> Launch:
    """A command that still works after this process ends."""
    exe = Path(sys.executable)
    if "archive-v" in str(exe) or "builds-v" in str(exe):  # `uvx`: this environment is a disposable cache
        source = _install_source()
        uvx = shutil.which("uvx") or "uvx"
        return Launch(uvx, ("--from", source, "ghidha-mcp", "serve"))
    return Launch(str(exe), ("-m", "ghidha_mcp", "serve"))


def shell_command(arguments: str) -> str:
    """What a person types to run this program again, wherever it is installed."""
    launch = local_launch()
    words = [launch.command, *launch.args[:-1]]
    line = " ".join(f'"{w}"' if " " in w or "\\" in w else w for w in words) + f" {arguments}"
    return f"& {line}" if sys.platform == "win32" else line  # PowerShell needs & before a quoted path


def _install_source() -> str:
    raw = importlib.metadata.distribution("ghidha-mcp").read_text("direct_url.json")
    if not raw:
        return "ghidha-mcp"  # from a package index
    info = json.loads(raw)
    vcs = info.get("vcs_info")
    if vcs:
        return f"{vcs['vcs']}+{info['url']}@{vcs['commit_id']}"
    return str(info["url"])


@dataclass(frozen=True, slots=True)
class Client:
    key: str
    label: str
    path: Path
    detect: tuple[Path, ...]
    install: Callable[[Path, Launch], None]
    remove: Callable[[Path], bool]
    supports_url: bool = True

    @property
    def found(self) -> bool:
        return any(p.exists() for p in self.detect)


def _backup_and_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".ghidha-backup"))
    tmp = path.with_name(path.name + ".ghidha-tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _load_json(path: Path) -> dict[str, Any]:
    if not path.exists() or not (text := path.read_text(encoding="utf-8-sig")).strip():
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InstallError(f"{path} is not plain JSON, so it was left alone. Add the entry by hand") from exc
    if not isinstance(data, dict):
        raise InstallError(f"{path} has an unexpected shape, so it was left alone")
    return data


def _json_client(root: str, entry: Callable[[Launch], dict[str, Any]]) -> tuple[Any, Any]:
    def install(path: Path, launch: Launch) -> None:
        data = _load_json(path)
        servers = data.setdefault(root, {})
        if not isinstance(servers, dict):
            raise InstallError(f"'{root}' in {path} has an unexpected shape, so it was left alone")
        servers[NAME] = entry(launch)
        _backup_and_write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    def remove(path: Path) -> bool:
        data = _load_json(path)
        if NAME not in (data.get(root) or {}):
            return False
        del data[root][NAME]
        _backup_and_write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        return True

    return install, remove


def _stdio(launch: Launch) -> dict[str, Any]:
    return {"command": launch.command, "args": list(launch.args)}


def _entry(url_field: str, **extra: str) -> Callable[[Launch], dict[str, Any]]:
    """Most clients use the same stdio shape and differ in the name of the URL field."""

    def make(launch: Launch) -> dict[str, Any]:
        return {**extra, url_field: launch.url} if launch.url else _stdio(launch)

    return make


def _vscode_entry(launch: Launch) -> dict[str, Any]:
    return {"type": "http", "url": launch.url} if launch.url else {"type": "stdio", **_stdio(launch)}


def _codex_install(path: Path, launch: Launch) -> None:
    doc = _load_toml(path)
    servers = doc.setdefault("mcp_servers", tomlkit.table(is_super_table=True))
    table = tomlkit.table()
    if launch.url:
        table["url"] = launch.url
    else:
        table["command"], table["args"] = launch.command, list(launch.args)
        table["startup_timeout_sec"] = 60  # the first start compiles bytecode; the default is 10
    table["tool_timeout_sec"] = 120
    servers[NAME] = table
    _backup_and_write(path, tomlkit.dumps(doc))


def _codex_remove(path: Path) -> bool:
    doc = _load_toml(path)
    if NAME not in doc.get("mcp_servers", {}):
        return False
    del doc["mcp_servers"][NAME]
    _backup_and_write(path, tomlkit.dumps(doc))
    return True


def _load_toml(path: Path) -> Any:
    try:
        return tomlkit.parse(path.read_text(encoding="utf-8")) if path.exists() else tomlkit.document()
    except tomlkit.exceptions.ParseError as exc:
        raise InstallError(f"{path} is not valid TOML, so it was left alone") from exc


def _claude_code_install(path: Path, launch: Launch) -> None:
    """Claude Code rewrites its own file while running, so go through its CLI when there is one."""
    exe = shutil.which("claude")
    if exe is None:
        _json_client("mcpServers", _entry("url", type="http"))[0](path, launch)
        return
    _run([exe, "mcp", "remove", "--scope", "user", NAME], check=False)
    if launch.url:
        _run([exe, "mcp", "add", "--scope", "user", "--transport", "http", NAME, launch.url])
    else:
        _run([exe, "mcp", "add", "--scope", "user", NAME, "--", launch.command, *launch.args])


def _claude_code_remove(path: Path) -> bool:
    if exe := shutil.which("claude"):
        return _run([exe, "mcp", "remove", "--scope", "user", NAME], check=False)
    return bool(_json_client("mcpServers", _stdio)[1](path))


def _run(command: list[str], *, check: bool = True) -> bool:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=60)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InstallError(f"Could not run {Path(command[0]).name}: {exc}") from exc
    if check and done.returncode != 0:
        raise InstallError((done.stderr or done.stdout).strip()[:300] or "the command failed")
    return done.returncode == 0


def clients(home: Path | None = None, env: dict[str, str] | None = None, platform: str = sys.platform) -> list[Client]:
    home, env = home or Path.home(), dict(os.environ) if env is None else env
    if platform == "win32":
        roaming = Path(env.get("APPDATA") or home / "AppData" / "Roaming")
        local = Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local")
        desktop, code = roaming / "Claude", roaming / "Code" / "User"
        # The Microsoft Store build of Claude keeps its files in a package folder.
        store = next(iter(sorted((local / "Packages").glob("Claude_*"))), None) if local.exists() else None
        if store and not desktop.exists():
            desktop = store / "LocalCache" / "Roaming" / "Claude"
    elif platform == "darwin":
        support = home / "Library" / "Application Support"
        desktop, code = support / "Claude", support / "Code" / "User"
    else:
        config = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
        desktop, code = config / "Claude", config / "Code" / "User"
    codex = Path(env.get("CODEX_HOME") or home / ".codex")

    def json_client(
        key: str, label: str, path: Path, detect: Path, entry: Callable[[Launch], dict[str, Any]],
        root: str = "mcpServers", supports_url: bool = True,
    ) -> Client:  # fmt: skip
        install, remove = _json_client(root, entry)
        return Client(key, label, path, (detect,), install, remove, supports_url)

    return [
        Client(
            "claude-code",
            "Claude Code",
            home / ".claude.json",
            (home / ".claude.json", home / ".claude"),
            _claude_code_install,
            _claude_code_remove,
        ),
        json_client(
            "claude-desktop",
            "Claude Desktop",
            desktop / "claude_desktop_config.json",
            desktop,
            _stdio,
            supports_url=False,
        ),
        Client("codex", "Codex", codex / "config.toml", (codex,), _codex_install, _codex_remove),
        json_client("cursor", "Cursor", home / ".cursor" / "mcp.json", home / ".cursor", _entry("url")),
        json_client("vscode", "VS Code (Copilot)", code / "mcp.json", code, _vscode_entry, root="servers"),
        json_client(
            "windsurf",
            "Windsurf",
            home / ".codeium" / "windsurf" / "mcp_config.json",
            home / ".codeium" / "windsurf",
            _entry("serverUrl"),
        ),
        json_client("gemini", "Gemini CLI", home / ".gemini" / "settings.json", home / ".gemini", _entry("httpUrl")),
    ]


def snippet(launch: Launch) -> str:
    """For any other MCP client."""
    entry = {"url": launch.url} if launch.url else _stdio(launch)
    return json.dumps({"mcpServers": {NAME: entry}}, indent=2)
