"""Static checks for model-generated SQL.

This is the first of three layers. The other two are the database role
(SELECT-only, read-only transactions) and the statement timeout. The static
check exists to give the model a clear, early error message and to block
obvious abuse; it is not meant to be the only line of defence.
"""

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

MAX_SQL_CHARS = 4000

# Anything that writes, locks, changes session state or can reach outside the database.
_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
    exp.Copy,
    exp.Command,
    exp.Set,
    exp.Use,
    exp.Grant,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Into,  # SELECT ... INTO creates a table
    exp.Lock,  # SELECT ... FOR UPDATE / SHARE
)

_BLOCKED_FUNCTIONS = {
    "set_config",
    "current_setting",
    "dblink",
    "dblink_exec",
    "lo_import",
    "lo_export",
    "lo_get",
    "lo_put",
}
_BLOCKED_FUNCTION_PREFIXES = ("pg_", "lo_")


class UnsafeSQLError(ValueError):
    """Raised when a query is not an allowed single read-only SELECT."""


def validate_select(sql: str, schema: str = "public") -> str:
    """Return the cleaned SQL if it is a single, read-only SELECT, else raise UnsafeSQLError."""
    cleaned = (sql or "").strip()
    if not cleaned:
        raise UnsafeSQLError("The query is empty.")
    if len(cleaned) > MAX_SQL_CHARS:
        raise UnsafeSQLError(f"The query is longer than {MAX_SQL_CHARS} characters.")

    try:
        statements = [s for s in sqlglot.parse(cleaned, read="postgres") if s is not None]
    except SqlglotError as exc:
        first_line = str(exc).splitlines()[0]
        raise UnsafeSQLError(f"The query could not be parsed: {first_line}") from exc

    if len(statements) != 1:
        raise UnsafeSQLError("Send exactly one SQL statement.")

    tree = statements[0]
    if not isinstance(tree, exp.Query):
        raise UnsafeSQLError("Only SELECT queries are allowed.")

    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise UnsafeSQLError(
                f"{type(node).__name__} is not allowed. Only read-only SELECT queries can run."
            )
        if isinstance(node, exp.Anonymous):
            _check_function(str(node.name))
        elif isinstance(node, exp.Table):
            _check_table(node, schema)

    return cleaned.rstrip(";").strip()


def _check_function(name: str) -> None:
    lowered = name.lower()
    if lowered in _BLOCKED_FUNCTIONS or lowered.startswith(_BLOCKED_FUNCTION_PREFIXES):
        raise UnsafeSQLError(f"The function {name}() is not allowed.")


def _check_table(node: exp.Table, schema: str) -> None:
    qualifier = node.args.get("db")
    if qualifier is not None and qualifier.name.lower() != schema.lower():
        raise UnsafeSQLError(f"Only tables in the '{schema}' schema can be queried.")
    if node.args.get("catalog") is not None:
        raise UnsafeSQLError("Cross-database references are not allowed.")
    if node.name.lower().startswith("pg_"):
        raise UnsafeSQLError("System catalog tables cannot be queried.")
