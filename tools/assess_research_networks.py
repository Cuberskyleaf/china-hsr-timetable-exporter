# -*- coding: utf-8 -*-
"""Offline empirical-use assessment of archived real evidence and GTFS."""
import csv,io,json,hashlib,zipfile,shutil
from pathlib import Path
from collections import Counter,defaultdict
from datetime import datetime,timedelta
from crtds.storage import Store
from crtds.research import digest
from crtds.research_use import prepare_admission,export_purpose
from crtds.exporters import write_table
from crtds.evidence import check_artifact
from crtds.reliability import compare_networks
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/research_usability';OUT.mkdir(parents=True,exist_ok=True)
PILOT=ROOT/'reports/evidence_pilot'
WS=ROOT/'crtds_workspace/research_usability';WS.mkdir(exist_ok=True)
def save(name,value):
    (OUT/name).write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str),encoding='utf8')
def audit_gtfs(store):
    tables={};inventory=[]
    with zipfile.ZipFile(PILOT/'sources/gtfs_data.zip') as z:
        for name in ['agency.txt','routes.txt','trips.txt','stops.txt','stop_times.txt','calendar.txt','calendar_dates.txt','feed_info.txt','fare_attributes.txt','fare_rules.txt','fare_products.txt','fare_leg_rules.txt']:
            present=name in z.namelist()
            if present:tables[name]=list(csv.DictReader(io.TextIOWrapper(z.open(name),encoding='utf-8-sig')))
            inventory.append(dict(member=name,present=present,rows=len(tables[name]) if present else None,fields=list(tables[name][0]) if present and tables[name] else None))
    dates=tables['calendar_dates.txt'];active={r['service_id'] for r in dates if r['date']=='20261012' and r['exception_type']=='1'}
    removed={r['service_id'] for r in dates if r['date']=='20261012' and r['exception_type']=='2'};active-=removed
    trips={r['trip_id']:r for r in tables['trips.txt']};times=defaultdict(list)
    for r in tables['stop_times.txt']:times[r['trip_id']].append(r)
    raw_stats=Counter();inversions=[]
    for trip,stops in times.items():
        prev=None
        for r in sorted(stops,key=lambda r:int(r['stop_sequence'])):
            for field in ['arrival_time','departure_time']:
                value=r[field]
                if not value:raw_stats['missing_times']+=1;continue
                h,m,s=map(int,value.split(':'));seconds=h*3600+m*60+s
                if h>=24:raw_stats['over_24h_fields']+=1
                if m==0 and s==0 and h%24==0:raw_stats['midnight_fields_ambiguous_origin']+=1
                if prev is not None and seconds<prev:inversions.append(dict(trip_id=trip,sequence=r['stop_sequence'],field=field,value=value,previous_seconds=prev))
                prev=seconds
    services=store.conn.execute('SELECT service_id,train_no,service_date,display_code FROM train_services ORDER BY service_id').fetchall()
    calendar_checks=[];time_mismatches=[];crossday=0
    all_stops=defaultdict(dict)
    for sid,seq,a,d in store.conn.execute('SELECT service_id,stop_sequence,arrival_datetime,departure_datetime FROM train_stops').fetchall():all_stops[sid][int(seq)]=(a,d)
    for sid,trip,day,display in services:
        calendar_checks.append(dict(service_id=sid,display_code=display,trip_id=trip,planned_origin_date=str(day),
          calendar_id=trips[trip]['service_id'],listed_in_target_calendar=trips[trip]['service_id'] in active,
          actual_operation=None,calendar_semantics='PUBLISHER_RUNDAYS_TO_ADDITIONS_ONLY'))
        normalized=all_stops[sid]
        cross=False
        for r in times[trip]:
            for index,field in enumerate(('arrival_time','departure_time')):
                h,m,s=map(int,r[field].split(':'));cross=cross or h>=24
                expected=datetime.combine(day,datetime.min.time())+timedelta(hours=h,minutes=m,seconds=s)
                actual=normalized[int(r['stop_sequence'])][index]
                if actual is None or actual.replace(tzinfo=None)!=expected:time_mismatches.append([sid,r['stop_sequence'],field])
        crossday+=cross
    assert all(r['listed_in_target_calendar'] for r in calendar_checks)
    assert not time_mismatches
    release=json.loads((PILOT/'sources/gtfs_release.json').read_text(encoding='utf8'))
    save('gtfs_member_audit.json',inventory);save('calendar_checks.json',calendar_checks);save('source_time_inversions.json',inversions)
    write_table(OUT/'service_calendar_checks.csv',calendar_checks,[])
    report=dict(published_at=release['published_at'],source_tag=release['tag_name'],
      source_acquisition_time_per_trip=None,local_download_time=json.loads((PILOT/'sources/gtfs_data.zip.receipt.json').read_text())['acquired_at'],
      feed_info=tables.get('feed_info.txt'),agency=tables['agency.txt'],
      total_trips=len(trips),target_day_trips=sum(t['service_id'] in active for t in trips.values()),accepted=len(services),
      accepted_target_calendar=sum(r['listed_in_target_calendar'] for r in calendar_checks),accepted_crossday=crossday,
      calendar_exception_types=dict(Counter(r['exception_type'] for r in dates)),calendar_dates_rows=len(dates),
      cancelled_service_groups_target_day=len(removed),cancellations_independently_known=False,
      raw_time_checks={k:raw_stats[k] for k in ('missing_times','over_24h_fields','midnight_fields_ambiguous_origin')},source_nonmonotonic_trips=len({r['trip_id'] for r in inversions}),
      normalized_timestamp_mismatches=len(time_mismatches),source_missing_time_recoverable=False,
      generator_missing_time_policy='Invalid/missing hour/minute default to zero; exact affected input rows unknown without upstream railgo.sqlite',
      interpolation='Coordinates interpolated when absent; no temporal interpolation found in inspected GTFS generator; upstream completeness unverified',
      actual_operated_services=None,service_date_definition='Planned origin date from calendar_dates, not each stop local calendar day',
      network_name='发布快照中的计划服务网络',future_reference_note='Downloaded Qunar pages show 2026-10-25 prospective travel/display date despite older requested URL; local query occurred 2026-10-24, neither proves Oct12')
    save('gtfs_date_audit.json',report)
    return report
def main():
    original=ROOT/'crtds_workspace/evidence_pilot/crtds.duckdb';original_hash=hashlib.sha256(original.read_bytes()).hexdigest()
    if not (WS/'crtds.duckdb').exists():shutil.copy2(original,WS/'crtds.duckdb')
    config=json.loads((ROOT/'configs/research_uses.json').read_text(encoding='utf8'))
    pilot=json.loads((PILOT/'station_reviews.json').read_text(encoding='utf8'))
    evidence=json.loads((PILOT/'station_evidence.json').read_text(encoding='utf8'))
    for e in evidence:check_artifact(e,PILOT)
    documents={}
    for dimension,filename in [('GEOLOCATION','gtfs_coordinates.csv'),('TIMETABLE_VALIDITY','gtfs_data.zip')]:
        receipt=json.loads((PILOT/'sources'/ (filename+'.receipt.json')).read_text(encoding='utf8'))
        assert hashlib.sha256((PILOT/'sources'/filename).read_bytes()).hexdigest()==receipt['sha256']
        documents[dimension]=[dict(artifact_path=str(PILOT/'sources'/filename),artifact_sha256=receipt['sha256'],source_url=receipt['url'],acquired_at=receipt['acquired_at'],source_family='chinese-railway-gtfs/RailGo',valid_from=None,valid_to=None)]
    with Store(WS) as store:
        original_candidates=store.conn.execute('SELECT count(*) FROM station_candidates').fetchone()[0]
        fields=prepare_admission(store,config,pilot,evidence,documents)
        print('Field evidence and admission prepared',flush=True)
        for fmt in ('csv','parquet'):write_table(OUT/('dimension_evidence.'+fmt),fields,[])
        save('dimension_summary.json',{d:dict(Counter(r['status'] for r in fields if r['dimension']==d)) for d in {r['dimension'] for r in fields}})
        audit=audit_gtfs(store)
        print('GTFS audit complete',flush=True)
        summaries={};networks={}
        for purpose in config['uses']:
            rows,summary=export_purpose(store,config,purpose,OUT/purpose);networks[purpose]=rows;summaries[purpose]=summary
            print(purpose+' exported',flush=True)
        compare=compare_networks(networks['OFFICIAL_SERVICE_CITY_NETWORK'],networks['EXPLORATORY_SCHEDULE_NETWORK'])
        # Rename legacy comparison labels; no strictness claim for service cities.
        compare['OFFICIAL_SERVICE_CITY_NETWORK']=compare.pop('STRICT');compare['EXPLORATORY_SCHEDULE_NETWORK']=compare.pop('RESEARCH_CANDIDATE')
        for r in compare['differences']:r['official_service_frequency']=r.pop('strict_frequency');r['exploratory_frequency']=r.pop('candidate_frequency')
        save('network_comparison.json',compare)
        rankings=[]
        for purpose,s in summaries.items():
            for rank,(city,degree) in enumerate(sorted(s['weighted_total_degree'].items(),key=lambda p:(-p[1],p[0])),1):
                rankings.append(dict(purpose=purpose,city_id=city,rank=rank,weighted_total_degree=degree))
        write_table(OUT/'weighted_degree_rankings.csv',rankings,[])
        bias=store.conn.execute('''SELECT coalesce(c.payload->>'province','UNKNOWN'),c.status,count(DISTINCT c.station_id),count(DISTINCT t.service_id),count(*)
          FROM station_candidates c LEFT JOIN train_stops t USING(station_id) WHERE c.mapping_version=? GROUP BY ALL ORDER BY ALL''',[config['candidate_version']]).fetchall()
        save('province_missingness.json',dict(columns=['candidate_province','mapping_status','stations','services_touching_status','stops'],rows=bias,
          interpretation='Province is a candidate label. Unknown province retained; not national completeness. Services overlap between categories.'))
        assert store.conn.execute('SELECT count(*) FROM station_candidates').fetchone()[0]==original_candidates
        save('summary.json',dict(networks=summaries,gtfs=audit,strict_rules_unchanged=True,formal_version='0.4.0',schema=6))
    assert hashlib.sha256(original.read_bytes()).hexdigest()==original_hash
    save('migration_receipt.json',dict(original_hash=original_hash,original_unchanged=True,target_schema=6))
    save('rules.json',config)
    save('manifest.json',dict(generated_at=datetime.now().astimezone().isoformat(),files={str(p.relative_to(OUT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(OUT.rglob('*')) if p.is_file() and p!=OUT/'manifest.json'},
      input_database_sha256=original_hash,rules_sha256=digest(config),source_zip_sha256=hashlib.sha256((PILOT/'sources/gtfs_data.zip').read_bytes()).hexdigest()))
    print(json.dumps({k:{key:v[key] for key in ['admitted_stations','participating_services','observed_nodes','directed_pairs','sum_pair_service_frequency']} for k,v in summaries.items()},indent=2))
if __name__=='__main__':main()
