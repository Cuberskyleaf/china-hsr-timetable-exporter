# -*- coding: utf-8 -*-
"""Additive, transactional migrations. Version 1 business tables are untouched."""
V2 = """
CREATE TABLE job_inputs(job_id VARCHAR PRIMARY KEY, format VARCHAR, mapping_json VARCHAR);
CREATE TABLE quarantined_rows(job_id VARCHAR, row_number INTEGER, payload VARCHAR, reason VARCHAR,
 PRIMARY KEY(job_id,row_number));
CREATE TABLE city_mappings(station_id VARCHAR REFERENCES stations(station_id), mapping_version VARCHAR,
 city_adcode VARCHAR, city_name VARCHAR, province VARCHAR, mapping_source VARCHAR,
 mapping_confidence DOUBLE, valid_from DATE, valid_to DATE, content_hash VARCHAR,
 PRIMARY KEY(station_id,mapping_version));
CREATE TABLE od_evidence(service_id VARCHAR REFERENCES train_services(service_id), origin_sequence VARCHAR,
 destination_sequence VARCHAR, status VARCHAR, reference VARCHAR, reviewed_by VARCHAR,
 reviewed_at TIMESTAMPTZ, content_hash VARCHAR,
 PRIMARY KEY(service_id,origin_sequence,destination_sequence));
CREATE TABLE reference_imports(content_hash VARCHAR PRIMARY KEY, kind VARCHAR, path VARCHAR, imported_at VARCHAR);
CREATE TABLE od_builds(service_id VARCHAR PRIMARY KEY, algorithm_version VARCHAR, built_at VARCHAR);
"""

V3 = """
CREATE TABLE station_registry (
 record_id VARCHAR PRIMARY KEY, station_id VARCHAR, station_code VARCHAR, station_name VARCHAR,
 source_id VARCHAR, source_version VARCHAR, valid_from DATE, valid_to DATE,
 city_name VARCHAR, city_adcode VARCHAR, province VARCHAR, longitude DOUBLE, latitude DOUBLE,
 coordinate_source VARCHAR, coordinate_status VARCHAR, mapping_status VARCHAR,
 mapping_source VARCHAR, mapping_version VARCHAR, lifecycle VARCHAR, supersedes VARCHAR,
 content_hash VARCHAR, imported_at VARCHAR);
CREATE TABLE registry_reviews (
 review_id VARCHAR PRIMARY KEY, record_id VARCHAR, status VARCHAR, evidence VARCHAR,
 reviewer VARCHAR, reviewed_at TIMESTAMPTZ, content_hash VARCHAR);
CREATE TABLE mapping_assessments (
 station_id VARCHAR, mapping_version VARCHAR, status VARCHAR, evidence VARCHAR,
 PRIMARY KEY(station_id,mapping_version));
CREATE TABLE service_provenance (
 service_id VARCHAR PRIMARY KEY, kind VARCHAR, snapshot_published_at VARCHAR,
 upstream_collected_at VARCHAR, acquired_at VARCHAR, original_trip_id VARCHAR,
 calendar_id VARCHAR, source_url VARCHAR, content_hash VARCHAR);
CREATE TABLE stop_permissions (
 service_id VARCHAR, stop_sequence VARCHAR, pickup_type VARCHAR, drop_off_type VARCHAR,
 PRIMARY KEY(service_id,stop_sequence));
CREATE TABLE field_reviews (
 review_id VARCHAR PRIMARY KEY, service_id VARCHAR, field VARCHAR, observed_value VARCHAR,
 reference_value VARCHAR, layer VARCHAR, outcome VARCHAR, reference_source VARCHAR,
 reviewer VARCHAR, reviewed_at VARCHAR, synthetic BOOLEAN, content_hash VARCHAR);
CREATE TABLE city_coordinates (
 city_adcode VARCHAR, mapping_version VARCHAR, longitude DOUBLE, latitude DOUBLE,
 source VARCHAR, status VARCHAR, valid_from DATE, valid_to DATE, content_hash VARCHAR,
 PRIMARY KEY(city_adcode,mapping_version));
"""


V4 = """
CREATE TABLE station_candidates(station_id VARCHAR, mapping_version VARCHAR, status VARCHAR,
 city_adcode VARCHAR, payload JSON, content_hash VARCHAR, PRIMARY KEY(station_id,mapping_version));
CREATE TABLE independent_reviews(review_id VARCHAR PRIMARY KEY,service_id VARCHAR,status VARCHAR,payload JSON,content_hash VARCHAR);
CREATE TABLE snapshot_versions(snapshot_id VARCHAR PRIMARY KEY,payload JSON,content_hash VARCHAR);
"""


def migrate(conn):
    versions = conn.execute("SELECT version FROM schema_meta").fetchall()
    if versions == [(1,)]:
        conn.execute("BEGIN")
        try:
            conn.execute(V2)
            conn.execute("UPDATE schema_meta SET version=2")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    elif versions not in ([(2,)], [(3,)], [(4,)], [(5,)], [(6,)]):
        raise ValueError("Unsupported schema version; explicit migration required")
    if conn.execute("SELECT version FROM schema_meta").fetchall() == [(2,)]:
        conn.execute("BEGIN")
        try:
            conn.execute(V3)
            conn.execute("UPDATE schema_meta SET version=3")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    if conn.execute("SELECT version FROM schema_meta").fetchall() == [(3,)]:
        conn.execute("BEGIN")
        try:
            conn.execute(V4)
            conn.execute("UPDATE schema_meta SET version=4")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    if conn.execute("SELECT version FROM schema_meta").fetchall() == [(4,)]:
        conn.execute("BEGIN")
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS mapping_batches(batch_id VARCHAR PRIMARY KEY, parent_version VARCHAR, result_version VARCHAR UNIQUE, payload JSON)")
            conn.execute("CREATE TABLE IF NOT EXISTS station_evidence(evidence_id VARCHAR PRIMARY KEY, payload JSON, content_hash VARCHAR)")
            conn.execute("UPDATE schema_meta SET version=5")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    if conn.execute("SELECT version FROM schema_meta").fetchall() == [(5,)]:
        conn.execute("BEGIN")
        try:
            conn.execute("CREATE TABLE dimension_evidence(record_id VARCHAR PRIMARY KEY, entity_id VARCHAR, dimension VARCHAR, status VARCHAR, payload JSON, content_hash VARCHAR)")
            conn.execute("CREATE TABLE research_admission_maps(station_id VARCHAR, mapping_version VARCHAR, status VARCHAR, city_adcode VARCHAR, payload JSON, content_hash VARCHAR, PRIMARY KEY(station_id,mapping_version))")
            conn.execute("UPDATE schema_meta SET version=6")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
