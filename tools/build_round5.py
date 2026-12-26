# -*- coding: utf-8 -*-
"""Reproduce Round 5 on a database copy; no railway network access."""
import json
import hashlib
import shutil
from pathlib import Path
from collections import Counter
import duckdb
from crtds.storage import Store
from crtds.evidence import import_batch,export_review_queue
from crtds.reliability import export_layers,service_instances,incremental_instances
from crtds.research import classify_anomaly,digest
from crtds.ingest import now

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/round5';OUT.mkdir(parents=True,exist_ok=True)
WS=ROOT/'crtds_workspace/round5';WS.mkdir(parents=True,exist_ok=True)
PARENT='round4-candidates-2023-hierarchy-v1'
VERSION='round5-evidence-audit-v1'


def write(name,data):
    (OUT/name).write_text(json.dumps(data,ensure_ascii=False,indent=2,default=str),encoding='utf-8')


def main():
    source=ROOT/'crtds_workspace/round4/crtds.duckdb'
    original_hash=hashlib.sha256(source.read_bytes()).hexdigest()
    if not (WS/'crtds.duckdb').exists():shutil.copy2(source,WS/'crtds.duckdb')
    with Store(WS) as store:
        records=[json.loads(r[0]) for r in store.conn.execute('SELECT payload FROM station_candidates WHERE mapping_version=? ORDER BY station_id',[PARENT]).fetchall()]
        # Preserve the three legacy reviews, but do not inherit their status across the stronger gate.
        packet=dict(batch_id='round5-legacy-evidence-audit',parent_version=PARENT,result_version=VERSION,evidence=[],decisions=[])
        for r in records:
            if r['status']=='VERIFIED':
                packet['decisions'].append(dict(station_id=r['station_id'],city_adcode=r['city_adcode'],status='PROVISIONAL',
                    administrative_version='round5-target-2026-10-12-pending',service_date='2026-10-12',verifier='CRTDS evidence-chain audit',
                    verified_at='2026-10-24T00:00:00+08:00',verification_notes='Legacy government references retained in parent; structured identity/admin/historical artifact chain not yet complete. Not evidence of incorrect membership.'))
        write('mapping_audit_batch.json',packet);batch=import_batch(store,WS,packet);write('batch_result.json',batch)
        write('review_queue_summary.json',export_review_queue(store,VERSION,OUT))
        layers,comparison=export_layers(store,VERSION,'2026-10-12','chinese_railway_gtfs','gtfs-20261012-065400',OUT)
        write('layers.json',layers);write('network_comparison.json',comparison)
        scope=('2026-10-12','chinese_railway_gtfs','gtfs-20261012-065400','EXPLORATORY')
        before=service_instances(store,PARENT,*scope)
        updated,incremental=incremental_instances(store,PARENT,VERSION,*scope,before)
        full=service_instances(store,VERSION,*scope)
        assert digest(updated)==digest(full)
        write('incremental_verification.json',dict(**incremental,result_sha256=digest(full),full_rebuild_equal=True,instances=len(full)))
        province=store.conn.execute("""SELECT coalesce(payload->>'province','UNKNOWN'),status,count(*) FROM station_candidates
          WHERE mapping_version=? GROUP BY ALL ORDER BY ALL""",[VERSION]).fetchall()
        train_types=store.conn.execute("""SELECT s.train_type,c.status,count(DISTINCT t.station_id),count(DISTINCT t.service_id),count(*)
          FROM train_stops t JOIN train_services s USING(service_id) JOIN station_candidates c ON t.station_id=c.station_id
          WHERE c.mapping_version=? GROUP BY ALL ORDER BY ALL""",[VERSION]).fetchall()
        write('coverage_bias.json',dict(province_columns=['province','status','stations'],province_rows=province,
              train_type_columns=['train_type','status','stations','services_touching_status','stop_records'],train_type_rows=train_types,
              denominator='Current accepted sample only; services across statuses overlap, do not sum',
              interpretation='STRICT empty under new gate. Legacy strict network was confined to three eastern hubs; cannot infer national connectivity.'))
        for fmt in ('csv','parquet'):
            store.conn.execute('COPY (SELECT c.*,s.station_name,s.station_code FROM station_candidates c JOIN stations s USING(station_id) WHERE c.mapping_version=? ORDER BY station_id) TO ? ('+('FORMAT CSV, HEADER' if fmt=='csv' else 'FORMAT PARQUET')+')',[VERSION,str(OUT/('station_dictionary.'+fmt))])
        statuses=dict(store.conn.execute('SELECT status,count(*) FROM station_candidates WHERE mapping_version=? GROUP BY status',[VERSION]).fetchall())
        # Re-evaluate actual archived payloads, not merely copy last round's counts.
        quarantine=store.conn.execute('SELECT job_id,row_number,payload FROM quarantined_rows ORDER BY job_id,row_number').fetchall()
        anomalies=[dict(job_id=r[0],row_number=r[1],raw_payload_sha256=hashlib.sha256(r[2].encode()).hexdigest(),
                        **classify_anomaly(json.loads(r[2]))) for r in quarantine]
        write('anomaly_rechecks.json',anomalies)
        packets=json.loads((ROOT/'reports/round4/independent_review_packets.json').read_text(encoding='utf-8'))
        for p in packets:
            p['legacy_status']=p['status'];p['status']='INSUFFICIENT_EVIDENCE'
            p['round5_note']='Target-date independent authoritative reference not acquired; no service verification claimed.'
        write('independent_reviews.json',packets)
        write('quality.json',dict(generated_at=now(),mapping_version=VERSION,station_statuses=statuses,total_stations=sum(statuses.values()),
             legacy_verified=3,new_verified=0,strict_status_change='Evidence eligibility downgrade, not an administrative reassignment',
             accepted_services=store.conn.execute('SELECT count(*) FROM train_services').fetchone()[0],quarantined_services=len(anomalies),
             independent_target=100,independent_sample=len(packets),independent_verified=0,field_accuracy=None,
             national_coverage=None,unverifiable_fraction=1.0,layers=layers,source_date='2026-10-12 planned service snapshot',
             limitations=['No actual-operation or ticket-saleability evidence','2023 hierarchy / 2017 boundaries remain candidates',
                          'No new verified station promotions','Automatic persistent incremental cache and full geospatial evidence adjudication remain pending']))
    assert hashlib.sha256(source.read_bytes()).hexdigest()==original_hash
    write('migration_receipt.json',dict(source_sha256=original_hash,source_preserved=True,target_schema=5))
    files={str(p.relative_to(OUT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(OUT.rglob('*')) if p.is_file() and p.name!='manifest.json'}
    code={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((ROOT/'src/crtds').glob('*.py'))}
    write('manifest.json',dict(generated_at=now(),rule_version='round5-evidence-gate-v1',input_sha256=original_hash,files=files,code_sha256=digest(code),code_files=code))


if __name__=='__main__':main()
