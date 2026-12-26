# -*- coding: utf-8 -*-
"""Immutable bytes first, atomic business commit second."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import hashlib
import json
import logging
import uuid
import time
from pydantic import ValidationError
from . import PARSER_VERSION
from .adapters import LocalJSONAdapter
from .storage import Store
from .tabular import parse_table


def now():
    return datetime.now(timezone(timedelta(hours=8))).isoformat()


def archive(content: bytes, workspace: Path, suffix="json") -> tuple[str, Path]:
    digest = hashlib.sha256(content).hexdigest()
    directory = workspace / "data" / "raw"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (digest + "." + suffix)
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError("Existing raw archive has been modified")
    else:
        temporary = directory / (uuid.uuid4().hex + ".tmp")
        try:
            temporary.write_bytes(content)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    return digest, target


def ingest(path: Path, source, workspace: Path, *, store=None, mapping=None):
    if not source.allow_archive:
        raise ValueError("Source forbids raw archiving; import refused")
    fmt = path.suffix.lower().lstrip(".")
    if fmt not in ("json", "csv", "xlsx", "parquet", "zip"):
        raise ValueError("Supported formats: JSON, CSV, XLSX, Parquet")
    content = path.read_bytes()
    digest, raw_path = archive(content, workspace, fmt)
    parser_version = PARSER_VERSION if fmt == "json" else ("gtfs-v1" if fmt == "zip" else "table-v1")
    identity = json.dumps([source.source_id, source.source_version, digest, parser_version])
    if fmt != "json":
        identity += json.dumps([fmt, mapping or {}, "table-v1"], sort_keys=True)
    job_id = hashlib.sha256(identity.encode()).hexdigest()
    if store is None:
        with Store(workspace) as opened:
            return _process(opened, source, workspace, content, digest, raw_path, job_id, fmt, mapping)
    return _process(store, source, workspace, content, digest, raw_path, job_id, fmt, mapping)


def _process(store, source, workspace, content, digest, raw_path, job_id, fmt="json", mapping=None):
    c = store.conn
    parser_version = PARSER_VERSION if fmt == "json" else ("gtfs-v1" if fmt == "zip" else "table-v1")
    store.register_source(source)
    prior = c.execute("SELECT status FROM collection_jobs WHERE job_id=?", [job_id]).fetchone()
    if prior and prior[0] == "COMPLETED":
        return {"job_id": job_id, "status": "COMPLETED", "inserted": 0, "duplicate": True}
    stamp = now()
    with store.transaction():
        if prior:
            c.execute("UPDATE collection_jobs SET status='RUNNING',attempts=attempts+1,error=NULL,updated_at=? WHERE job_id=?", [stamp, job_id])
        else:
            c.execute("INSERT INTO collection_jobs VALUES (?,?,?,?,?,'RUNNING',1,NULL,?)",
                      [job_id, source.source_id, source.source_version, digest, parser_version, stamp])
            c.execute("INSERT INTO raw_archives VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      [job_id, source.source_id, source.source_type, job_id, stamp, None, parser_version,
                       source.source_version, digest, str(raw_path.relative_to(workspace)), "ARCHIVED"])
        c.execute("INSERT INTO job_inputs VALUES (?,?,?) ON CONFLICT DO NOTHING", [job_id, fmt, json.dumps(mapping or {}, sort_keys=True)])
    try:
        parse_started=time.perf_counter()
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError("Archived file hash mismatch; cannot resume")
        issues = []
        if fmt == "json":
            bundle = LocalJSONAdapter().parse(content)
        elif fmt == "zip":
            from .gtfs import parse_gtfs
            from zipfile import BadZipFile
            mapping = dict(mapping or {})
            # Acquisition is a measured archive event, never a configured publication date.
            mapping["acquired_at"] = c.execute("SELECT collected_at FROM raw_archives WHERE job_id=?", [job_id]).fetchone()[0]
            try:
                bundle, issues = parse_gtfs(content, mapping, source)
            except (BadZipFile, KeyError, UnicodeError) as exc:
                raise ValueError(f"GTFS structure/content invalid: {exc}") from exc
        else:
            try:
                bundle, issues = parse_table(content, fmt, mapping or {}, source)
            except Exception as exc:
                raise ValueError(f"{fmt} parsing failed: {exc}") from exc
        for service in bundle.train_services:
            if (service.source_id, service.source_version) != (source.source_id, source.source_version):
                raise ValueError("Service provenance differs from configured source/version")
        parse_seconds=time.perf_counter()-parse_started
        write_started=time.perf_counter()
        with store.transaction():
            inserted = store.insert_bundle(bundle, job_id)
            if fmt == "zip":
                from .gtfs import save_provenance
                save_provenance(store, bundle, content, mapping, digest)
            c.execute("DELETE FROM quarantined_rows WHERE job_id=?", [job_id])
            for number, raw, reason in issues:
                c.execute("INSERT INTO quarantined_rows VALUES (?,?,?,?)", [job_id, number, json.dumps(raw, ensure_ascii=False, default=str), reason])
            dates = sorted({str(r.service_date) for r in bundle.train_services})
            status = "PARSE_ERROR" if issues else "COMPLETED"
            error = f"{len(issues)} rows quarantined; affected services excluded" if issues else None
            c.execute("UPDATE raw_archives SET travel_dates=?,status=? WHERE job_id=?", [json.dumps(dates), "PARTIAL" if issues else "ACCEPTED", job_id])
            c.execute("UPDATE collection_jobs SET status=?,error=?,updated_at=? WHERE job_id=?", [status, error, now(), job_id])
        result = {"job_id": job_id, "status": status, "inserted": inserted, "duplicate": False, "quarantined_rows": len(issues),
                  "parse_seconds":parse_seconds,"transaction_seconds":time.perf_counter()-write_started}
    except (Exception, KeyboardInterrupt) as exc:
        status = "CANCELLED" if isinstance(exc, KeyboardInterrupt) else (
            "PARSE_ERROR" if isinstance(exc, (ValidationError, ValueError)) else "FAILED")
        message = str(exc) or type(exc).__name__
        with store.transaction():
            c.execute("UPDATE collection_jobs SET status=?,error=?,updated_at=? WHERE job_id=?", [status, message, now(), job_id])
            c.execute("UPDATE raw_archives SET status='QUARANTINED' WHERE job_id=?", [job_id])
            c.execute("INSERT INTO quality_issues VALUES (?,?,?,?)", [uuid.uuid4().hex, job_id, message, now()])
        logging.getLogger("crtds").warning("job %s %s: %s", job_id, status, message)
        if isinstance(exc, KeyboardInterrupt):
            raise
        result = {"job_id": job_id, "status": status, "error": message}
    logging.getLogger("crtds").info("import result %s", result)
    return result
