from __future__ import annotations

from typing import Annotated

import asyncpg
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from opsgate.catalog import TableInfo
from opsgate.db import quote_ident, run_readonly
from opsgate.formatting import DATA_NOTICE, markdown_table, md_cell, tool_result, tr_number
from opsgate.models import ColumnModel, ForeignKeyModel, TableDescription, TableList, TableSummary
from opsgate.runtime import Runtime, runtime_of

SAMPLE_ROWS = 3
SAMPLE_CELL_LEN = 80


async def list_tables(ctx: Context[Runtime]) -> Annotated[CallToolResult, TableList]:
    catalog = runtime_of(ctx).schema
    tables = [
        TableSummary(name=t.name, description=t.description, approx_rows=t.approx_rows) for t in catalog.tables.values()
    ]
    rows = [[t.name, t.description or "", f"~{tr_number(t.approx_rows)}"] for t in tables]
    text = (
        f"'{catalog.schema}' şemasında sorgulanabilir {len(tables)} tablo:\n\n"
        + markdown_table(["tablo", "açıklama", "satır"], rows, max_cell=200)
        + "\n\nKolonlar ve izinli değerler için describe_table kullanın."
    )
    return tool_result(text, TableList(schema_name=catalog.schema, tables=tables))


async def describe_table(
    table: Annotated[str, Field(description="Tablo adı, ör. 'orders' veya 'shop.orders'.")],
    ctx: Context[Runtime],
) -> Annotated[CallToolResult, TableDescription]:
    rt = runtime_of(ctx)
    info = rt.schema.get(table)
    if info is None:
        available = ", ".join(rt.schema.tables)
        raise ToolError(f"'{table}' adında erişilebilir bir tablo yok. Mevcut tablolar: {available}.")

    samples = await _sample_rows(rt, info)
    result = TableDescription(
        name=info.name,
        description=info.description,
        approx_rows=info.approx_rows,
        columns=[ColumnModel(name=c.name, data_type=c.data_type, nullable=c.nullable, description=c.description)
                 for c in info.columns],
        foreign_keys=[ForeignKeyModel(column=f.column, ref_table=f.ref_table, ref_column=f.ref_column)
                      for f in info.foreign_keys],
        constraints=list(info.constraints),
        sample_rows=samples,
    )  # fmt: skip
    return tool_result(_render(info, samples), result)


async def _sample_rows(rt: Runtime, info: TableInfo) -> list[dict[str, object]]:
    cols = ", ".join(quote_ident(c.name) for c in info.columns)
    sql = f"SELECT {cols} FROM {quote_ident(rt.schema.schema)}.{quote_ident(info.name)} ORDER BY 1 LIMIT {SAMPLE_ROWS}"
    try:
        outcome = await run_readonly(rt.db, sql, timeout_ms=rt.settings.statement_timeout_ms)
    except asyncpg.PostgresError:
        return []  # örnek satırlar olmazsa da açıklama işe yarar
    return [
        {
            col: (md_cell(v, SAMPLE_CELL_LEN) if isinstance(v, str) else v)
            for col, v in zip(outcome.columns, row, strict=True)
        }
        for row in outcome.rows
    ]


def _render(info: TableInfo, samples: list[dict[str, object]]) -> str:
    parts = [f"## {info.name}", info.description or "(açıklama yok)", f"Yaklaşık {tr_number(info.approx_rows)} satır."]
    parts.append(
        markdown_table(
            ["kolon", "tip", "boş olabilir", "açıklama"],
            [[c.name, c.data_type, "evet" if c.nullable else "hayır", c.description or ""] for c in info.columns],
            max_cell=200,
        )
    )
    if info.foreign_keys:
        parts.append(
            "**İlişkiler:** " + "; ".join(f"{f.column} → {f.ref_table}.{f.ref_column}" for f in info.foreign_keys)
        )
    if info.constraints:
        parts.append("**Kısıtlar / izinli değerler:**\n" + "\n".join(f"- {c}" for c in info.constraints))
    if samples:
        columns = list(samples[0].keys())
        parts.append(
            f"**Örnek satırlar** ({DATA_NOTICE.lower()})\n\n"
            + markdown_table(columns, [list(s.values()) for s in samples], max_cell=SAMPLE_CELL_LEN)
        )
    return "\n\n".join(parts)


def register(server: MCPServer[Runtime]) -> None:
    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False, idempotent_hint=True)
    server.add_tool(
        list_tables,
        title="Tabloları listele",
        description="Sorgulanabilir tabloları açıklamaları ve yaklaşık satır sayılarıyla listeler. "
        "Veri sorusu geldiğinde ilk adım olarak kullanın.",
        annotations=read_only,
    )
    server.add_tool(
        describe_table,
        title="Tabloyu açıkla",
        description="Bir tablonun kolonlarını, tiplerini, açıklamalarını, ilişkilerini, izinli değerlerini "
        "(ör. status ∈ {...}) ve 3 örnek satırını döndürür. SQL yazmadan önce ilgili tablolar için kullanın.",
        annotations=read_only,
    )
