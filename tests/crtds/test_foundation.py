# -*- coding: utf-8 -*-
from pathlib import Path
import hashlib
import json
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner
from crtds.cli import app
from crtds.config import Source, load_config
from crtds.models import Bundle, JobStatus
from crtds.ingest import ingest
from crtds.storage import Store
from crtds.quality import quality

FIXTURE = Path(__file__).parents[1] / "fixtures" / "sample.json"


@pytest.fixture
def payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def source():
    return Source(source_id="synthetic_fixture", source_version="v1", usage_basis="Synthetic test fixture", allow_archive=True)


def save(tmp_path, payload):
    path = tmp_path / "input.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_roundtrip_idempotency_and_quality(tmp_path, source):
    a = ingest(FIXTURE, source, tmp_path)
    b = ingest(FIXTURE, source, tmp_path)
    assert a["status"] == "COMPLETED" and a["inserted"] == 9
    assert b["duplicate"] and b["inserted"] == 0
    with Store(tmp_path) as store:
        assert store.conn.execute("SELECT stop_sequence FROM train_stops ORDER BY stop_sequence").fetchall() == [("01",), ("02",), ("03",)]
        assert store.conn.execute("SELECT price FROM ticket_prices WHERE price_id='fixture:fare002'").fetchone() == (None,)
        assert len(store.jobs()) == 1
        q = quality(store, tmp_path)
        assert q["station_mapping_coverage"] == 2 / 3
        assert q["fare_field_coverage"] == 0.5
        assert q["national_coverage"] is None
    raw = next((tmp_path / "data/raw").glob("*.json"))
    assert raw.read_bytes() == FIXTURE.read_bytes()
    assert raw.stem == hashlib.sha256(FIXTURE.read_bytes()).hexdigest()


@pytest.mark.parametrize("table,index,field,value", [
    ("stations", 0, "station_code", "bad"),
    ("stations", 0, "longitude", float("nan")),
    ("stations", 0, "mapping_version", None),
    ("train_services", 0, "service_date", "2026-02-30"),
    ("train_services", 0, "display_code", "bad"),
    ("train_services", 0, "train_type", "G"),
    ("train_services", 0, "origin_station", "missing"),
    ("train_services", 0, "collected_at", "2026-10-23T00:00:00"),
    ("train_stops", 1, "stop_sequence", "1"),
    ("train_stops", 1, "station_id", "missing"),
    ("train_stops", 1, "arrival_day_offset", 0),
    ("train_stops", 1, "departure_datetime", "2026-10-24T05:00:00+08:00"),
    ("ticket_prices", 0, "price", "-1"),
    ("ticket_prices", 0, "price", "NaN"),
    ("ticket_prices", 0, "travel_date", "2026-10-23"),
    ("ticket_prices", 0, "seat_class", "invented"),
    ("ticket_prices", 0, "validation_status", "VERIFIED"),
])
def test_invalid_data_quarantined(tmp_path, source, payload, table, index, field, value):
    payload[table][index][field] = value
    result = ingest(save(tmp_path, payload), source, tmp_path)
    assert result["status"] == "PARSE_ERROR"
    with Store(tmp_path) as store:
        assert store.conn.execute("SELECT count(*) FROM stations").fetchone()[0] == 0
        assert store.conn.execute("SELECT status FROM raw_archives").fetchone()[0] == "QUARANTINED"
        assert store.conn.execute("SELECT count(*) FROM quality_issues").fetchone()[0] == 1


def test_malformed_json_and_retry(tmp_path, source):
    path = tmp_path / "broken.json"
    path.write_text('{"stations":', encoding="utf-8")
    first = ingest(path, source, tmp_path)
    second = ingest(path, source, tmp_path)
    assert first["job_id"] == second["job_id"]
    with Store(tmp_path) as store:
        assert store.jobs()[0]["attempts"] == 2


def test_semantic_duplicate_different_bytes(tmp_path, source, payload):
    ingest(FIXTURE, source, tmp_path)
    result = ingest(save(tmp_path, payload), source, tmp_path)
    assert result["status"] == "COMPLETED" and result["inserted"] == 0


def test_conflict_rolls_back_preserves_original(tmp_path, source, payload):
    ingest(FIXTURE, source, tmp_path)
    payload["stations"].insert(0, {"station_id": "new", "station_name": "new"})
    payload["stations"][1]["station_name"] = "changed"
    result = ingest(save(tmp_path, payload), source, tmp_path)
    assert result["status"] == "PARSE_ERROR"
    with Store(tmp_path) as store:
        assert store.conn.execute("SELECT count(*) FROM stations").fetchone()[0] == 3
        assert store.conn.execute("SELECT station_name FROM stations WHERE station_id='fixture:2026:BJP'").fetchone()[0] == "北京测试站"


def test_runtime_failure_and_resume_same_bytes(tmp_path, source, monkeypatch):
    original = Store.insert_bundle
    def fail(self, bundle, job_id):
        original(self, bundle, job_id)
        raise RuntimeError("simulated crash before commit")
    monkeypatch.setattr(Store, "insert_bundle", fail)
    assert ingest(FIXTURE, source, tmp_path)["status"] == "FAILED"
    with Store(tmp_path) as store:
        assert store.conn.execute("SELECT count(*) FROM train_services").fetchone()[0] == 0
    monkeypatch.setattr(Store, "insert_bundle", original)
    assert ingest(FIXTURE, source, tmp_path)["status"] == "COMPLETED"
    with Store(tmp_path) as store:
        assert store.jobs()[0]["attempts"] == 2


def test_interrupt_is_cancelled_and_atomic(tmp_path, source, monkeypatch):
    original = Store.insert_bundle
    def cancel(self, bundle, job_id):
        original(self, bundle, job_id)
        raise KeyboardInterrupt()
    monkeypatch.setattr(Store, "insert_bundle", cancel)
    with pytest.raises(KeyboardInterrupt):
        ingest(FIXTURE, source, tmp_path)
    with Store(tmp_path) as store:
        assert store.jobs()[0]["status"] == "CANCELLED"
        assert store.conn.execute("SELECT count(*) FROM stations").fetchone()[0] == 0


def test_archive_permission_and_tampering(tmp_path, source):
    source.allow_archive = False
    with pytest.raises(ValueError, match="forbids"):
        ingest(FIXTURE, source, tmp_path)
    assert not (tmp_path / "data").exists()
    source.allow_archive = True
    ingest(FIXTURE, source, tmp_path)
    next((tmp_path / "data/raw").glob("*.json")).write_bytes(b"changed")
    with Store(tmp_path) as store:
        assert len(quality(store, tmp_path)["archive_integrity_failures"]) == 1
    with pytest.raises(ValueError, match="modified"):
        ingest(FIXTURE, source, tmp_path)


def test_missing_time_is_not_inferred(payload):
    payload["train_stops"][1]["arrival_datetime"] = None
    payload["train_stops"][1]["arrival_day_offset"] = None
    assert Bundle.model_validate(payload).train_stops[1].arrival_datetime is None


def test_empty_is_not_no_service(tmp_path, source):
    result = ingest(save(tmp_path, {}), source, tmp_path)
    assert result["status"] == "COMPLETED" and result["inserted"] == 0
    with Store(tmp_path) as store:
        assert quality(store, tmp_path)["station_mapping_coverage"] is None


def test_unknown_fields_and_wrong_source(tmp_path, source, payload):
    payload["unexpected"] = True
    assert ingest(save(tmp_path, payload), source, tmp_path)["status"] == "PARSE_ERROR"
    del payload["unexpected"]
    source.source_id = "different"
    assert ingest(save(tmp_path, payload), source, tmp_path)["status"] == "PARSE_ERROR"


def test_statuses_distinct():
    assert len(JobStatus) == 11


def test_existing_service_stop_set_cannot_be_extended(tmp_path, source, payload):
    ingest(FIXTURE, source, tmp_path)
    payload["train_stops"].append({"service_id": payload["train_services"][0]["service_id"],
        "stop_sequence": "04", "station_id": "fixture:2026:GZQ", "source_id": "synthetic_fixture"})
    result = ingest(save(tmp_path, payload), source, tmp_path)
    assert result["status"] == "PARSE_ERROR"
    with Store(tmp_path) as store:
        assert store.conn.execute("SELECT count(*) FROM train_stops").fetchone()[0] == 3


def test_same_train_on_two_dates_is_two_services(tmp_path, source, payload):
    from datetime import datetime, timedelta
    ingest(FIXTURE, source, tmp_path)
    old_id = payload["train_services"][0]["service_id"]
    new_id = old_id.replace("2026-10-23", "2026-10-24")
    payload["train_services"][0]["service_id"] = new_id
    payload["train_services"][0]["service_date"] = "2026-10-24"
    for stop in payload["train_stops"]:
        stop["service_id"] = new_id
        for key in ("arrival_datetime", "departure_datetime"):
            if stop.get(key):
                stop[key] = (datetime.fromisoformat(stop[key]) + timedelta(days=1)).isoformat()
    payload["ticket_prices"] = []
    assert ingest(save(tmp_path, payload), source, tmp_path)["status"] == "COMPLETED"
    with Store(tmp_path) as store:
        assert store.conn.execute("SELECT count(*) FROM train_services").fetchone()[0] == 2


def test_source_declaration_is_immutable(tmp_path, source):
    ingest(FIXTURE, source, tmp_path)
    source.usage_basis = "different claim"
    with pytest.raises(ValueError, match="declaration changed"):
        ingest(FIXTURE, source, tmp_path)


def test_cli_flow_from_other_cwd(tmp_path, monkeypatch):
    conf = tmp_path / "conf.yaml"
    conf.write_text('workspace: output\nsources:\n  local:\n    source_id: synthetic_fixture\n    source_version: v1\n    usage_basis: Synthetic test fixture\n    allow_archive: true\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    for args in (["--help"], ["--config", str(conf), "init"],
                 ["--config", str(conf), "sources", "list"],
                 ["--config", str(conf), "ingest", "--path", str(FIXTURE.resolve())],
                 ["--config", str(conf), "jobs", "status"],
                 ["--config", str(conf), "validate", "--report"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
    assert (tmp_path / "output/reports/quality.md").is_file()
    assert (tmp_path / "output/logs/crtds.log").is_file()
    result = runner.invoke(app, ["--config", str(conf), "ingest", "--source", "missing", "--path", str(FIXTURE)])
    assert result.exit_code == 2
