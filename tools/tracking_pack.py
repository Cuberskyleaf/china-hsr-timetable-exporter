# -*- coding: utf-8 -*-
from pathlib import Path
import hashlib
import json
import zipfile
import duckdb

o = Path("reports/gtfs_tracking")
lic = Path("reports/schedule_refresh/LICENSE")
doc = o / "说明.md"

for p in sorted(o.glob("gtfs-*")):
    if not p.is_dir():
        continue
    d = duckdb.connect()
    for f in ["instances", "city_od", "mapping", "stops", "services"]:
        d.read_parquet(str(p / (f + ".parquet"))).create_view(f)
    assert d.sql(
        "select count(*) from (select orig,dest,service_id from instances group by all having count(*)>1 or orig=dest)"
    ).fetchone()[0] == 0
    assert d.sql(
        "select count(*) from (select orig,dest,count(*) n,min(mins) m,avg(mins) a from instances group by all) "
        "full join (select * from city_od where category='ALL') using(orig,dest) "
        "where n is distinct from frequency or m is distinct from shortest or abs(a-average)>0.00001"
    ).fetchone()[0] == 0
    assert d.sql("select count(*) from instances where mins<0 or mins is null").fetchone()[0] == 0

    csv_mats = sorted(p.glob("202*.csv"))
    mapped_active = d.sql(
        "select count(*) from mapping where city is not null and station_id in (select station_id from stops)"
    ).fetchone()[0]
    print(f"[VERIFIED] {p.name}: matrices={len(csv_mats)}, active_mapped_stations={mapped_active}")

    zpath = o / f"{p.name}-matrices.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in csv_mats + [p / n for n in ["cities.csv", "summary.json", "mapping.csv", "additions.csv", "pending.csv", "city_od.parquet", "city_od_macro.parquet"]] + [doc, lic]:
            z.write(f, f.name)
    with zipfile.ZipFile(zpath) as z:
        assert z.testzip() is None

files_to_hash = (
    list(o.glob("gtfs-*/*"))
    + list(o.glob("*.zip"))
    + [o / n for n in ["calendar.csv", "same_day.csv", "renumber.csv", "renumber_1228.csv", "probe_12306_20261226.json", "说明.md"]]
    + [o / "archive" / "archive_index.json", o / "archive" / "archive_index.csv"]
    + [Path("tools/tracking_matrix.py"), Path("tools/tracking_compare.py"), Path("tools/gtfs_archiver.py"), Path("tools/tracking_pack.py"), Path("tools/probe_12306_feasibility.py")]
)
checksums = {
    str(f).replace("\\", "/"): hashlib.sha256(f.read_bytes()).hexdigest()
    for f in sorted(set(files_to_hash))
    if f.is_file()
}
(o / "checksums.json").write_text(json.dumps(checksums, indent=2, ensure_ascii=False), encoding="utf-8")
print(f"[PACKED] checksums.json entries={len(checksums)}")
