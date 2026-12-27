# -*- coding: utf-8 -*-
"""Offline GTFS rail adapter. Service calendar is planned service, never actual operation."""
import csv
import hashlib
import io
import json
import re
import zipfile
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from .models import Bundle


def pack_directory(path, target):
    """Deterministic archive of locally held feed members; no extraction or network access."""
    path, target = Path(path), Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    manifest_path = path / "manifest.json"
    expected = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    for member in expected.get("members", []):
        if member.get("downloaded"):
            file = path / member["name"]
            if not file.resolve().is_relative_to(path.resolve()) or hashlib.sha256(file.read_bytes()).hexdigest() != member["sha256"]:
                raise ValueError("Local feed member hash mismatch: " + member["name"])
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in sorted(path.iterdir()):
            if file.is_file() and file.name != "shapes.txt" and (file.suffix == ".txt" or file.name == "manifest.json"):
                info = zipfile.ZipInfo(file.name, (1980,1,1,0,0,0))
                archive.writestr(info, file.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    return target


def tables(content):
    result = {}
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        for member in archive.infolist():
            name = member.filename
            if name != Path(name).name:
                raise ValueError("GTFS members must be at root; nested paths refused")
            if name == "shapes.txt":
                continue
            if member.file_size > 250_000_000:
                raise ValueError("GTFS member exceeds offline adapter size limit")
            if name.endswith(".txt"):
                reader = csv.DictReader(io.StringIO(archive.read(name).decode("utf-8-sig")))
                result[name] = list(reader)
    for required in ("stops.txt", "trips.txt", "stop_times.txt", "agency.txt"):
        if required not in result:
            raise ValueError("Missing GTFS file " + required)
    if any(r.get("agency_timezone") != "Asia/Shanghai" for r in result["agency.txt"]):
        raise ValueError("This rail adapter requires Asia/Shanghai agency timezone")
    if result.get("frequencies.txt"):
        raise ValueError("Frequency-based trips need a dedicated instance expander; not silently treated as one train")
    return result


def calendar_services(data, day):
    active = set()
    compact = day.strftime("%Y%m%d")
    weekdays = ["monday","tuesday","wednesday","thursday","friday","saturday","sunday"]
    if not data.get("calendar.txt") and not data.get("calendar_dates.txt"):
        raise ValueError("Missing service calendar; date cannot be invented")
    for row in data.get("calendar.txt", []):
        if row["start_date"] <= compact <= row["end_date"] and row[weekdays[day.weekday()]] == "1":
            active.add(row["service_id"])
    exceptions = set()
    for row in data.get("calendar_dates.txt", []):
        if row["date"] == compact:
            if row["service_id"] in exceptions:
                raise ValueError("Duplicate calendar exception")
            exceptions.add(row["service_id"])
            if row["exception_type"] == "1": active.add(row["service_id"])
            elif row["exception_type"] == "2": active.discard(row["service_id"])
            else: raise ValueError("Invalid calendar exception_type")
    return active


def gtfs_time(text, day):
    if not text:
        return None, None
    if not re.fullmatch(r"\d{1,3}:[0-5]\d:[0-5]\d", text):
        raise ValueError("Invalid GTFS time: " + text)
    hour, minute, second = map(int, text.split(":"))
    if hour > 168:
        raise ValueError("GTFS time exceeds seven-day review threshold")
    stamp = datetime.combine(day, time(), timezone(timedelta(hours=8))) + timedelta(hours=hour, minutes=minute, seconds=second)
    return stamp.isoformat(), hour // 24


def identity(source, trip, day):
    return json.dumps([source.source_id, source.source_version, trip, str(day)], ensure_ascii=False, separators=(",", ":"))


def parse_gtfs(content, options, source):
    if not options.get("license_url") or not options.get("attribution"):
        raise ValueError("GTFS import requires license_url and attribution")
    day = date.fromisoformat(options["service_date"])
    data = tables(content)
    active = calendar_services(data, day)
    for info in data.get("feed_info.txt", []):
        compact = day.strftime("%Y%m%d")
        if info.get("feed_start_date") and compact < info["feed_start_date"] or info.get("feed_end_date") and compact > info["feed_end_date"]:
            raise ValueError("Selected date outside feed validity window")
    def unique(rows, key):
        result = {}
        for row in rows:
            if row[key] in result:
                raise ValueError("Duplicate GTFS " + key)
            result[row[key]] = row
        return result
    stations = unique(data["stops.txt"], "stop_id")
    trips = unique(data["trips.txt"], "trip_id")
    times = defaultdict(list)
    for line, row in enumerate(data["stop_times.txt"], 2):
        if row["trip_id"] not in trips:
            raise ValueError("stop_times references unknown trip")
        times[row["trip_id"]].append((line, row))
    station_id = lambda code: source.source_id + ":" + source.source_version + ":" + code
    standard_stations = [{"station_id": station_id(code), "station_code": code if re.fullmatch("[A-Z]{3}", code) else None,
                          "station_name": row["stop_name"]} for code,row in stations.items()]
    accepted, stops, issues = [], [], []
    for line, (trip_id, trip) in enumerate(trips.items(), 2):
        if trip["service_id"] not in active:
            continue
        try:
            sid = identity(source, trip_id, day)
            sequence = sorted(times[trip_id], key=lambda pair: int(pair[1]["stop_sequence"]))
            result = []
            for raw_line, row in sequence:
                if row["stop_id"] not in stations:
                    raise ValueError(f"Unknown stop {row['stop_id']} at stop_times line {raw_line}")
                if any(row.get(k, "") not in ("", "0", "1", "2", "3") for k in ("pickup_type", "drop_off_type")):
                    raise ValueError("Invalid GTFS pickup/drop-off type")
                record = dict(service_id=sid, stop_sequence=row["stop_sequence"], station_id=station_id(row["stop_id"]), source_id=source.source_id)
                for prefix in ("arrival", "departure"):
                    stamp, offset = gtfs_time(row.get(prefix + "_time", ""), day)
                    record[prefix + "_datetime"], record[prefix + "_day_offset"] = stamp, offset
                result.append(record)
            code = trip.get("trip_short_name")
            if not code:
                raise ValueError("Missing trip_short_name; route_id is not assumed to be a train display code")
            kind = code[0] if code[0] in "GDCZTKSYL" else ("P" if code[0].isdigit() else "OTHER")
            service = dict(service_id=sid, train_no=trip_id, display_code=code, train_type=kind,
                           origin_station=result[0]["station_id"], destination_station=result[-1]["station_id"],
                           service_date=day, collected_at=options["acquired_at"], source_id=source.source_id, source_version=source.source_version)
            used = {r["station_id"] for r in result}
            # Validate each real service separately; no endpoint time 'repair'.
            bundle = Bundle.model_validate(dict(stations=[r for r in standard_stations if r["station_id"] in used], train_services=[service], train_stops=result))
            accepted.extend(bundle.train_services)
            stops.extend(bundle.train_stops)
        except Exception as exc:
            issues.append((line, {"trip": trip, "stop_times": times[trip_id]}, str(exc)))
    return Bundle.model_validate(dict(stations=standard_stations, train_services=accepted, train_stops=stops)), issues


def save_provenance(store, bundle, content, options, digest):
    import pyarrow as pa
    data = tables(content)
    trips = {r["trip_id"]: r for r in data["trips.txt"]}
    ids = {s.train_no: s.service_id for s in bundle.train_services}
    rows = [(s.service_id,"PLANNED_GTFS",options.get("snapshot_published_at"),None,options["acquired_at"],s.train_no,trips[s.train_no]["service_id"],options.get("source_url"),digest) for s in bundle.train_services]
    permissions = [(ids[r["trip_id"]],r["stop_sequence"],r.get("pickup_type") or None,r.get("drop_off_type") or None) for r in data["stop_times.txt"] if r["trip_id"] in ids]
    for name,values in (("service_provenance",rows),("stop_permissions",permissions)):
        if not values: continue
        columns=[r[0] for r in store.conn.execute('DESCRIBE '+name).fetchall()]
        store.conn.register('provenance_batch',pa.table({key:pa.array([r[i] for r in values],type=pa.string()) for i,key in enumerate(columns)}))
        try:
            store.conn.execute('INSERT INTO '+name+' SELECT * FROM provenance_batch ON CONFLICT DO NOTHING')
        finally:
            store.conn.unregister('provenance_batch')
