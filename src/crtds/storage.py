# -*- coding: utf-8 -*-
"""Single-writer transactional DuckDB store; no access to legacy SQLite."""
from contextlib import contextmanager
from pathlib import Path
import duckdb
from .models import JobStatus
from .migrations import migrate

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta(version INTEGER PRIMARY KEY);
INSERT INTO schema_meta SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM schema_meta);
CREATE TABLE IF NOT EXISTS sources (
 source_id VARCHAR, source_version VARCHAR, source_type VARCHAR NOT NULL,
 usage_basis VARCHAR NOT NULL, allow_archive BOOLEAN NOT NULL,
 PRIMARY KEY(source_id,source_version));
CREATE TABLE IF NOT EXISTS collection_jobs (
 job_id VARCHAR PRIMARY KEY, source_id VARCHAR NOT NULL, source_version VARCHAR NOT NULL,
 content_hash VARCHAR NOT NULL, parser_version VARCHAR NOT NULL,
 status VARCHAR NOT NULL CHECK(status IN (__STATUSES__)), attempts INTEGER NOT NULL,
 error VARCHAR, updated_at VARCHAR NOT NULL);
CREATE TABLE IF NOT EXISTS raw_archives (
 job_id VARCHAR PRIMARY KEY REFERENCES collection_jobs(job_id), source_id VARCHAR, source_type VARCHAR,
 collection_job_id VARCHAR, collected_at VARCHAR, travel_dates VARCHAR,
 parser_version VARCHAR, source_version VARCHAR, content_hash VARCHAR, path VARCHAR, status VARCHAR);
CREATE TABLE IF NOT EXISTS quality_issues (
 issue_id VARCHAR PRIMARY KEY, job_id VARCHAR REFERENCES collection_jobs(job_id),
 message VARCHAR, created_at VARCHAR);
CREATE TABLE IF NOT EXISTS stations (
 station_id VARCHAR PRIMARY KEY, station_name VARCHAR NOT NULL, station_code VARCHAR,
 longitude DOUBLE, latitude DOUBLE, city_name VARCHAR, city_adcode VARCHAR, province VARCHAR,
 mapping_source VARCHAR, mapping_confidence DOUBLE, mapping_version VARCHAR,
 job_id VARCHAR NOT NULL REFERENCES collection_jobs(job_id));
CREATE TABLE IF NOT EXISTS train_services (
 service_id VARCHAR PRIMARY KEY, train_no VARCHAR NOT NULL, display_code VARCHAR NOT NULL,
 train_type VARCHAR NOT NULL, origin_station VARCHAR REFERENCES stations(station_id),
 destination_station VARCHAR REFERENCES stations(station_id), service_date DATE NOT NULL,
 collected_at TIMESTAMPTZ NOT NULL, source_id VARCHAR NOT NULL, source_version VARCHAR NOT NULL,
 validation_status VARCHAR NOT NULL, job_id VARCHAR NOT NULL REFERENCES collection_jobs(job_id),
 UNIQUE(source_id,source_version,train_no,service_date));
CREATE TABLE IF NOT EXISTS train_stops (
 service_id VARCHAR REFERENCES train_services(service_id), stop_sequence VARCHAR,
 station_id VARCHAR REFERENCES stations(station_id), arrival_datetime TIMESTAMPTZ,
 departure_datetime TIMESTAMPTZ, arrival_day_offset INTEGER, departure_day_offset INTEGER,
 source_id VARCHAR, job_id VARCHAR NOT NULL REFERENCES collection_jobs(job_id),
 PRIMARY KEY(service_id, stop_sequence));
CREATE TABLE IF NOT EXISTS ticket_prices (
 price_id VARCHAR PRIMARY KEY, service_id VARCHAR REFERENCES train_services(service_id),
 travel_date DATE, origin_station_id VARCHAR REFERENCES stations(station_id),
 destination_station_id VARCHAR REFERENCES stations(station_id), seat_class VARCHAR,
 fare_type VARCHAR, price DECIMAL(12,2), currency VARCHAR, collected_at TIMESTAMPTZ,
 source_id VARCHAR, validation_status VARCHAR, job_id VARCHAR NOT NULL REFERENCES collection_jobs(job_id));
CREATE TABLE IF NOT EXISTS station_od (
 service_id VARCHAR REFERENCES train_services(service_id), origin_sequence VARCHAR,
 destination_sequence VARCHAR, origin_station_id VARCHAR REFERENCES stations(station_id),
 destination_station_id VARCHAR REFERENCES stations(station_id), service_date DATE,
 departure_datetime TIMESTAMPTZ, arrival_datetime TIMESTAMPTZ, duration_minutes DOUBLE,
 connection_type VARCHAR, evidence_status VARCHAR,
 PRIMARY KEY(service_id,origin_sequence,destination_sequence));
""".replace("__STATUSES__", ",".join("'" + status.value + "'" for status in JobStatus))

TABLE_KEYS = {"stations": ("station_id",), "train_services": ("service_id",),
              "train_stops": ("service_id", "stop_sequence"), "ticket_prices": ("price_id",)}


class ConflictError(ValueError):
    pass


class Store:
    def __init__(self, workspace: Path):
        workspace.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(str(workspace / "crtds.duckdb"))
        self.conn.execute("SET TimeZone='Asia/Shanghai'")
        try:
            self.conn.execute(SCHEMA)
            migrate(self.conn)
        except BaseException:
            self.conn.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.conn.close()

    @contextmanager
    def transaction(self):
        self.conn.execute("BEGIN")
        try:
            yield
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    def register_source(self, source):
        data = source.model_dump()
        previous = self.conn.execute("SELECT * FROM sources WHERE source_id=? AND source_version=?",
                                     [source.source_id, source.source_version]).fetchone()
        if previous and previous != tuple(data.values()):
            raise ConflictError("Source declaration changed; use a new source_version")
        if not previous:
            self.conn.execute("INSERT INTO sources VALUES (?,?,?,?,?)", list(data.values()))

    def insert_bundle(self, bundle, job_id):
        from .bulk import insert_bundle
        return insert_bundle(self, bundle, job_id)

    def jobs(self):
        result = self.conn.execute("SELECT job_id,status,attempts,error FROM collection_jobs ORDER BY job_id")
        return [dict(zip([c[0] for c in result.description], row)) for row in result.fetchall()]
