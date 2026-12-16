"""Server ömrü boyunca paylaşılan nesneler (bağlantı havuzu, katalog, guard)."""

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
            raise RuntimeError("Veritabanı havuzu hazır değil (server başlatılmadı).")
        return self.pool

    @property
    def schema(self) -> Catalog:
        if self.catalog is None:
            raise RuntimeError("Şema kataloğu hazır değil (server başlatılmadı).")
        return self.catalog

    @property
    def sql_guard(self) -> SqlGuard:
        if self.guard is None:
            raise RuntimeError("SQL guard hazır değil (server başlatılmadı).")
        return self.guard


def runtime_of(ctx: Context[Runtime]) -> Runtime:
    return ctx.request_context.lifespan_context
