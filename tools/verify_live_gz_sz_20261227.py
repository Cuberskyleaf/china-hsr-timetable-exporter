# -*- coding: utf-8 -*-
"""Live cross-verification: 12306 corridor_rows (2026-12-27, Guangzhou<->Shenzhen)
vs free GTFS (gtfs-20261225-083118.zip, board_date=2026-12-27).

Zero network requests; reads local SQLite (高铁数据_v2.db) and local GTFS zip.
Outputs:
  - reports/gtfs_tracking/live_verify_gz_sz_20261227.json
  - reports/gtfs_tracking/live_verify_gz_sz_20261227_diff.csv
"""
from __future__ import annotations

import collections
import csv
import datetime
import io
import json
import sqlite3
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from railspider import api

TARGET_DATE = datetime.date(2026, 12, 27)
TARGET_STR = TARGET_DATE.isoformat()
GTFS_ZIP = ROOT / "reports" / "schedule_refresh" / "gtfs-20261225-083118.zip"
DB_PATH = ROOT / "高铁数据_v2.db"
STATION_JS = ROOT / "reports" / "gtfs_tracking" / "station.js"
OUT_JSON = ROOT / "reports" / "gtfs_tracking" / "live_verify_gz_sz_20261227.json"
OUT_CSV = ROOT / "reports" / "gtfs_tracking" / "live_verify_gz_sz_20261227_diff.csv"


def load_station_maps():
    code_to_city = {}
    code_to_name = {}
    name_to_code = {}
    for rec in STATION_JS.read_text(encoding="utf-8").split("@")[1:]:
        f = rec.split("|")
        if len(f) >= 8 and f[2]:
            code_to_city[f[2]] = f[7]
            code_to_name[f[2]] = f[1]
            name_to_code.setdefault(f[1], f[2])
    return code_to_city, code_to_name, name_to_code


def hhmm_to_min(hhmm: str) -> int:
    h, m = hhmm.split(":")[:2]
    return int(h) * 60 + int(m)


def gtfs_clock_and_day(hms: str) -> tuple[str, int]:
    h, m = map(int, hms.split(":")[:2])
    return f"{h % 24:02d}:{m:02d}", h // 24


def load_12306_rows(code_to_city: dict[str, str]):
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT train_no, station_train_code, fs, ts, start_time, arrive_time, duration, "
        "start_train_date, raw FROM corridor_rows WHERE date=?",
        (TARGET_STR,),
    ).fetchall()
    conn.close()

    by_dir_train = {"广州->深圳": {}, "深圳->广州": {}}
    by_seg = {}
    price_stats = collections.defaultdict(list)
    discount_rows = 0

    for r in rows:
        fc = code_to_city.get(r["fs"])
        tc = code_to_city.get(r["ts"])
        if {fc, tc} != {"广州", "深圳"}:
            continue
        direction = f"{fc}->{tc}"
        tno = r["train_no"]
        code = r["station_train_code"]
        dur_m = hhmm_to_min(r["duration"]) if ":" in (r["duration"] or "") else None

        by_dir_train[direction].setdefault(tno, {"code": code, "start_date": r["start_train_date"], "segs": []})
        by_dir_train[direction][tno]["segs"].append((r["fs"], r["ts"], r["start_time"], r["arrive_time"], dur_m))
        by_seg[(direction, tno, r["fs"], r["ts"])] = {
            "code": code,
            "start_time": r["start_time"],
            "arrive_time": r["arrive_time"],
            "duration_min": dur_m,
            "start_train_date": r["start_train_date"],
        }

        if r["raw"]:
            fields = api.parse_queryg_row(r["raw"].split("|"))
            if fields.get("seat_discount_info"):
                discount_rows += 1
            try:
                quotes = api.parse_queryg_quotes(
                    fields["yp_info_new"], fields["seat_discount_info"], fields["seat_types"]
                )
                for q in quotes.values():
                    if q.get("price") is not None:
                        price_stats[q["seat_name"]].append(float(q["price"]))
            except Exception:
                pass

    return by_dir_train, by_seg, price_stats, discount_rows


def load_gtfs_rows(code_to_city: dict[str, str], name_to_code: dict[str, str]):
    with zipfile.ZipFile(GTFS_ZIP) as zf:
        def rd(name):
            return list(csv.DictReader(io.TextIOWrapper(zf.open(name + ".txt"), encoding="utf-8-sig")))

        stops_meta = {r["stop_id"]: r["stop_name"] for r in rd("stops")}
        # Map GTFS stop_id -> (canonical 12306 code, city)
        stop_canon = {}
        for sid, sname in stops_meta.items():
            if sid in code_to_city:
                stop_canon[sid] = (sid, code_to_city[sid])
            elif sname in name_to_code and name_to_code[sname] in code_to_city:
                c = name_to_code[sname]
                stop_canon[sid] = (c, code_to_city[c])

        # Active service_ids for TARGET_DATE and prior 3 days (to handle overnight trains boarding on TARGET_DATE)
        dates = collections.defaultdict(set)
        for r in rd("calendar_dates"):
            if r["exception_type"] == "1":
                dates[r["date"]].add(r["service_id"])

        active_by_offset = {}
        for off in range(4):
            d_str = (TARGET_DATE - datetime.timedelta(days=off)).strftime("%Y%m%d")
            active_by_offset[off] = dates[d_str]

        trips = {r["trip_id"]: r for r in rd("trips")}
        stop_times = collections.defaultdict(list)
        for r in rd("stop_times"):
            stop_times[r["trip_id"]].append(
                (int(r["stop_sequence"]), r["stop_id"], r["arrival_time"], r["departure_time"])
            )

    by_dir_train = {"广州->深圳": {}, "深圳->广州": {}}
    by_seg = {}

    for tid, seq in stop_times.items():
        tr = trips[tid]
        sid_service = tr["service_id"]
        seq.sort()
        # Filter to stops in Guangzhou or Shenzhen
        gz_sz = []
        for idx_pos, (sseq, stop_id, arr, dep) in enumerate(seq):
            if stop_id in stop_canon:
                c_code, city = stop_canon[stop_id]
                if city in ("广州", "深圳"):
                    gz_sz.append((idx_pos, sseq, c_code, city, arr, dep))
        if len(gz_sz) < 2:
            continue

        for i in range(len(gz_sz)):
            _, _, fs, fc, _, dep = gz_sz[i]
            dep_clock, dep_off = gtfs_clock_and_day(dep)
            if dep_off not in active_by_offset or sid_service not in active_by_offset[dep_off]:
                continue
            dep_total = hhmm_to_min(dep)
            start_day = (TARGET_DATE - datetime.timedelta(days=dep_off)).isoformat()
            for j in range(i + 1, len(gz_sz)):
                _, _, ts, tc, arr, _ = gz_sz[j]
                if fc == tc:
                    continue
                direction = f"{fc}->{tc}"
                arr_clock, _ = gtfs_clock_and_day(arr)
                arr_total = hhmm_to_min(arr)
                dur_m = arr_total - dep_total
                code = tr["trip_short_name"]
                by_dir_train[direction].setdefault(tid, {"code": code, "start_date": start_day, "segs": []})
                by_dir_train[direction][tid]["segs"].append((fs, ts, dep_clock, arr_clock, dur_m))
                by_seg[(direction, tid, fs, ts)] = {
                    "code": code,
                    "start_time": dep_clock,
                    "arrive_time": arr_clock,
                    "duration_min": dur_m,
                    "start_train_date": start_day,
                }

    return by_dir_train, by_seg


def main():
    code_to_city, code_to_name, name_to_code = load_station_maps()
    r12306_trains, r12306_segs, price_stats, discount_rows = load_12306_rows(code_to_city)
    gtfs_trains, gtfs_segs = load_gtfs_rows(code_to_city, name_to_code)

    summary = {
        "target_date": TARGET_STR,
        "gtfs_source": GTFS_ZIP.name,
        "db_source": DB_PATH.name,
        "directions": {},
        "segment_verification": {},
        "price_summary_12306": {},
    }
    diff_rows = []

    for d in ("广州->深圳", "深圳->广州"):
        s1 = set(r12306_trains[d].keys())
        s2 = set(gtfs_trains[d].keys())
        both = s1 & s2
        only_12306 = sorted(s1 - s2)
        only_gtfs = sorted(s2 - s1)

        # Also check G/D/C subset
        s1_gdc = {k for k in s1 if r12306_trains[d][k]["code"][0] in "GDC"}
        s2_gdc = {k for k in s2 if gtfs_trains[d][k]["code"][0] in "GDC"}

        summary["directions"][d] = {
            "all_types": {
                "12306_trains": len(s1),
                "gtfs_trains": len(s2),
                "matched_by_train_no": len(both),
                "only_12306": len(only_12306),
                "only_gtfs": len(only_gtfs),
                "recall_gtfs_in_12306": round(len(both) / len(s1), 4) if s1 else None,
                "precision_gtfs_vs_12306": round(len(both) / len(s2), 4) if s2 else None,
                "only_12306_samples": [(k, r12306_trains[d][k]["code"]) for k in only_12306[:10]],
                "only_gtfs_samples": [(k, gtfs_trains[d][k]["code"]) for k in only_gtfs[:10]],
            },
            "gdc_only": {
                "12306_trains": len(s1_gdc),
                "gtfs_trains": len(s2_gdc),
                "matched_by_train_no": len(s1_gdc & s2_gdc),
                "only_12306": len(s1_gdc - s2_gdc),
                "only_gtfs": len(s2_gdc - s1_gdc),
                "recall_gtfs_in_12306": round(len(s1_gdc & s2_gdc) / len(s1_gdc), 4) if s1_gdc else None,
            },
        }
        for k in only_12306:
            diff_rows.append(dict(kind="ONLY_12306", direction=d, train_no=k,
                                  code_12306=r12306_trains[d][k]["code"], code_gtfs="",
                                  fs="", ts="", detail="12306有、GTFS无（可能临客/加开/改点后新编号）"))
        for k in only_gtfs:
            diff_rows.append(dict(kind="ONLY_GTFS", direction=d, train_no=k,
                                  code_12306="", code_gtfs=gtfs_trains[d][k]["code"],
                                  fs="", ts="", detail="GTFS有、12306无（可能当日停运/限售/未开售）"))

    # Exact segment-level comparison on common (direction, train_no, fs, ts)
    common_segs = sorted(set(r12306_segs.keys()) & set(gtfs_segs.keys()))
    exact_all = 0
    dep_match = 0
    arr_match = 0
    dur_match = 0
    code_match = 0
    for key in common_segs:
        a = r12306_segs[key]
        b = gtfs_segs[key]
        cm = a["code"] == b["code"]
        dm = a["start_time"] == b["start_time"]
        am = a["arrive_time"] == b["arrive_time"]
        tm = a["duration_min"] == b["duration_min"]
        code_match += int(cm)
        dep_match += int(dm)
        arr_match += int(am)
        dur_match += int(tm)
        if cm and dm and am and tm:
            exact_all += 1
        else:
            d, tno, fs, ts = key
            diff_rows.append(dict(
                kind="TIME_OR_CODE_DIFF", direction=d, train_no=tno,
                code_12306=a["code"], code_gtfs=b["code"],
                fs=f"{fs}({code_to_name.get(fs,'')})", ts=f"{ts}({code_to_name.get(ts,'')})",
                detail=f"12306={a['start_time']}-{a['arrive_time']}({a['duration_min']}m) vs "
                       f"GTFS={b['start_time']}-{b['arrive_time']}({b['duration_min']}m)"
            ))

    n_seg = len(common_segs)
    summary["segment_verification"] = {
        "12306_total_segments": len(r12306_segs),
        "gtfs_total_segments": len(gtfs_segs),
        "common_segments": n_seg,
        "code_match": code_match,
        "dep_time_match": dep_match,
        "arr_time_match": arr_match,
        "duration_match": dur_match,
        "exact_all_match": exact_all,
        "exact_match_rate": round(exact_all / n_seg, 4) if n_seg else None,
        "dep_match_rate": round(dep_match / n_seg, 4) if n_seg else None,
        "arr_match_rate": round(arr_match / n_seg, 4) if n_seg else None,
    }

    summary["price_summary_12306"] = {
        "corridor_rows_with_discount_field": discount_rows,
        "seats": {
            k: {
                "count": len(v),
                "min_yuan": round(min(v), 1),
                "mean_yuan": round(sum(v) / len(v), 1),
                "max_yuan": round(max(v), 1),
            }
            for k, v in sorted(price_stats.items())
        },
    }

    OUT_JSON.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    if diff_rows:
        with OUT_CSV.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(diff_rows[0].keys()))
            w.writeheader()
            w.writerows(diff_rows)
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
