"""Veritabanı erişimi: bağlantı havuzu ve salt okuma sorgu çalıştırma."""

from __future__ import annotations

import datetime as dt
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from opsgate.config import Settings

DISPLAY_TZ = ZoneInfo("Europe/Istanbul")

type JsonValue = bool | int | float | str | list[JsonValue] | dict[str, JsonValue] | None


async def create_pool(settings: Settings) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        settings.database_url,
        min_size=1,
        max_size=settings.pool_max_size,
        server_settings={
            "application_name": "opsgate-mcp",
            "search_path": settings.db_schema,
            "timezone": "Europe/Istanbul",
        },
    )


@dataclass(frozen=True)
class QueryOutcome:
    columns: list[str]
    rows: list[list[JsonValue]]
    duration_ms: int


async def run_readonly(pool: asyncpg.Pool, sql: str, *args: Any, timeout_ms: int) -> QueryOutcome:
    """Sorguyu salt okuma işlemi içinde, işlem düzeyinde zaman aşımıyla çalıştırır.

    Rol zaten varsayılan olarak salt okumadır; burada işlemi ayrıca READ ONLY açmak,
    rol ayarı yanlışlıkla değişse bile yazmayı engeller.
    """
    started = time.perf_counter()
    async with pool.acquire() as conn, conn.transaction(readonly=True):
        await conn.execute(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
        stmt = await conn.prepare(sql)
        columns = [attr.name for attr in stmt.get_attributes()]
        records = await stmt.fetch(*args)
    duration_ms = round((time.perf_counter() - started) * 1000)
    rows = [[to_jsonable(value) for value in record.values()] for record in records]
    return QueryOutcome(columns=columns, rows=rows, duration_ms=duration_ms)


def to_jsonable(value: Any) -> JsonValue:
    """PostgreSQL değerlerini JSON'a ve LLM'e uygun sade tiplere çevirir."""
    match value:
        case None | bool() | int() | float() | str():
            return value
        case Decimal():
            return int(value) if value == value.to_integral_value() else float(value)
        case dt.datetime() if value.tzinfo is not None:
            # asyncpg timestamptz'yi UTC döndürür; SQL tarafındaki hesaplar (date_trunc vb.) ise
            # oturum saat dilimindedir. Tutarlılık için LLM'e İstanbul saatiyle gösteriyoruz.
            return value.astimezone(DISPLAY_TZ).isoformat()
        case dt.datetime() | dt.date() | dt.time():
            return value.isoformat()
        case dt.timedelta():
            return str(value)
        case uuid.UUID():
            return str(value)
        case bytes() | bytearray() | memoryview():
            return f"<ikili veri, {len(value)} bayt>"
        case list() | tuple():
            return [to_jsonable(v) for v in value]
        case dict():
            return {str(k): to_jsonable(v) for k, v in value.items()}
        case _:
            return str(value)


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'
