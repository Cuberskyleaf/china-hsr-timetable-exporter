# -*- coding: utf-8 -*-
"""Append-only source-qualified station history and explicit review decisions."""
from datetime import date, datetime
from pathlib import Path
from typing import Literal
import json
import hashlib
from collections import defaultdict
from pydantic import Field, model_validator
from .models import Record, Text, Bundle
from .ingest import archive, now, ingest
from .od import dictionaries


class StationRecord(Record):
    record_id: Text
    station_id: Text
    station_code: str | None = None
    station_name: Text
    source_id: Text
    source_version: Text
    valid_from: date
    valid_to: date
    city_name: str | None = None
    city_adcode: str | None = Field(default=None, pattern=r"^\d{6}$")
    province: str | None = None
    longitude: float | None = Field(default=None, ge=-180, le=180)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    coordinate_source: str | None = None
    coordinate_status: Literal["VERIFIED", "PROVISIONAL", "UNMATCHED", "CONFLICT"] = "UNMATCHED"
    mapping_status: Literal["PROVISIONAL", "UNMATCHED", "CONFLICT"] = "UNMATCHED"
    mapping_source: str | None = None
    mapping_version: str | None = None
    lifecycle: Literal["ACTIVE", "RENAMED", "CLOSED", "PLANNED", "UNKNOWN"] = "UNKNOWN"
    supersedes: str | None = None

    @model_validator(mode="after")
    def validate_record(self):
        if self.valid_from > self.valid_to:
            raise ValueError("Reversed validity dates")
        if (self.longitude is None) != (self.latitude is None):
            raise ValueError("Coordinates must be paired")
        if self.coordinate_status == "VERIFIED" and (self.longitude is None or not self.coordinate_source):
            raise ValueError("Verified coordinates require source and values")
        if self.city_adcode and not all((self.city_name,self.mapping_version,self.mapping_source)):
            raise ValueError("City assignment requires explicit version and evidence")
        return self


class RegistryReview(Record):
    review_id: Text
    record_id: Text
    status: Literal["VERIFIED", "PROVISIONAL", "UNMATCHED", "CONFLICT"]
    evidence: Text
    reviewer: Text
    reviewed_at: datetime


def import_registry(store, workspace, path, source):
    raw = path.read_bytes()
    digest, saved = archive(raw, workspace)
    records = [StationRecord.model_validate(r) for r in json.loads(raw)]
    existing = {r[0] for r in store.conn.execute("SELECT station_id FROM stations").fetchall()}
    new = {}
    for r in records:
        if (r.source_id,r.source_version) != (source.source_id,source.source_version):
            raise ValueError("Registry source/version mismatch")
        if r.station_id not in existing:
            value = dict(station_id=r.station_id, station_name=r.station_name, station_code=r.station_code)
            if r.station_id in new and new[r.station_id] != value:
                raise ValueError("New station identity has competing names; import history sequentially")
            new[r.station_id] = value
    bundle=Bundle.model_validate({"stations":list(new.values())})
    store.register_source(source)
    with store.transaction():
        if new:
            job=hashlib.sha256((digest+source.source_id+source.source_version+'registry-v1').encode()).hexdigest()
            stamp=now()
            store.conn.execute("INSERT INTO collection_jobs VALUES (?,?,?,?,?,'COMPLETED',1,NULL,?) ON CONFLICT DO NOTHING",[job,source.source_id,source.source_version,digest,'registry-v1',stamp])
            store.conn.execute("INSERT INTO raw_archives VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",[job,source.source_id,source.source_type,job,stamp,None,'registry-v1',source.source_version,digest,str(saved.relative_to(workspace)),'ACCEPTED'])
            store.insert_bundle(bundle,job)
        for record in records:
            data = record.model_dump()
            prior = store.conn.execute("SELECT " + ",".join(data) + " FROM station_registry WHERE record_id=?", [record.record_id]).fetchone()
            if prior and prior != tuple(data.values()):
                raise ValueError("Registry revision immutable; provide new record_id and supersedes")
            if record.supersedes and not store.conn.execute("SELECT 1 FROM station_registry WHERE record_id=? AND station_id=?",[record.supersedes,record.station_id]).fetchone():
                raise ValueError("supersedes must reference the same existing station identity")
            if not prior:
                store.conn.execute("INSERT INTO station_registry VALUES (" + ",".join("?" for _ in range(len(data)+2)) + ")", [*data.values(),digest,now()])
        store.conn.execute("INSERT INTO reference_imports VALUES (?,?,?,?) ON CONFLICT DO NOTHING",[digest,"station_registry",str(saved.relative_to(workspace)),now()])
    return {"records":len(records),"content_hash":digest}


def review_registry(store, workspace, path):
    raw=path.read_bytes(); digest,saved=archive(raw,workspace)
    records=[RegistryReview.model_validate(r) for r in json.loads(raw)]
    with store.transaction():
        for r in records:
            station=store.conn.execute("SELECT city_adcode,mapping_source FROM station_registry WHERE record_id=?",[r.record_id]).fetchone()
            if station is None or (r.status=="VERIFIED" and not all(station)):
                raise ValueError("Review requires existing record; verified mapping requires explicit city and evidence")
            data=r.model_dump()
            previous=store.conn.execute("SELECT " + ",".join(data) + " FROM registry_reviews WHERE review_id=?",[r.review_id]).fetchone()
            if previous and previous != tuple(data.values()): raise ValueError("Review is immutable")
            if not previous:
                store.conn.execute("INSERT INTO registry_reviews VALUES (?,?,?,?,?,?,?)",[*data.values(),digest])
        store.conn.execute("INSERT INTO reference_imports VALUES (?,?,?,?) ON CONFLICT DO NOTHING",[digest,"registry_review",str(saved.relative_to(workspace)),now()])
    return {"reviews":len(records)}


def registry_rows(store, day=None):
    rows=dictionaries(store.conn.execute("""SELECT r.*,COALESCE(v.status,r.mapping_status) AS effective_status
      FROM station_registry r LEFT JOIN (SELECT *,row_number() OVER(PARTITION BY record_id ORDER BY reviewed_at DESC,review_id DESC) n
      FROM registry_reviews) v ON v.record_id=r.record_id AND v.n=1 ORDER BY r.station_id,r.valid_from,r.record_id"""))
    if day:
        day=date.fromisoformat(str(day))
        rows=[r for r in rows if r["valid_from"]<=day<=r["valid_to"]]
        superseded={r["supersedes"] for r in rows if r["supersedes"]}
        rows=[r for r in rows if r["record_id"] not in superseded]
    groups=defaultdict(list)
    for r in rows: groups[(r["station_id"],r["mapping_version"])].append(r)
    for group in groups.values():
        for r in group:
            if any(x["city_adcode"] != r["city_adcode"] and x["valid_from"]<=r["valid_to"] and r["valid_from"]<=x["valid_to"] for x in group):
                r["effective_status"]="CONFLICT"
    return rows


def publish_mappings(store, day, version, allow_provisional=False):
    rows=[r for r in registry_rows(store,day) if r["mapping_version"]==version]
    allowed={"VERIFIED","PROVISIONAL"} if allow_provisional else {"VERIFIED"}
    published=0
    with store.transaction():
        for r in rows:
            status="UNMATCHED" if r["lifecycle"] in ("CLOSED","PLANNED") else r["effective_status"]
            # Revoke a previously published mapping when review drops below the selected gate.
            admitted_status=status if status in allowed else ("UNMATCHED" if status=="PROVISIONAL" else status)
            store.conn.execute("INSERT OR REPLACE INTO mapping_assessments VALUES (?,?,?,?)",[r["station_id"],version,admitted_status,r["mapping_source"]])
            if status not in allowed or not r["city_adcode"] or r["lifecycle"] in ("CLOSED","PLANNED"):
                continue
            values=[r["station_id"],version,r["city_adcode"],r["city_name"],r["province"],r["mapping_source"],1.0 if status=="VERIFIED" else 0.5,r["valid_from"],r["valid_to"],r["content_hash"]]
            old=store.conn.execute("SELECT * FROM city_mappings WHERE station_id=? AND mapping_version=?",values[:2]).fetchone()
            if old and old!=tuple(values): raise ValueError("Published mapping changed; use a new mapping_version")
            if not old: store.conn.execute("INSERT INTO city_mappings VALUES (?,?,?,?,?,?,?,?,?,?)",values)
            published+=1
    return {"published":published,"candidate_records":len(rows)}
