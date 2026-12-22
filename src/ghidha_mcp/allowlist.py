"""The versioned allowlist: which hosts may be read, how far they are trusted, what is watched."""

from __future__ import annotations

import json
from importlib.resources import files
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, field_validator

from ghidha_mcp.models import Jurisdiction, Source, Tier


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str
    tier: Tier
    jurisdiction: Jurisdiction
    subdomains: list[str] = ["www"]
    watch: list[str] = []

    @field_validator("host")
    @classmethod
    def _bare_lowercase(cls, v: str) -> str:
        if v != v.lower() or "/" in v or ":" in v or v.startswith("www."):
            raise ValueError("host must be a bare lower-case domain without www, scheme, port or path")
        return v

    def matches(self, host: str) -> bool:
        return host == self.host or host in {f"{s}.{self.host}" for s in self.subdomains}


class Allowlist(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str
    entries: list[Entry]
    read_instead: dict[str, str] = {}
    expect: dict[str, list[str]] = {}
    render: list[str] = []
    not_watched: list[str] = []

    def better(self, url: str) -> str:
        """The page to read when the corpus cites `url`. Case and a trailing slash do not matter."""
        table = {k.lower().rstrip("/"): v for k, v in self.read_instead.items()}
        return table.get(url.lower().rstrip("/"), url)

    def lacks_expected(self, url: str, text: str) -> bool:
        words = self.expect.get(url)
        return bool(words) and not any(w.casefold() in text.casefold() for w in words or [])

    def find(self, host: str) -> Entry | None:
        return next((e for e in self.entries if e.matches(host)), None)

    def tier_a_hosts(self, jurisdictions: list[Jurisdiction]) -> list[str]:
        # GSO standards apply in every member state, so they are always in scope.
        wanted = {*jurisdictions, Jurisdiction.GSO}
        return [e.host for e in self.entries if e.tier is Tier.A and e.jurisdiction in wanted]

    def watched(self) -> list[Source]:
        return [Source(url=u, jurisdiction=e.jurisdiction) for e in self.entries for u in e.watch]


def _config_text(name: str) -> str:
    return files("ghidha_mcp").joinpath("config", name).read_text(encoding="utf-8")


def load_allowlist(path: Path | None = None) -> Allowlist:
    text = path.read_text(encoding="utf-8") if path else _config_text("allowlist.yaml")
    return Allowlist.model_validate(yaml.safe_load(text))


def seed_sources() -> list[Source]:
    """Corpus key to URL map taken from GHIDHA corpus 2026.12.21; used until GHIDHA serves the live one."""
    return [Source.model_validate(s) for s in json.loads(_config_text("sources.seed.json"))["sources"]]
