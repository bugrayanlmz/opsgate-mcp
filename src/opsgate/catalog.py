"""Schema metadata: which tables exist, which columns the MCP role can see, and their descriptions.

The catalog is read once at server startup, with the MCP role's own privileges.
Columns the role cannot see (e.g. customers.tckn) never appear in the catalog,
so the LLM does not even know they exist.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import asyncpg


@dataclass(frozen=True)
class Column:
    name: str
    data_type: str
    nullable: bool
    description: str | None


@dataclass(frozen=True)
class ForeignKey:
    column: str
    ref_table: str
    ref_column: str


@dataclass(frozen=True)
class TableInfo:
    name: str
    description: str | None
    approx_rows: int
    columns: tuple[Column, ...]
    foreign_keys: tuple[ForeignKey, ...] = ()
    constraints: tuple[str, ...] = ()


@dataclass(frozen=True)
class Catalog:
    schema: str
    tables: dict[str, TableInfo] = field(default_factory=dict)

    def get(self, name: str) -> TableInfo | None:
        name = name.strip().strip('"').lower()
        prefix = f"{self.schema}."
        if name.startswith(prefix):
            name = name[len(prefix) :]
        return self.tables.get(name)


_TABLES_SQL = """
SELECT c.relname AS name,
       obj_description(c.oid, 'pg_class') AS description,
       GREATEST(c.reltuples, 0)::bigint AS approx_rows
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = $1
  AND c.relkind IN ('r', 'v', 'm', 'p')
  AND has_any_column_privilege(c.oid, 'SELECT')
ORDER BY c.relname
"""

_COLUMNS_SQL = """
SELECT c.relname AS table_name,
       a.attname AS name,
       format_type(a.atttypid, a.atttypmod) AS data_type,
       NOT a.attnotnull AS nullable,
       col_description(a.attrelid, a.attnum) AS description
FROM pg_attribute a
JOIN pg_class c ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = $1
  AND a.attnum > 0
  AND NOT a.attisdropped
  AND has_column_privilege(a.attrelid, a.attnum, 'SELECT')
ORDER BY c.relname, a.attnum
"""

_FOREIGN_KEYS_SQL = """
SELECT cl.relname AS table_name, a.attname AS column_name, cf.relname AS ref_table, af.attname AS ref_column
FROM pg_constraint con
JOIN pg_class cl ON cl.oid = con.conrelid
JOIN pg_namespace n ON n.oid = cl.relnamespace
JOIN pg_class cf ON cf.oid = con.confrelid
CROSS JOIN LATERAL unnest(con.conkey, con.confkey) AS k(attnum, fattnum)
JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
JOIN pg_attribute af ON af.attrelid = con.confrelid AND af.attnum = k.fattnum
WHERE con.contype = 'f' AND n.nspname = $1
ORDER BY cl.relname, a.attnum
"""

_CHECKS_SQL = """
SELECT cl.relname AS table_name, pg_get_constraintdef(con.oid) AS definition
FROM pg_constraint con
JOIN pg_class cl ON cl.oid = con.conrelid
JOIN pg_namespace n ON n.oid = cl.relnamespace
WHERE con.contype = 'c' AND n.nspname = $1
ORDER BY cl.relname, con.conname
"""


async def load_catalog(pool: asyncpg.Pool, schema: str) -> Catalog:
    async with pool.acquire() as conn:
        tables = await conn.fetch(_TABLES_SQL, schema)
        columns = await conn.fetch(_COLUMNS_SQL, schema)
        fks = await conn.fetch(_FOREIGN_KEYS_SQL, schema)
        checks = await conn.fetch(_CHECKS_SQL, schema)

    visible = {t["name"] for t in tables}
    cols_by_table: dict[str, list[Column]] = {}
    for c in columns:
        cols_by_table.setdefault(c["table_name"], []).append(
            Column(c["name"], c["data_type"], c["nullable"], c["description"])
        )
    fks_by_table: dict[str, list[ForeignKey]] = {}
    for f in fks:
        if f["ref_table"] in visible:
            fks_by_table.setdefault(f["table_name"], []).append(
                ForeignKey(f["column_name"], f["ref_table"], f["ref_column"])
            )
    checks_by_table: dict[str, list[str]] = {}
    for ch in checks:
        checks_by_table.setdefault(ch["table_name"], []).append(pretty_check(ch["definition"]))

    return Catalog(
        schema=schema,
        tables={
            t["name"]: TableInfo(
                name=t["name"],
                description=t["description"],
                approx_rows=t["approx_rows"],
                columns=tuple(cols_by_table.get(t["name"], [])),
                foreign_keys=tuple(fks_by_table.get(t["name"], [])),
                constraints=tuple(checks_by_table.get(t["name"], [])),
            )
            for t in tables
        },
    )


_ANY_ARRAY = re.compile(r"^CHECK \(\((\w+) = ANY \(ARRAY\[(.*)\]\)\)\)$")
_ARRAY_ITEM = re.compile(r"'((?:[^']|'')*)'(?:::\w+(?:\s\w+)*)?")


def pretty_check(definition: str) -> str:
    """`CHECK ((status = ANY (ARRAY['a'::text, 'b'::text])))` → `status ∈ {a, b}`."""
    match = _ANY_ARRAY.match(definition)
    if not match:
        return definition
    column, items = match.groups()
    values = [v.replace("''", "'") for v in _ARRAY_ITEM.findall(items)]
    return f"{column} ∈ {{{', '.join(values)}}}" if values else definition
