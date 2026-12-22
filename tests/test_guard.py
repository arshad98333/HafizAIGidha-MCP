import pytest

from evals import golden
from ghidha_mcp.allowlist import load_allowlist, seed_sources
from ghidha_mcp.errors import BlockedUrl
from ghidha_mcp.guard import UrlGuard
from ghidha_mcp.models import Tier

GUARD = UrlGuard(load_allowlist())
BLOCKED = [c["target"] for c in golden.load() if c["suite"] == "blocked_urls"]


@pytest.mark.parametrize(
    "url",
    [
        *BLOCKED,
        "",
        "https://",
        "https://www.sfda.gov.sa/a b",
        "https://sfda.gov.sa/\n",
        "https://sfda.gov.sa/" + "a" * 2100,
    ],
)
def test_fetch_rejects_private_metadata_and_lookalike_addresses(url: str) -> None:
    with pytest.raises(BlockedUrl):
        GUARD.check(url)


@pytest.mark.parametrize(
    ("url", "canonical"),
    [
        ("https://sfda.gov.sa", "https://sfda.gov.sa/"),
        ("https://WWW.SFDA.gov.sa/en#top", "https://www.sfda.gov.sa/en"),
        ("https://sfda.gov.sa.:443/x?a=1", "https://sfda.gov.sa/x?a=1"),
    ],
)
def test_allowed_urls_are_made_canonical(url: str, canonical: str) -> None:
    assert GUARD.check(url).url == canonical


def test_every_seed_and_watched_url_is_allowed() -> None:
    allowlist = load_allowlist()
    for s in seed_sources() + allowlist.watched():
        GUARD.check(s.url)
    assert all(GUARD.check(s.url).tier is Tier.A for s in allowlist.watched())


def test_redirect_is_judged_by_where_it_lands() -> None:
    start = GUARD.check("https://www.sfda.gov.sa/en")
    assert GUARD.check_final(start, "https://sfda.gov.sa/en/new").url == "https://sfda.gov.sa/en/new"
    assert GUARD.check_final(start, "https://www.ecolex.org/x").tier is Tier.B
    for bad in ("https://evil.com/", "http://www.sfda.gov.sa/en", None, ""):
        with pytest.raises(BlockedUrl):
            GUARD.check_final(start, bad)


@pytest.mark.parametrize(("address", "ok"), [("10.0.0.4", False), ("169.254.169.254", False), ("8.8.8.8", True)])
async def test_dns_check_refuses_internal_addresses(monkeypatch, address: str, ok: bool) -> None:
    import asyncio

    async def fake(*_a, **_k):
        return [(2, 1, 6, "", (address, 443))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fake)
    guard = UrlGuard(load_allowlist(), resolve_dns=True)
    target = guard.check("https://sfda.gov.sa/")
    if ok:
        await guard.check_dns(target)
    else:
        with pytest.raises(BlockedUrl):
            await guard.check_dns(target)


def test_better_sources_are_official_and_expected_words_belong_to_known_pages() -> None:
    a = load_allowlist()
    assert all(GUARD.check(u).tier is Tier.A for u in a.read_instead.values())
    canonical = {GUARD.check(u).url for u in [*a.read_instead, *a.read_instead.values(), *(s.url for s in a.watched())]}
    assert set(a.expect) <= canonical, "an `expect` entry that matches no page checks nothing"
    assert a.better("https://www.SFDA.gov.sa/en/") == "https://www.sfda.gov.sa/en/regulations"
    assert a.better("https://www.gso.org.sa/") == "https://www.gso.org.sa/"
