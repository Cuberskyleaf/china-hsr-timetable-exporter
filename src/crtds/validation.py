# -*- coding: utf-8 -*-
"""Layered review records; synthetic tests never enter real-data accuracy metrics."""
import json
import hashlib
from datetime import datetime
from collections import Counter
from typing import Literal
from pydantic import model_validator
from .models import Record, Text
from .ingest import archive, now
from .od import dictionaries
from .gtfs import tables,calendar_services


class FieldReview(Record):
    review_id: Text
    service_id: Text
    field: Text
    observed_value: str | None = None
    reference_value: str | None = None
    layer: Literal["RAW_CONSISTENCY","PARSER","BUSINESS_LOGIC","INDEPENDENT_AUTHORITY"]
    outcome: Literal["MATCH","MISMATCH","UNVERIFIABLE"]
    reference_source: Text
    reviewer: Text
    reviewed_at: Text
    synthetic: bool = False

    @model_validator(mode="after")
    def consistency(self):
        if self.outcome == "MATCH" and (self.observed_value is None or self.reference_value is None or self.observed_value != self.reference_value):
            raise ValueError("MATCH requires equal non-null observed/reference values")
        if self.layer=="INDEPENDENT_AUTHORITY" and self.reviewer.startswith("automated:"):
            raise ValueError("Automated source-copy checks cannot become independent authority reviews")
        if datetime.fromisoformat(self.reviewed_at).utcoffset() is None:
            raise ValueError("Review timestamp must include its timezone")
        return self


def import_reviews(store,workspace,path):
    raw=path.read_bytes();digest,saved=archive(raw,workspace)
    reviews=[FieldReview.model_validate(r) for r in json.loads(raw)]
    with store.transaction():
        for r in reviews:
            if not store.conn.execute("SELECT 1 FROM train_services WHERE service_id=?",[r.service_id]).fetchone():
                raise ValueError("Unknown reviewed service")
            data=r.model_dump()
            old=store.conn.execute("SELECT " + ",".join(data) + " FROM field_reviews WHERE review_id=?",[r.review_id]).fetchone()
            if old and old!=tuple(data.values()): raise ValueError("Review ID conflict")
            if not old: store.conn.execute("INSERT INTO field_reviews VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",[*data.values(),digest])
        store.conn.execute("INSERT INTO reference_imports VALUES (?,?,?,?) ON CONFLICT DO NOTHING",[digest,"field_reviews",str(saved.relative_to(workspace)),now()])
    return review_report(store)


def review_report(store):
    rows=dictionaries(store.conn.execute("SELECT * FROM field_reviews WHERE NOT synthetic ORDER BY review_id"))
    layers={}
    for layer in ("RAW_CONSISTENCY","PARSER","BUSINESS_LOGIC","INDEPENDENT_AUTHORITY"):
        chosen=[r for r in rows if r["layer"]==layer]
        counts=Counter(r["outcome"] for r in chosen)
        checked=counts["MATCH"]+counts["MISMATCH"]
        layers[layer]={"records":len(chosen),"services":len({r["service_id"] for r in chosen}),"field_accuracy":counts["MATCH"]/checked if checked else None,
            "conflict_ratio":counts["MISMATCH"]/len(chosen) if chosen else None,"unverifiable_ratio":counts["UNVERIFIABLE"]/len(chosen) if chosen else None}
    fields={}
    for row in rows:
        field=row["field"].split(":",1)[-1]
        key=row["layer"]+":"+field
        fields.setdefault(key,Counter())[row["outcome"]]+=1
    field_metrics={}
    for key,counts in fields.items():
        checked=counts["MATCH"]+counts["MISMATCH"]
        field_metrics[key]={"counts":dict(counts),"accuracy":counts["MATCH"]/checked if checked else None}
    return {"layers":layers,"fields":field_metrics,"independent_100_target_met":layers["INDEPENDENT_AUTHORITY"]["services"]>=100,
            "synthetic_excluded":store.conn.execute("SELECT count(*) FROM field_reviews WHERE synthetic").fetchone()[0]}


def audit_gtfs_sample(store,workspace,content,count=150):
    """Deterministic stratified samples checked against raw values, not another authority."""
    data=tables(content);trip_map={r["trip_id"]:r for r in data["trips.txt"]}
    stop_map={(r["trip_id"],r["stop_sequence"]):r for r in data["stop_times.txt"]}
    services=dictionaries(store.conn.execute("SELECT s.* FROM train_services s JOIN service_provenance p USING(service_id) WHERE p.kind='PLANNED_GTFS' AND p.content_hash=? ORDER BY train_type,service_id",[hashlib.sha256(content).hexdigest()]))
    groups={}
    for service in services: groups.setdefault(service["train_type"],[]).append(service)
    selected=[]
    while len(selected)<count and any(groups.values()):
        for kind in sorted(groups):
            if groups[kind] and len(selected)<count: selected.append(groups[kind].pop(0))
    records=[]
    review_stamp=now()
    def add(s,field,observed,expected,layer="PARSER"):
        left=str(observed) if observed is not None else None
        right=str(expected) if expected is not None else None
        ident=hashlib.sha256((s["service_id"]+field+layer).encode()).hexdigest()
        records.append(dict(review_id=ident,service_id=s["service_id"],field=field,observed_value=left,reference_value=right,layer=layer,
            outcome="UNVERIFIABLE" if left is None or right is None else ("MATCH" if left==right else "MISMATCH"),
            reference_source="archived GTFS raw bytes; same source, no independent authority",reviewer="automated:raw_projection_audit",reviewed_at=review_stamp,synthetic=False))
        prior=store.conn.execute("SELECT reviewed_at FROM field_reviews WHERE review_id=?",[ident]).fetchone()
        if prior: records[-1]["reviewed_at"]=prior[0]
    for s in selected:
        trip=trip_map[s["train_no"]]
        add(s,"display_code",s["display_code"],trip.get("trip_short_name") or trip["route_id"],"RAW_CONSISTENCY")
        add(s,"service_date_active_calendar",trip["service_id"] in calendar_services(data,s["service_date"]),True,"BUSINESS_LOGIC")
        rows=dictionaries(store.conn.execute("SELECT * FROM train_stops WHERE service_id=? ORDER BY CAST(stop_sequence AS INTEGER)",[s["service_id"]]))
        raw_first=stop_map[(s["train_no"],rows[0]["stop_sequence"])]
        raw_last=stop_map[(s["train_no"],rows[-1]["stop_sequence"])]
        def seconds(value):
            if not value: return None
            h,m,sec=map(int,value.split(":"));return h*3600+m*60+sec
        start,end=seconds(raw_first.get("departure_time")),seconds(raw_last.get("arrival_time"))
        actual_duration=store.conn.execute("SELECT duration_minutes FROM station_od WHERE service_id=? AND origin_sequence=? AND destination_sequence=?",[s["service_id"],rows[0]["stop_sequence"],rows[-1]["stop_sequence"]]).fetchone()
        add(s,"endpoint_od_duration_minutes",float(actual_duration[0]) if actual_duration and actual_duration[0] is not None else None,
            (end-start)/60 if end is not None and start is not None else None,"BUSINESS_LOGIC")
        for r in (rows[0],rows[len(rows)//2],rows[-1]):
            raw=stop_map[(s["train_no"],r["stop_sequence"])]
            actual_code=store.conn.execute("SELECT station_code FROM stations WHERE station_id=?",[r["station_id"]]).fetchone()[0]
            add(s,r["stop_sequence"]+":station_code",actual_code,raw["stop_id"],"RAW_CONSISTENCY")
            for prefix in ("arrival","departure"):
                clock=raw.get(prefix+"_time")
                expected=None
                if clock:
                    h,m,sec=map(int,clock.split(":")); expected=h*3600+m*60+sec
                stamp=r[prefix+"_datetime"]
                actual=((stamp.date()-s["service_date"]).days*86400+stamp.hour*3600+stamp.minute*60+stamp.second) if stamp else None
                add(s,r["stop_sequence"]+":"+prefix+"_service_seconds",actual,expected)
    # Short two-stop trains may select their final stop twice; identical checks are one record.
    records=list({r["review_id"]:r for r in records}.values())
    path=workspace/"reports/real_sample_reviews.json";path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding="utf-8")
    return import_reviews(store,workspace,path)
