from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass

import anyio
import pytest
from mcp import Client

from opsgate.config import Settings
from opsgate.devtools.seed import SeedConfig
from opsgate.devtools.setup_db import setup_database
from opsgate.server import create_server

READER_PASSWORD = "reader-test-password"


@dataclass(frozen=True)
class DatabaseInfo:
    admin_dsn: str
    reader_dsn: str
    counts: dict[str, int]


def _docker_available() -> bool:
    try:
        import docker

        docker.from_env().ping()
        return True
    except Exception:
        return False


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def database() -> Iterator[DatabaseInfo]:
    if not _docker_available():
        pytest.skip("Docker is not running; integration tests skipped.")
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(
        "postgres:17-alpine", username="opsgate_owner", password="owner-test-password", dbname="opsgate", driver=None
    ) as pg:
        admin_dsn = pg.get_connection_url()
        counts = anyio.run(setup_database, admin_dsn, READER_PASSWORD, SeedConfig.small())
        host, port = pg.get_container_host_ip(), pg.get_exposed_port(5432)
        yield DatabaseInfo(
            admin_dsn=admin_dsn,
            reader_dsn=f"postgresql://mcp_reader:{READER_PASSWORD}@{host}:{port}/opsgate",
            counts=counts,
        )


def make_settings(database: DatabaseInfo, **overrides: object) -> Settings:
    return Settings(database_url=database.reader_dsn, _env_file=None, **overrides)  # type: ignore[call-arg]


@pytest.fixture
async def client(database: DatabaseInfo) -> AsyncIterator[Client]:
    async with Client(create_server(make_settings(database))) as c:
        yield c
