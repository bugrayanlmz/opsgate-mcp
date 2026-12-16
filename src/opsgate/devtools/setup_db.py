"""Builds the development database from scratch: schema, comments, roles and sample data.

    uv run opsgate-setup            # full dataset
    uv run opsgate-setup --small    # small, fast dataset

Runs with the database owner (superuser) connection; the MCP server never uses this connection.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from datetime import datetime
from pathlib import Path

import asyncpg
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from opsgate.devtools.seed import COLUMNS, TZ, SeedConfig, generate

SQL_DIR = Path(__file__).resolve().parents[3] / "db"
SQL_FILES = ["01_schema.sql", "02_comments.sql", "03_roles.sql"]


class SetupSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OPSGATE_", env_file=".env", extra="ignore")

    admin_database_url: str = Field(description="Connection URL for the database owner role.")
    reader_password: str = Field(min_length=8, description="Password to assign to the mcp_reader role.")


async def setup_database(
    admin_dsn: str, reader_password: str, seed: SeedConfig | None = None, *, verbose: bool = False
) -> dict[str, int]:
    """Drops and recreates the schema and loads data if a seed is given. Returns row counts per table."""
    conn = await asyncpg.connect(admin_dsn)
    try:
        async with conn.transaction():
            await conn.execute("DROP SCHEMA IF EXISTS shop CASCADE")
            for name in SQL_FILES:
                await conn.execute((SQL_DIR / name).read_text(encoding="utf-8"))
            password = await conn.fetchval("SELECT quote_literal($1)", reader_password)
            await conn.execute(f"ALTER ROLE mcp_reader PASSWORD {password}")

            counts: dict[str, int] = {}
            if seed is not None:
                started = time.perf_counter()
                dataset = generate(seed)
                if verbose:
                    print(f"Data generated ({time.perf_counter() - started:.1f} s)")
                for table, columns in COLUMNS.items():
                    rows = getattr(dataset, table)
                    await conn.copy_records_to_table(table, schema_name="shop", columns=columns, records=rows)
                    await conn.execute(
                        f"SELECT setval(pg_get_serial_sequence('shop.{table}', 'id'), "
                        f"(SELECT coalesce(max(id), 0) + 1 FROM shop.{table}), false)"
                    )
                    counts[table] = len(rows)
        await conn.execute("ANALYZE")  # for the approximate row counts in the catalog
        return counts
    finally:
        await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Sets up the OpsGate dev database (drops the existing shop schema).")
    parser.add_argument("--small", action="store_true", help="small dataset (for tests)")
    parser.add_argument("--no-seed", action="store_true", help="schema and roles only")
    parser.add_argument("--seed", type=int, default=42, help="random seed")
    parser.add_argument("--anchor", type=datetime.fromisoformat, help="the data's 'now', e.g. 2026-12-01T12:00")
    args = parser.parse_args()

    settings = SetupSettings()  # pyright: ignore[reportCallIssue]
    seed = None
    if not args.no_seed:
        anchor = args.anchor.replace(tzinfo=args.anchor.tzinfo or TZ) if args.anchor else None
        seed = (SeedConfig.small if args.small else SeedConfig)(seed=args.seed, anchor=anchor)

    counts = asyncio.run(setup_database(settings.admin_database_url, settings.reader_password, seed, verbose=True))
    print("Setup complete.")
    for table, n in counts.items():
        print(f"  shop.{table:<16} {n:>7} rows")


if __name__ == "__main__":
    main()
