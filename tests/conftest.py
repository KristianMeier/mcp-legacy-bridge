from __future__ import annotations

import os

import asyncpg
import pytest

from mcp_legacy.config import load_dotenv

load_dotenv()


@pytest.fixture(scope="session")
def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("DATABASE_URL er ikke sat (kør docker compose up -d og opret .env)")
    return url


@pytest.fixture(scope="session")
async def reader(database_url):
    try:
        conn = await asyncpg.connect(database_url, timeout=5)
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"Legacy-databasen kører ikke: {exc}")
    yield conn
    await conn.close()
