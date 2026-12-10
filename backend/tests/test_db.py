import psycopg
import pytest

from app.sql_guard import UnsafeSQLError


async def test_run_select_returns_columns_and_rows(db):
    result = await db.run_select("SELECT genre_id, name FROM genre ORDER BY genre_id LIMIT 3")
    assert result.columns == ["genre_id", "name"]
    assert result.rows[0] == [1, "Rock"]
    assert len(result.rows) == 3
    assert result.truncated is False


async def test_large_results_are_truncated_at_max_rows(db):
    result = await db.run_select("SELECT track_id FROM track")
    assert len(result.rows) == db.max_rows
    assert result.truncated is True


async def test_numeric_values_are_json_friendly(db):
    result = await db.run_select("SELECT SUM(total) AS revenue FROM invoice")
    assert isinstance(result.rows[0][0], float)


async def test_guard_runs_before_the_database(db):
    with pytest.raises(UnsafeSQLError):
        await db.run_select("DELETE FROM artist")


async def test_database_blocks_writes_even_if_the_guard_is_bypassed(db):
    with pytest.raises(psycopg.Error):
        await db._execute("DELETE FROM artist")


async def test_statement_timeout_cancels_slow_queries(db):
    with pytest.raises(psycopg.errors.QueryCanceled):
        await db._execute("SELECT pg_sleep(5)")


async def test_describe_table_returns_columns_and_samples(db):
    info = await db.describe_table("customer")
    names = [c["name"] for c in info["columns"]]
    assert "country" in names
    assert len(info["sample_rows"]) == 3


async def test_describe_unknown_table_lists_known_tables(db):
    with pytest.raises(ValueError, match="Known tables"):
        await db.describe_table("users; DROP TABLE artist")



async def test_schema_text_content(db):
    text = await db.load_schema_text()
    assert "invoice_line(" in text
    assert "FOREIGN KEY (invoice_id) REFERENCES invoice(invoice_id)" in text
    assert "pg_" not in text


async def test_financial_schema_text_carries_the_glossary(financial_db):
    text = await financial_db.load_schema_text()
    assert "status: 'A' = contract finished, no problems" in text
    assert "-- Bank accounts." in text
    assert "FOREIGN KEY (account_id) REFERENCES account(account_id)" in text


async def test_glossary_can_be_withheld_from_prompt_and_table_tool(financial_db):
    financial_db.include_glossary = False
    text = await financial_db.load_schema_text()
    assert "  -- " not in text
    assert "FOREIGN KEY (account_id) REFERENCES account(account_id)" in text
    info = await financial_db.describe_table("loan")
    assert all("description" not in col for col in info["columns"])
    assert len(info["sample_rows"]) == 3


async def test_financial_description_comes_from_the_database_comment(financial_db):
    assert "Czech bank" in await financial_db.load_description()


async def test_reserved_word_table_can_be_queried_when_quoted(financial_db):
    result = await financial_db.run_select('SELECT COUNT(*) FROM "order"')
    assert result.rows == [[6471]]


async def test_describe_table_includes_column_descriptions(financial_db):
    info = await financial_db.describe_table("loan")
    status = next(c for c in info["columns"] if c["name"] == "status")
    assert "client in debt" in status["description"]
