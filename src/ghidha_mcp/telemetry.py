"""JSON logs to stderr (stdout belongs to the stdio protocol), metrics, and Azure Monitor export."""

from __future__ import annotations

import json
import logging
import re
import sys
from typing import Any

from opentelemetry import metrics

from ghidha_mcp.settings import Settings

_meter = metrics.get_meter("ghidha_mcp")
web_fetch_total = _meter.create_counter("web_fetch_total", description="Page fetches by tier and outcome")
web_credits_used = _meter.create_counter("web_credits_used")
web_cache_total = _meter.create_counter("web_cache_total", description="hit=true/false; ratio = hits / all")
web_injection_blocked_total = _meter.create_counter("web_injection_blocked_total")
watch_pages_total = _meter.create_counter("watch_pages_total", description="Watched pages by outcome")
candidates_sent_total = _meter.create_counter("candidates_sent_total", description="By result")
tool_calls_total = _meter.create_counter("tool_calls_total", description="By tool and outcome code")
candidates_waiting = _meter.create_gauge("candidates_waiting", description="Reports GHIDHA has not accepted yet")
change_brief_total = _meter.create_counter("change_brief_total", description="By written_by: azure-openai, diff-only")
model_claims_total = _meter.create_counter("model_claims_total", description="kind=brief|currency, kept=true|false")
currency_verdict_total = _meter.create_counter("currency_verdict_total", description="By verdict")
prompt_shields_total = _meter.create_counter("prompt_shields_total", description="By result; unavailable = not checked")
breaker_open_total = _meter.create_counter("breaker_open_total", description="Firecrawl circuit breaker opened")
http_refused_total = _meter.create_counter("http_refused_total", description="By status: 401, 403, 413, 421")
secrets_scrubbed_total = _meter.create_counter("secrets_scrubbed_total", description="Secrets caught in log lines")
credit_counter_errors = _meter.create_counter("credit_counter_errors_total")

_SECRETS = re.compile(
    r"(fc-)[A-Za-z0-9]{8,}|(Bearer\s+)[\w.~+/=-]+|(eyJ)[\w-]{6,}\.[\w-]+\.[\w-]+",
    re.IGNORECASE,
)
_STANDARD = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime", "taskName"}


def scrub(text: str) -> str:
    clean, found = _SECRETS.subn(lambda m: next(g for g in m.groups() if g) + "[redacted]", text)
    if found:
        secrets_scrubbed_total.add(found)
    return clean


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        entry |= {k: v for k, v in record.__dict__.items() if k not in _STANDARD}
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return scrub(json.dumps(entry, ensure_ascii=False, default=str))


def configure(settings: Settings) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(settings.log_level)
    for noisy in ("azure", "httpx", "httpcore", "mcp.server.lowlevel"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if settings.applicationinsights_connection_string:
        from azure.identity import ManagedIdentityCredential
        from azure.monitor.opentelemetry import configure_azure_monitor

        # Also installs the tracer provider that the MCP SDK's built-in spans use.
        configure_azure_monitor(
            connection_string=settings.applicationinsights_connection_string,
            credential=ManagedIdentityCredential(client_id=settings.azure_client_id),
            logger_name="ghidha_mcp",
        )
