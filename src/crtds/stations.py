# -*- coding: utf-8 -*-
"""Exact station IDs and explicit administrative versions; no fuzzy inference."""
from datetime import date, datetime
import json
from typing import Literal
from pydantic import Field, model_validator
from .models import Record, Text
from .ingest import archive, now


class CityMapping(Record):
    station_id: Text
    mapping_version: Text
    city_adcode: str = Field(pattern=r"^\d{6}$")
    city_name: Text
    province: Text | None = None
    mapping_source: Text
    mapping_confidence: float = Field(ge=0, le=1)
    valid_from: date
    valid_to: date

    @model_validator(mode="after")
    def dates(self):
        if self.valid_from > self.valid_to:
            raise ValueError("Mapping validity dates reversed")
        return self


class Evidence(Record):
    service_id: Text
    origin_sequence: str = Field(pattern=r"^\d+$")
    destination_sequence: str = Field(pattern=r"^\d+$")
    status: Literal["VERIFIED", "NOT_SALEABLE"]
    reference: Text
    reviewed_by: Text
    reviewed_at: datetime


def import_reference(store, workspace, path, kind):
    content = path.read_bytes()
    digest, saved = archive(content, workspace)
    model = CityMapping if kind == "mapping" else Evidence
    table = "city_mappings" if kind == "mapping" else "od_evidence"
    keys = ("station_id", "mapping_version") if kind == "mapping" else ("service_id", "origin_sequence", "destination_sequence")
    records = [model.model_validate(r) for r in json.loads(content)]
    with store.transaction():
        for record in records:
            values = record.model_dump()
            if kind == "evidence":
                seqs = {r[0] for r in store.conn.execute("SELECT stop_sequence FROM train_stops WHERE service_id=?", [record.service_id]).fetchall()}
                if record.origin_sequence not in seqs or record.destination_sequence not in seqs or int(record.origin_sequence) >= int(record.destination_sequence):
                    raise ValueError("Evidence requires existing forward stop sequences")
            prior = store.conn.execute(f"SELECT {','.join(values)} FROM {table} WHERE " + " AND ".join(k + "=?" for k in keys), [values[k] for k in keys]).fetchone()
            if prior is not None and prior != tuple(values.values()):
                raise ValueError("Conflicting reference; explicit revision required")
            if prior is None:
                store.conn.execute(f"INSERT INTO {table} VALUES (" + ",".join("?" for _ in range(len(values)+1)) + ")", [*values.values(), digest])
        store.conn.execute("INSERT INTO reference_imports VALUES (?,?,?,?) ON CONFLICT DO NOTHING", [digest, kind, str(saved.relative_to(workspace)), now()])
    return {"records": len(records), "content_hash": digest}


def mapping_for(store, station, day, version=None):
    if version:
        assessment=store.conn.execute("SELECT status FROM mapping_assessments WHERE station_id=? AND mapping_version=?",[station,version]).fetchone()
        if assessment and assessment[0] not in ("VERIFIED","PROVISIONAL"):
            return None
        rows = store.conn.execute("""SELECT city_adcode,city_name,mapping_version,mapping_source FROM city_mappings
            WHERE station_id=? AND mapping_version=? AND valid_from<=? AND valid_to>=?""", [station, version, day, day]).fetchall()
        if rows:
            return dict(zip(("city_adcode", "city_name", "mapping_version", "mapping_source"), rows[0]))
    # Legacy inline mappings are available only when explicitly selecting their version.
    if version:
        row = store.conn.execute("""SELECT city_adcode,city_name,mapping_version,mapping_source FROM stations
            WHERE station_id=? AND mapping_version=? AND city_adcode IS NOT NULL""", [station, version]).fetchone()
        explicit = store.conn.execute("SELECT 1 FROM city_mappings WHERE station_id=? AND mapping_version=?", [station, version]).fetchone()
        if row and not explicit:
            return dict(zip(("city_adcode", "city_name", "mapping_version", "mapping_source"), row))
    return None


def mapping_report(store, services, version):
    rows = []
    for day in sorted({s["service_date"] for s in services}):
        ids = {s["service_id"] for s in services if s["service_date"] == day}
        stations = {r[0] for sid in ids for r in store.conn.execute("SELECT station_id FROM train_stops WHERE service_id=?", [sid]).fetchall()}
        for sid in sorted(stations):
            name, code = store.conn.execute("SELECT station_name,station_code FROM stations WHERE station_id=?", [sid]).fetchone()
            mapping = mapping_for(store, sid, day, version)
            rows.append(dict(service_date=str(day), station_id=sid, station_name=name, station_code=code,
                             city_adcode=mapping["city_adcode"] if mapping else None,
                             city_name=mapping["city_name"] if mapping else None,
                             mapping_version=version, mapping_source=mapping["mapping_source"] if mapping else None,
                             status="MAPPED" if mapping else "PENDING_REVIEW"))
    return rows


def annotate_station_od(store, rows, version):
    cache = {}
    for row in rows:
        for station in (row["origin_station_id"],row["destination_station_id"]):
            key=(station,row["service_date"])
            if key not in cache: cache[key]=mapping_for(store,station,row["service_date"],version)
        a = cache[(row["origin_station_id"],row["service_date"])]
        b = cache[(row["destination_station_id"],row["service_date"])]
        row.update(origin_city=a["city_adcode"] if a else None, destination_city=b["city_adcode"] if b else None,
                   mapping_version=version, intracity=a["city_adcode"] == b["city_adcode"] if a and b else None)
    return rows
