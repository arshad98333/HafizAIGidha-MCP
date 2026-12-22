"""All SQL. Every read of tenant data filters by tenant; the audit log only grows."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel

from ghidha_mcp.adapters.db import Database, Row, Session
from ghidha_mcp.models import (
    ChangeBrief,
    FreshnessStatus,
    Jurisdiction,
    PageChange,
    Principal,
    Snapshot,
    Source,
    now,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
  tenant_id TEXT NOT NULL, web_key TEXT NOT NULL, content_hash TEXT NOT NULL, compare_hash TEXT NOT NULL,
  url TEXT NOT NULL, final_url TEXT NOT NULL, tier TEXT NOT NULL, jurisdiction TEXT NOT NULL,
  title TEXT NOT NULL, http_status INTEGER NOT NULL, fetched_at TIMESTAMPTZ NOT NULL,
  last_seen_at TIMESTAMPTZ NOT NULL, user_id TEXT NOT NULL, client_id TEXT NOT NULL,
  request_id TEXT NOT NULL, chars INTEGER NOT NULL, screened_by TEXT NOT NULL,
  PRIMARY KEY (tenant_id, web_key));
CREATE INDEX IF NOT EXISTS snapshots_latest ON snapshots (tenant_id, url, last_seen_at DESC);
CREATE INDEX IF NOT EXISTS snapshots_hash ON snapshots (tenant_id, content_hash);
CREATE TABLE IF NOT EXISTS watch_baselines (
  tenant_id TEXT NOT NULL, url TEXT NOT NULL, web_key TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (tenant_id, url));
CREATE TABLE IF NOT EXISTS watch_runs (
  handle TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, user_id TEXT NOT NULL, client_id TEXT NOT NULL,
  auto_report INTEGER NOT NULL, created_at TIMESTAMPTZ NOT NULL);
CREATE TABLE IF NOT EXISTS watch_items (
  handle TEXT NOT NULL REFERENCES watch_runs (handle), url TEXT NOT NULL, jurisdiction TEXT NOT NULL,
  citation_keys TEXT NOT NULL, state TEXT NOT NULL, lease_until TIMESTAMPTZ, attempts INTEGER NOT NULL,
  baseline_key TEXT, status TEXT, new_key TEXT, diff TEXT, brief TEXT, detail TEXT, finished_at TIMESTAMPTZ,
  PRIMARY KEY (handle, url));
CREATE INDEX IF NOT EXISTS watch_items_open ON watch_items (state, lease_until);
CREATE INDEX IF NOT EXISTS watch_items_new_key ON watch_items (new_key);
CREATE TABLE IF NOT EXISTS candidates (
  idempotency_key TEXT NOT NULL, tenant_id TEXT NOT NULL, web_key TEXT NOT NULL, body TEXT NOT NULL,
  state TEXT NOT NULL, attempts INTEGER NOT NULL, next_attempt_at TIMESTAMPTZ NOT NULL, last_error TEXT,
  created_at TIMESTAMPTZ NOT NULL, sent_at TIMESTAMPTZ, PRIMARY KEY (tenant_id, idempotency_key));
CREATE INDEX IF NOT EXISTS candidates_due ON candidates (state, next_attempt_at);
CREATE TABLE IF NOT EXISTS audit_log (
  id TEXT PRIMARY KEY, at TIMESTAMPTZ NOT NULL, action TEXT NOT NULL, tenant_id TEXT NOT NULL,
  user_id TEXT NOT NULL, client_id TEXT NOT NULL, url TEXT, final_url TEXT, content_hash TEXT,
  request_id TEXT, outcome TEXT NOT NULL, detail TEXT);
CREATE INDEX IF NOT EXISTS audit_log_at ON audit_log (tenant_id, at);
"""
_APPEND_ONLY = {
    "sqlite": """
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
""",
    "postgres": """
CREATE OR REPLACE FUNCTION audit_append_only() RETURNS trigger LANGUAGE plpgsql AS
  $f$ BEGIN RAISE EXCEPTION 'audit_log is append-only'; END $f$;
CREATE OR REPLACE TRIGGER audit_no_change BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log
  FOR EACH STATEMENT EXECUTE FUNCTION audit_append_only();
""",
}

LEASE = timedelta(minutes=12)  # longer than one page can take (waiting for a turn, two reads, shields, brief)
MAX_ATTEMPTS = 3


class WatchItem(BaseModel):
    handle: str
    source: Source
    principal: Principal
    auto_report: bool
    baseline_key: str | None
    attempts: int


class RecordedChange(BaseModel):
    source: Source
    old_key: str
    diff: str


class Repository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def migrate(self) -> None:
        schema = SCHEMA if self._db.dialect == "postgres" else SCHEMA.replace("TIMESTAMPTZ", "TEXT")
        await self._db.script(schema + _APPEND_ONLY[self._db.dialect])

    async def ping(self) -> None:
        await self._db.fetch("SELECT 1 AS ok")

    # --- snapshots ---

    async def save_snapshot(self, s: Snapshot) -> None:
        d = s.model_dump()
        columns = list(d)
        marks = ", ".join(f"${i}" for i in range(1, len(columns) + 1))
        # Column names come from the Snapshot model, not from input. A page that reverts to an older text
        # reuses that row, and last_seen_at makes it the latest again.
        await self._db.fetch(
            f"INSERT INTO snapshots ({', '.join(columns)}) VALUES ({marks}) "  # noqa: S608
            "ON CONFLICT (tenant_id, web_key) DO UPDATE SET last_seen_at = excluded.last_seen_at",
            *(str(v) if isinstance(v, str) else v for v in d.values()),
        )

    async def snapshot(self, tenant_id: str, web_key: str) -> Snapshot | None:
        return _one(
            await self._db.fetch("SELECT * FROM snapshots WHERE tenant_id = $1 AND web_key = $2", tenant_id, web_key)
        )

    async def snapshot_by_hash(self, tenant_id: str, content_hash: str) -> Snapshot | None:
        return _one(
            await self._db.fetch(
                "SELECT * FROM snapshots WHERE tenant_id = $1 AND content_hash = $2 ORDER BY last_seen_at DESC LIMIT 1",
                tenant_id,
                content_hash,
            )
        )

    async def latest_snapshot(self, tenant_id: str, url: str) -> Snapshot | None:
        return _one(
            await self._db.fetch(
                "SELECT * FROM snapshots WHERE tenant_id = $1 AND url = $2 ORDER BY last_seen_at DESC LIMIT 1",
                tenant_id,
                url,
            )
        )

    # --- baselines: the version each page is compared with ---

    async def baseline(self, tenant_id: str, url: str) -> str | None:
        rows = await self._db.fetch(
            "SELECT web_key FROM watch_baselines WHERE tenant_id = $1 AND url = $2", tenant_id, url
        )
        return str(rows[0]["web_key"]) if rows else None

    async def set_first_baseline(self, tenant_id: str, url: str, web_key: str) -> None:
        await self._db.fetch(
            "INSERT INTO watch_baselines (tenant_id, url, web_key, updated_at) VALUES ($1, $2, $3, $4) "
            "ON CONFLICT (tenant_id, url) DO NOTHING",
            tenant_id,
            url,
            web_key,
            now(),
        )

    # --- watch runs ---

    async def create_run(self, principal: Principal, sources: list[Source], *, auto_report: bool) -> str:
        handle = f"watch_{uuid.uuid4().hex}"
        async with self._db.transaction() as tx:
            await tx.fetch(
                "INSERT INTO watch_runs (handle, tenant_id, user_id, client_id, auto_report, created_at) "
                "VALUES ($1, $2, $3, $4, $5, $6)",
                handle,
                principal.tenant_id,
                principal.user_id,
                principal.client_id,
                int(auto_report),
                now(),
            )
            for s in sources:
                await tx.fetch(
                    # The baseline is fixed now, so a page retried after a crash is still compared with
                    # the version from before this run.
                    "INSERT INTO watch_items (handle, url, jurisdiction, citation_keys, state, attempts, baseline_key) "
                    "VALUES ($1, $2, $3, $4, 'pending', 0, "
                    "(SELECT web_key FROM watch_baselines WHERE tenant_id = $5 AND url = $2))",
                    handle,
                    s.url,
                    s.jurisdiction.value,
                    json.dumps(s.citation_keys),
                    principal.tenant_id,
                )
        return handle

    async def claim_item(self) -> WatchItem | None:
        """Take one open page. A page whose worker died becomes claimable when its lease ends."""
        at = now()
        rows = await self._db.fetch(
            "UPDATE watch_items SET state = 'running', lease_until = $1, attempts = attempts + 1 "  # noqa: S608
            "WHERE (handle, url) IN (SELECT handle, url FROM watch_items "
            "WHERE state = 'pending' OR (state = 'running' AND lease_until < $2) "
            f"ORDER BY attempts, handle, url LIMIT 1 {self._db.skip_locked}) RETURNING *",
            at + LEASE,
            at,
        )
        if not rows:
            return None
        item = rows[0]
        run = (await self._db.fetch("SELECT * FROM watch_runs WHERE handle = $1", item["handle"]))[0]
        return WatchItem(
            handle=item["handle"],
            source=_source(item),
            principal=Principal(
                tenant_id=run["tenant_id"],
                user_id=run["user_id"],
                client_id=run["client_id"],
                scopes=frozenset({"web.read", "web.watch"}),
            ),
            auto_report=bool(run["auto_report"]),
            baseline_key=item["baseline_key"],
            attempts=item["attempts"],
        )

    async def finish_item(self, item: WatchItem, change: PageChange) -> None:
        """Record the result and move the baseline in one transaction."""
        async with self._db.transaction() as tx:
            await tx.fetch(
                "UPDATE watch_items SET state = 'done', lease_until = NULL, status = $1, new_key = $2, diff = $3, "
                "brief = $4, detail = $5, finished_at = $6 WHERE handle = $7 AND url = $8",
                change.status.value,
                change.new_web_key,
                change.diff,
                change.brief.model_dump_json() if change.brief else None,
                change.detail,
                now(),
                item.handle,
                item.source.url,
            )
            if change.new_web_key and change.status in (FreshnessStatus.first_seen, FreshnessStatus.changed):
                await _move_baseline(tx, item.principal.tenant_id, item.source.url, change.new_web_key)

    async def release_item(self, item: WatchItem) -> None:
        await self._db.fetch(
            "UPDATE watch_items SET state = 'pending', lease_until = NULL WHERE handle = $1 AND url = $2 "
            "AND state = 'running'",
            item.handle,
            item.source.url,
        )

    async def run(self, tenant_id: str, handle: str) -> tuple[datetime, list[Row]] | None:
        runs = await self._db.fetch(
            "SELECT created_at FROM watch_runs WHERE handle = $1 AND tenant_id = $2", handle, tenant_id
        )
        if not runs:
            return None
        items = await self._db.fetch("SELECT * FROM watch_items WHERE handle = $1 ORDER BY jurisdiction, url", handle)
        return _time(runs[0]["created_at"]), items

    async def recorded_change(self, tenant_id: str, new_key: str) -> RecordedChange | None:
        rows = await self._db.fetch(
            "SELECT i.* FROM watch_items i JOIN watch_runs r ON r.handle = i.handle "
            "WHERE r.tenant_id = $1 AND i.new_key = $2 AND i.status = 'changed' ORDER BY i.finished_at DESC LIMIT 1",
            tenant_id,
            new_key,
        )
        if not rows:
            return None
        return RecordedChange(source=_source(rows[0]), old_key=rows[0]["baseline_key"], diff=rows[0]["diff"])

    async def unreported_changes(self, tenant_id: str, since: datetime) -> list[str]:
        rows = await self._db.fetch(
            "SELECT DISTINCT i.new_key FROM watch_items i JOIN watch_runs r ON r.handle = i.handle "
            "WHERE r.tenant_id = $1 AND i.status = 'changed' AND i.finished_at >= $2 AND NOT EXISTS "
            "(SELECT 1 FROM candidates c WHERE c.tenant_id = r.tenant_id AND c.web_key = i.new_key)",
            tenant_id,
            since,
        )
        return [str(r["new_key"]) for r in rows]

    # --- candidates: an outbox, so a change survives GHIDHA being down ---

    async def queue_candidate(self, tenant_id: str, idempotency_key: str, web_key: str, body: str) -> str:
        """Returns the state. Queuing the same change twice keeps the first one."""
        at = now()
        await self._db.fetch(
            "INSERT INTO candidates (idempotency_key, tenant_id, web_key, body, state, attempts, next_attempt_at, "
            "created_at) VALUES ($1, $2, $3, $4, 'queued', 0, $5, $5) "
            "ON CONFLICT (tenant_id, idempotency_key) DO NOTHING",
            idempotency_key,
            tenant_id,
            web_key,
            body,
            at,
        )
        return await self.candidate_state(tenant_id, idempotency_key)

    async def candidate_state(self, tenant_id: str, idempotency_key: str) -> str:
        rows = await self._db.fetch(
            "SELECT state FROM candidates WHERE tenant_id = $1 AND idempotency_key = $2", tenant_id, idempotency_key
        )
        return str(rows[0]["state"])

    async def candidates_waiting(self) -> int:
        rows = await self._db.fetch("SELECT count(*) AS n FROM candidates WHERE state <> 'sent'")
        return int(rows[0]["n"])

    async def due_candidates(self, limit: int = 20) -> list[Row]:
        """Push next_attempt_at forward while claiming, so two replicas do not send the same row."""
        at = now()
        return await self._db.fetch(
            "UPDATE candidates SET next_attempt_at = $1 WHERE (tenant_id, idempotency_key) IN "  # noqa: S608
            "(SELECT tenant_id, idempotency_key FROM candidates WHERE state = 'queued' AND next_attempt_at <= $2 "
            f"ORDER BY next_attempt_at LIMIT {int(limit)} {self._db.skip_locked}) RETURNING *",
            at + timedelta(minutes=2),
            at,
        )

    async def candidate_result(self, row: Row, *, error: str | None = None, permanent: bool = False) -> None:
        attempts = int(row["attempts"]) + 1
        at = now()
        state = "sent" if error is None else "failed" if permanent else "queued"
        backoff = min(timedelta(minutes=2**attempts), timedelta(hours=6))
        await self._db.fetch(
            "UPDATE candidates SET state = $1, attempts = $2, last_error = $3, next_attempt_at = $4, sent_at = $5 "
            "WHERE tenant_id = $6 AND idempotency_key = $7",
            state,
            attempts,
            error,
            at + backoff,
            at if error is None else None,
            row["tenant_id"],
            row["idempotency_key"],
        )

    # --- audit ---

    async def audit(
        self,
        principal: Principal,
        action: str,
        outcome: str,
        *,
        url: str | None = None,
        final_url: str | None = None,
        content_hash: str | None = None,
        request_id: str | None = None,
        detail: str | None = None,
    ) -> None:
        await self._db.fetch(
            "INSERT INTO audit_log (id, at, action, tenant_id, user_id, client_id, url, final_url, content_hash, "
            "request_id, outcome, detail) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)",
            uuid.uuid4().hex,
            now(),
            action,
            principal.tenant_id,
            principal.user_id,
            principal.client_id,
            url,
            final_url,
            content_hash,
            request_id,
            outcome,
            detail,
        )


async def _move_baseline(tx: Session, tenant_id: str, url: str, web_key: str) -> None:
    await tx.fetch(
        "INSERT INTO watch_baselines (tenant_id, url, web_key, updated_at) VALUES ($1, $2, $3, $4) "
        "ON CONFLICT (tenant_id, url) DO UPDATE SET web_key = excluded.web_key, updated_at = excluded.updated_at",
        tenant_id,
        url,
        web_key,
        now(),
    )


def _one(rows: list[Row]) -> Snapshot | None:
    return Snapshot.model_validate(dict(rows[0])) if rows else None


def _source(row: Row) -> Source:
    return Source(
        url=row["url"], jurisdiction=Jurisdiction(row["jurisdiction"]), citation_keys=json.loads(row["citation_keys"])
    )


def _time(value: Any) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(value)


def page_change(row: Row) -> PageChange:
    """A finished watch item as tool output (the diff is still unfenced)."""
    return PageChange(
        url=row["url"],
        jurisdiction=Jurisdiction(row["jurisdiction"]),
        status=FreshnessStatus(row["status"]),
        citation_keys=json.loads(row["citation_keys"]),
        old_web_key=row["baseline_key"],
        new_web_key=row["new_key"],
        diff=row["diff"] or "",
        brief=ChangeBrief.model_validate_json(row["brief"]) if row["brief"] else None,
        detail=row["detail"] or "",
    )
