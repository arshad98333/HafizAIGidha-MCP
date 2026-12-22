"""Failures the server anticipates. Tools turn them into `isError: true` results the model can act on."""

from __future__ import annotations


class GhidhaError(Exception):
    """Base class. `code` is stable and goes into metrics; the message is written for the calling model."""

    code = "error"


class BlockedUrl(GhidhaError):
    code = "blocked_url"


class InvalidInput(GhidhaError):
    code = "invalid_input"


class NotFound(GhidhaError):
    code = "not_found"


class Forbidden(GhidhaError):
    code = "forbidden"


class CreditsExhausted(GhidhaError):
    code = "credits_exhausted"


class PromptInjection(GhidhaError):
    code = "prompt_injection"


class PageUnusable(GhidhaError):
    """The site answered, but not with a page worth storing (HTTP error, empty body)."""

    code = "page_unusable"


class WebUnavailable(GhidhaError):
    """Firecrawl is down, slow, rate limited or switched off."""

    code = "web_unavailable"


class CorpusUnavailable(GhidhaError):
    code = "corpus_unavailable"
