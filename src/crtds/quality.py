# -*- coding: utf-8 -*-
"""Known denominators only; no invented nationwide coverage."""
import hashlib
from .storage import TABLE_KEYS


def quality(store, workspace):
    c = store.conn
    counts = {table: c.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in TABLE_KEYS}
    jobs = dict(c.execute("SELECT status,count(*) FROM collection_jobs GROUP BY status ORDER BY status").fetchall())
    total = sum(jobs.values())
    ratio = lambda n, d: n / d if d else None
    mapped = c.execute("""SELECT count(*) FROM stations s WHERE
        (city_adcode IS NOT NULL AND mapping_version IS NOT NULL AND mapping_source IS NOT NULL)
        OR EXISTS (SELECT 1 FROM city_mappings m WHERE m.station_id=s.station_id)""").fetchone()[0]
    prices = c.execute("SELECT count(*) FROM ticket_prices WHERE price IS NOT NULL").fetchone()[0]
    broken = []
    for job, digest, relative in c.execute("SELECT job_id,content_hash,path FROM raw_archives ORDER BY job_id").fetchall():
        path = (workspace / relative).resolve()
        if not path.is_relative_to(workspace.resolve()) or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            broken.append(job)
    for digest, relative in c.execute("SELECT content_hash,path FROM reference_imports ORDER BY content_hash").fetchall():
        path = (workspace / relative).resolve()
        if not path.is_relative_to(workspace.resolve()) or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            broken.append("reference:" + digest)
    od_total = c.execute("SELECT count(*) FROM station_od").fetchone()[0]
    od_verified = c.execute("SELECT count(*) FROM station_od WHERE evidence_status='VERIFIED'").fetchone()[0]
    return {"record_counts": counts, "job_states": jobs,
            "task_success_rate": ratio(jobs.get("COMPLETED", 0), total),
            "task_incomplete_rate": ratio(total - jobs.get("COMPLETED", 0), total),
            "parse_failure_job_rate": ratio(jobs.get("PARSE_ERROR", 0), total),
            "station_mapping_coverage": ratio(mapped, counts["stations"]),
            "mapping_coverage_basis": "any recorded mapping version; selected-date validity reported in export mapping table",
            "fare_field_coverage": ratio(prices, counts["ticket_prices"]),
            "quality_issue_count": c.execute("SELECT count(*) FROM quality_issues").fetchone()[0],
            "archive_integrity_failures": broken,
            "quarantined_row_count": c.execute("SELECT count(*) FROM quarantined_rows").fetchone()[0],
            "failed_jobs": [j for j in store.jobs() if j["status"] != "COMPLETED"],
            "station_od_count": c.execute("SELECT count(*) FROM station_od").fetchone()[0],
            "valid_record_ratio": None, "cross_source_conflicts": None,
            "sample_field_accuracy": None, "verified_od_ratio": ratio(od_verified, od_total), "national_coverage": None,
            "note": "Rule validation only; unknown denominators remain null. Synthetic fixtures are not real services."}
