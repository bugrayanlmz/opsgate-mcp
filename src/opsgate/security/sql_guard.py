"""Validates SQL written by the LLM before it is executed.

This module is the second line of defense. The first is the database role (`mcp_reader`):
read-only transactions, column-level privileges and timeouts. Even if the guard is bypassed,
the role cannot modify data. The guard's job is to reject harmful or out-of-scope queries
before they reach the database, with a clear message the LLM can act on.

Key design decision: the executed SQL is not the text the client sent, but text regenerated
from the validated AST. This closes bypasses that could arise from sqlglot and PostgreSQL
interpreting the same text differently.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError


class SqlRejected(ValueError):
    """The query violates the safety rules. The message is shown to the LLM as is."""


def _expression_types(names: Iterable[str]) -> tuple[type[exp.Expr], ...]:
    # Class names can change between sqlglot versions, so collect only the ones that exist.
    return tuple(getattr(exp, name) for name in names if isinstance(getattr(exp, name, None), type))


# Nodes that cause a rejection anywhere in the query (e.g. inside a CTE).
_FORBIDDEN_NODES = _expression_types(
    [
        "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable",
        "Command", "Into", "Lock", "Copy", "Set", "Transaction", "Commit", "Rollback",
        "TruncateTable", "Grant", "Revoke", "LoadData", "Use", "Attach", "Detach",
    ]
)  # fmt: skip

_FORBIDDEN_NODE_MESSAGES = {
    "Into": "SELECT ... INTO creates a table and is not allowed.",
    "Lock": "Row locks such as FOR UPDATE/SHARE are not allowed.",
}

# Functions that read/change server state, touch the file system or execute SQL from text.
_DENIED_FUNCTION_PREFIXES = (
    "pg_", "lo_", "dblink", "query_to_", "table_to_", "cursor_to_", "schema_to_", "database_to_",
)  # fmt: skip
_DENIED_FUNCTIONS = frozenset(
    {"set_config", "current_setting", "nextval", "setval", "currval", "lastval", "txid_current"}
)


@dataclass(frozen=True)
class GuardedQuery:
    """A validated query, ready to run."""

    sql: str
    """SQL generated from the AST with LIMIT applied. This is what gets executed."""
    tables: frozenset[str]
    """Tables the query reads (CTE names excluded)."""
    max_rows: int
    """Maximum rows to return to the client."""


class SqlGuard:
    def __init__(self, *, schema: str, allowed_tables: Iterable[str], hard_max_rows: int = 1000) -> None:
        self.schema = schema.lower()
        self.allowed_tables = frozenset(t.lower() for t in allowed_tables)
        self.hard_max_rows = hard_max_rows

    def check(self, sql: str, *, max_rows: int) -> GuardedQuery:
        if not sql or not sql.strip():
            raise SqlRejected("Empty query.")
        max_rows = max(1, min(max_rows, self.hard_max_rows))

        tree = self._parse_single(sql)
        if not isinstance(tree, exp.Query):
            kind = type(tree).__name__.upper()
            raise SqlRejected(f"Only SELECT queries are allowed (received: {kind}).")

        self._reject_forbidden_nodes(tree)
        self._reject_denied_functions(tree)
        tables = self._check_tables(tree)
        tree = self._apply_limit(tree, fetch_limit=max_rows + 1)

        # comments=False: comments are not carried into the executed text (no hidden content, no log noise).
        return GuardedQuery(sql=tree.sql(dialect="postgres", comments=False), tables=tables, max_rows=max_rows)

    # -- steps ---------------------------------------------------------------------------------------

    @staticmethod
    def _parse_single(sql: str) -> exp.Expr:
        try:
            statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
        except (ParseError, TokenError) as e:
            raise SqlRejected(f"Could not parse SQL: {_first_line(str(e))}") from e
        if len(statements) != 1:
            raise SqlRejected(f"Only one SQL statement can be run at a time ({len(statements)} found).")
        return statements[0]

    @staticmethod
    def _reject_forbidden_nodes(tree: exp.Expr) -> None:
        for node in tree.find_all(*_FORBIDDEN_NODES):
            name = type(node).__name__
            raise SqlRejected(
                _FORBIDDEN_NODE_MESSAGES.get(name)
                or f"The query contains a disallowed operation ({name.upper()}). Only reads are allowed."
            )

    @staticmethod
    def _reject_denied_functions(tree: exp.Expr) -> None:
        for func in tree.find_all(exp.Func):
            for name in _function_names(func):
                if name in _DENIED_FUNCTIONS or name.startswith(_DENIED_FUNCTION_PREFIXES):
                    raise SqlRejected(f"The function {name}() is blocked for security reasons.")

    def _check_tables(self, tree: exp.Expr) -> frozenset[str]:
        cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
        used: set[str] = set()
        for table in tree.find_all(exp.Table):
            if not isinstance(table.this, exp.Identifier):
                continue  # table functions such as generate_series(...); already passed the function check
            name, schema = table.name.lower(), table.db.lower()
            if table.catalog:
                raise SqlRejected("Table names qualified with a database name are not allowed.")
            if not schema and name in cte_names:
                continue
            if schema and schema != self.schema:
                raise SqlRejected(f"Only tables in the '{self.schema}' schema can be queried (not '{schema}').")
            if name not in self.allowed_tables:
                allowed = ", ".join(sorted(self.allowed_tables))
                raise SqlRejected(f"No access to table '{name}'. Queryable tables: {allowed}.")
            used.add(name)
        return frozenset(used)

    @staticmethod
    def _apply_limit(tree: exp.Query, *, fetch_limit: int) -> exp.Query:
        """Adds a LIMIT if missing; caps an existing one that is above the limit.

        fetch_limit = max_rows + 1: fetching one extra row tells us whether the result was truncated.
        """
        user_limit = _literal_limit(tree)
        if user_limit is not None and user_limit <= fetch_limit:
            return tree
        if isinstance(tree, exp.Subquery):
            # "(SELECT ...)" root: apply to the inner query instead of wrapping it.
            inner = tree.unnest()
            if isinstance(inner, exp.Query):
                return SqlGuard._apply_limit(inner, fetch_limit=fetch_limit)
        return tree.limit(fetch_limit)


def _literal_limit(tree: exp.Expr) -> int | None:
    limit = tree.args.get("limit")
    if isinstance(limit, exp.Limit) and isinstance(limit.expression, exp.Literal) and limit.expression.is_int:
        return int(limit.expression.this)
    return None


def _function_names(func: exp.Func) -> set[str]:
    if isinstance(func, exp.Anonymous):
        return {func.name.lower()}
    return {name.lower() for name in type(func).sql_names()}


def _first_line(text: str) -> str:
    return text.strip().splitlines()[0] if text.strip() else text
