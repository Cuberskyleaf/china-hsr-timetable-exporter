# -*- coding: utf-8 -*-
r"""Build and incrementally update the China HSR Timetable & OD DuckDB database.

Usage:
  # Incremental ingest of all local verified GTFS archives (same-day snapshot per release date)
  .\.venv-crtds\Scripts\python -X utf8 tools/build_hsr_db.py

  # Also ingest specific target/future dates (e.g. 2026-12-28, 2026-12-31) from latest matching archive
  .\.venv-crtds\Scripts\python -X utf8 tools/build_hsr_db.py --extra-dates 2026-12-28,2026-12-31

  # Force rebuild specific or all dates
  .\.venv-crtds\Scripts\python -X utf8 tools/build_hsr_db.py --force
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
import time
import zipfile
from pathlib import Path

import duckdb
import pyarrow as pa

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "tools"), str(ROOT / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import gtfs_archiver
import rail_export
from gtfs_mapping import _asset, build_tables, station_mapping
from crtds.config import load_config
from crtds.gtfs import calendar_services, parse_gtfs, tables

ROOT = gtfs_archiver.ROOT
CN = dt.timezone(dt.timedelta(hours=8))
DEFAULT_DB = ROOT / "data" / "hsr_database.duckdb"
DEFAULT_COORD_CSV = Path(r"D:\Source\China-rail-way-stations-data\raw\cnstation.csv")


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS dim_releases (
    service_date DATE PRIMARY KEY,
    release_tag VARCHAR NOT NULL,
    release_date DATE NOT NULL,
    is_same_day BOOLEAN NOT NULL,
    sha256 VARCHAR NOT NULL,
    total_active_trips INTEGER NOT NULL,
    valid_services INTEGER NOT NULL,
    quarantined_services INTEGER NOT NULL,
    ingested_at TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_cities (
    city_adcode VARCHAR PRIMARY KEY,
    city_name VARCHAR NOT NULL,
    province_code VARCHAR NOT NULL,
    province_name VARCHAR NOT NULL,
    is_prov_direct BOOLEAN NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_stations (
    station_code VARCHAR PRIMARY KEY,
    station_name VARCHAR NOT NULL,
    service_city VARCHAR,
    city_adcode VARCHAR,
    city_name VARCHAR,
    mapping_status VARCHAR NOT NULL,
    mapping_reason VARCHAR,
    wgs84_lon DOUBLE,
    wgs84_lat DOUBLE,
    railway_bureau VARCHAR
);

CREATE TABLE IF NOT EXISTS fact_train_services (
    service_date DATE NOT NULL,
    release_tag VARCHAR NOT NULL,
    service_id VARCHAR NOT NULL,
    train_no VARCHAR NOT NULL,
    display_code VARCHAR NOT NULL,
    train_type VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    macro_class VARCHAR NOT NULL,
    stop_count INTEGER NOT NULL,
    origin_station VARCHAR,
    dest_station VARCHAR,
    PRIMARY KEY (service_date, service_id)
);

CREATE TABLE IF NOT EXISTS fact_train_stops (
    service_date DATE NOT NULL,
    service_id VARCHAR NOT NULL,
    train_no VARCHAR NOT NULL,
    display_code VARCHAR NOT NULL,
    stop_seq INTEGER NOT NULL,
    station_code VARCHAR NOT NULL,
    station_name VARCHAR NOT NULL,
    city_adcode VARCHAR,
    arrival_dt TIMESTAMP,
    departure_dt TIMESTAMP,
    PRIMARY KEY (service_date, service_id, stop_seq)
);

CREATE TABLE IF NOT EXISTS fact_city_od_daily (
    service_date DATE NOT NULL,
    orig_adcode VARCHAR NOT NULL,
    dest_adcode VARCHAR NOT NULL,
    macro_class VARCHAR NOT NULL,
    freq INTEGER NOT NULL,
    min_mins DOUBLE NOT NULL,
    avg_mins DOUBLE NOT NULL,
    PRIMARY KEY (service_date, orig_adcode, dest_adcode, macro_class)
);

CREATE TABLE IF NOT EXISTS fact_quarantine (
    service_date DATE NOT NULL,
    release_tag VARCHAR NOT NULL,
    source_line INTEGER NOT NULL,
    trip_id VARCHAR NOT NULL,
    reason VARCHAR NOT NULL
);
"""


def _load_station_coords(csv_path: Path) -> dict[str, tuple[float | None, float | None, str | None]]:
    coords: dict[str, tuple[float | None, float | None, str | None]] = {}
    if not csv_path.exists():
        return coords
    with csv_path.open("r", encoding="utf-8-sig", errors="replace") as f:
        for row in csv.DictReader(f):
            raw_name = (row.get("站名") or "").strip()
            if not raw_name:
                continue
            name = raw_name[:-1] if raw_name.endswith("站") and len(raw_name) > 2 else raw_name
            try:
                lon = float(row.get("WGS84_Lng") or "")
                lat = float(row.get("WGS84_Lat") or "")
            except ValueError:
                lon, lat = None, None
            bureau = (row.get("铁路局") or "").strip() or None
            coords.setdefault(name, (lon, lat, bureau))
    return coords


def _load_receipt(zip_path: Path) -> tuple[str, str]:
    receipt = zip_path.parent / "receipt.json"
    meta = json.loads(receipt.read_bytes())
    digest = meta.get("hashes", {}).get("output_gtfs.zip", meta.get("sha256", ""))
    at = meta.get("at") or meta.get("acquired_at") or dt.datetime.now(CN).isoformat()
    if not digest or gtfs_archiver.sha256_file(zip_path) != digest:
        raise ValueError(f"SHA-256 verification failed for {zip_path}")
    return digest, at


def _refresh_dim_cities(con: duckdb.DuckDBPyConnection, admin: dict[str, str]) -> None:
    rows = []
    for code, name in admin.items():
        if code.endswith("0000") and code[:2] not in ("11", "12", "31", "50", "81", "82"):
            continue
        is_muni = code[:2] in ("11", "12", "31", "50", "81", "82") and code.endswith("0000")
        is_pref = (not code.endswith("0000")) and code.endswith("00") and ("直辖县" not in name)
        parent = code[:4] + "00"
        is_prov_direct = (
            (not code.endswith("0000"))
            and (not code.endswith("00"))
            and ((parent not in admin) or ("直辖县" in admin.get(parent, "")))
        )
        if is_muni or is_pref or is_prov_direct:
            prov_code = code[:2] + "0000"
            prov_name = admin.get(prov_code, name)
            rows.append((code, name, prov_code, prov_name, is_prov_direct))
    con.execute("DELETE FROM dim_cities")
    con.executemany("INSERT INTO dim_cities VALUES (?, ?, ?, ?, ?)", rows)


def _ingest_one_day(
    con: duckdb.DuckDBPyConnection,
    day: dt.date,
    tag: str,
    zip_path: Path,
    cfg,
    coords: dict[str, tuple[float | None, float | None, str | None]],
    force: bool = False,
) -> str:
    digest, at = _load_receipt(zip_path)
    existing = con.execute(
        "SELECT release_tag, sha256 FROM dim_releases WHERE service_date = ?", [day]
    ).fetchone()
    if existing and not force and existing[0] == tag and existing[1] == digest:
        return "skipped"

    raw_bytes = zip_path.read_bytes()
    with zipfile.ZipFile(zip_path) as zf:
        if day.strftime("%Y%m%d").encode() not in zf.read("calendar_dates.txt"):
            return "no_calendar"

    data = tables(raw_bytes)
    active = calendar_services(data, day)
    active_trips = sum(1 for x in data["trips.txt"] if x["service_id"] in active)
    if active_trips == 0:
        return "empty_calendar"

    src = cfg.sources["gtfs"].model_copy(update={"source_version": tag})
    gtfs_opts = dict(
        cfg.gtfs,
        service_date=str(day),
        acquired_at=dt.datetime.fromisoformat(at).astimezone(CN).isoformat(),
    )
    bundle, issues = parse_gtfs(raw_bytes, gtfs_opts, src)

    mem = duckdb.connect()
    mem.execute("SET timezone='Asia/Shanghai'")
    for tbl_name, objs in (("services", bundle.train_services), ("stops", bundle.train_stops)):
        pa_tbl = pa.Table.from_pylist([x.model_dump() for x in objs])
        mem.execute(f"CREATE TABLE {tbl_name} AS SELECT * FROM pa_tbl")

    mapping = station_mapping(bundle.stations, ROOT)
    regime = "post_20261228" if day >= dt.date(2026, 12, 28) else "earlier"
    build_tables(mem, mapping, regime)

    # Prepare Arrow tables for zero-copy bulk insert into persistent DuckDB
    svc_arrow = mem.execute(
        f"""
        WITH ep AS (
            SELECT
                l.service_id,
                CAST(COUNT(*) AS INTEGER) AS stop_count,
                ARG_MIN(m.station_name, l.seq) AS origin_station,
                ARG_MAX(m.station_name, l.seq) AS dest_station
            FROM links l
            JOIN mapping m USING (station_id)
            GROUP BY l.service_id
        )
        SELECT
            CAST('{day}' AS DATE) AS service_date,
            '{tag}' AS release_tag,
            s.service_id,
            s.train_no,
            s.display_code,
            s.train_type,
            CASE
                WHEN s.train_type = 'P' THEN 'NUMERIC'
                WHEN s.train_type = 'OTHER' AND LEFT(s.display_code, 1) IN ('N', 'V') THEN LEFT(s.display_code, 1)
                ELSE s.train_type
            END AS kind,
            CASE
                WHEN (CASE WHEN s.train_type='P' THEN 'NUMERIC' WHEN s.train_type='OTHER' AND LEFT(s.display_code,1) IN ('N','V') THEN LEFT(s.display_code,1) ELSE s.train_type END)
                     IN ({("'G','T','K','D','C'" if regime == "post_20261228" else "'G','D','C'")}) THEN 'EMU'
                WHEN s.train_type = 'S' THEN 'SUBURBAN'
                ELSE 'CONV'
            END AS macro_class,
            ep.stop_count,
            ep.origin_station,
            ep.dest_station
        FROM services s
        JOIN ep USING (service_id)
        """
    ).to_arrow_table()

    stop_arrow = mem.execute(
        f"""
        SELECT
            CAST('{day}' AS DATE) AS service_date,
            l.service_id,
            s.train_no,
            s.display_code,
            CAST(l.seq AS INTEGER) AS stop_seq,
            m.code AS station_code,
            m.station_name,
            m.city AS city_adcode,
            CAST(l.arr AS TIMESTAMP) AS arrival_dt,
            CAST(l.dep AS TIMESTAMP) AS departure_dt
        FROM links l
        JOIN services s USING (service_id)
        JOIN mapping m USING (station_id)
        """
    ).to_arrow_table()

    od_arrow = mem.execute(
        f"""
        SELECT
            CAST('{day}' AS DATE) AS service_date,
            orig AS orig_adcode,
            dest AS dest_adcode,
            macro_class,
            CAST(frequency AS INTEGER) AS freq,
            CAST(shortest AS DOUBLE) AS min_mins,
            CAST(average AS DOUBLE) AS avg_mins
        FROM macro_edges
        """
    ).to_arrow_table()

    quar_rows = [
        (day, tag, int(line), str(obj["trip"]["trip_id"]), msg.splitlines()[1][:200] if len(msg.splitlines()) > 1 else msg[:200])
        for line, obj, msg in issues
    ]

    station_rows = []
    for m in mapping:
        c = coords.get(m["station_name"], (None, None, None))
        station_rows.append(
            (
                m["code"],
                m["station_name"],
                m["service_city"],
                m["city"],
                m["city_name"],
                m["status"],
                m["reason"],
                c[0],
                c[1],
                c[2],
            )
        )
    mem.close()

    # Atomic transaction into persistent DuckDB
    con.execute("BEGIN TRANSACTION")
    try:
        for tbl in ("fact_train_services", "fact_train_stops", "fact_city_od_daily", "fact_quarantine", "dim_releases"):
            con.execute(f"DELETE FROM {tbl} WHERE service_date = ?", [day])

        for tmp_name, arrow_obj, target_tbl in (
            ("_tmp_svc", svc_arrow, "fact_train_services"),
            ("_tmp_stops", stop_arrow, "fact_train_stops"),
            ("_tmp_od", od_arrow, "fact_city_od_daily"),
        ):
            con.register(tmp_name, arrow_obj)
            con.execute(f"INSERT INTO {target_tbl} SELECT * FROM {tmp_name}")
            con.unregister(tmp_name)

        if quar_rows:
            con.executemany("INSERT INTO fact_quarantine VALUES (?, ?, ?, ?, ?)", quar_rows)

        # Upsert stations dictionary from latest processed mapping
        st_tbl = pa.Table.from_pylist(
            [
                {
                    "station_code": r[0],
                    "station_name": r[1],
                    "service_city": r[2],
                    "city_adcode": r[3],
                    "city_name": r[4],
                    "mapping_status": r[5],
                    "mapping_reason": r[6],
                    "wgs84_lon": r[7],
                    "wgs84_lat": r[8],
                    "railway_bureau": r[9],
                }
                for r in station_rows
            ]
        )
        con.register("_tmp_stations", st_tbl)
        con.execute("INSERT OR REPLACE INTO dim_stations SELECT * FROM _tmp_stations")
        con.unregister("_tmp_stations")

        rel_date = dt.date.fromisoformat(tag[5:13])
        con.execute(
            "INSERT INTO dim_releases VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                day,
                tag,
                rel_date,
                rel_date == day,
                digest,
                active_trips,
                svc_arrow.num_rows,
                len(quar_rows),
                dt.datetime.now(),
            ],
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise

    return f"ingested (services={svc_arrow.num_rows}, stops={stop_arrow.num_rows}, od_rows={od_arrow.num_rows}, quarantined={len(quar_rows)})"


def ingest_dates(
    dates: list[str],
    db_path: Path | None = None,
    tag: str | None = None,
    offline: bool = True,
    force: bool = False,
) -> tuple[Path, list[tuple[str, str]]]:
    """Ingest specific YYYY-MM-DD dates into DuckDB (callable from GUI or scripts)."""
    target_db = Path(db_path) if db_path else (gtfs_archiver.ROOT / "data" / "hsr_database.duckdb")
    target_db.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(target_db))
    con.execute("SET timezone='Asia/Shanghai'")
    con.execute(SCHEMA_SQL)

    admin = dict(
        s.split(maxsplit=1)
        for s in _asset(ROOT, "tools/bundled_assets/admin2025.txt").read_text(encoding="utf8").splitlines()
        if s.strip()
    )
    _refresh_dim_cities(con, admin)
    coords = _load_station_coords(DEFAULT_COORD_CSV)
    cfg = load_config(_asset(ROOT, "configs/round3_real.yaml"))

    results: list[tuple[str, str]] = []
    try:
        for d_str in dates:
            day = dt.date.fromisoformat(d_str)
            chosen_tag, zpath, *_ = rail_export.choose(day, offline=offline, tag=tag)
            st = _ingest_one_day(con, day, chosen_tag, zpath, cfg, coords, force=force)
            print(f"[数据库] {day} ({chosen_tag}): {st}", flush=True)
            results.append((d_str, st))
    finally:
        con.close()
    return target_db, results


def sync_all_archives(
    db_path: Path | None = None,
    fill_gaps: bool = False,
    force: bool = False,
) -> tuple[Path, int, int]:
    """Incrementally sync all local verified GTFS archives into DuckDB."""
    target_db = Path(db_path) if db_path else (gtfs_archiver.ROOT / "data" / "hsr_database.duckdb")
    target_db.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(target_db))
    con.execute("SET timezone='Asia/Shanghai'")
    con.execute(SCHEMA_SQL)

    admin = dict(
        s.split(maxsplit=1)
        for s in _asset(ROOT, "tools/bundled_assets/admin2025.txt").read_text(encoding="utf8").splitlines()
        if s.strip()
    )
    _refresh_dim_cities(con, admin)
    coords = _load_station_coords(DEFAULT_COORD_CSV)
    cfg = load_config(_asset(ROOT, "configs/round3_real.yaml"))

    archives = gtfs_archiver.collect_local_archives()
    by_day: dict[dt.date, tuple[str, Path]] = {}
    for tag, zpath in sorted(archives):
        by_day[dt.date.fromisoformat(tag[5:13])] = (tag, zpath)

    jobs: list[tuple[dt.date, str, Path]] = [(d, t, p) for d, (t, p) in sorted(by_day.items())]
    scheduled_days = set(by_day.keys())
    if fill_gaps and archives:
        cover_map: dict[dt.date, list[tuple[dt.date, str, Path]]] = {}
        for tag, zpath in sorted(archives):
            rel_day = dt.date.fromisoformat(tag[5:13])
            try:
                with zipfile.ZipFile(zpath) as zf:
                    if "calendar_dates.txt" not in zf.namelist():
                        continue
                    raw_cal = zf.read("calendar_dates.txt").decode("utf-8-sig", errors="replace")
                seen_days = {
                    line.split(",")[1].strip()
                    for line in raw_cal.splitlines()[1:]
                    if len(line.split(",")) >= 3 and line.split(",")[2].strip() == "1"
                }
                for ds in seen_days:
                    if len(ds) == 8 and ds.isdigit():
                        d_obj = dt.date.fromisoformat(f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}")
                        cover_map.setdefault(d_obj, []).append((rel_day, tag, zpath))
            except Exception:
                continue
        for d_obj, candidates in sorted(cover_map.items()):
            if d_obj in scheduled_days:
                continue
            candidates.sort(key=lambda c: (abs((c[0] - d_obj).days), c[0] > d_obj, c[1]))
            jobs.append((d_obj, candidates[0][1], candidates[0][2]))
            scheduled_days.add(d_obj)
        jobs.sort(key=lambda x: x[0])

    ingested_n, skipped_n = 0, 0
    try:
        print(f"[数据库] 目标: {target_db} | 待检查日期: {len(jobs)} 天", flush=True)
        for idx, (day, tag, zpath) in enumerate(jobs, 1):
            st = _ingest_one_day(con, day, tag, zpath, cfg, coords, force=force)
            if st == "skipped":
                skipped_n += 1
            elif st.startswith("ingested"):
                ingested_n += 1
                print(f"  [{idx}/{len(jobs)}] {day} ({tag}): {st}", flush=True)
    finally:
        con.close()
    print(f"[数据库] 同步完成：新增/更新 {ingested_n} 天，跳过已存在 {skipped_n} 天。", flush=True)
    return target_db, ingested_n, skipped_n


def main() -> int:
    parser = argparse.ArgumentParser(description="Build / incrementally update China HSR DuckDB database")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="Path to DuckDB file")
    parser.add_argument("--extra-dates", default="", help="Comma-separated extra dates (YYYY-MM-DD) to ingest from latest archive")
    parser.add_argument("--fill-gaps", action="store_true", help="Auto-fill missing dates using nearest archive containing that date's calendar")
    parser.add_argument("--force", action="store_true", help="Force re-ingest existing dates")
    args = parser.parse_args()

    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    con.execute("SET timezone='Asia/Shanghai'")
    con.execute(SCHEMA_SQL)

    admin = dict(
        s.split(maxsplit=1)
        for s in _asset(ROOT, "tools/bundled_assets/admin2025.txt").read_text(encoding="utf8").splitlines()
        if s.strip()
    )
    _refresh_dim_cities(con, admin)
    coords = _load_station_coords(DEFAULT_COORD_CSV)
    cfg = load_config(_asset(ROOT, "configs/round3_real.yaml"))

    # Group local archives by release date, keeping the latest tag per release date
    archives = gtfs_archiver.collect_local_archives()
    by_day: dict[dt.date, tuple[str, Path]] = {}
    for tag, zpath in sorted(archives):
        rel_day = dt.date.fromisoformat(tag[5:13])
        by_day[rel_day] = (tag, zpath)

    jobs: list[tuple[dt.date, str, Path]] = [(d, t, p) for d, (t, p) in sorted(by_day.items())]
    scheduled_days = set(by_day.keys())

    if args.fill_gaps and archives:
        # Scan calendar_dates.txt across all local archives to find every coverable date
        cover_map: dict[dt.date, list[tuple[dt.date, str, Path]]] = {}
        for tag, zpath in sorted(archives):
            rel_day = dt.date.fromisoformat(tag[5:13])
            try:
                with zipfile.ZipFile(zpath) as zf:
                    if "calendar_dates.txt" not in zf.namelist():
                        continue
                    raw_cal = zf.read("calendar_dates.txt").decode("utf-8-sig", errors="replace")
                seen_days = {
                    line.split(",")[1].strip()
                    for line in raw_cal.splitlines()[1:]
                    if len(line.split(",")) >= 3 and line.split(",")[2].strip() == "1"
                }
                for ds in seen_days:
                    if len(ds) == 8 and ds.isdigit():
                        d_obj = dt.date.fromisoformat(f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}")
                        cover_map.setdefault(d_obj, []).append((rel_day, tag, zpath))
            except Exception:
                continue

        for d_obj, candidates in sorted(cover_map.items()):
            if d_obj in scheduled_days:
                continue
            # Prefer nearest release on or before target day; otherwise nearest overall
            candidates.sort(key=lambda c: (abs((c[0] - d_obj).days), c[0] > d_obj, c[1]))
            best_rel, best_tag, best_path = candidates[0]
            jobs.append((d_obj, best_tag, best_path))
            scheduled_days.add(d_obj)
        jobs.sort(key=lambda x: x[0])

    if args.extra_dates.strip() and archives:
        latest_tag, latest_path = sorted(archives)[-1]
        for raw in args.extra_dates.replace("，", ",").split(","):
            raw = raw.strip()
            if not raw:
                continue
            d = dt.date.fromisoformat(raw)
            if d not in scheduled_days:
                jobs.append((d, latest_tag, latest_path))
                scheduled_days.add(d)

    print(f"目标数据库: {db_path} | 待处理日期: {len(jobs)} 天 | 坐标参考站数: {len(coords)}", flush=True)
    t_all = time.time()
    ingested_n, skipped_n = 0, 0
    for idx, (day, tag, zpath) in enumerate(jobs, 1):
        t0 = time.time()
        status = _ingest_one_day(con, day, tag, zpath, cfg, coords, force=args.force)
        if status == "skipped":
            skipped_n += 1
        elif status.startswith("ingested"):
            ingested_n += 1
        print(f"[{idx}/{len(jobs)}] {day} ({tag}): {status} [{time.time()-t0:.1f}s]", flush=True)

    # Summary stats
    summary = con.execute(
        """
        SELECT
            (SELECT COUNT(*) FROM dim_releases) AS days,
            (SELECT COUNT(*) FROM dim_cities) AS cities,
            (SELECT COUNT(*) FROM dim_stations) AS stations,
            (SELECT COUNT(*) FROM fact_train_services) AS services,
            (SELECT COUNT(*) FROM fact_train_stops) AS stops,
            (SELECT COUNT(*) FROM fact_city_od_daily) AS od_rows
        """
    ).fetchone()
    con.close()
    print(
        f"\n完成！新增/更新 {ingested_n} 天，跳过 {skipped_n} 天，总耗时 {time.time()-t_all:.1f}s。\n"
        f"数据库汇总: {summary[0]} 天 | {summary[1]} 城 | {summary[2]} 站 | "
        f"{summary[3]:,} 车次 | {summary[4]:,} 停站 | {summary[5]:,} OD记录\n"
        f"文件大小: {db_path.stat().st_size / (1<<20):.2f} MB",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
