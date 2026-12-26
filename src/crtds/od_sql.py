# -*- coding: utf-8 -*-
"""Set-based implementation of the same directed-OD rules for national-size inputs."""
from contextlib import contextmanager
import pyarrow as pa
from .ingest import now


@contextmanager
def selection(store, services):
    store.conn.register("selected_services", pa.table({"service_id": pa.array([s["service_id"] for s in services], type=pa.string())}))
    try:
        yield
    finally:
        store.conn.unregister("selected_services")


def build_station_bulk(store, services):
    if not services:
        return 0
    c = store.conn
    with selection(store, services), store.transaction():
        c.execute("""CREATE OR REPLACE TEMP TABLE selected_stops AS SELECT t.* FROM train_stops t
                     JOIN selected_services s USING(service_id)""")
        invalid = c.execute("""WITH events AS (
            SELECT service_id,CAST(stop_sequence AS INTEGER)*2 AS pos,arrival_datetime AS t FROM selected_stops
            UNION ALL SELECT service_id,CAST(stop_sequence AS INTEGER)*2+1,departure_datetime FROM selected_stops),
            sequence AS (SELECT *,lag(t) OVER(PARTITION BY service_id ORDER BY pos) AS previous FROM events WHERE t IS NOT NULL)
            SELECT 1 FROM sequence WHERE t<previous LIMIT 1""").fetchone()
        if invalid:
            raise ValueError("Timetable goes backwards")
        c.execute("""CREATE OR REPLACE TEMP TABLE od_candidates AS
            SELECT a.service_id,a.stop_sequence AS origin_sequence,b.stop_sequence AS destination_sequence,
              a.station_id AS origin_station_id,b.station_id AS destination_station_id,s.service_date,
              a.departure_datetime,b.arrival_datetime,
              epoch(b.arrival_datetime-a.departure_datetime)/60.0 AS duration_minutes,
              'DIRECT_STOP_SEQUENCE' AS connection_type,
              CASE WHEN e.status IS NOT NULL THEN e.status
                   WHEN p.pickup_type='1' OR d.drop_off_type='1' THEN 'NOT_SALEABLE'
                   ELSE 'POTENTIAL' END AS evidence_status
            FROM selected_stops a JOIN selected_stops b ON a.service_id=b.service_id
                AND CAST(a.stop_sequence AS INTEGER)<CAST(b.stop_sequence AS INTEGER)
            JOIN train_services s ON s.service_id=a.service_id
            LEFT JOIN od_evidence e ON e.service_id=a.service_id AND e.origin_sequence=a.stop_sequence AND e.destination_sequence=b.stop_sequence
            LEFT JOIN stop_permissions p ON p.service_id=a.service_id AND p.stop_sequence=a.stop_sequence
            LEFT JOIN stop_permissions d ON d.service_id=b.service_id AND d.stop_sequence=b.stop_sequence""")
        if c.execute("SELECT 1 FROM od_candidates WHERE duration_minutes<=0 OR duration_minutes>10080 LIMIT 1").fetchone():
            raise ValueError("OD duration outside (0,10080] minutes; review required")
        c.execute("DELETE FROM station_od WHERE service_id IN (SELECT service_id FROM selected_services)")
        c.execute("INSERT INTO station_od SELECT * FROM od_candidates")
        c.execute("INSERT OR REPLACE INTO od_builds SELECT service_id,'od-1.1',? FROM selected_services", [now()])
        count = c.execute("SELECT count(*) FROM od_candidates").fetchone()[0]
        c.execute("DROP TABLE od_candidates")
        c.execute("DROP TABLE selected_stops")
        return count


def city_query(mapping_version, evidence="POTENTIAL", include_intracity=False):
    if not mapping_version or evidence not in ("POTENTIAL", "VERIFIED", "NOT_SALEABLE", "ALL"):
        raise ValueError("Explicit mapping version and valid evidence required")
    # Parameters are passed separately. Caller must have selected_services registered.
    return """WITH mapped AS (
        SELECT o.*,s.train_type,s.source_id,s.source_version,a.city_adcode AS origin_city,b.city_adcode AS destination_city
        FROM station_od o JOIN selected_services sel USING(service_id) JOIN train_services s USING(service_id)
        JOIN city_mappings a ON a.station_id=o.origin_station_id AND a.mapping_version=? AND o.service_date BETWEEN a.valid_from AND a.valid_to
        JOIN city_mappings b ON b.station_id=o.destination_station_id AND b.mapping_version=? AND o.service_date BETWEEN b.valid_from AND b.valid_to
        LEFT JOIN mapping_assessments ma ON ma.station_id=a.station_id AND ma.mapping_version=a.mapping_version
        LEFT JOIN mapping_assessments mb ON mb.station_id=b.station_id AND mb.mapping_version=b.mapping_version
        WHERE COALESCE(ma.status,'PROVISIONAL') IN ('VERIFIED','PROVISIONAL')
          AND COALESCE(mb.status,'PROVISIONAL') IN ('VERIFIED','PROVISIONAL')
          AND (?='ALL' OR o.evidence_status=?) AND (? OR a.city_adcode<>b.city_adcode)),
        instances AS (SELECT service_date,source_id,source_version,evidence_status,origin_city,destination_city,service_id,train_type,
            min(duration_minutes) AS duration,min(departure_datetime) AS first_departure,max(departure_datetime) AS last_departure
            FROM mapped GROUP BY ALL)
        SELECT service_date,source_id,source_version,evidence_status,? AS mapping_version,origin_city,destination_city,
            origin_city=destination_city AS intracity,count(*) AS frequency,
            min(duration) AS min_duration,avg(duration) AS mean_duration,count(duration) AS duration_service_count,
            min(first_departure) AS earliest_departure,max(last_departure) AS latest_departure,
            CASE WHEN evidence_status='VERIFIED' THEN true ELSE NULL END AS verified_connection,
            sum(CASE WHEN train_type='G' THEN 1 ELSE 0 END) AS frequency_G,
            sum(CASE WHEN train_type='D' THEN 1 ELSE 0 END) AS frequency_D,
            sum(CASE WHEN train_type='C' THEN 1 ELSE 0 END) AS frequency_C,
            sum(CASE WHEN train_type NOT IN ('G','D','C') THEN 1 ELSE 0 END) AS frequency_conventional
        FROM instances GROUP BY service_date,source_id,source_version,evidence_status,origin_city,destination_city
        ORDER BY service_date,source_id,source_version,evidence_status,origin_city,destination_city""", [mapping_version,mapping_version,evidence,evidence,include_intracity,mapping_version]


def materialize_city(store, services, mapping_version, evidence="POTENTIAL", include_intracity=False):
    query, params = city_query(mapping_version, evidence, include_intracity)
    with selection(store, services):
        store.conn.execute("CREATE OR REPLACE TEMP TABLE city_result AS " + query, params)
    return store.conn.execute("SELECT count(*) FROM city_result").fetchone()[0]
