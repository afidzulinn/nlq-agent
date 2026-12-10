import pytest

from app.sql_guard import UnsafeSQLError, validate_select

ALLOWED = [
    "SELECT * FROM artist",
    "select name from genre order by name limit 5;",
    "WITH t AS (SELECT customer_id, SUM(total) s FROM invoice GROUP BY 1) SELECT * FROM t",
    "SELECT 1 UNION SELECT 2",
    "SELECT a.title FROM public.album a JOIN artist r ON r.artist_id = a.artist_id",
    "SELECT billing_country, COUNT(*) FROM invoice GROUP BY billing_country HAVING COUNT(*) > 10",
    "SELECT EXTRACT(YEAR FROM invoice_date) AS y, SUM(total) FROM invoice GROUP BY y",
]

REJECTED = [
    ("", "empty"),
    ("   ", "empty"),
    ("DELETE FROM artist", "SELECT"),
    ("UPDATE artist SET name = 'x'", "SELECT"),
    ("INSERT INTO genre VALUES (99, 'x')", "SELECT"),
    ("DROP TABLE artist", "SELECT"),
    ("CREATE TABLE t (id int)", "SELECT"),
    ("TRUNCATE artist", "SELECT"),
    ("SELECT 1; DROP TABLE artist", "exactly one"),
    ("SELECT 1; SELECT 2", "exactly one"),
    ("SELECT * INTO backup FROM artist", "Into"),
    ("SELECT * FROM artist FOR UPDATE", "Lock"),
    ("SELECT pg_sleep(30)", "not allowed"),
    ("SELECT pg_read_file('/etc/passwd')", "not allowed"),
    ("SELECT lo_import('/etc/passwd')", "not allowed"),
    ("SELECT set_config('role', 'postgres', false)", "not allowed"),
    ("SELECT * FROM pg_catalog.pg_user", "schema"),
    ("SELECT * FROM information_schema.tables", "schema"),
    ("SELECT * FROM pg_roles", "System catalog"),
    ("SELECT * FROM other_db.public.artist", "Cross-database"),
    ("SET ROLE postgres", "SELECT"),
    ("COPY artist TO STDOUT", "SELECT"),
    ("EXPLAIN SELECT 1", "SELECT"),
    ("SELEC * FROM artist", "parsed"),
    ("SELECT " + "x," * 3000 + "1", "longer"),
]


@pytest.mark.parametrize("query", ALLOWED)
def test_allows_read_only_selects(query):
    cleaned = validate_select(query)
    assert not cleaned.endswith(";")


@pytest.mark.parametrize(("query", "fragment"), REJECTED)
def test_rejects_unsafe_queries(query, fragment):
    with pytest.raises(UnsafeSQLError) as info:
        validate_select(query)
    assert fragment.lower() in str(info.value).lower()
