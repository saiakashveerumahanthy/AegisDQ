"""Dagster loads this file: `dagster ... -m aegis.pipeline.workspace`."""

from aegis.config import Settings
from aegis.pipeline.definitions import build

defs = build(Settings())
