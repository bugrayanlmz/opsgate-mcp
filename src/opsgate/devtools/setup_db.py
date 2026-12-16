"""Geliştirme veritabanını sıfırdan kurar: şema, açıklamalar, roller ve örnek veri.

    uv run opsgate-setup            # tam veri
    uv run opsgate-setup --small    # hızlı, küçük veri

Veritabanı sahibi (süper kullanıcı) bağlantısıyla çalışır; MCP server bu bağlantıyı asla kullanmaz.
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

    admin_database_url: str = Field(description="Veritabanı sahibi rolüyle bağlantı adresi.")
    reader_password: str = Field(min_length=8, description="mcp_reader rolüne atanacak şifre.")


async def setup_database(
    admin_dsn: str, reader_password: str, seed: SeedConfig | None = None, *, verbose: bool = False
) -> dict[str, int]:
    """Şemayı silip yeniden kurar ve (seed verilirse) veriyi yükler. Tablo başına satır sayısını döner."""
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
                    print(f"Veri üretildi ({time.perf_counter() - started:.1f} sn)")
                for table, columns in COLUMNS.items():
                    rows = getattr(dataset, table)
                    await conn.copy_records_to_table(table, schema_name="shop", columns=columns, records=rows)
                    await conn.execute(
                        f"SELECT setval(pg_get_serial_sequence('shop.{table}', 'id'), "
                        f"(SELECT coalesce(max(id), 0) + 1 FROM shop.{table}), false)"
                    )
                    counts[table] = len(rows)
        await conn.execute("ANALYZE")  # katalogdaki yaklaşık satır sayıları için
        return counts
    finally:
        await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="OpsGate geliştirme veritabanını kurar (mevcut shop şeması silinir).")
    parser.add_argument("--small", action="store_true", help="küçük veri seti (testler için)")
    parser.add_argument("--no-seed", action="store_true", help="yalnızca şema ve roller")
    parser.add_argument("--seed", type=int, default=42, help="rastgelelik tohumu")
    parser.add_argument("--anchor", type=datetime.fromisoformat, help="verinin 'şimdi'si, ör. 2026-12-01T12:00")
    args = parser.parse_args()

    settings = SetupSettings()  # pyright: ignore[reportCallIssue]
    seed = None
    if not args.no_seed:
        anchor = args.anchor.replace(tzinfo=args.anchor.tzinfo or TZ) if args.anchor else None
        seed = (SeedConfig.small if args.small else SeedConfig)(seed=args.seed, anchor=anchor)

    counts = asyncio.run(setup_database(settings.admin_database_url, settings.reader_password, seed, verbose=True))
    print("Kurulum tamam.")
    for table, n in counts.items():
        print(f"  shop.{table:<16} {n:>7} satır")


if __name__ == "__main__":
    main()
