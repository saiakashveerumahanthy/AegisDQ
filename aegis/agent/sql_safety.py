"""Checks a proposed model before it runs anywhere. Nothing here executes the SQL."""

import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

_REF = re.compile(r"\{\{\s*ref\(\s*(['\"])(\w+)\1\s*\)\s*\}\}")
_SOURCE = re.compile(r"\{\{\s*source\(\s*(['\"])(\w+)\1\s*,\s*(['\"])(\w+)\3\s*\)\s*\}\}")
_PREFIX = "aegis_ref__"
_FORBIDDEN_NODES = (exp.Command, exp.DML, exp.DDL, exp.Drop, exp.Alter, exp.Copy, exp.Attach, exp.Detach, exp.Pragma,
                    exp.Set, exp.Use, exp.Into)
# Functions that reach outside the query: files, settings, secrets, or SQL built from text.
_FORBIDDEN_FUNCTIONS = re.compile(
    r"^(read_|write_|glob$|getenv$|query$|query_table$|current_setting$|getvariable$|pragma_|duckdb_|sniff_|parquet_"
    r"|sqlite_|postgres_|mysql_|iceberg_|delta_|http_|load_|which_secret$)")


def render(sql: str) -> str:
    """Replace dbt's ref() and source() with plain names so the SQL can be parsed."""
    sql = _REF.sub(lambda m: f"{_PREFIX}{m[2]}", sql)
    return _SOURCE.sub(lambda m: f"{_PREFIX}{m[2]}__{m[4]}", sql)


def _inputs(sql: str) -> set[str]:
    return {m[2] for m in _REF.finditer(sql)} | {f"{m[2]}.{m[4]}" for m in _SOURCE.finditer(sql)}


def _function_name(node: exp.Func) -> str:
    return (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()


def find_problems(original: str, proposed: str) -> list[str]:
    """Return every reason to refuse the proposed SQL. An empty list means it is safe to test."""
    if _PREFIX in proposed.lower():
        return ["Uses a table name reserved by AegisDQ"]
    rendered = render(proposed)
    if any(mark in rendered for mark in ("{{", "{%", "{#")):
        return ["Only ref() and source() are allowed as template code"]
    new_inputs = _inputs(proposed) - _inputs(original)
    if new_inputs:
        return [f"Reads from tables the model did not use before: {', '.join(sorted(new_inputs))}"]
    try:
        statements = [s for s in sqlglot.parse(rendered, dialect="duckdb") if s is not None]
    except (SqlglotError, RecursionError) as error:
        return [f"The SQL could not be read: {str(error)[:300]}"]
    if len(statements) != 1 or not isinstance(statements[0], exp.Query):
        return ["The model must be one SELECT statement"]

    tree, problems = statements[0], []
    if any(tree.find_all(*_FORBIDDEN_NODES)):
        problems.append("The model must be one SELECT statement and may not change anything")
    known = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        name = table.name.lower()
        allowed = isinstance(table.this, exp.Identifier) and not table.db and (name in known or name.startswith(_PREFIX))
        if not allowed:
            problems.append(f"Reads directly from a table or file: {table.sql(dialect='duckdb')[:100]}")
    for function in tree.find_all(exp.Func):
        if _FORBIDDEN_FUNCTIONS.match(_function_name(function)):
            problems.append(f"Uses a forbidden function: {_function_name(function)}")
    return problems


def raw_column_for(sql: str, output_column: str) -> str | None:
    """Find which input column feeds an output column, for example payment_amount <- amount."""
    tree = sqlglot.parse_one(render(sql), dialect="duckdb")
    for projection in tree.selects:
        if projection.alias_or_name == output_column:
            columns = {c.name for c in projection.find_all(exp.Column)}
            return columns.pop() if len(columns) == 1 else None
    return None
