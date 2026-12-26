# -*- coding: utf-8 -*-
"""Reproducible tabular outputs with a scope/lineage manifest for every run."""
from pathlib import Path
import hashlib
import json
import csv as stdcsv
from datetime import date, datetime
import pyarrow as pa
import pyarrow.parquet as parquet
from . import __version__
from .ingest import now
from .od import build_station, station_rows, city_rows, dictionaries, ALGORITHM_VERSION
from .stations import mapping_report, annotate_station_od
from .quality import quality


def write_table(path, rows, columns):
    if path.suffix == ".csv":
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = stdcsv.DictWriter(stream, fieldnames=list(rows[0]) if rows else columns)
            writer.writeheader()
            for row in rows:
                writer.writerow({k: v.isoformat() if isinstance(v, (date, datetime)) else v for k,v in row.items()})
    else:
        table = pa.Table.from_pylist(rows) if rows else pa.table({col: pa.array([], type=pa.string()) for col in columns})
        parquet.write_table(table, path)


def export_dataset(store, workspace, services, output, fmt="csv", metric="all", evidence="POTENTIAL", mapping_version=None, include_intracity=False):
    if fmt not in ("csv", "parquet") or metric not in ("all", "frequency", "min-duration"):
        raise ValueError("Unknown format or metric")
    if not services:
        raise ValueError("No services in selected scope; not evidence of no service")
    scopes = {(str(s["service_date"]), s["source_id"], s["source_version"]) for s in services}
    if len(scopes) != 1:
        raise ValueError("Export requires exactly one service_date/source_id/source_version; specify filters")
    build_station(store, services)
    station = station_rows(store, services, evidence)
    annotate_station_od(store, station, mapping_version)
    city = city_rows(store, station, mapping_version, include_intracity)
    mapping = mapping_report(store, services, mapping_version)
    stops = []
    for service in services:
        for row in dictionaries(store.conn.execute("SELECT * FROM train_stops WHERE service_id=? ORDER BY CAST(stop_sequence AS INTEGER)", [service["service_id"]])):
            row.update(service_date=service["service_date"], train_no=service["train_no"], display_code=service["display_code"], source_version=service["source_version"])
            stops.append(row)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    tables = {"train_stops": (stops, ["service_id", "stop_sequence", "station_id"]),
              "station_od": (station, ["service_id", "origin_sequence", "destination_sequence", "evidence_status"]),
              "city_od": (city, ["service_date", "origin_city", "destination_city", "frequency", "evidence_status"]),
              "station_city_mapping": (mapping, ["station_id", "city_adcode", "status"])}
    cities = sorted({r["city_adcode"] for r in mapping if r["city_adcode"]})
    statuses = ("POTENTIAL", "VERIFIED", "NOT_SALEABLE") if evidence == "ALL" else (evidence,)
    for status in statuses:
        index = {(r["origin_city"], r["destination_city"]): r for r in city if r["evidence_status"] == status}
        for name, field in (("frequency", "frequency"), ("min-duration", "min_duration")):
            if metric not in ("all", name):
                continue
            matrix = [{"origin_city": a, **{b: index.get((a, b), {}).get(field) for b in cities}} for a in cities]
            tables[f"{name}_{status}_matrix"] = (matrix, ["origin_city", *cities])
    report = quality(store, workspace)
    report["selected_scope_mapping_coverage"] = sum(r["status"] == "MAPPED" for r in mapping)/len(mapping) if mapping else None
    report["selected_scope_station_od_count"] = len(station)
    report["selected_scope_city_od_count"] = len(city)
    tables["quality_report"] = ([{"metric": key, "value_json": json.dumps(value, ensure_ascii=False, default=str)} for key, value in report.items()], ["metric", "value_json"])
    manifest = dict(generated_at=now(), software_version=__version__, algorithm_version=ALGORITHM_VERSION,
                    service_date=next(iter(scopes))[0], source_id=next(iter(scopes))[1], source_version=next(iter(scopes))[2],
                    train_types=sorted({s["train_type"] for s in services}), evidence=evidence, mapping_version=mapping_version,
                    include_intracity=include_intracity, date_basis="service origin date; not boarding date",
                    missing_policy="NULL; absence is not confirmed zero", metric=metric, format=fmt,
                    quality_scope="whole database; other tables selected scope", service_ids=sorted(s["service_id"] for s in services),
                    input_hashes=sorted({r[0] for s in services for r in store.conn.execute("SELECT content_hash FROM raw_archives WHERE job_id=?", [s["job_id"]]).fetchall()}),
                    reference_hashes=[r[0] for r in store.conn.execute("SELECT content_hash FROM reference_imports ORDER BY content_hash").fetchall()],
                    outputs={})
    for name, (rows, columns) in tables.items():
        path = output / f"{name}.{fmt}"
        write_table(path, rows, columns)
        manifest["outputs"][path.name] = dict(rows=len(rows), sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest
