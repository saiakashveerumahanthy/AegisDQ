"""All settings in one place. Every value can be changed with an AEGIS_* variable or .env."""

import os
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Switch off usage reporting in every tool we embed, before any of them is imported.
os.environ.setdefault("DO_NOT_TRACK", "1")
os.environ.setdefault("SODA_CORE_TELEMETRY_ENABLED", "false")
os.environ.setdefault("DBT_SEND_ANONYMOUS_USAGE_STATS", "false")

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AEGIS_", env_file=".env", extra="ignore", populate_by_name=True)

    # Runtime files live outside the project so OneDrive never syncs an open database.
    home: Path = Path.home() / ".aegisdq"

    # 127.0.0.1, not localhost: on Windows localhost tries IPv6 first and hangs.
    db_host: str = "127.0.0.1"
    db_port: int = 5440
    db_user: str = "aegis"
    db_password: str = "aegis-local"
    source_db: str = "source_db"
    meta_db: str = "aegis_meta"

    lake_url: str = "s3://aegis-lake"
    s3_endpoint: str = "http://127.0.0.1:9100"
    s3_access_key: str = "aegis"
    s3_secret_key: str = "aegis-local"

    api_url: str = "http://127.0.0.1:8100"
    dagster_host: str = "127.0.0.1"
    dagster_port: int = 3300

    max_attempts: int = 3
    llm_model: str = "qwen/qwen3.8-27b"  # best in tests/bench_models.py, 2026-12-30
    llm_usd_per_million_input: float = 0.0  # Groq free tier
    llm_usd_per_million_output: float = 0.0
    groq_api_key: str = Field("", validation_alias=AliasChoices("GROQ_API_KEY", "groq_api_key"))

    def postgres_url(self, database: str) -> str:
        return f"postgresql://{self.db_user}:{self.db_password}@{self.db_host}:{self.db_port}/{database}?connect_timeout=10"

    @property
    def warehouse_path(self) -> Path:
        return self.home / "warehouse" / "warehouse.duckdb"

    @property
    def dbt_repo(self) -> Path:
        return self.home / "dbt_repo"

    @property
    def sandboxes(self) -> Path:
        return self.home / "sandboxes"
