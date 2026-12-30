"""First-time setup: databases, storage bucket, shop data and the live dbt repository."""

import psycopg
from psycopg import sql

from aegis import dbt_runner
from aegis.config import Settings
from aegis.lake import S3Lake, open_lake
from aegis.repo import DbtRepo
from aegis.source.generator import seed_source


def _create_databases(settings: Settings, names: list[str]) -> None:
    with psycopg.connect(settings.postgres_url("postgres"), autocommit=True) as conn:
        for name in names:
            if not conn.execute("select 1 from pg_database where datname = %s", [name]).fetchone():
                try:
                    conn.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
                except (psycopg.errors.DuplicateDatabase, psycopg.errors.UniqueViolation):
                    pass  # another setup created it at the same moment


def _source_is_empty(settings: Settings) -> bool:
    with psycopg.connect(settings.postgres_url(settings.source_db)) as conn:
        return conn.execute("select to_regclass('public.orders')").fetchone()[0] is None


def prepare(settings: Settings, customers: int = 500, orders: int = 5000) -> None:
    """Safe to run on every start: anything that already exists is left alone."""
    _create_databases(settings, [settings.source_db, settings.meta_db, "dagster"])
    lake = open_lake(settings.lake_url, settings)
    if isinstance(lake, S3Lake):
        lake.create_bucket()
    if _source_is_empty(settings):
        seed_source(settings, customers, orders)
    DbtRepo(settings.dbt_repo).create()
    settings.warehouse_path.parent.mkdir(parents=True, exist_ok=True)
    dbt_runner.parse(settings.dbt_repo, settings.home / "manifest")
