"""Tool'ların structured output şemaları."""

from typing import Any

from pydantic import BaseModel, Field


class QueryResult(BaseModel):
    sql: str = Field(description="Gerçekte çalıştırılan SQL (doğrulanmış ve LIMIT uygulanmış).")
    columns: list[str]
    rows: list[list[Any]]
    row_count: int = Field(description="Döndürülen satır sayısı.")
    truncated: bool = Field(description="True ise sonuç max_rows'ta kesildi; daha fazla satır var.")
    duration_ms: int


class TableSummary(BaseModel):
    name: str
    description: str | None
    approx_rows: int


class TableList(BaseModel):
    schema_name: str
    tables: list[TableSummary]


class ColumnModel(BaseModel):
    name: str
    data_type: str
    nullable: bool
    description: str | None


class ForeignKeyModel(BaseModel):
    column: str
    ref_table: str
    ref_column: str


class TableDescription(BaseModel):
    name: str
    description: str | None
    approx_rows: int
    columns: list[ColumnModel]
    foreign_keys: list[ForeignKeyModel]
    constraints: list[str] = Field(description="CHECK kısıtları; çoğunlukla kolonların izinli değerleri.")
    sample_rows: list[dict[str, Any]]
