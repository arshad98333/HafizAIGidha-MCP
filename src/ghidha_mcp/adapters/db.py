"""One small async SQL interface over PostgreSQL (Azure) and SQLite (laptop).

Queries use PostgreSQL's `$1` placeholders. Values are str, int, None or datetime.
"""

from __future__ import annotations

import asyncio
import re
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

Row = Mapping[str, Any]
Value = str | int | datetime | None

_PLACEHOLDER = re.compile(r"\$(\d+)")


class Session(Protocol):
    async def fetch(self, sql: str, *args: Value) -> list[Row]: ...


class Database(Session, Protocol):
    skip_locked: str
    dialect: str

    def transaction(self) -> AbstractAsyncContextManager[Session]: ...
    async def script(self, sql: str) -> None: ...
    async def close(self) -> None: ...


class SqliteDatabase:
    skip_locked = ""
    dialect = "sqlite"

    def __init__(self, connection: Any) -> None:
        self._c = connection
        self._lock = asyncio.Lock()  # one connection: statements of two transactions must not interleave

    @classmethod
    async def open(cls, path: Path) -> SqliteDatabase:
        import aiosqlite

        path.parent.mkdir(parents=True, exist_ok=True)
        # autocommit mode; several AI tools may run this server at once, so wait for locks
        c = await aiosqlite.connect(path, isolation_level=None, timeout=15)
        c.row_factory = aiosqlite.Row
        await c.execute("PRAGMA journal_mode=WAL")
        await c.execute("PRAGMA foreign_keys=ON")
        return cls(c)

    async def _run(self, sql: str, args: tuple[Value, ...]) -> list[Row]:
        # Plain "?" marks, one per use: Python 3.14 rejects numbered marks with a sequence.
        order = [int(n) - 1 for n in _PLACEHOLDER.findall(sql)]
        values = [a.astimezone(UTC).isoformat(timespec="microseconds") if isinstance(a, datetime) else a for a in args]
        async with self._c.execute(_PLACEHOLDER.sub("?", sql), [values[i] for i in order]) as cursor:
            return [dict(r) for r in await cursor.fetchall()]

    async def fetch(self, sql: str, *args: Value) -> list[Row]:
        async with self._lock:
            return await self._run(sql, args)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Session]:
        async with self._lock:
            await self._c.execute("BEGIN IMMEDIATE")
            try:
                yield _SqliteSession(self)
            except BaseException:
                await self._c.execute("ROLLBACK")
                raise
            await self._c.execute("COMMIT")

    async def script(self, sql: str) -> None:
        async with self._lock:
            await self._c.executescript(sql)

    async def close(self) -> None:
        await self._c.close()


class _SqliteSession:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    async def fetch(self, sql: str, *args: Value) -> list[Row]:
        return await self._db._run(sql, args)


class PostgresDatabase:
    skip_locked = "FOR UPDATE SKIP LOCKED"
    dialect = "postgres"

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    @classmethod
    async def open(
        cls,
        *,
        host: str,
        database: str,
        user: str,
        password: Callable[[], Awaitable[str]] | str,
        tls: bool = True,
    ) -> PostgresDatabase:
        import asyncpg

        # asyncpg calls `password` for each new connection, so an expired Entra token is never reused.
        pool = await asyncpg.create_pool(
            host=host, database=database, user=user, password=password,
            ssl=ssl.create_default_context() if tls else False,
            min_size=1, max_size=8, command_timeout=15, timeout=20, max_inactive_connection_lifetime=300,
        )  # fmt: skip
        return cls(pool)

    async def fetch(self, sql: str, *args: Value) -> list[Row]:
        return [dict(r) for r in await self._pool.fetch(sql, *args)]

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Session]:
        async with self._pool.acquire() as c, c.transaction():
            yield _PostgresSession(c)

    async def script(self, sql: str) -> None:
        # The lock stops replicas that start together from migrating at the same time.
        async with self._pool.acquire() as c, c.transaction():
            await c.execute("SELECT pg_advisory_xact_lock(712026)")
            await c.execute(sql)

    async def close(self) -> None:
        await self._pool.close()


class _PostgresSession:
    def __init__(self, connection: Any) -> None:
        self._c = connection

    async def fetch(self, sql: str, *args: Value) -> list[Row]:
        return [dict(r) for r in await self._c.fetch(sql, *args)]
