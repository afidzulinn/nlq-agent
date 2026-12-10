import os

import pytest

from app.db import Database


@pytest.fixture
async def db():
    """A Database on the test Chinook instance. Skipped unless TEST_DATABASE_URL is set."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    database = await Database.connect(url, max_rows=50, timeout_ms=2000)
    await database.load_schema_text()
    yield database
    await database.close()


@pytest.fixture
async def financial_db():
    """The Czech bank (Berka) database. Skipped unless TEST_FINANCIAL_DATABASE_URL is set."""
    url = os.environ.get("TEST_FINANCIAL_DATABASE_URL")
    if not url:
        pytest.skip("TEST_FINANCIAL_DATABASE_URL not set")
    database = await Database.connect(url, max_rows=50, timeout_ms=15000)
    await database.load_schema_text()
    yield database
    await database.close()
