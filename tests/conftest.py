import os
import uuid

os.environ["DO_NOT_TRACK"] = "1"
os.environ["SODA_CORE_TELEMETRY_ENABLED"] = "false"
os.environ["DBT_SEND_ANONYMOUS_USAGE_STATS"] = "false"
os.environ.pop("GROQ_API_KEY", None)  # tests never call a paid or remote model

import psycopg
import pytest

from aegis.config import Settings


@pytest.fixture
def settings(tmp_path):
    """Real Postgres databases, unique to one test and dropped afterwards."""
    admin = Settings(_env_file=None).postgres_url("postgres")
    tag = uuid.uuid4().hex[:8]
    names = [f"test_source_{tag}", f"test_meta_{tag}"]
    with psycopg.connect(admin, autocommit=True) as conn:
        for name in names:
            conn.execute(f'create database "{name}"')
    yield Settings(
        _env_file=None, home=tmp_path / "home", source_db=names[0], meta_db=names[1],
        lake_url=(tmp_path / "lake").as_uri(), groq_api_key="",
    )
    with psycopg.connect(admin, autocommit=True) as conn:
        for name in names:
            conn.execute(f'drop database "{name}" with (force)')


@pytest.fixture(scope="session")
def template(tmp_path_factory):
    """One healthy shop + warehouse per test worker. Tests copy it instead of rebuilding it."""
    from aegis import bootstrap, warehouse
    from aegis.dbt_runner import run_build
    from aegis.lake import open_lake

    root = tmp_path_factory.mktemp("template")
    tag = uuid.uuid4().hex[:8]
    cfg = Settings(_env_file=None, home=root / "home", source_db=f"tmpl_source_{tag}", meta_db=f"tmpl_meta_{tag}",
                   lake_url=(root / "lake").as_uri(), groq_api_key="")
    bootstrap.prepare(cfg, customers=60, orders=400)
    lake = open_lake(cfg.lake_url, cfg)
    warehouse.load_raw(cfg, lake, "seed")
    result = run_build(cfg.dbt_repo, cfg.warehouse_path, root / "target")
    assert result.ok, result.summary()
    warehouse.publish_last_good(cfg, lake)
    yield cfg, root
    with psycopg.connect(cfg.postgres_url("postgres"), autocommit=True) as conn:
        for name in (cfg.source_db, cfg.meta_db):
            conn.execute(f'drop database "{name}" with (force)')


@pytest.fixture
def healthy(template, tmp_path):
    import shutil

    cfg, root = template
    tag = uuid.uuid4().hex[:8]
    copy = cfg.model_copy(update=dict(home=tmp_path / "home", lake_url=(tmp_path / "lake").as_uri(),
                                      source_db=f"test_source_{tag}", meta_db=f"test_meta_{tag}"))
    shutil.copytree(root / "home", copy.home)
    shutil.copytree(root / "lake", tmp_path / "lake")
    with psycopg.connect(cfg.postgres_url("postgres"), autocommit=True) as conn:
        conn.execute(f'create database "{copy.source_db}" template "{cfg.source_db}"')
        conn.execute(f'create database "{copy.meta_db}" template "{cfg.meta_db}"')
    yield copy
    with psycopg.connect(cfg.postgres_url("postgres"), autocommit=True) as conn:
        for name in (copy.source_db, copy.meta_db):
            conn.execute(f'drop database "{name}" with (force)')


@pytest.fixture
def break_shop(healthy, tmp_path):
    """Inject chaos, reload raw data, rebuild, and return the incident the pipeline would send."""
    from aegis import failures, warehouse
    from aegis.dbt_runner import run_build
    from aegis.lake import open_lake
    from aegis.source.chaos import inject

    def run(mode):
        inject(healthy, mode)
        warehouse.load_raw(healthy, open_lake(healthy.lake_url, healthy), "broken")
        result = run_build(healthy.dbt_repo, healthy.warehouse_path, tmp_path / "broken_target")
        assert not result.ok
        return failures.describe(result, uuid.uuid4())

    return run
