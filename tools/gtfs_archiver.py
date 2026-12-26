# -*- coding: utf-8 -*-
"""Free public GTFS continuous archiver & automated quality gate.

Source: https://github.com/wensimehrp/chinese-railway-gtfs/releases (CC BY 4.0)
Usage:
  python -X utf8 tools/gtfs_archiver.py                  # fetch latest releases + rebuild index
  python -X utf8 tools/gtfs_archiver.py --limit 3        # fetch at most 3 latest releases
  python -X utf8 tools/gtfs_archiver.py --audit-only     # offline audit of all local archives
  python -X utf8 tools/gtfs_archiver.py gtfs-20261225-083118
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime
import hashlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path

import requests

def _detect_root() -> Path:
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if (exe_dir / "reports" / "gtfs_tracking" / "archive").exists():
            return exe_dir
        if (exe_dir.parent / "reports" / "gtfs_tracking" / "archive").exists():
            return exe_dir.parent
        return exe_dir
    return Path(__file__).resolve().parents[1]


ROOT = _detect_root()
ARCHIVE_DIR = ROOT / "reports" / "gtfs_tracking" / "archive"
ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)

REPO = "wensimehrp/chinese-railway-gtfs"
RELEASES_URL = f"https://github.com/{REPO}/releases"
REQUIRED_GTFS_FILES = {"stop_times.txt", "calendar_dates.txt", "trips.txt", "stops.txt"}
PREFIXES = ["G", "D", "C", "S", "T", "K", "Z", "N", "V", "Y", "NUM"]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def http_get(url: str, timeout: int = 45) -> bytes:
    r = requests.get(url, timeout=timeout)
    r.raise_for_status()
    return r.content


def discover_latest_tags(limit: int = 5) -> list[str]:
    html = http_get(RELEASES_URL).decode("utf-8", errors="replace")
    tags = list(dict.fromkeys(re.findall(r"gtfs-\d{8}-\d{6}", html)))
    return tags[:limit] if limit > 0 else tags


def archive_tag(tag: str) -> tuple[Path, bool]:
    if not re.fullmatch(r"gtfs-\d{8}-\d{6}", tag):
        raise ValueError(f"Invalid tag format: {tag}")
    dest = ARCHIVE_DIR / tag
    dest.mkdir(parents=True, exist_ok=True)
    receipt = dest / "receipt.json"
    if receipt.exists():
        meta = json.loads(receipt.read_bytes())
        for name, expected in meta["hashes"].items():
            actual = sha256_file(dest / name)
            if actual != expected:
                raise ValueError(f"Hash mismatch in {tag}/{name}: {actual} != {expected}")
        return dest / "output_gtfs.zip", False

    assets = http_get(f"{RELEASES_URL}/expanded_assets/{tag}")
    m = re.search(rb'/output_gtfs\.zip".*?sha256:([a-f0-9]{64})', assets, re.S)
    if not m:
        raise RuntimeError(f"Cannot locate output_gtfs.zip sha256 for {tag}")
    expected_sha = m.group(1).decode()

    files: dict[str, bytes] = {"assets.html": assets}
    for fname in ("README.md", "LICENSE"):
        files[fname] = http_get(f"https://raw.githubusercontent.com/{REPO}/{tag}/{fname}")
    if b"CC BY 4.0" not in files["README.md"] or b"Attribution 4.0" not in files["LICENSE"]:
        raise RuntimeError(f"License check failed for {tag}")

    dl_url = f"{RELEASES_URL}/download/{tag}/output_gtfs.zip"
    raw = http_get(dl_url, timeout=120)
    if sha256_bytes(raw) != expected_sha:
        raise RuntimeError(f"Downloaded zip SHA-256 mismatch for {tag}")

    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        if zf.testzip() is not None:
            raise RuntimeError(f"Corrupt zip archive for {tag}")
        missing = REQUIRED_GTFS_FILES - set(zf.namelist())
        if missing:
            raise RuntimeError(f"Missing required GTFS tables in {tag}: {sorted(missing)}")

    files["output_gtfs.zip"] = raw
    for fname, content in files.items():
        (dest / fname).write_bytes(content)

    receipt_payload = {
        "tag": tag,
        "url": dl_url,
        "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "hashes": {fname: sha256_bytes(content) for fname, content in files.items()},
    }
    receipt.write_text(json.dumps(receipt_payload, indent=2), encoding="utf-8")
    return dest / "output_gtfs.zip", True


def inspect_gtfs_zip(tag: str, zip_path: Path) -> dict:
    tag_day = tag[5:13]
    size_bytes = zip_path.stat().st_size
    sha = sha256_file(zip_path)
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        missing = sorted(REQUIRED_GTFS_FILES - names)
        shapes_rows = 0
        if "shapes.txt" in names:
            with io.TextIOWrapper(zf.open("shapes.txt"), encoding="utf-8-sig") as f:
                shapes_rows = max(0, sum(1 for _ in f) - 1)

        dates: dict[str, set[str]] = collections.defaultdict(set)
        with io.TextIOWrapper(zf.open("calendar_dates.txt"), encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if r.get("exception_type") == "1":
                    dates[r["date"]].add(r["service_id"])

        all_days = sorted(dates.keys())
        probe_day = tag_day if tag_day in dates else (all_days[0] if all_days else "")
        active_sids = dates.get(probe_day, set())
        feed_trips = 0
        counts: collections.Counter[str] = collections.Counter()
        with io.TextIOWrapper(zf.open("trips.txt"), encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                feed_trips += 1
                if r["service_id"] in active_sids:
                    short = (r.get("trip_short_name") or "").strip()
                    key = "NUM" if (short and short[0].isdigit()) else (short[0] if short else "OTHER")
                    counts[key] += 1

    active_total = sum(counts.values())
    flags: list[str] = []
    if missing:
        flags.append(f"MISSING_FILES:{','.join(missing)}")
    if probe_day != tag_day:
        flags.append(f"TAG_DAY_ABSENT_USED_{probe_day}")
    if active_total < 8000:
        flags.append("LOW_ACTIVE_COVERAGE")
    if (counts["T"] + counts["K"] + counts["NUM"] + counts["N"] + counts["V"]) == 0:
        flags.append("MISSING_CONVENTIONAL_PREFIXES")
    if shapes_rows == 0:
        flags.append("SHAPES_HEADER_ONLY")

    row = {
        "tag": tag,
        "path": str(zip_path.relative_to(ROOT)).replace("\\", "/"),
        "size_bytes": size_bytes,
        "sha256": sha,
        "min_date": all_days[0] if all_days else "",
        "max_date": all_days[-1] if all_days else "",
        "calendar_days": len(all_days),
        "feed_trips": feed_trips,
        "probe_day": probe_day,
        "active_total": active_total,
        "shapes_rows": shapes_rows,
    }
    for p in PREFIXES:
        row[p] = counts[p]
    row["flags"] = ";".join(flags) if flags else "OK"
    return row


def collect_local_archives() -> list[tuple[str, Path]]:
    found: dict[str, Path] = {}
    for p in sorted((ROOT / "reports" / "round6_sources" / "source_documents").glob("gtfs-*.zip")):
        found[p.stem] = p
    for p in sorted(ARCHIVE_DIR.glob("gtfs-*/output_gtfs.zip")):
        found[p.parent.name] = p
    for p in sorted((ROOT / "reports" / "schedule_refresh").glob("gtfs-????????-??????.zip")):
        found.setdefault(p.stem, p)
    return sorted(found.items(), key=lambda x: x[0])


def rebuild_index() -> list[dict]:
    items = collect_local_archives()
    rows: list[dict] = []
    prev: dict | None = None
    for tag, zip_path in items:
        row = inspect_gtfs_zip(tag, zip_path)
        if prev is not None:
            shifts = []
            for p in PREFIXES:
                a, b = prev[p], row[p]
                if max(a, b) >= 50 and (a == 0 or b == 0 or abs(b - a) / max(a, b) >= 0.5):
                    shifts.append(f"{p}:{a}->{b}")
            if shifts:
                extra = "PREFIX_SHIFT(" + ",".join(shifts) + ")"
                row["flags"] = extra if row["flags"] == "OK" else (row["flags"] + ";" + extra)
        rows.append(row)
        prev = row

    idx_json = ARCHIVE_DIR / "archive_index.json"
    idx_csv = ARCHIVE_DIR / "archive_index.csv"
    payload = {
        "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "source_repo": REPO,
        "license": "CC BY 4.0",
        "count": len(rows),
        "archives": rows,
    }
    idx_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    if rows:
        with idx_csv.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Archive and quality-check free public GTFS releases.")
    parser.add_argument("tags", nargs="*", help="Specific release tags to fetch (default: latest from GitHub)")
    parser.add_argument("--limit", type=int, default=1, help="Max latest releases to fetch when no tags specified (default: 1)")
    parser.add_argument("--audit-only", action="store_true", help="Skip network fetch; rebuild index & audit local archives only")
    args = parser.parse_args()

    if not args.audit_only:
        tags = args.tags or discover_latest_tags(limit=args.limit)
        for tag in tags:
            zpath, downloaded = archive_tag(tag)
            status = "DOWNLOADED" if downloaded else "VERIFIED_LOCAL"
            print(f"[{status}] {tag} -> {zpath}", flush=True)

    rows = rebuild_index()
    print(f"Indexed {len(rows)} GTFS archives -> {ARCHIVE_DIR / 'archive_index.json'}")
    for r in rows:
        print(f"  {r['tag']} day={r['probe_day']} active={r['active_total']} flags={r['flags']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
