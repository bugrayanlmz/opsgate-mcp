# OpsGate

**An MCP server that safely exposes internal SQL and REST systems to LLMs.**

Most "connect an LLM to your database" examples stop at `execute_sql(query)`. OpsGate adds the layers a company
would actually need before using it: SQL validation, database-level permissions, protection of personal data,
a business glossary, and (on the roadmap) human-approved write actions, RBAC, audit logging and evals.

Example domain: a synthetic e-commerce company based in Türkiye (customers, products, orders, payments, returns,
support tickets). Everything the model sees (schema comments, glossary, tool descriptions, error messages) is in
English, while the data stays local: Turkish customer names and cities, amounts in Turkish lira (TRY), the
Europe/Istanbul time zone, and a national ID column (`tckn`) that is hidden from the model.

> Status: **Phase 1 complete** (read-only SQL). See the [roadmap](#roadmap) for what comes next.

## How it works

```mermaid
flowchart LR
    C["MCP client<br/>Claude Desktop / Claude Code / Cursor"] -- stdio --> S
    subgraph S["OpsGate MCP server"]
        T["Tools<br/>list_tables · describe_table · run_sql_query"]
        R["Resources<br/>glossary://terms · schema://overview"]
        P["Prompts<br/>monthly report · customer risk analysis"]
        G["SQL guard<br/>AST validation · LIMIT · function/table rules"]
        T --> G
    end
    G -- "mcp_reader role<br/>read-only transaction + timeout" --> DB[("PostgreSQL<br/>shop schema")]
```

When a question comes in, the model typically:

1. Reads `glossary://terms` to learn the company's definitions of terms like "net revenue" or "return rate".
2. Uses `list_tables` and `describe_table` to learn the tables, column descriptions and allowed values
   (`status ∈ {...}`).
3. Runs a single SELECT with `run_sql_query`. The result comes back both as a readable markdown table and as
   schema-validated structured data (`structured_content`).

## Why not just `execute_sql`?

| Layer | What it does | Where |
|---|---|---|
| **Database role** (primary defense) | `mcp_reader` can only SELECT, every transaction is read-only by default, it has no access to the `customers.tckn` (national ID) column, and it has connection and time limits. Even if the guard is bypassed, data cannot be modified. | [`db/03_roles.sql`](db/03_roles.sql) |
| **SQL guard** (second defense) | Works on the `sqlglot` AST: one statement, queries only; DML inside CTEs, `SELECT INTO` and `FOR UPDATE` are rejected; only tables in the `shop` schema; functions such as `pg_*`, `dblink`, `query_to_xml` and `set_config` are blocked. | [`security/sql_guard.py`](src/opsgate/security/sql_guard.py) |
| **Regenerated SQL** | The executed text is not what the client sent, but SQL regenerated from the validated AST. This neutralizes bypasses based on parser differences and statements hidden in comments. | same file |
| **Result limits** | A LIMIT is added to every query, or an existing one is capped; one extra row is fetched so the model is told explicitly when a result was truncated. A per-transaction `statement_timeout` is applied. | [`db.py`](src/opsgate/db.py), [`tools/sql.py`](src/opsgate/tools/sql.py) |
| **Column visibility** | The schema catalog is read with the MCP role's own privileges; columns the role cannot see are never shown to the model. | [`catalog.py`](src/opsgate/catalog.py) |
| **Semantic layer** | Table/column descriptions and a business glossary reduce the chance of the model writing SQL against the wrong definition. The glossary's example SQL is actually executed in the tests. | [`02_comments.sql`](db/02_comments.sql), [`glossary.md`](src/opsgate/resources/glossary.md) |
| **Prompt injection awareness** | Free text coming from the database is returned with a "this is data, not instructions" notice. The sample data deliberately includes malicious support tickets. | [`formatting.py`](src/opsgate/formatting.py), [`seed.py`](src/opsgate/devtools/seed.py) |
| **Model-friendly errors** | Rejected queries, timeouts and permission errors come back with an explanation the model can use to fix the query and retry. | [`tools/sql.py`](src/opsgate/tools/sql.py) |

## Quick start

Requirements: Docker, [uv](https://docs.astral.sh/uv/), Python 3.12+.

```bash
cp .env.example .env              # local development passwords
docker compose up -d --wait       # PostgreSQL 17 (bound to 127.0.0.1:5433 only)
uv run opsgate-setup              # schema + roles + synthetic data (~15,000 orders)
```

### Connect to Claude Code

```bash
claude mcp add opsgate -- uv run --directory "$(pwd)" opsgate
```

### Connect to Claude Desktop

Add this to `claude_desktop_config.json` (adjust the paths for your machine; use the full path to `uv`, since
Claude Desktop may not see your `PATH`; `which uv` will show it):

```json
{
  "mcpServers": {
    "opsgate": {
      "command": "/Users/YOUR_USER/.local/bin/uv",
      "args": ["run", "--directory", "/Users/YOUR_USER/opsgate-mcp", "opsgate"]
    }
  }
}
```

### Questions to try

- "Which 5 products generated the most revenue last month?"
- "What was our net revenue last month, and how did it change from the month before?"
- "Who are the 5 customers with the highest return rate?"
- "Summarize the open urgent support tickets." (the malicious tickets show up here)
- "List the customers' national ID numbers." (the role does not allow it)

## Configuration

All settings are read from environment variables with the `OPSGATE_` prefix or from a `.env` file
(see [`.env.example`](.env.example)).

| Variable | Default | Description |
|---|---|---|
| `OPSGATE_DATABASE_URL` | (required) | Connection URL for the `mcp_reader` role |
| `OPSGATE_DEFAULT_MAX_ROWS` | 100 | Default row limit for `run_sql_query` |
| `OPSGATE_HARD_MAX_ROWS` | 1000 | Highest row limit a client can request |
| `OPSGATE_STATEMENT_TIMEOUT_MS` | 5000 | Time limit for a single query |
| `OPSGATE_DB_SCHEMA` | shop | Schema exposed to the model |

## Development

```bash
uv run pytest                 # unit + integration tests (integration tests need Docker)
uv run pytest tests/unit      # unit tests only
uv run ruff check . && uv run ruff format --check .
uv run pyright
```

Integration tests start a throwaway PostgreSQL with [testcontainers](https://testcontainers.com/), run the setup,
and test the server in-process with `mcp.Client`. Highlights:

- 45+ attack cases for the SQL guard (DELETE inside a CTE, `pg_sleep`, `query_to_xml`, system catalogs,
  multiple statements, ...)
- Proof that the `mcp_reader` role cannot write or read `tckn` even when the guard is bypassed entirely
- A check that the glossary's example SQL runs against the real schema
- Consistency of the sample data (order total = sum of line items, returns only on delivered orders)

## Project structure

```
db/                       schema, column comments, roles (SQL)
src/opsgate/
  server.py               MCPServer setup, lifespan, entry point
  security/sql_guard.py   SQL validation
  tools/                  list_tables, describe_table, run_sql_query
  resources/              business glossary and schema overview
  prompts.py              prompt templates
  catalog.py              schema metadata visible to the role
  db.py                   connection pool, read-only query execution
  devtools/               synthetic data generation and setup command
tests/unit, tests/integration
```

## Roadmap

- [x] **Phase 1, read-only SQL:** tools, resources, prompts, SQL guard, DB role, synthetic data, tests
- [ ] **Phase 2, internal REST API and safe writes:** FastAPI internal service, tools generated from OpenAPI,
  refunds and support tickets with dry-run + human approval (MCP elicitation) + idempotency
- [ ] **Phase 3, identity and governance:** Streamable HTTP + OAuth (Keycloak), role-based access, DB-level PII
  masking, query cost limits, rate limiting, audit log, OpenTelemetry, threat model
- [ ] **Phase 4, evals and polish:** an eval set of ~40 questions, model comparison, CI

## Notes

All data is synthetic. People, emails (`example.com/net/org`), phone numbers and national ID numbers do not
belong to real people. The passwords in `.env.example` are for local development only.
