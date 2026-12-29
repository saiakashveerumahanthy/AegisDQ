"""The agreed message between the pipeline (Dagster) and the healing service (API)."""

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ErrorType(StrEnum):
    SCHEMA_DRIFT = "SCHEMA_DRIFT"
    NULL_SPIKE = "NULL_SPIKE"
    TYPE_MISMATCH = "TYPE_MISMATCH"
    DUPLICATE_PK = "DUPLICATE_PK"


class IncidentEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident_id: UUID
    asset_key: str = Field(min_length=1, max_length=200)
    # The path decides which file gets rewritten, so only plain model paths are accepted.
    dbt_model_path: str = Field(pattern=r"^models/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.sql$")
    error_type: ErrorType
    error_log: str
    failed_check_yaml: str

    @property
    def model_name(self) -> str:
        return self.dbt_model_path.rsplit("/", 1)[-1].removesuffix(".sql")
