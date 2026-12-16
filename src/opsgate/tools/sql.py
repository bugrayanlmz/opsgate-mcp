from __future__ import annotations

import logging
from typing import Annotated

import asyncpg
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from opsgate.db import run_readonly
from opsgate.formatting import DATA_NOTICE, markdown_table, tool_result
from opsgate.models import QueryResult
from opsgate.runtime import Runtime, runtime_of
from opsgate.security.sql_guard import SqlRejected

log = logging.getLogger(__name__)

RUN_SQL_DESCRIPTION = """\
Şirket veritabanında tek bir salt okuma SELECT sorgusu çalıştırır (PostgreSQL).

Ne zaman: list_tables ve describe_table ile tabloları/kolonları öğrendikten sonra,
soruyu cevaplamak için veri gerektiğinde.
Kurallar:
- Yalnızca tek bir SELECT. WITH (CTE), JOIN, alt sorgu ve window fonksiyonları serbest.
  INSERT/UPDATE/DELETE/DDL reddedilir.
- Yalnızca shop şemasındaki tablolar. Sistem katalogları ve pg_* fonksiyonları kapalı.
- Sonuç en fazla max_rows satırdır. Ham satır listelemek yerine GROUP BY ile toplulaştırın.
- SELECT * yerine gereken kolonları yazın; bazı kişisel veri kolonları kapalıdır.
- Ciro, aktif müşteri, iade oranı gibi terimlerin şirket tanımı glossary://terms kaynağındadır.
Zaman dilimi Europe/Istanbul, tutarlar TL'dir.\
"""


async def run_sql_query(
    sql: Annotated[str, Field(description="Çalıştırılacak tek SELECT sorgusu (PostgreSQL sözdizimi).")],
    ctx: Context[Runtime],
    max_rows: Annotated[
        int | None,
        Field(ge=1, description="Döndürülecek en fazla satır (varsayılan 100, üst sınır 1000)."),
    ] = None,
) -> Annotated[CallToolResult, QueryResult]:
    rt = runtime_of(ctx)
    try:
        query = rt.sql_guard.check(sql, max_rows=max_rows or rt.settings.default_max_rows)
    except SqlRejected as e:
        log.info("SQL reddedildi: %s", e)
        raise ToolError(f"Sorgu reddedildi: {e}") from e

    try:
        outcome = await run_readonly(rt.db, query.sql, timeout_ms=rt.settings.statement_timeout_ms)
    except asyncpg.QueryCanceledError as e:
        raise ToolError(
            f"Sorgu {rt.settings.statement_timeout_ms} ms süre sınırını aştı. "
            "Tarih aralığını daraltın, filtre ekleyin veya toplulaştırın."
        ) from e
    except asyncpg.InsufficientPrivilegeError as e:
        raise ToolError(
            f"Yetki hatası: {e}. Bazı kişisel veri kolonları (ör. customers.tckn) bu role kapalıdır; "
            "SELECT * yerine describe_table'da listelenen kolonları açıkça yazın."
        ) from e
    except (asyncpg.UndefinedColumnError, asyncpg.UndefinedTableError) as e:
        raise ToolError(f"PostgreSQL hatası: {e}. Doğru adlar için describe_table kullanın.") from e
    except asyncpg.PostgresError as e:
        hint = getattr(e, "hint", None)
        raise ToolError(f"PostgreSQL hatası: {e}." + (f" İpucu: {hint}" if hint else "")) from e
    except (OSError, asyncpg.InterfaceError) as e:
        raise ToolError("Veritabanına şu anda ulaşılamıyor.") from e

    truncated = len(outcome.rows) > query.max_rows
    rows = outcome.rows[: query.max_rows]
    result = QueryResult(
        sql=query.sql,
        columns=outcome.columns,
        rows=rows,
        row_count=len(rows),
        truncated=truncated,
        duration_ms=outcome.duration_ms,
    )

    summary = f"{len(rows)} satır ({outcome.duration_ms} ms)."
    if truncated:
        summary += (
            f" Sonuç {query.max_rows} satırda kesildi; daha fazla satır var. "
            "Toplulaştırın, filtreleyin veya max_rows'u artırın."
        )
    text = "\n\n".join(
        [summary, DATA_NOTICE, markdown_table(outcome.columns, rows), f"Çalıştırılan SQL:\n```sql\n{query.sql}\n```"]
    )
    return tool_result(text, result)


def register(server: MCPServer[Runtime]) -> None:
    server.add_tool(
        run_sql_query,
        title="SQL sorgusu çalıştır (salt okuma)",
        description=RUN_SQL_DESCRIPTION,
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False, idempotent_hint=True),
    )
