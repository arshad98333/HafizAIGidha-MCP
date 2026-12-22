"""URL guard. Every URL passes `check` before any network call, and `check_final` after redirects."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import idna

from ghidha_mcp.allowlist import Allowlist
from ghidha_mcp.errors import BlockedUrl
from ghidha_mcp.models import Jurisdiction, Tier

# urlsplit() silently drops tabs and newlines and browsers read "\" as "/", so refuse them up front.
_UNSAFE = re.compile(r"[\x00-\x20\x7f-\x9f\\\u200b-\u200f\u2028-\u202e\u2060\ufeff]")
_LABEL = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)")
MAX_URL = 2048


@dataclass(frozen=True, slots=True)
class Target:
    url: str
    host: str
    tier: Tier
    jurisdiction: Jurisdiction


class UrlGuard:
    def __init__(self, allowlist: Allowlist, *, resolve_dns: bool = False) -> None:
        self._allowlist = allowlist
        self._resolve_dns = resolve_dns

    def check(self, url: str) -> Target:
        """Return the canonical, allowlisted form of `url` or raise BlockedUrl. Makes no network call."""
        if not url or len(url) > MAX_URL or _UNSAFE.search(url):
            raise BlockedUrl("The URL is empty, too long, or contains spaces, backslashes or control characters.")
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError as exc:
            raise BlockedUrl("The URL cannot be parsed.") from exc
        if parts.scheme != "https":
            raise BlockedUrl("Only https:// URLs are allowed.")
        if "@" in parts.netloc:
            raise BlockedUrl("URLs with a user name or password are not allowed.")
        if port not in (None, 443):
            raise BlockedUrl("Only the default https port is allowed.")
        host = self._normalise_host(parts.hostname or "")
        entry = self._allowlist.find(host)
        if entry is None:
            raise BlockedUrl(
                f"{host} is not on the official-source allowlist. News, vendor and unknown sites are refused. "
                "Call list_watched_sources to see the allowed hosts."
            )
        canonical = urlunsplit(("https", host, parts.path or "/", parts.query, ""))
        return Target(canonical, host, entry.tier, entry.jurisdiction)

    def check_final(self, requested: Target, final_url: str | None) -> Target:
        """Judge where the fetch ended up. The less trusted of the two tiers applies."""
        if not final_url:
            raise BlockedUrl("The fetch service did not say where the request ended, so the page was discarded.")
        final = self.check(final_url)
        tier = Tier.B if Tier.B in (requested.tier, final.tier) else Tier.A
        return Target(final.url, final.host, tier, final.jurisdiction)

    async def check_dns(self, target: Target) -> None:
        """Refuse hosts that resolve to internal addresses. Matters when Firecrawl runs in our own network."""
        if not self._resolve_dns:
            return
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(target.host, 443, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise BlockedUrl(f"{target.host} does not resolve.") from exc
        if not infos or any(not ipaddress.ip_address(i[4][0]).is_global for i in infos):
            raise BlockedUrl(f"{target.host} resolves to a non-public address.")

    @staticmethod
    def _normalise_host(raw: str) -> str:
        host = raw.lower().removesuffix(".")
        if not host or "%" in host:
            raise BlockedUrl("The URL has no valid host name.")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise BlockedUrl("IP addresses are not allowed; use the regulator's host name.")
        try:
            # Punycode form, so a Cyrillic or full-width look-alike can never equal an allowlisted name.
            host = host if host.isascii() else idna.encode(host).decode("ascii")
        except idna.IDNAError as exc:
            raise BlockedUrl("The host name is not valid.") from exc
        labels = host.split(".")
        if len(labels) < 2 or not all(_LABEL.fullmatch(label) for label in labels):
            raise BlockedUrl("The host name is not valid.")
        return host
