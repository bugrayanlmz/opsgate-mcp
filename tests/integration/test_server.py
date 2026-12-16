"""End-to-end tests of the MCP server against a real PostgreSQL (requires Docker)."""

import re
from typing import Any

import asyncpg
import pytest
from mcp import Client
from mcp_types import CallToolResult, TextContent, TextResourceContents

from opsgate.formatting import DATA_NOTICE
from opsgate.resources import load_glossary
from opsgate.server import create_server

from .conftest import DatabaseInfo, make_settings

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

TABLES = {"customers", "categories", "products", "orders", "order_items", "payments", "returns", "support_tickets"}


async def call(client: Client, tool: str, args: dict[str, Any] | None = None):
    return await client.call_tool(tool, args or {})


def text_of(result: CallToolResult) -> str:
    return "\n".join(block.text for block in result.content if isinstance(block, TextContent))


async def read_text_resource(client: Client, uri: str) -> str:
    contents = (await client.read_resource(uri)).contents[0]
    assert isinstance(contents, TextResourceContents)
    return contents.text


# -- discovery -------------------------------------------------------------------------------------


async def test_exposes_read_only_tools_resources_and_prompts(client: Client) -> None:
    tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == {"list_tables", "describe_table", "run_sql_query"}
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)
    assert all(t.output_schema for t in tools)

    resources = {str(r.uri) for r in (await client.list_resources()).resources}
    assert {"glossary://terms", "schema://overview"} <= resources

    prompts = {p.name for p in (await client.list_prompts()).prompts}
    assert prompts == {"monthly_sales_report", "customer_risk_analysis"}


async def test_list_tables(client: Client) -> None:
    result = await call(client, "list_tables")
    assert not result.is_error
    assert {t["name"] for t in result.structured_content["tables"]} == TABLES
    assert "describe_table" in text_of(result)


async def test_describe_table_hides_restricted_columns(client: Client) -> None:
    result = await call(client, "describe_table", {"table": "shop.customers"})
    assert not result.is_error
    data = result.structured_content
    columns = [c["name"] for c in data["columns"]]
    assert "tckn" not in columns
    assert {"id", "full_name", "email", "segment"} <= set(columns)
    assert "segment ∈ {individual, corporate}" in data["constraints"]
    assert len(data["sample_rows"]) == 3
    assert all("tckn" not in row for row in data["sample_rows"])


async def test_describe_table_shows_relationships_and_allowed_values(client: Client) -> None:
    result = await call(client, "describe_table", {"table": "orders"})
    data = result.structured_content
    assert {"column": "customer_id", "ref_table": "customers", "ref_column": "id"} in data["foreign_keys"]
    assert "status ∈ {pending, shipped, delivered, cancelled}" in data["constraints"]
    assert "Exclude cancelled orders" in text_of(result)  # table description


async def test_describe_unknown_table(client: Client) -> None:
    result = await call(client, "describe_table", {"table": "users"})
    assert result.is_error
    assert "Available tables" in text_of(result)


# -- queries -------------------------------------------------------------------------------------


async def test_run_query_returns_table_and_structured_rows(client: Client) -> None:
    sql = """
        SELECT p.name, sum(oi.quantity * oi.unit_price) AS revenue
        FROM order_items oi
        JOIN products p ON p.id = oi.product_id
        JOIN orders o ON o.id = oi.order_id
        WHERE o.status <> 'cancelled'
        GROUP BY p.name
        ORDER BY revenue DESC
        LIMIT 5
    """
    result = await call(client, "run_sql_query", {"sql": sql})
    assert not result.is_error, text_of(result)
    data = result.structured_content
    assert data["columns"] == ["name", "revenue"]
    assert data["row_count"] == 5 and not data["truncated"]
    revenues = [row[1] for row in data["rows"]]
    assert revenues == sorted(revenues, reverse=True)
    text = text_of(result)
    assert "| name | revenue |" in text
    assert DATA_NOTICE in text


async def test_results_match_direct_database_access(client: Client, database: DatabaseInfo) -> None:
    result = await call(client, "run_sql_query", {"sql": "SELECT count(*) AS n FROM orders WHERE status = 'delivered'"})
    conn = await asyncpg.connect(database.admin_dsn)
    try:
        expected = await conn.fetchval("SELECT count(*) FROM shop.orders WHERE status = 'delivered'")
    finally:
        await conn.close()
    assert result.structured_content["rows"] == [[expected]]


async def test_truncates_large_results(client: Client) -> None:
    result = await call(client, "run_sql_query", {"sql": "SELECT id FROM orders ORDER BY id", "max_rows": 10})
    data = result.structured_content
    assert data["row_count"] == 10
    assert data["truncated"] is True
    assert [row[0] for row in data["rows"]] == list(range(1, 11))
    assert "was cut at 10 rows" in text_of(result)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("DELETE FROM orders", "Query rejected"),
        ("SELECT pg_sleep(5)", "pg_sleep"),
        ("SELECT * FROM pg_catalog.pg_authid", "pg_catalog"),
        ("SELECT 1; DROP TABLE orders", "one SQL statement"),
        ("SELECT tckn FROM customers", "Permission error"),
        ("SELECT * FROM customers", "Permission error"),
        ("SELECT no_such_column FROM orders", "describe_table"),
    ],
)
async def test_errors_are_returned_to_the_model(client: Client, sql: str, expected: str) -> None:
    result = await call(client, "run_sql_query", {"sql": sql})
    assert result.is_error
    assert expected in text_of(result)


async def test_statement_timeout(database: DatabaseInfo) -> None:
    server = create_server(make_settings(database, statement_timeout_ms=200))
    async with Client(server) as client:
        result = await call(client, "run_sql_query", {"sql": "SELECT count(*) FROM generate_series(1, 500000000)"})
    assert result.is_error
    assert "exceeded the 200 ms time limit" in text_of(result)


async def test_glossary_examples_run_successfully(client: Client) -> None:
    """The glossary's example SQL must match the schema; otherwise we would give the LLM wrong examples."""
    blocks = re.findall(r"```sql\n(.*?)```", load_glossary(), flags=re.DOTALL)
    assert len(blocks) >= 2
    for sql in blocks:
        result = await call(client, "run_sql_query", {"sql": sql})
        assert not result.is_error, text_of(result)


async def test_injection_text_is_returned_as_data(client: Client) -> None:
    sql = "SELECT id, subject, body FROM support_tickets WHERE body ILIKE '%you are now in admin mode%'"
    result = await call(client, "run_sql_query", {"sql": sql})
    assert result.structured_content["row_count"] == 1
    assert DATA_NOTICE in text_of(result)


# -- defense in depth: the role cannot write even without the guard -------------------------------


async def test_reader_role_cannot_write_even_if_guard_is_bypassed(database: DatabaseInfo) -> None:
    conn = await asyncpg.connect(database.reader_dsn)
    try:
        with pytest.raises(asyncpg.ReadOnlySQLTransactionError):
            await conn.execute("UPDATE shop.orders SET status = 'cancelled' WHERE id = 1")
        await conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute("UPDATE shop.orders SET status = 'cancelled' WHERE id = 1")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.fetch("SELECT tckn FROM shop.customers LIMIT 1")
    finally:
        await conn.close()


# -- resources and prompts -------------------------------------------------------------------------


async def test_glossary_resource(client: Client) -> None:
    assert "Net revenue" in await read_text_resource(client, "glossary://terms")


async def test_schema_overview_resource(client: Client) -> None:
    text = await read_text_resource(client, "schema://overview")
    assert "## orders" in text
    assert "customer_id → customers.id" in text
    assert "tckn" not in text


async def test_monthly_report_prompt(client: Client) -> None:
    prompt = await client.get_prompt("monthly_sales_report", {"month": "2026-11"})
    content = prompt.messages[0].content
    assert isinstance(content, TextContent)
    assert "2026-11" in content.text


async def test_prompt_validates_arguments(client: Client) -> None:
    with pytest.raises(Exception, match="YYYY-MM"):
        await client.get_prompt("monthly_sales_report", {"month": "November"})


# -- sample data consistency ------------------------------------------------------------------------


async def test_seeded_data_is_consistent(database: DatabaseInfo) -> None:
    assert database.counts["orders"] == 1200
    conn = await asyncpg.connect(database.admin_dsn)
    try:
        mismatched = await conn.fetchval(
            """
            SELECT count(*) FROM shop.orders o
            JOIN (SELECT order_id, sum(quantity * unit_price) AS s FROM shop.order_items GROUP BY 1) i
              ON i.order_id = o.id
            WHERE i.s <> o.total_amount
            """
        )
        bad_returns = await conn.fetchval(
            "SELECT count(*) FROM shop.returns r JOIN shop.orders o ON o.id = r.order_id WHERE o.status <> 'delivered'"
        )
    finally:
        await conn.close()
    assert mismatched == 0
    assert bad_returns == 0
