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
Runs a single read-only SELECT query against the company database (PostgreSQL).

When: after learning the tables and columns with list_tables and describe_table,
whenever data is needed to answer the question.
Rules:
- A single SELECT only. WITH (CTEs), JOINs, subqueries and window functions are fine.
  INSERT/UPDATE/DELETE/DDL are rejected.
- Only tables in the shop schema. System catalogs and pg_* functions are blocked.
- The result has at most max_rows rows. Aggregate with GROUP BY instead of listing raw rows.
- List the columns you need instead of SELECT *; some personal data columns are hidden.
- The company's definitions of terms like revenue, active customer and return rate are in glossary://terms.
Time zone is Europe/Istanbul; amounts are in Turkish lira (TRY).\
"""


async def run_sql_query(
    sql: Annotated[str, Field(description="The single SELECT query to run (PostgreSQL syntax).")],
    ctx: Context[Runtime],
    max_rows: Annotated[
        int | None,
        Field(ge=1, description="Maximum rows to return (default 100, upper limit 1000)."),
    ] = None,
) -> Annotated[CallToolResult, QueryResult]:
    rt = runtime_of(ctx)
    try:
        query = rt.sql_guard.check(sql, max_rows=max_rows or rt.settings.default_max_rows)
    except SqlRejected as e:
        log.info("SQL rejected: %s", e)
        raise ToolError(f"Query rejected: {e}") from e

    try:
        outcome = await run_readonly(rt.db, query.sql, timeout_ms=rt.settings.statement_timeout_ms)
    except asyncpg.QueryCanceledError as e:
        raise ToolError(
            f"The query exceeded the {rt.settings.statement_timeout_ms} ms time limit. "
            "Narrow the date range, add filters or aggregate."
        ) from e
    except asyncpg.InsufficientPrivilegeError as e:
        raise ToolError(
            f"Permission error: {e}. Some personal data columns (e.g. customers.tckn) are hidden from this role; "
            "instead of SELECT *, list the columns shown by describe_table explicitly."
        ) from e
    except (asyncpg.UndefinedColumnError, asyncpg.UndefinedTableError) as e:
        raise ToolError(f"PostgreSQL error: {e}. Use describe_table for the correct names.") from e
    except asyncpg.PostgresError as e:
        hint = getattr(e, "hint", None)
        raise ToolError(f"PostgreSQL error: {e}." + (f" Hint: {hint}" if hint else "")) from e
    except (OSError, asyncpg.InterfaceError) as e:
        raise ToolError("The database is unreachable right now.") from e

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

    summary = f"{len(rows)} rows ({outcome.duration_ms} ms)."
    if truncated:
        summary += (
            f" The result was cut at {query.max_rows} rows; more rows exist. Aggregate, filter or increase max_rows."
        )
    text = "\n\n".join(
        [summary, DATA_NOTICE, markdown_table(outcome.columns, rows), f"Executed SQL:\n```sql\n{query.sql}\n```"]
    )
    return tool_result(text, result)


def register(server: MCPServer[Runtime]) -> None:
    server.add_tool(
        run_sql_query,
        title="Run SQL query (read-only)",
        description=RUN_SQL_DESCRIPTION,
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False, idempotent_hint=True),
    )
