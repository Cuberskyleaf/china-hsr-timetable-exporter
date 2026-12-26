# -*- coding: utf-8 -*-
"""Explicit flat-stop-table mapping; a faulty service is isolated as a whole."""
import csv
import io
import json
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from .models import Bundle

REQUIRED = {"train_no", "display_code", "train_type", "service_date", "collected_at",
            "station_id", "station_name", "stop_sequence"}
ALLOWED = REQUIRED | {"station_code", "arrival_time", "departure_time", "arrival_day_offset",
                     "departure_day_offset", "longitude", "latitude", "city_name", "city_adcode",
                     "province", "mapping_source", "mapping_confidence", "mapping_version"}


def read_rows(content, fmt, mapping):
    if fmt == "csv":
        reader = csv.DictReader(io.StringIO(content.decode(mapping.get("encoding", "utf-8-sig"))),
                                delimiter=mapping.get("delimiter", ","))
        headers = reader.fieldnames or []
        rows = list(reader)
    elif fmt == "xlsx":
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        try:
            sheet = workbook[mapping.get("sheet", workbook.sheetnames[0])]
            values = iter(sheet.values)
            headers = list(next(values, ()))
            rows = [dict(zip(headers, row)) for row in values]
        finally:
            workbook.close()
    elif fmt == "parquet":
        import pyarrow.parquet as pq
        table = pq.read_table(io.BytesIO(content))
        headers, rows = table.column_names, table.to_pylist()
    else:
        raise ValueError(f"Unsupported table format: {fmt}")
    if len(headers) != len(set(headers)) or any(h is None or h == "" for h in headers):
        raise ValueError("Duplicate or blank column headers")
    columns = mapping.get("columns", {})
    defaults = mapping.get("defaults", {})
    if set(columns) - ALLOWED or set(defaults) - ALLOWED:
        raise ValueError("Unknown mapping target field")
    missing = REQUIRED - (set(columns) | set(defaults))
    if missing:
        raise ValueError(f"Mapping missing required fields: {sorted(missing)}")
    missing_headers = set(columns.values()) - set(headers)
    if missing_headers:
        raise ValueError(f"Missing input columns: {sorted(missing_headers)}")
    return rows, columns, defaults


def standard_time(value, offset, service_date):
    if offset not in (None, ""):
        days = int(offset)
        if str(offset).strip() not in (str(days), f"{days}.0") or days < 0:
            raise ValueError("Invalid day offset")
        offset = days
    if value is None or value == "":
        return None, None if offset in (None, "") else int(offset)
    text = str(value).strip()
    if "T" in text or ("-" in text and " " in text):
        stamp = datetime.fromisoformat(text)
        if stamp.utcoffset() != timedelta(hours=8):
            raise ValueError("Absolute datetime requires UTC+08:00")
        actual = (stamp.date() - service_date).days
        if offset not in (None, "") and int(offset) != actual:
            raise ValueError("Explicit offset conflicts with datetime")
        return stamp.isoformat(), actual
    if offset in (None, ""):
        raise ValueError("Clock time requires explicit day offset; midnight is never guessed")
    days = int(offset)
    if str(offset).strip() not in (str(days), f"{days}.0") or days < 0:
        raise ValueError("Invalid day offset")
    clock = time.fromisoformat(text)
    if clock.tzinfo is not None:
        raise ValueError("Clock field must not contain timezone")
    stamp = datetime.combine(service_date + timedelta(days=days), clock, timezone(timedelta(hours=8)))
    return stamp.isoformat(), days


def parse_table(content, fmt, mapping, source):
    rows, columns, defaults = read_rows(content, fmt, mapping)
    groups = defaultdict(list)
    issues = []
    unsafe_trains = set()
    for number, raw in enumerate(rows, 2):
        data = dict(defaults)
        data.update({key: raw.get(column) for key, column in columns.items()})
        data = {k: (None if v == "" else v) for k, v in data.items()}
        try:
            if not data.get("train_no") or not data.get("service_date"):
                raise ValueError("Missing train_no or service_date")
            raw_day = data["service_date"]
            day = raw_day.date() if isinstance(raw_day, datetime) else date.fromisoformat(str(raw_day))
            groups[(str(data["train_no"]), day.isoformat())].append((number, raw, data))
        except Exception as exc:
            issues.append((number, raw, str(exc)))
            if data.get("train_no"):
                unsafe_trains.add(str(data["train_no"]))
    combined = {"stations": [], "train_services": [], "train_stops": []}
    station_index = {}
    for (train_no, day), entries in groups.items():
        try:
            if train_no in unsafe_trains:
                raise ValueError("Other rows of this train have invalid/missing service dates; incomplete service excluded")
            stations, stops = {}, {}
            service_id = json.dumps([source.source_id, source.source_version, train_no, day], ensure_ascii=False, separators=(",", ":"))
            service_values = set()
            for number, raw, data in entries:
                if None in raw:
                    raise ValueError("Row has more fields than CSV headers")
                station = {k: data[k] for k in ("station_id", "station_name", "station_code", "longitude", "latitude",
                           "city_name", "city_adcode", "province", "mapping_source", "mapping_confidence", "mapping_version") if k in data}
                for k in ("station_id", "station_name", "station_code", "city_adcode"):
                    if station.get(k) is not None:
                        station[k] = str(station[k])
                sid = station["station_id"]
                if sid in stations and stations[sid] != station:
                    raise ValueError("Conflicting station dictionary rows")
                stations[sid] = station
                seq = str(data["stop_sequence"])
                if not seq.isdigit() or int(seq) < 1:
                    raise ValueError("Invalid stop sequence")
                stop = {"service_id": service_id, "stop_sequence": seq, "station_id": sid, "source_id": source.source_id}
                for prefix in ("arrival", "departure"):
                    stamp, offset = standard_time(data.get(prefix + "_time"), data.get(prefix + "_day_offset"), date.fromisoformat(day))
                    stop[prefix + "_datetime"], stop[prefix + "_day_offset"] = stamp, offset
                if int(seq) in stops and stops[int(seq)] != stop:
                    raise ValueError("Conflicting duplicate stop sequence")
                stops[int(seq)] = stop
                service_values.add((str(data["display_code"]), str(data["train_type"]), str(data["collected_at"])))
            if len(service_values) != 1:
                raise ValueError("Inconsistent service metadata")
            ordered = [stops[k] for k in sorted(stops)]
            if sorted(stops) != list(range(1, len(stops)+1)):
                raise ValueError("Flat timetable must contain a complete contiguous sequence starting at 1")
            code, kind, collected = next(iter(service_values))
            service = dict(service_id=service_id, train_no=train_no, display_code=code, train_type=kind,
                           origin_station=ordered[0]["station_id"], destination_station=ordered[-1]["station_id"],
                           service_date=day, collected_at=collected, source_id=source.source_id, source_version=source.source_version)
            bundle = Bundle.model_validate(dict(stations=list(stations.values()), train_services=[service], train_stops=ordered))
            for station in bundle.stations:
                if station.station_id in station_index and station_index[station.station_id] != station:
                    raise ValueError("Station conflict between services")
            station_index.update({s.station_id: s for s in bundle.stations})
            combined["train_services"].extend(bundle.train_services)
            combined["train_stops"].extend(bundle.train_stops)
        except Exception as exc:
            issues.extend((number, raw, str(exc)) for number, raw, _ in entries)
    combined["stations"] = list(station_index.values())
    return Bundle.model_validate(combined), issues
