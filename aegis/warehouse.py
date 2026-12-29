"""The DuckDB warehouse: loading raw tables, copying it safely, and reading its columns."""

import shutil
import time
from contextlib import contextmanager
from pathlib import Path

import duckdb
import psycopg
import pyarrow as pa
import pyarrow.parquet as pq

from aegis.config import Settings
from aegis.lake import Lake

# raw table -> its key column and the staging model that cleans it
RAW_TABLES = {
    "customers": ("customer_id", "stg_customers"),
    "orders": ("order_id", "stg_orders"),
    "payments": ("payment_id", "stg_payments"),
}
LAST_GOOD_KEY = "warehouse/last_good/warehouse.duckdb"
_ARROW_TYPES = {"int4": pa.int32(), "int8": pa.int64(), "text": pa.string(),
                "numeric": pa.decimal128(12, 2), "timestamp": pa.timestamp("us")}


@contextmanager
def connect(path: Path, read_only: bool = False, wait_seconds: float = 60):
    """Open the warehouse. DuckDB allows one writing program at a time, so wait for our turn."""
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            con = duckdb.connect(str(path), read_only=read_only)
            break
        except duckdb.IOException:
            if not path.exists() or time.monotonic() > deadline:
                raise
            time.sleep(0.25)
    try:
        yield con
    finally:
        con.close()


def _read_source_table(conn: psycopg.Connection, table: str) -> pa.Table:
    cursor = conn.execute(f"select * from {table}")
    names = [c.name for c in cursor.description]
    # Use Postgres' own types: guessing from values fails when a column is all null.
    types = [_ARROW_TYPES[conn.adapters.types[c.type_code].name] for c in cursor.description]
    rows = cursor.fetchall()
    columns = zip(*rows) if rows else [[] for _ in names]
    return pa.table([pa.array(list(v), type=t) for v, t in zip(columns, types)], names=names)


def load_raw(settings: Settings, lake: Lake, run_id: str) -> dict[str, int]:
    """Postgres -> Parquet file in the lake -> DuckDB raw table. Safe to repeat."""
    scratch = settings.home / "scratch" / run_id
    scratch.mkdir(parents=True, exist_ok=True)
    counts = {}
    try:
        with psycopg.connect(settings.postgres_url(settings.source_db)) as conn:
            conn.execute("set transaction isolation level repeatable read")
            for table in RAW_TABLES:
                data = _read_source_table(conn, table)
                pq.write_table(data, scratch / f"{table}.parquet")
                counts[table] = data.num_rows
        for table in RAW_TABLES:
            key = f"raw/{table}/{run_id}.parquet"
            lake.upload(scratch / f"{table}.parquet", key)
            lake.download(key, scratch / f"{table}.from_lake.parquet")
        with connect(settings.warehouse_path) as con:
            con.execute("create schema if not exists raw")
            con.execute("begin")
            for table in RAW_TABLES:
                con.execute(f"create or replace table raw.{table} as select * from read_parquet(?)",
                            [str(scratch / f"{table}.from_lake.parquet")])
            con.execute("commit")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return counts


def clone(source: Path, target: Path) -> None:
    """Copy the warehouse while holding a read lock, so nobody can write during the copy."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with connect(source, read_only=True):
        shutil.copyfile(source, target)
        wal = source.with_name(source.name + ".wal")
        if wal.exists():
            shutil.copyfile(wal, target.with_name(target.name + ".wal"))


def publish_last_good(settings: Settings, lake: Lake) -> None:
    copy = settings.home / "scratch" / "last_good" / "warehouse.duckdb"
    clone(settings.warehouse_path, copy)
    lake.upload(copy, LAST_GOOD_KEY)
    shutil.rmtree(copy.parent, ignore_errors=True)


def fetch_last_good(lake: Lake, target: Path) -> bool:
    if not lake.exists(LAST_GOOD_KEY):
        return False
    lake.download(LAST_GOOD_KEY, target)
    return True


def columns(con: duckdb.DuckDBPyConnection, schema: str, table: str) -> dict[str, str]:
    return dict(con.execute(
        "select column_name, data_type from information_schema.columns"
        " where table_catalog = current_database() and table_schema = ? and table_name = ?"
        " order by ordinal_position", [schema, table]).fetchall())


def raw_columns(con: duckdb.DuckDBPyConnection) -> dict[str, dict[str, str]]:
    return {table: columns(con, "raw", table) for table in RAW_TABLES}
