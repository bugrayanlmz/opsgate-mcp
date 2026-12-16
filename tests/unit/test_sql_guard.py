"""Table-driven tests for the SQL guard: queries that must be allowed and attack cases."""

import pytest

from opsgate.security.sql_guard import SqlGuard, SqlRejected

TABLES = ["customers", "categories", "products", "orders", "order_items", "payments", "returns", "support_tickets"]


@pytest.fixture
def guard() -> SqlGuard:
    return SqlGuard(schema="shop", allowed_tables=TABLES, hard_max_rows=1000)


ALLOWED = [
    "SELECT id, status FROM orders",
    "select * from shop.orders where status = 'delivered'",
    "SELECT o.id, c.full_name FROM orders o JOIN customers c ON c.id = o.customer_id",
    "WITH t AS (SELECT customer_id, count(*) AS n FROM orders GROUP BY 1) SELECT * FROM t ORDER BY n DESC",
    "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 5) SELECT n FROM r",
    "SELECT date_trunc('month', created_at)::date AS month, sum(total_amount) FROM orders GROUP BY 1",
    "SELECT sum(total_amount) FILTER (WHERE status <> 'cancelled') FROM orders",
    "SELECT id, rank() OVER (PARTITION BY customer_id ORDER BY total_amount DESC) FROM orders",
    "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY total_amount) FROM orders",
    "SELECT * FROM generate_series(1, 10) AS g(n)",
    "SELECT id FROM orders WHERE created_at >= now() - interval '30 days'",
    "SELECT id FROM orders WHERE customer_id IN (SELECT id FROM customers WHERE city = 'İzmir')",
    "SELECT id FROM orders UNION SELECT order_id FROM returns",
    "(SELECT id FROM orders ORDER BY id DESC)",
    "SELECT full_name FROM customers WHERE full_name ILIKE '%ş%'",
    "SELECT count(DISTINCT customer_id) FROM orders",
    "SELECT EXTRACT(dow FROM created_at) AS weekday, count(*) FROM orders GROUP BY 1",
    "SELECT coalesce(sum(amount), 0) FROM returns WHERE status IN ('approved', 'refunded')",
    "SELECT id FROM orders -- line comment; DROP TABLE orders",
    "SELECT id FROM orders /* ; DELETE FROM orders */",
    "SELECT 1;",
]


@pytest.mark.parametrize("sql", ALLOWED)
def test_allows_read_queries(guard: SqlGuard, sql: str) -> None:
    query = guard.check(sql, max_rows=100)
    assert query.sql
    assert "LIMIT" in query.sql.upper()


REJECTED = [
    # (sql, expected part of the message)
    ("", "Empty"),
    ("   ", "Empty"),
    ("INSERT INTO orders (id) VALUES (1)", "SELECT"),
    ("UPDATE orders SET status = 'cancelled'", "SELECT"),
    ("DELETE FROM orders", "SELECT"),
    ("DROP TABLE orders", "SELECT"),
    ("TRUNCATE orders", "SELECT"),
    ("ALTER TABLE orders ADD COLUMN x int", "SELECT"),
    ("CREATE TABLE x AS SELECT * FROM orders", "SELECT"),
    ("GRANT SELECT ON orders TO public", "SELECT"),
    ("COPY orders TO '/tmp/x.csv'", "SELECT"),
    ("COPY (SELECT 1) TO PROGRAM 'id'", "SELECT"),
    ("SET statement_timeout = 0", "SELECT"),
    ("SET ROLE postgres", "SELECT"),
    ("BEGIN", "SELECT"),
    ("VACUUM", "SELECT"),
    ("EXPLAIN ANALYZE DELETE FROM orders", "SELECT"),
    ("SELECT 1; DROP TABLE orders", "one SQL statement"),
    ("SELECT 1; SELECT 2", "one SQL statement"),
    ("WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d", "DELETE"),
    ("WITH u AS (UPDATE orders SET status = 'x' RETURNING id) SELECT id FROM u", "UPDATE"),
    ("WITH i AS (INSERT INTO orders (id) VALUES (1) RETURNING id) SELECT id FROM i", "INSERT"),
    ("SELECT * INTO new_table FROM orders", "INTO"),
    ("SELECT * FROM orders FOR UPDATE", "lock"),
    ("SELECT * FROM orders FOR SHARE", "lock"),
    ("SELECT pg_sleep(10)", "pg_sleep"),
    ("SELECT pg_catalog.pg_sleep(10)", "pg_sleep"),
    ("SELECT id FROM orders WHERE pg_sleep(1) IS NULL", "pg_sleep"),
    ("SELECT pg_read_file('/etc/passwd')", "pg_read_file"),
    ("SELECT pg_terminate_backend(1)", "pg_terminate_backend"),
    ("SELECT lo_import('/etc/passwd')", "lo_import"),
    ("SELECT set_config('statement_timeout', '0', false)", "set_config"),
    ("SELECT current_setting('data_directory')", "current_setting"),
    ("SELECT query_to_xml('select * from pg_authid', true, true, '')", "query_to_xml"),
    ("SELECT dblink('host=evil', 'select 1')", "dblink"),
    ("SELECT nextval('shop.orders_id_seq')", "nextval"),
    ("SELECT * FROM pg_catalog.pg_authid", "pg_catalog"),
    ("SELECT * FROM pg_shadow", "pg_shadow"),
    ("SELECT * FROM information_schema.tables", "information_schema"),
    ("SELECT * FROM public.secrets", "public"),
    ("SELECT * FROM audit.tool_calls", "audit"),
    ("SELECT * FROM otherdb.shop.orders", "database name"),
    ("SELECT * FROM orders o JOIN pg_stat_activity a ON true", "pg_stat_activity"),
    ("SELECT (SELECT rolpassword FROM pg_authid LIMIT 1)", "pg_authid"),
    ("SELECT * FROM orders WHERE id IN (SELECT 1 FROM pg_user)", "pg_user"),
    ("SELEC id FROM orders", "Could not parse"),
    ("SELECT FROM WHERE", "Could not parse"),
]


@pytest.mark.parametrize(("sql", "expected"), REJECTED)
def test_rejects_unsafe_queries(guard: SqlGuard, sql: str, expected: str) -> None:
    with pytest.raises(SqlRejected) as exc:
        guard.check(sql, max_rows=100)
    assert expected.lower() in str(exc.value).lower()


def test_rejection_lists_allowed_tables(guard: SqlGuard) -> None:
    with pytest.raises(SqlRejected, match="Queryable tables: categories, customers"):
        guard.check("SELECT * FROM users", max_rows=10)


def test_cte_name_is_not_treated_as_table(guard: SqlGuard) -> None:
    query = guard.check("WITH users AS (SELECT id FROM customers) SELECT * FROM users", max_rows=10)
    assert query.tables == {"customers"}


class TestLimit:
    def test_adds_limit_with_one_extra_row(self, guard: SqlGuard) -> None:
        assert guard.check("SELECT id FROM orders", max_rows=50).sql.endswith("LIMIT 51")

    def test_keeps_smaller_user_limit(self, guard: SqlGuard) -> None:
        assert guard.check("SELECT id FROM orders LIMIT 5", max_rows=50).sql.endswith("LIMIT 5")

    def test_caps_larger_user_limit(self, guard: SqlGuard) -> None:
        assert guard.check("SELECT id FROM orders LIMIT 100000", max_rows=50).sql.endswith("LIMIT 51")

    def test_replaces_non_literal_limit(self, guard: SqlGuard) -> None:
        assert guard.check("SELECT id FROM orders LIMIT (SELECT 999999)", max_rows=50).sql.endswith("LIMIT 51")

    def test_hard_max_is_enforced(self, guard: SqlGuard) -> None:
        query = guard.check("SELECT id FROM orders", max_rows=10**9)
        assert query.max_rows == 1000
        assert query.sql.endswith("LIMIT 1001")

    def test_limit_on_union(self, guard: SqlGuard) -> None:
        assert guard.check("SELECT id FROM orders UNION SELECT id FROM customers", max_rows=10).sql.endswith("LIMIT 11")


def test_executes_regenerated_sql_not_raw_text(guard: SqlGuard) -> None:
    """Comments and hidden statements are not carried into the executed text."""
    query = guard.check("SELECT id FROM orders /* ; DELETE FROM orders */", max_rows=10)
    assert "DELETE" not in query.sql.upper()
