# -*- coding: utf-8 -*-
"""Offline empirical station matching and tier-separated research delivery."""
import csv,json,hashlib,shutil,sys
from pathlib import Path
from collections import Counter,defaultdict
import duckdb
import geopandas as gpd
from shapely.geometry import Point
from crtds.storage import Store
from crtds.ingest import now
from crtds.od import dictionaries
from crtds.registry import registry_rows
from crtds.exporters import write_table
from crtds.research import admin_index,match_station,save_candidates,classify_anomaly,city_tier,service_snapshot,import_independent_reviews,digest

ROOT=Path(__file__).resolve().parents[1];OUT=ROOT/'reports/round4';REF=ROOT/'.research/round4'
WORK=ROOT/'crtds_workspace/round4';VERSION='round4-candidates-2023-hierarchy-v1'

def dump(path,value):
    path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str),encoding='utf-8')

def table(name,rows,columns=None):
    flat=[{k:json.dumps(v,ensure_ascii=False,default=str) if isinstance(v,(dict,list)) else v for k,v in r.items()} for r in rows]
    keys=list(dict.fromkeys(k for r in flat for k in r))
    flat=[{k:r.get(k) for k in keys} for r in flat]
    for fmt in ('csv','parquet'): write_table(OUT/(name+'.'+fmt),flat,columns or ['station_id','status'])

def main():
    OUT.mkdir(parents=True,exist_ok=True);WORK.mkdir(parents=True,exist_ok=True)
    source=ROOT/'crtds_workspace/round3_real/crtds.duckdb'
    if not (WORK/'crtds.duckdb').exists(): shutil.copy2(source,WORK/'crtds.duckdb')
    # Immutable third-round source is kept at schema3; migrate the research working copy.
    old=duckdb.connect(str(source),read_only=True)
    baseline={t[0]:old.execute('SELECT count(*),bit_xor(hash(t)) FROM '+t[0]+' t').fetchone() for t in old.execute('SHOW TABLES').fetchall() if t[0]!='schema_meta'};old.close()
    raw=(REF/'station_data.ts').read_text(encoding='utf-8');text=json.loads(raw.split('export default ',1)[1].strip().rstrip(';'))
    refs=[]
    for part in text.split('@'):
        r=part.split('|')
        if len(r)>=8: refs.append(dict(code=r[2],name=r[1],city_group=r[7],railway_city_code=r[6],source='pomerun/china-railway-station',alias_verified=False))
    admins=admin_index(json.loads((REF/'admin_codes.json').read_text(encoding='utf-8')))
    excluded={r['stop_id'] for r in csv.DictReader((ROOT/'.research/2026-10-13-gtfs/coordinates_without_source.csv').open(encoding='utf-8-sig'))}
    coordinate_source={r['station_name']:(float(r['lon']),float(r['lat'])) for r in csv.DictReader((ROOT/'.research/2026-10-13-gtfs/release_coordinates.csv').open(encoding='utf-8-sig'))}
    with Store(WORK) as store:
        if not (OUT/'migration_copy_receipt.json').exists():
            assert all(store.conn.execute('SELECT count(*),bit_xor(hash(t)) FROM '+t+' t').fetchone()==value for t,value in baseline.items())
        dump(OUT/'migration_copy_receipt.json',dict(old_tables_unchanged=True,source_preserved=str(source),schema=4))
        prior=registry_rows(store,'2026-10-12');verified={r['station_id']:r for r in prior if r['effective_status']=='VERIFIED'}
        rows=[]
        for r in prior:
            station={k:r[k] for k in ('station_id','station_name','station_code','longitude','latitude','coordinate_source')}
            match=match_station(station,refs,admins,verified.get(r['station_id']))
            match.update(mapping_version=VERSION,service_date='2026-10-12',administrative_vintage='2023-06-30 candidate hierarchy; not verified for 2026',
                         valid_from=None,valid_to=None,observed_at='2026-10-23',source_version=r['source_version'])
            xy=coordinate_source.get(r['station_name']);exact=xy and abs(xy[0]-r['longitude'])<1e-6 and abs(xy[1]-r['latitude'])<1e-6
            match['coordinate_status']='PROVISIONAL_SOURCE_SUPPORTED' if exact and r['station_code'] not in excluded else 'UNVERIFIED_DO_NOT_SPATIALLY_MATCH'
            rows.append(match)
        # Spatial support retains native identifiers; no guessed transliteration/adcode join.
        boundaries=gpd.read_file(REF/'counties.geojson').to_crs(4326)
        if not boundaries.geometry.is_valid.all(): boundaries.geometry=boundaries.geometry.make_valid()
        for r in rows:
            r.update(spatial_county_id=None,spatial_county_label=None,boundary_vintage='2017',boundary_near_edge=None)
            if r['coordinate_status']!='PROVISIONAL_SOURCE_SUPPORTED': continue
            point=Point(r['longitude'],r['latitude'])
            hits=list(boundaries.sindex.query(point,predicate='intersects'))
            if len(hits)==1:
                b=boundaries.iloc[hits[0]];r['spatial_county_id']=b['shapeID'];r['spatial_county_label']=b['shapeName']
                # Degree guard is a conservative flag only, never represented as metric distance.
                r['boundary_near_edge']=b.geometry.boundary.distance(point)<0.005
                r['issues'].append('2017 boundary spatial candidate; untranslated identifier not joined to 2023 administrative codes')
            elif len(hits)>1: r['issues'].append('multiple spatial polygons; manual review');r['status']='CONFLICT'
        dump(OUT/'station_candidates_input.json',rows);save_candidates(store,WORK,OUT/'station_candidates_input.json',VERSION)
        table('station_dictionary',rows);table('station_city_mapping',[{k:r[k] for k in ('station_id','station_code','station_name','county_adcode','county_name','city_adcode','city_name','province','province_adcode','status','method','mapping_version','valid_from','valid_to','issues')} for r in rows])
        stations={r['station_id']:r for r in rows}
        impacts=dictionaries(store.conn.execute('SELECT station_id,count(DISTINCT service_id) service_count FROM train_stops GROUP BY station_id'))
        for r in impacts:
            s=stations[r['station_id']];r.update(station_name=s['station_name'],status=s['status'],province=s['province'])
        counterpart={r[0]:r[1] for r in store.conn.execute('SELECT station_id,count(DISTINCT other) FROM (SELECT origin_station_id station_id,destination_station_id other FROM station_od UNION ALL SELECT destination_station_id,origin_station_id FROM station_od) GROUP BY station_id').fetchall()}
        for r in impacts: r['distinct_connected_stations']=counterpart.get(r['station_id'],0);r['review_priority_score']=r['service_count']*r['distinct_connected_stations']
        impacts=sorted((r for r in impacts if r['status']!='VERIFIED'),key=lambda r:(-r['review_priority_score'],r['station_id']));table('review_priority',impacts)
        province=defaultdict(Counter)
        for r in rows: province[r['province'] or 'UNKNOWN'][r['status']]+=1
        table('province_coverage',[dict(province=p,total=sum(c.values()),verified=c['VERIFIED'],provisional=c['PROVISIONAL'],conflict=c['CONFLICT'],unmatched=c['UNMATCHED']) for p,c in sorted(province.items())])
        bytype=[]
        for kind, in store.conn.execute('SELECT DISTINCT train_type FROM train_services ORDER BY train_type').fetchall():
            ids={r[0] for r in store.conn.execute('SELECT DISTINCT t.station_id FROM train_stops t JOIN train_services s USING(service_id) WHERE s.train_type=?',[kind]).fetchall()}
            count=Counter(stations[i]['status'] for i in ids)
            bytype.append(dict(train_type=kind,total_stations=len(ids),**{k:count[k] for k in ('VERIFIED','PROVISIONAL','CONFLICT','UNMATCHED')},verified_ratio=count['VERIFIED']/len(ids),candidate_mapped_ratio=(count['VERIFIED']+count['PROVISIONAL'])/len(ids)))
        table('train_type_coverage',bytype)
        anomalies=[]
        for job,line,payload,reason in store.conn.execute('SELECT * FROM quarantined_rows ORDER BY row_number').fetchall():
            p=json.loads(payload);a=classify_anomaly(p);a.update(job_id=job,row_number=line,trip_id=p['trip'].get('trip_id'),display_code=p['trip'].get('trip_short_name'),original_parser_reason=reason,raw_payload=p)
            anomalies.append(a)
        table('anomaly_details',anomalies)
        counts=Counter(k for r in anomalies for k in r['categories']);categories=['TIME_ANOMALY','MISSING_STOPS','DUPLICATE_SEQUENCE','IDENTIFIER_CONFLICT','STATION_CODE_ERROR','DATE_ERROR','PARSE_FAILURE','SOURCE_MISSING_INFORMATION','UNCLASSIFIED']
        dump(OUT/'anomaly_report.json',dict(services=len(anomalies),multi_label_counts={k:counts[k] for k in categories},services_with_repeated_station_visits=sum(bool(r['repeated_station_codes']) for r in anomalies),repaired=0,parser_bug_established=False,date_error_note='zero detected is not independent validation; origin date errors cannot be proven from this feed alone'))
        coverage={}
        for tier in ('VERIFIED','EXPLORATORY'):
            city,cov=city_tier(store,VERSION,tier,'2026-10-12','chinese_railway_gtfs','gtfs-20261012-065400');table('city_od_'+tier,city,['service_date','origin_city','destination_city','frequency'])
            cov['services_with_any_omitted_od']=store.conn.execute('SELECT count(DISTINCT service_id) FROM research_links WHERE origin_city IS NULL OR destination_city IS NULL').fetchone()[0]
            cov['services_with_no_intercity_od']=store.conn.execute('SELECT count(*) FROM train_services WHERE service_id NOT IN (SELECT service_id FROM research_links WHERE origin_city<>destination_city)').fetchone()[0]
            cov['services_with_no_intercity_od_ratio']=cov['services_with_no_intercity_od']/10990
            cov['services_unmappable_all_pairs']=store.conn.execute('SELECT count(*) FROM train_services WHERE service_id NOT IN (SELECT service_id FROM research_links WHERE origin_city IS NOT NULL AND destination_city IS NOT NULL)').fetchone()[0]
            cov['services_unmappable_all_pairs_ratio']=cov['services_unmappable_all_pairs']/10990
            coverage[tier]=cov
            store.conn.execute("COPY (SELECT * FROM research_links WHERE origin_city IS NULL OR destination_city IS NULL) TO ? (FORMAT PARQUET,COMPRESSION ZSTD)",[str(OUT/('omitted_station_od_'+tier+'.parquet'))])
            cities=sorted({r[k] for r in city for k in ('origin_city','destination_city')})
            index={(r['origin_city'],r['destination_city']):r for r in city if r['evidence_status']=='POTENTIAL'}
            for label,field in [('frequency','frequency'),('min_duration','min_duration')]: table(label+'_matrix_'+tier,[dict(origin_city=a,**{b:index.get((a,b),{}).get(field) for b in cities}) for a in cities],['origin_city'])
        store.conn.execute('COPY (SELECT o.*,s.train_no,s.display_code,s.train_type,s.source_id,s.source_version FROM station_od o JOIN train_services s USING(service_id)) TO ? (FORMAT PARQUET,COMPRESSION ZSTD)',[str(OUT/'station_od.parquet')])
        # Deterministic stratification by type, cross-day, long-duration and candidate origin province.
        service_rows=dictionaries(store.conn.execute('SELECT s.*,max(t.arrival_day_offset) max_day,count(*) nstops FROM train_services s JOIN train_stops t USING(service_id) GROUP BY ALL ORDER BY s.service_id'))
        groups=defaultdict(list)
        for s in service_rows:
            origin=stations[s['origin_station']];groups[(s['train_type'],bool(s['max_day']),origin.get('province') or 'UNKNOWN')].append(s)
        selected=[];types=sorted({k[0] for k in groups});turns=Counter()
        while len(selected)<150 and any(groups.values()):
            for kind in types:
                keys=[k for k in sorted(groups) if k[0]==kind and groups[k]]
                if keys and len(selected)<150:
                    key=keys[turns[kind]%len(keys)];turns[kind]+=1;selected.append(groups[key].pop(0))
        reviews=[];stamp=now();existing=OUT/'independent_review_packets.json'
        if existing.exists(): stamp=json.loads(existing.read_text(encoding='utf-8'))[0]['reviewed_at']
        for s in selected:
            original=service_snapshot(store,s['service_id'])
            service_stations=[r[0] for r in store.conn.execute('SELECT station_id FROM train_stops WHERE service_id=?',[s['service_id']]).fetchall()]
            mapped=[stations[i]['city_adcode'] for i in service_stations if stations[i]['city_adcode']]
            reviews.append(dict(review_id=digest([s['service_id'],'round4-independent-packet-v2']),cohort='round4-stratified-v2',service_id=s['service_id'],status='UNVERIFIED',
                reviewed_at=stamp,reviewer='CRTDS evidence availability audit',reference_source=None,independent_source_family=None,
                reference_valid_from=None,reference_valid_to=None,reference_date_basis=None,
                reason='No independent authoritative reference covering origin date 2026-10-12 acquired; nearby GTFS releases share upstream and are not independent',
                train_type=s['train_type'],origin_province=stations[s['origin_station']]['province'],cross_day=bool(s['max_day']),
                long_duration=original['duration_minutes'] is not None and original['duration_minutes']>=480,
                same_city_multiple_stops=len(mapped)!=len(set(mapped)),
                checks=[dict(field=k,original=v,reference=None,outcome='UNVERIFIED',difference_reason='reference missing') for k,v in original.items()]))
        dump(existing,reviews);import_independent_reviews(store,WORK,existing);table('real_service_review_packets',reviews,['review_id','service_id','status'])
        g1=store.conn.execute("SELECT service_id FROM train_services WHERE display_code='G1'").fetchone()[0]
        screened=[]
        for label,url,note in [
            ('hao86','https://train.hao86.com/G1/','Page presents 07:00 to Shanghai 11:29 and a rolling operating-date table; no authenticated timetable version or independent authority established'),
            ('gaotiekaki','https://gaotiekaki.app/train/g1/','17 Oct snapshot shows 06:30 to Hongqiao 11:24; target 12 Oct not covered; cannot transfer reference date'),
            ('gaotiecomcn','https://www.gaotie.com.cn/checi/G1.html','Shows seven-stop 06:30 to 11:24 schedule but applicable origin-date interval and upstream independence unproven')]:
            screened.append(dict(review_id='round4-G1-source-screen-'+label,service_id=g1,status='NOT_COMPARABLE',reviewed_at=stamp,reviewer='agent:public page screening',reference_source=url,
                                 independent_source_family=None,reason=note,checks=[],cohort='reference-availability-screening'))
        dump(OUT/'reference_screening.json',screened);import_independent_reviews(store,WORK,OUT/'reference_screening.json')
        calendar=list(csv.DictReader((ROOT/'.research/2026-10-13-gtfs/latest_core/calendar_dates.txt').open()))
        snapshot=dict(snapshot_id='gtfs-20261012-065400',kind='PLANNED_SERVICE_NETWORK_SNAPSHOT',published_at='2026-10-12T06:55:51Z',
            acquired_at=store.conn.execute('SELECT min(acquired_at) FROM service_provenance').fetchone()[0],feed_start='2026-09-27',feed_end='2026-12-31',
            timetable_effective_start=None,timetable_effective_end=None,selected_planned_service_date='2026-10-12',actual_operation_status='UNKNOWN',
            fare_query_at=None,calendar_dates_rows=len(calendar),calendar_exception_types=dict(Counter(r['exception_type'] for r in calendar)),
            calendar_semantics='enumerated planned dates; absence is not independently confirmed cancellation',
            source_family='chinese_railway_gtfs',administrative_mapping_version=VERSION)
        old_snapshot=store.conn.execute('SELECT content_hash FROM snapshot_versions WHERE snapshot_id=?',[snapshot['snapshot_id']]).fetchone()
        if old_snapshot and old_snapshot[0]!=digest(snapshot): raise ValueError('Snapshot identity is immutable; choose a new version')
        store.conn.execute('INSERT INTO snapshot_versions VALUES (?,?,?) ON CONFLICT DO NOTHING',[snapshot['snapshot_id'],json.dumps(snapshot),digest(snapshot)]);dump(OUT/'snapshot_version.json',snapshot)
        summary=dict(stations=len(rows),statuses=dict(Counter(r['status'] for r in rows)),code_matches=sum(r['method']=='EXACT_CODE' for r in rows),
            spatial_candidates=sum(bool(r['spatial_county_id']) for r in rows),spatial_admin_crosswalk_used=False,
            spatial_near_boundary=sum(r['boundary_near_edge'] is True for r in rows),tiers=coverage,anomaly_counts=dict(counts),
            independent_review_packets=len(reviews),independently_verified_services=0,independent_statuses={'UNVERIFIED':len(reviews)},
            sampling=dict(train_types=dict(Counter(r['train_type'] for r in reviews)),provinces=dict(Counter(r['origin_province'] or 'UNKNOWN' for r in reviews)),cross_day=sum(r['cross_day'] for r in reviews),long_duration=sum(r['long_duration'] for r in reviews),same_city_multistop=sum(r['same_city_multiple_stops'] for r in reviews)),
            national_coverage=None,scope='3177 stations in one third-party planned snapshot; not a complete verified national railway database')
        dump(OUT/'mapping_quality.json',summary)
        print(json.dumps(summary,ensure_ascii=False),flush=True)
    dump(OUT/'source_manifest.json',dict(generated_at=now(),sources={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in REF.iterdir() if p.is_file()},licenses={'station':'BSD-3-Clause, Pomerun','administrative_hierarchy':'WTFPL; modood; 2023-06-30','boundary':'PDDL v1.0 per geoBoundaries metadata; 2017; not joined to adcodes'},mapping_version=VERSION))

if __name__=='__main__': main()
