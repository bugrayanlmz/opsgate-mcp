"""Structured output schemas for the tools."""

from typing import Any

from pydantic import BaseModel, Field


class QueryResult(BaseModel):
    sql: str = Field(description="The SQL that was actually executed (validated, with LIMIT applied).")
    columns: list[str]
    rows: list[list[Any]]
    row_count: int = Field(description="Number of rows returned.")
    truncated: bool = Field(description="If true, the result was cut at max_rows and more rows exist.")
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
    constraints: list[str] = Field(description="CHECK constraints; mostly the allowed values of columns.")
    sample_rows: list[dict[str, Any]]
