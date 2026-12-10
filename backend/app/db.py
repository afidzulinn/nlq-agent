import datetime as dt
import decimal
import uuid
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql
from psycopg_pool import AsyncConnectionPool

from .sql_guard import validate_select


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool


def to_jsonable(value: Any) -> Any:
    """Convert a database value into something json.dumps can handle."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, decimal.Decimal):
        return float(value) if value.is_finite() else str(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<binary {len(bytes(value))} bytes>"
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    return str(value)


class Database:
    """Thin async wrapper that only ever runs read-only, bounded queries."""

    def __init__(
        self,
        pool: AsyncConnectionPool,
        *,
        schema: str = "public",
        include_glossary: bool = True,
        max_rows: int = 200,
        timeout_ms: int = 5000,
    ) -> None:
        self.pool = pool
        self.schema = schema
        self.include_glossary = include_glossary
        self.max_rows = max_rows
        self.timeout_ms = timeout_ms
        self.table_names: set[str] = set()

    @classmethod
    async def connect(
        cls,
        url: str,
        *,
        schema: str = "public",
        include_glossary: bool = True,
        max_rows: int = 200,
        timeout_ms: int = 5000,
    ) -> "Database":
        # Fail fast with the real error if the database is unreachable; the pool alone would
        # keep retrying in the background until its timeout.
        probe = await psycopg.AsyncConnection.connect(url, connect_timeout=5)
        await probe.close()
        pool = AsyncConnectionPool(
            url,
            min_size=1,
            max_size=5,
            kwargs={"autocommit": True},
            open=False,
        )
        await pool.open(wait=True, timeout=30)
        return cls(pool, schema=schema, include_glossary=include_glossary, max_rows=max_rows, timeout_ms=timeout_ms)

    async def close(self) -> None:
        await self.pool.close()

    async def run_select(self, query: str) -> QueryResult:
        """Validate and run one SELECT. Raises UnsafeSQLError or psycopg.Error."""
        cleaned = validate_select(query, self.schema)
        return await self._execute(cleaned)

    async def _execute(self, query: str | sql.Composable) -> QueryResult:
        async with self.pool.connection() as conn:
            async with conn.transaction():
                await conn.execute("SET TRANSACTION READ ONLY")
                await conn.execute(
                    sql.SQL("SET LOCAL statement_timeout = {}").format(
                        sql.Literal(int(self.timeout_ms))
                    )
                )
                # A server-side cursor streams rows, so a huge result never loads fully into memory.
                async with conn.cursor(name="nlq_cursor") as cur:
                    await cur.execute(query)  # type: ignore[call-overload]
                    fetched = await cur.fetchmany(self.max_rows + 1)
                    columns = [col.name for col in (cur.description or [])]
        truncated = len(fetched) > self.max_rows
        rows = [[to_jsonable(v) for v in row] for row in fetched[: self.max_rows]]
        return QueryResult(columns=columns, rows=rows, truncated=truncated)

    async def describe_table(self, table: str, sample_rows: int = 3) -> dict[str, Any]:
        """Column list (with any column comments) plus a few sample rows."""
        if table not in self.table_names:
            known = ", ".join(sorted(self.table_names))
            raise ValueError(f"Unknown table '{table}'. Known tables: {known}")
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT c.column_name, c.data_type, c.is_nullable, "
                "       col_description(format('%%I.%%I', c.table_schema, c.table_name)::regclass, c.ordinal_position) "
                "FROM information_schema.columns c "
                "WHERE c.table_schema = %s AND c.table_name = %s ORDER BY c.ordinal_position",
                (self.schema, table),
            )
            columns = []
            for name, dtype, nullable, comment in await cur.fetchall():
                column = {"name": name, "type": dtype, "nullable": nullable == "YES"}
                if self.include_glossary and comment:
                    column["description"] = comment
                columns.append(column)
        sample = await self._execute(
            sql.SQL("SELECT * FROM {}.{} LIMIT {}").format(
                sql.Identifier(self.schema),
                sql.Identifier(table),
                sql.Literal(sample_rows),
            )
        )
        return {"table": table, "columns": columns, "sample_columns": sample.columns, "sample_rows": sample.rows}

    async def load_description(self) -> str:
        """The database's own COMMENT, if it has one (used to introduce the dataset to the model)."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = current_database()"
            )
            row = await cur.fetchone()
        return (row[0] if row and row[0] else "").strip()

    async def load_schema_text(self) -> str:
        """Compact schema description for the system prompt. Also fills table_names.

        Table and column comments (COMMENT ON ...) are included, so a business glossary kept in
        the database reaches the model without any code change.
        """
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT c.table_name, c.column_name, c.data_type, "
                "       col_description(format('%%I.%%I', c.table_schema, c.table_name)::regclass, c.ordinal_position) "
                "FROM information_schema.columns c "
                "JOIN information_schema.tables t "
                "  ON t.table_schema = c.table_schema AND t.table_name = c.table_name "
                "WHERE c.table_schema = %s AND t.table_type = 'BASE TABLE' "
                "ORDER BY c.table_name, c.ordinal_position",
                (self.schema,),
            )
            column_rows = await cur.fetchall()
            cur = await conn.execute(
                "SELECT cl.relname, obj_description(cl.oid, 'pg_class') "
                "FROM pg_class cl JOIN pg_namespace ns ON ns.oid = cl.relnamespace "
                "WHERE ns.nspname = %s AND cl.relkind = 'r'",
                (self.schema,),
            )
            table_comments = {name: comment for name, comment in await cur.fetchall() if comment}
            cur = await conn.execute(
                "SELECT cl.relname, pg_get_constraintdef(con.oid) "
                "FROM pg_constraint con "
                "JOIN pg_class cl ON cl.oid = con.conrelid "
                "JOIN pg_namespace ns ON ns.oid = cl.relnamespace "
                "WHERE ns.nspname = %s AND con.contype IN ('p', 'f') "
                "ORDER BY cl.relname, con.contype DESC, con.oid",
                (self.schema,),
            )
            constraint_rows = await cur.fetchall()

        columns: dict[str, list[str]] = {}
        notes: dict[str, list[str]] = {}
        for table, column, dtype, comment in column_rows:
            columns.setdefault(table, []).append(f"{column} {dtype}")
            if self.include_glossary and comment:
                notes.setdefault(table, []).append(f"{column}: {comment}")
        constraints: dict[str, list[str]] = {}
        for table, definition in constraint_rows:
            constraints.setdefault(table, []).append(definition)

        self.table_names = set(columns)
        lines = []
        for table, cols in columns.items():
            lines.append(f"{table}({', '.join(cols)})")
            if self.include_glossary and table in table_comments:
                lines.append(f"  -- {table_comments[table]}")
            for note in notes.get(table, []):
                lines.append(f"  -- {note}")
            for definition in constraints.get(table, []):
                lines.append(f"  {definition}")
        return "\n".join(lines)
