"""Objects shared for the lifetime of the server (connection pool, catalog, guard)."""

from __future__ import annotations

from dataclasses import dataclass

import asyncpg
from mcp.server.mcpserver import Context

from opsgate.catalog import Catalog
from opsgate.config import Settings
from opsgate.security.sql_guard import SqlGuard


@dataclass
class Runtime:
    settings: Settings
    pool: asyncpg.Pool | None = None
    catalog: Catalog | None = None
    guard: SqlGuard | None = None

    @property
    def db(self) -> asyncpg.Pool:
        if self.pool is None:
            raise RuntimeError("Database pool is not ready (server not started).")
        return self.pool

    @property
    def schema(self) -> Catalog:
        if self.catalog is None:
            raise RuntimeError("Schema catalog is not ready (server not started).")
        return self.catalog

    @property
    def sql_guard(self) -> SqlGuard:
        if self.guard is None:
            raise RuntimeError("SQL guard is not ready (server not started).")
        return self.guard


def runtime_of(ctx: Context[Runtime]) -> Runtime:
    return ctx.request_context.lifespan_context
