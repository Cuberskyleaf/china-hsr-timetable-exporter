# -*- coding: utf-8 -*-
"""Explicit recovery from archived bytes and frozen parser configuration."""
import json
from pathlib import Path
from .config import Source
from .ingest import _process, now


def resume(store, workspace, job_id=None, retry_parse=False):
    statuses = ["PENDING", "RUNNING", "FAILED", "RETRYABLE_ERROR", "CANCELLED"]
    if retry_parse:
        statuses.append("PARSE_ERROR")
    query = "SELECT job_id FROM collection_jobs WHERE status IN (" + ",".join("?" for _ in statuses) + ")"
    params = statuses[:]
    if job_id:
        query += " AND job_id=?"
        params.append(job_id)
    ids = store.conn.execute(query + " ORDER BY job_id", params).fetchall()
    results = []
    for (ident,) in ids:
        row = store.conn.execute("""SELECT j.content_hash,r.path,s.source_id,s.source_version,s.source_type,
            s.usage_basis,s.allow_archive,COALESCE(i.format,'json'),COALESCE(i.mapping_json,'{}')
            FROM collection_jobs j JOIN raw_archives r USING(job_id)
            JOIN sources s ON s.source_id=j.source_id AND s.source_version=j.source_version
            LEFT JOIN job_inputs i USING(job_id) WHERE j.job_id=?""", [ident]).fetchone()
        digest, relative, sid, version, kind, basis, allow, fmt, mapping = row
        path = (workspace / relative).resolve()
        if not path.is_relative_to(workspace.resolve()) or not path.is_file():
            store.conn.execute("UPDATE collection_jobs SET status='FAILED',error=?,updated_at=? WHERE job_id=?",
                               ["Archive missing or outside workspace", now(), ident])
            results.append({"job_id": ident, "status": "FAILED", "error": "Archive missing or outside workspace"})
            continue
        source = Source(source_id=sid, source_version=version, source_type=kind, usage_basis=basis, allow_archive=allow)
        results.append(_process(store, source, workspace, path.read_bytes(), digest, path, ident, fmt, json.loads(mapping)))
    return results
