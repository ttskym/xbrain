from __future__ import annotations

import hashlib
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from pgvector.psycopg import register_vector_async
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


class Database:
    """Async PostgreSQL connection pool wrapper with pgvector registration."""

    def __init__(self, dsn: str, min_size: int = 1, max_size: int = 10) -> None:
        self.dsn = dsn
        self.pool = AsyncConnectionPool(
            conninfo=dsn,
            min_size=min_size,
            max_size=max_size,
            open=False,
            configure=self._configure_conn,
            kwargs={"row_factory": dict_row},
        )

    @staticmethod
    async def _configure_conn(conn: Any) -> None:
        try:
            await register_vector_async(conn)
        except ValueError:
            await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            await conn.commit()
            await register_vector_async(conn)

    async def open(self) -> None:
        """Open the underlying async connection pool."""
        await self.pool.open()

    async def close(self) -> None:
        """Close the underlying async connection pool."""
        await self.pool.close()

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        """Yield a pooled async connection."""
        async with self.pool.connection() as conn:
            yield conn

    async def execute(self, query: str, params: tuple[Any, ...] | dict[str, Any] = ()) -> None:
        """Execute a statement without returning rows."""
        async with self.pool.connection() as conn:
            await conn.execute(query, params)

    async def fetchone(self, query: str, params: tuple[Any, ...] | dict[str, Any] = ()) -> dict[str, Any] | None:
        """Execute a query and return a single dict row or None."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(query, params)
            return await cur.fetchone()

    async def fetchall(self, query: str, params: tuple[Any, ...] | dict[str, Any] = ()) -> list[dict[str, Any]]:
        """Execute a query and return all dict rows."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(query, params)
            return await cur.fetchall()

    async def ensure_schema(self, sql_path: Path) -> None:
        """Apply DDL script at `sql_path` to the database."""
        ddl = sql_path.read_text(encoding="utf-8")
        async with self.pool.connection() as conn:
            await conn.execute(ddl)

    async def run_migrations(self, base_sql_path: Path, migrations_dir: Path | None = None) -> list[str]:
        """Apply base DDL and ordered incremental SQL migrations tracked in `schema_migrations`."""
        if base_sql_path.is_file():
            await self.ensure_schema(base_sql_path)

        async with self.pool.connection() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version     TEXT PRIMARY KEY,
                    filename    TEXT NOT NULL,
                    checksum    TEXT NOT NULL,
                    applied_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cur = await conn.execute("SELECT version FROM schema_migrations")
            rows = await cur.fetchall()
            applied = {str(r["version"]) for r in rows if isinstance(r, dict) and r.get("version")}

            newly_applied: list[str] = []
            if migrations_dir is None or not migrations_dir.is_dir():
                return newly_applied

            for mig_file in sorted(migrations_dir.glob("*.sql")):
                version = mig_file.stem
                if version in applied:
                    continue
                sql_text = mig_file.read_text(encoding="utf-8")
                checksum = hashlib.sha256(sql_text.encode("utf-8")).hexdigest()
                async with conn.transaction():
                    await conn.execute(sql_text)
                    await conn.execute(
                        """
                        INSERT INTO schema_migrations (version, filename, checksum)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (version) DO NOTHING
                        """,
                        (version, mig_file.name, checksum),
                    )
                newly_applied.append(version)
            return newly_applied
