"""MCP resource'ları: iş terimleri sözlüğü ve şema özeti."""

from __future__ import annotations

from importlib.resources import files

from mcp.server.mcpserver import MCPServer

from opsgate.catalog import Catalog
from opsgate.formatting import tr_number
from opsgate.runtime import Runtime


def load_glossary() -> str:
    return files(__package__).joinpath("glossary.md").read_text(encoding="utf-8")


def render_overview(catalog: Catalog) -> str:
    lines = [
        f"# '{catalog.schema}' şeması",
        "",
        "Tablolar, kolonlar ve ilişkiler. Ayrıntı ve izinli değerler için describe_table tool'unu kullanın.",
    ]
    for t in catalog.tables.values():
        lines += ["", f"## {t.name} (~{tr_number(t.approx_rows)} satır)"]
        if t.description:
            lines.append(t.description)
        lines.append("Kolonlar: " + ", ".join(f"{c.name} ({c.data_type})" for c in t.columns))
        if t.foreign_keys:
            lines.append(
                "İlişkiler: " + "; ".join(f"{f.column} → {f.ref_table}.{f.ref_column}" for f in t.foreign_keys)
            )
    return "\n".join(lines) + "\n"


def register(server: MCPServer[Runtime], runtime: Runtime) -> None:
    # Statik resource'lar Context almaz; çalışma zamanı nesnesine closure ile erişiyoruz.

    @server.resource(
        "glossary://terms",
        name="glossary",
        title="İş terimleri sözlüğü",
        description="Ciro, net ciro, aktif müşteri, iade oranı gibi terimlerin şirket tanımları ve örnek SQL. "
        "Bu terimlerle ilgili bir soruyu cevaplamadan önce okuyun.",
        mime_type="text/markdown",
    )
    def glossary() -> str:
        return load_glossary()

    @server.resource(
        "schema://overview",
        name="schema-overview",
        title="Şema özeti",
        description="Tüm tabloların kolonları ve ilişkileri, tek sayfada.",
        mime_type="text/markdown",
    )
    def schema_overview() -> str:
        return render_overview(runtime.schema)
