"""MCP resources: business glossary and schema overview."""

from __future__ import annotations

from importlib.resources import files

from mcp.server.mcpserver import MCPServer

from opsgate.catalog import Catalog
from opsgate.formatting import fmt_number
from opsgate.runtime import Runtime


def load_glossary() -> str:
    return files(__package__).joinpath("glossary.md").read_text(encoding="utf-8")


def render_overview(catalog: Catalog) -> str:
    lines = [
        f"# Schema '{catalog.schema}'",
        "",
        "Tables, columns and relationships. Use the describe_table tool for details and allowed values.",
    ]
    for t in catalog.tables.values():
        lines += ["", f"## {t.name} (~{fmt_number(t.approx_rows)} rows)"]
        if t.description:
            lines.append(t.description)
        lines.append("Columns: " + ", ".join(f"{c.name} ({c.data_type})" for c in t.columns))
        if t.foreign_keys:
            lines.append(
                "Relationships: " + "; ".join(f"{f.column} → {f.ref_table}.{f.ref_column}" for f in t.foreign_keys)
            )
    return "\n".join(lines) + "\n"


def register(server: MCPServer[Runtime], runtime: Runtime) -> None:
    # Static resources do not receive a Context; we reach the runtime through a closure.

    @server.resource(
        "glossary://terms",
        name="glossary",
        title="Business glossary",
        description="The company's definitions of terms such as revenue, net revenue, active customer and return rate, "
        "with example SQL. Read it before answering a question that uses these terms.",
        mime_type="text/markdown",
    )
    def glossary() -> str:
        return load_glossary()

    @server.resource(
        "schema://overview",
        name="schema-overview",
        title="Schema overview",
        description="Columns and relationships of every table, on one page.",
        mime_type="text/markdown",
    )
    def schema_overview() -> str:
        return render_overview(runtime.schema)
