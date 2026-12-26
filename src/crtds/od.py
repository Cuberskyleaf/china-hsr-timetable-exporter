# -*- coding: utf-8 -*-
"""Directed potential OD and explicit evidence; date is service origin date."""
from collections import defaultdict
from datetime import date
from .ingest import now
from .stations import mapping_for

ALGORITHM_VERSION = "od-1.1"
EVIDENCE = {"POTENTIAL", "VERIFIED", "NOT_SALEABLE", "ALL"}


def dictionaries(cursor):
    names = [col[0] for col in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def select_services(store, service_date=None, source_id=None, source_version=None, train_types=None):
    clauses, values = [], []
    for key, value in (("service_date", service_date), ("source_id", source_id), ("source_version", source_version)):
        if value:
            if key == "service_date":
                value = date.fromisoformat(str(value))
            clauses.append(key + "=?")
            values.append(value)
    if train_types:
        types = train_types.split(",") if isinstance(train_types, str) else train_types
        valid = {"G", "D", "C", "Z", "T", "K", "S", "Y", "L", "P", "OTHER"}
        if not set(types) <= valid:
            raise ValueError("Unknown train type")
        clauses.append("train_type IN (" + ",".join("?" for _ in types) + ")")
        values.extend(types)
    return dictionaries(store.conn.execute("SELECT * FROM train_services" + (" WHERE " + " AND ".join(clauses) if clauses else "") + " ORDER BY service_date,service_id", values))


def potential_pairs(stops):
    """Pure core: zero/one stop -> zero OD; invalid sequence/time -> explicit error."""
    numbers = [int(s["stop_sequence"]) for s in stops]
    if any(n <= 0 for n in numbers) or numbers != sorted(set(numbers)):
        raise ValueError("Stops must be strictly ordered and unique")
    previous = None
    for stop in stops:
        for key in ("arrival_datetime", "departure_datetime"):
            stamp = stop.get(key)
            if stamp is not None:
                if stamp.utcoffset() is None:
                    raise ValueError("Timezone required")
                if previous is not None and stamp < previous:
                    raise ValueError("Timetable goes backwards")
                previous = stamp
    rows = []
    for i, origin in enumerate(stops):
        for destination in stops[i+1:]:
            depart, arrive = origin.get("departure_datetime"), destination.get("arrival_datetime")
            duration = (arrive - depart).total_seconds()/60 if depart is not None and arrive is not None else None
            # Seven days is an engineering review threshold, not a claim about valid national services.
            if duration is not None and not 0 < duration <= 10080:
                raise ValueError("OD duration outside (0,10080] minutes; review required")
            rows.append(dict(origin_sequence=origin["stop_sequence"], destination_sequence=destination["stop_sequence"],
                             origin_station_id=origin["station_id"], destination_station_id=destination["station_id"],
                             departure_datetime=depart, arrival_datetime=arrive, duration_minutes=duration))
    return rows


def build_station(store, services):
    from .od_sql import build_station_bulk
    return build_station_bulk(store, services)


def station_rows(store, services, evidence="POTENTIAL"):
    if evidence not in EVIDENCE:
        raise ValueError("Evidence must be POTENTIAL, VERIFIED, NOT_SALEABLE or ALL")
    from .od_sql import selection
    with selection(store, services):
        return dictionaries(store.conn.execute("""SELECT o.*,s.train_type,s.display_code,s.train_no,s.source_id,s.source_version,
            CASE WHEN o.duration_minutes IS NULL THEN 'MISSING' ELSE 'KNOWN' END AS time_status
            FROM station_od o JOIN selected_services sel USING(service_id) JOIN train_services s USING(service_id)
            WHERE ?='ALL' OR o.evidence_status=?
            ORDER BY s.service_date,s.service_id,CAST(o.origin_sequence AS INTEGER),CAST(o.destination_sequence AS INTEGER)""",[evidence,evidence]))


def city_rows(store, rows, mapping_version, include_intracity=False):
    if not mapping_version:
        raise ValueError("City OD requires an explicit mapping_version")
    instances = defaultdict(list)
    mappings = {}
    for row in rows:
        for station in (row["origin_station_id"], row["destination_station_id"]):
            key = (station, row["service_date"])
            if key not in mappings:
                mappings[key] = mapping_for(store, station, row["service_date"], mapping_version)
        a = mappings[(row["origin_station_id"], row["service_date"])]
        b = mappings[(row["destination_station_id"], row["service_date"])]
        if not a or not b:
            continue  # retained in station OD and mapping_report pending-review rows
        same = a["city_adcode"] == b["city_adcode"]
        if same and not include_intracity:
            continue
        key = (str(row["service_date"]), row["source_id"], row["source_version"], row["evidence_status"],
               a["city_adcode"], b["city_adcode"], row["service_id"])
        instances[key].append(row)
    groups = defaultdict(list)
    for key, links in instances.items():
        durations = [r["duration_minutes"] for r in links if r["duration_minutes"] is not None]
        departures = [r["departure_datetime"] for r in links if r["departure_datetime"] is not None]
        groups[key[:-1]].append(dict(service_id=key[-1], duration=min(durations) if durations else None,
                                    earliest=min(departures) if departures else None, latest=max(departures) if departures else None,
                                    train_type=links[0]["train_type"]))
    output = []
    for key, services in sorted(groups.items()):
        day, source, version, status, a, b = key
        duration = [s["duration"] for s in services if s["duration"] is not None]
        departures = [s["earliest"] for s in services if s["earliest"] is not None]
        lasts = [s["latest"] for s in services if s["latest"] is not None]
        row = dict(service_date=day, source_id=source, source_version=version, evidence_status=status,
                   mapping_version=mapping_version, origin_city=a, destination_city=b, intracity=a == b,
                   frequency=len(services), min_duration=min(duration) if duration else None,
                   mean_duration=sum(duration)/len(duration) if duration else None, duration_service_count=len(duration),
                   earliest_departure=min(departures) if departures else None, latest_departure=max(lasts) if lasts else None,
                   verified_connection=True if status == "VERIFIED" else None,
                   service_ids=json_ids(services))
        for kind in ("G", "D", "C"):
            row["frequency_" + kind] = sum(s["train_type"] == kind for s in services)
        row["frequency_conventional"] = sum(s["train_type"] not in ("G", "D", "C") for s in services)
        output.append(row)
    return output


def json_ids(services):
    import json
    return json.dumps(sorted(s["service_id"] for s in services), ensure_ascii=False)
