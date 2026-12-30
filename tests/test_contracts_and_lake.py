import uuid

import pytest
from pydantic import ValidationError

from aegis.contracts import ErrorType, IncidentEvent
from aegis.lake import open_lake

EVENT = dict(incident_id=str(uuid.uuid4()), asset_key="staging/stg_orders",
             dbt_model_path="models/staging/stg_orders.sql", error_type="SCHEMA_DRIFT",
             error_log="Binder Error", failed_check_yaml="check: schema")


def test_incident_event_round_trips_the_agreed_json():
    event = IncidentEvent.model_validate(EVENT)
    assert event.error_type is ErrorType.SCHEMA_DRIFT
    assert event.model_dump(mode="json") == EVENT


@pytest.mark.parametrize("change", [
    {"error_type": "SOMETHING_ELSE"}, {"incident_id": "nope"},
    {"dbt_model_path": "../../secrets.sql"}, {"dbt_model_path": "C:/x/models/a.sql"},
    {"dbt_model_path": "models/staging/schema.yml"}, {"unknown": 1},
])
def test_incident_event_rejects_bad_payloads(change):
    with pytest.raises(ValidationError):
        IncidentEvent.model_validate(EVENT | change)


def test_local_lake_stores_and_returns_files(tmp_path):
    lake = open_lake((tmp_path / "lake").as_uri())
    source = tmp_path / "a.bin"
    source.write_bytes(b"hello")
    lake.upload(source, "raw/orders/a.bin")
    assert lake.exists("raw/orders/a.bin") and not lake.exists("raw/orders/b.bin")
    lake.download("raw/orders/a.bin", tmp_path / "out" / "b.bin")
    assert (tmp_path / "out" / "b.bin").read_bytes() == b"hello"
