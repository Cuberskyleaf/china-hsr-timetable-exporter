# -*- coding: utf-8 -*-
"""Arrow staging preserves field conflict checks while removing per-row SQL overhead."""
import pyarrow as pa
from .storage import TABLE_KEYS, ConflictError


def insert_bundle(store, bundle, job_id):
    c = store.conn
    registered = []
    try:
        for table in TABLE_KEYS:
            records = getattr(bundle, table)
            if not records:
                continue
            data = pa.Table.from_pylist([r.model_dump() for r in records])
            name = "incoming_" + table
            c.register(name, data)
            registered.append(name)
        if "incoming_train_services" in registered:
            if "incoming_train_stops" not in registered:
                raise ConflictError("Services require stops")
            different = c.execute("""WITH old AS (
                SELECT t.service_id,t.stop_sequence FROM train_stops t
                JOIN incoming_train_services s USING(service_id)), new AS (
                SELECT t.service_id,t.stop_sequence FROM incoming_train_stops t
                JOIN train_services s USING(service_id))
                SELECT * FROM ((SELECT * FROM old EXCEPT SELECT * FROM new)
                UNION ALL (SELECT * FROM new EXCEPT SELECT * FROM old)) LIMIT 1""").fetchone()
            if different:
                raise ConflictError("Stop set changed for existing service; use a new source version/service_id")
        inserted = 0
        for table, keys in TABLE_KEYS.items():
            name = "incoming_" + table
            if name not in registered:
                continue
            columns = list(type(getattr(bundle, table)[0]).model_fields)
            types = {r[1]: r[2] for r in c.execute(f"PRAGMA table_info('{table}')").fetchall()}
            # Cast once into actual DB types, including decimal and timezone, before equality tests.
            select = ",".join(f'CAST("{col}" AS {types[col]}) AS "{col}"' for col in columns)
            stage = "typed_" + table
            c.execute(f"CREATE OR REPLACE TEMP TABLE {stage} AS SELECT {select} FROM {name}")
            join = " AND ".join(f"a.{key}=b.{key}" for key in keys)
            diff = " OR ".join(f'a."{col}" IS DISTINCT FROM b."{col}"' for col in columns)
            if c.execute(f"SELECT 1 FROM {stage} a JOIN {table} b ON {join} WHERE {diff} LIMIT 1").fetchone():
                raise ConflictError(f"Conflicting {table} key; new source version required")
            count = c.execute(f"SELECT count(*) FROM {stage} a WHERE NOT EXISTS(SELECT 1 FROM {table} b WHERE {join})").fetchone()[0]
            c.execute(f"INSERT INTO {table} ({','.join(columns)},job_id) SELECT " + ",".join(f'a."{col}"' for col in columns) + f",? FROM {stage} a WHERE NOT EXISTS(SELECT 1 FROM {table} b WHERE {join})", [job_id])
            inserted += count
            c.execute(f"DROP TABLE {stage}")
        return inserted
    finally:
        for name in registered:
            c.unregister(name)
