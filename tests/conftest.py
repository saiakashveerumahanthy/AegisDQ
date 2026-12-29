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
