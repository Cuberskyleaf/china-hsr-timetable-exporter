# -*- coding: utf-8 -*-
"""Evidence-gated station candidates and date-comparable independent review ledger."""
import json
import hashlib
from datetime import date,datetime
from collections import defaultdict,Counter
from pathlib import Path
from .ingest import archive,now
from .od import dictionaries


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()


def admin_index(tree):
    """Exact administrative labels, never station-name substring matching."""
    index=defaultdict(list)
    for province in tree:
        for city in province.get('children',[]):
            municipal=province['code'] in ('11','12','31','50')
            city_name=province['name'] if municipal else city['name']
            # Direct provincial county groups are not an actual prefectural city.
            if '直辖县' in city_name: continue
            adcode=province['code']+'0000' if municipal else city['code'].ljust(6,'0')
            base=dict(city_adcode=adcode,city_name=city_name,province=province['name'],province_adcode=province['code']+'0000')
            names={city_name,city_name[:-1]} if city_name.endswith('市') else {city_name}
            for name in names: index[name].append(dict(base,county_name=None,county_adcode=None))
            for county in city.get('children',[]):
                item=dict(base,county_name=county['name'],county_adcode=county['code'])
                names={county['name']}
                if county['name'].endswith(('市','县')): names.add(county['name'][:-1])
                for name in names: index[name].append(item)
    return index


def match_station(station,references,admins,verified=None,aliases=()):
    """Only pre-reviewed aliases allowed as fallback. All automatic matches provisional."""
    refs=[r for r in references if station.get('station_code') and r.get('code')==station['station_code']]
    method='EXACT_CODE'
    if not refs:
        names={station['station_name'],*aliases}
        refs=[r for r in references if r.get('alias_verified') and names.intersection({r['name'],*r.get('aliases',[])})]
        method='REVIEWED_ALIAS'
    result=dict(station,status='UNMATCHED',city_adcode=None,city_name=None,province=None,province_adcode=None,
        county_name=None,county_adcode=None,method=method if refs else None,reference_names=sorted({r['name'] for r in refs}),
        historical_aliases=[],candidate_evidence=refs,issues=[])
    candidates=[]
    for ref in refs: candidates.extend(admins.get(ref.get('city_group',''),[]))
    cities={r['city_adcode'] for r in candidates}
    if len(cities)>1:
        result['status']='CONFLICT';result['issues'].append('ambiguous administrative label or competing code references')
    elif len(cities)==1:
        result.update(candidates[0],status='PROVISIONAL')
        counties={r['county_adcode'] for r in candidates}
        if len(counties)>1: result.update(county_name=None,county_adcode=None)
        result['issues'].append('automatic mapping; 2023 hierarchy and current railway grouping require date-specific review')
    elif refs: result['issues'].append('railway city group has no unique prefectural administrative crosswalk')
    if refs and station['station_name'] not in result['reference_names']:
        result['issues'].append('code matched but name differs; possible rename, code reuse or source conflict')
        result['status']='CONFLICT'
    if verified:
        if cities and cities!={verified['city_adcode']}:
            result['status']='CONFLICT';result['issues'].append('independent review disagrees with candidate')
        else:
            result.update({k:verified.get(k) for k in ('city_adcode','city_name','province')},status='VERIFIED',method='INDEPENDENT_DOCUMENT_REVIEW')
            result['verification_evidence']=verified['mapping_source']
    return result


def save_candidates(store,workspace,path,version):
    raw=path.read_bytes();content_hash,saved=archive(raw,workspace)
    rows=json.loads(raw)
    ids=set()
    for r in rows:
        if r['station_id'] in ids: raise ValueError('Duplicate station candidate')
        ids.add(r['station_id'])
        if r['status'] not in ('VERIFIED','PROVISIONAL','UNMATCHED','CONFLICT'): raise ValueError('Invalid mapping status')
        if r['status']=='VERIFIED' and not r.get('verification_evidence'): raise ValueError('Verified mapping needs independent evidence')
        if r['status'] in ('VERIFIED','PROVISIONAL') and not r.get('city_adcode'): raise ValueError('Mapped candidate needs city code')
        if not r.get('service_date') and not (r.get('valid_from') and r.get('valid_to')): raise ValueError('Candidate needs explicit date scope')
        if r.get('service_date'): date.fromisoformat(r['service_date'])
        if r.get('valid_from') and date.fromisoformat(r['valid_from'])>date.fromisoformat(r['valid_to']): raise ValueError('Reversed candidate validity')
        if r.get('mapping_version',version)!=version: raise ValueError('Candidate mapping version mismatch')
        if not store.conn.execute('SELECT 1 FROM stations WHERE station_id=?',[r['station_id']]).fetchone(): raise ValueError('Unknown candidate station')
    with store.transaction():
        for r in rows:
            payload=json.dumps(r,sort_keys=True,ensure_ascii=False)
            previous=store.conn.execute('SELECT payload FROM station_candidates WHERE station_id=? AND mapping_version=?',[r['station_id'],version]).fetchone()
            if previous and json.loads(previous[0])!=r: raise ValueError('Immutable candidate version; publish a new version')
            if not previous: store.conn.execute('INSERT INTO station_candidates VALUES (?,?,?,?,?,?)',[r['station_id'],version,r['status'],r.get('city_adcode'),payload,content_hash])
        store.conn.execute('INSERT INTO reference_imports VALUES (?,?,?,?) ON CONFLICT DO NOTHING',[content_hash,'station_candidates',str(saved.relative_to(workspace)),now()])
    return len(rows)


def classify_anomaly(payload):
    """Recompute raw anomalies without relying on exception message text."""
    rows=[r[1] for r in payload.get('stop_times',[])]
    categories=set();details=[]
    if len(rows)<2: categories.add('MISSING_STOPS')
    seq=[];previous=None
    for r in rows:
        try: seq.append(int(r['stop_sequence']))
        except (ValueError,KeyError): categories.add('PARSE_FAILURE')
        if not r.get('stop_id'): categories.add('STATION_CODE_ERROR')
        for key in ('arrival_time','departure_time'):
            value=r.get(key)
            if not value: categories.add('SOURCE_MISSING_INFORMATION');continue
            try:
                h,m,s=map(int,value.split(':'))
                if h<0 or not 0<=m<60 or not 0<=s<60: raise ValueError()
                seconds=h*3600+m*60+s
                if previous is not None and seconds<previous:
                    categories.add('TIME_ANOMALY');details.append(dict(sequence=r.get('stop_sequence'),field=key,raw=value,previous_seconds=previous))
                previous=seconds
            except ValueError: categories.add('PARSE_FAILURE')
    if len(set(seq))!=len(seq): categories.add('DUPLICATE_SEQUENCE')
    if not payload.get('trip',{}).get('trip_id'): categories.add('IDENTIFIER_CONFLICT')
    visits=Counter(r.get('stop_id') for r in rows)
    return dict(categories=sorted(categories or {'UNCLASSIFIED'}),details=details,repeated_station_codes=sorted(k for k,v in visits.items() if k and v>1),disposition='REMAIN_QUARANTINED',repair=None,
                date_error_assessment='not independently ascertainable from quarantined stop times alone')


def import_independent_reviews(store,workspace,path):
    raw=path.read_bytes();hash_,saved=archive(raw,workspace);rows=json.loads(raw)
    with store.transaction():
        for r in rows:
            service=store.conn.execute('SELECT service_date,source_id FROM train_services WHERE service_id=?',[r['service_id']]).fetchone()
            if service is None: raise ValueError('Unknown service')
            if datetime.fromisoformat(r['reviewed_at']).utcoffset() is None: raise ValueError('Review timezone required')
            status=r['status']
            if status not in ('MATCH','MISMATCH','UNVERIFIED','NOT_COMPARABLE'): raise ValueError('Invalid review status')
            if status in ('MATCH','MISMATCH'):
                if not r.get('independent_source_family') or r['independent_source_family']==service[1]: raise ValueError('Independent source family required')
                if not r.get('reference_source') or not r.get('evidence_sha256') or not r.get('reviewer'): raise ValueError('Evidence and reviewer required')
                evidence=(workspace/r['evidence_path']).resolve()
                if not evidence.is_relative_to(workspace.resolve()) or hashlib.sha256(evidence.read_bytes()).hexdigest()!=r['evidence_sha256']: raise ValueError('Evidence artifact hash invalid')
                if r.get('reference_date_basis')!='SERVICE_ORIGIN_DATE' or not (date.fromisoformat(r['reference_valid_from'])<=service[0]<=date.fromisoformat(r['reference_valid_to'])): raise ValueError('Non-comparable date semantics')
                checks=r['checks']
                original=service_snapshot(store,r['service_id'])
                if any(c['field'] not in original or c['original']!=original[c['field']] for c in checks): raise ValueError('Original values differ from stored service')
                if not checks or any(c.get('original') is None or c.get('reference') is None for c in checks): raise ValueError('No comparable fields')
                equal=all(c['original']==c['reference'] for c in checks)
                if (status=='MATCH')!=equal: raise ValueError('Outcome disagrees with field values')
            elif not r.get('reason'): raise ValueError('Unverified records require reason')
            old=store.conn.execute('SELECT payload FROM independent_reviews WHERE review_id=?',[r['review_id']]).fetchone()
            if old and json.loads(old[0])!=r: raise ValueError('Immutable review')
            if not old: store.conn.execute('INSERT INTO independent_reviews VALUES (?,?,?,?,?)',[r['review_id'],r['service_id'],status,json.dumps(r,ensure_ascii=False),hash_])
        store.conn.execute('INSERT INTO reference_imports VALUES (?,?,?,?) ON CONFLICT DO NOTHING',[hash_,'independent_reviews',str(saved.relative_to(workspace)),now()])
    return dict(records=len(rows),statuses=dict(Counter(r['status'] for r in rows)))


def service_snapshot(store,sid):
    s=dictionaries(store.conn.execute('SELECT * FROM train_services WHERE service_id=?',[sid]))[0]
    stops=dictionaries(store.conn.execute('SELECT t.*,st.station_code FROM train_stops t JOIN stations st USING(station_id) WHERE service_id=? ORDER BY CAST(stop_sequence AS INTEGER)',[sid]))
    arrival=stops[-1]['arrival_datetime'];departure=stops[0]['departure_datetime']
    return dict(display_code=s['display_code'],service_date=str(s['service_date']),origin_code=stops[0]['station_code'],
        destination_code=stops[-1]['station_code'],stop_sequence=[r['station_code'] for r in stops],
        departure_times=[r['departure_datetime'].isoformat() if r['departure_datetime'] else None for r in stops],
        arrival_times=[r['arrival_datetime'].isoformat() if r['arrival_datetime'] else None for r in stops],
        duration_minutes=(arrival-departure).total_seconds()/60 if arrival and departure else None)


def city_tier(store,version,tier,day,source,source_version,mapping_relation='station_candidates'):
    day=str(date.fromisoformat(str(day)))
    if tier not in ('VERIFIED','EXPLORATORY'): raise ValueError('Unknown mapping tier')
    allowed=['VERIFIED'] if tier=='VERIFIED' else ['VERIFIED','PROVISIONAL']
    if mapping_relation not in ('station_candidates','research_admission_maps'): raise ValueError('Unknown mapping relation')
    store.conn.execute(f"""CREATE OR REPLACE TEMP TABLE research_maps AS SELECT station_id,city_adcode,status FROM {mapping_relation}
      WHERE mapping_version=? AND status IN (SELECT unnest(?)) AND
      ((payload->>'service_date')=? OR (? BETWEEN (payload->>'valid_from') AND (payload->>'valid_to')))""",[version,allowed,str(day),str(day)])
    store.conn.execute("""CREATE OR REPLACE TEMP TABLE research_links AS
      SELECT o.*,s.train_type,a.city_adcode origin_city,b.city_adcode destination_city,
        a.status origin_mapping_status,b.status destination_mapping_status
      FROM station_od o JOIN train_services s USING(service_id)
      LEFT JOIN research_maps a ON a.station_id=o.origin_station_id
      LEFT JOIN research_maps b ON b.station_id=o.destination_station_id
      WHERE s.service_date=? AND s.source_id=? AND s.source_version=?""",[day,source,source_version])
    # Missing endpoint mappings remain explicit; same-city links are a separate count.
    coverage=dictionaries(store.conn.execute("""SELECT count(*) total_station_od,
      count(*) FILTER(WHERE origin_city IS NOT NULL AND destination_city IS NOT NULL) mapped_station_od,
      count(*) FILTER(WHERE origin_city=destination_city) intracity_station_od,
      count(*) FILTER(WHERE origin_city IS NULL OR destination_city IS NULL) omitted_station_od FROM research_links"""))[0]
    coverage['record_coverage']=coverage['mapped_station_od']/coverage['total_station_od'] if coverage['total_station_od'] else None
    rows=dictionaries(store.conn.execute("""WITH instances AS (
       SELECT service_date,origin_city,destination_city,service_id,train_type,evidence_status,
         min(duration_minutes) duration,min(departure_datetime) first_departure,max(departure_datetime) last_departure,
         bool_or(origin_mapping_status='PROVISIONAL' OR destination_mapping_status='PROVISIONAL') provisional
       FROM research_links WHERE origin_city<>destination_city GROUP BY ALL)
       SELECT service_date,origin_city,destination_city,evidence_status,count(*) frequency,
         min(duration) min_duration,avg(duration) mean_duration,count(duration) duration_service_count,
         min(first_departure) earliest_departure,max(last_departure) latest_departure,
         sum(CASE WHEN train_type='G' THEN 1 ELSE 0 END) frequency_G,
         sum(CASE WHEN train_type='D' THEN 1 ELSE 0 END) frequency_D,
         sum(CASE WHEN train_type='C' THEN 1 ELSE 0 END) frequency_C,
         sum(CASE WHEN train_type NOT IN ('G','D','C') THEN 1 ELSE 0 END) frequency_conventional,
         bool_or(provisional) contains_provisional
       FROM instances GROUP BY service_date,origin_city,destination_city,evidence_status ORDER BY ALL"""))
    for r in rows:
        r.update(mapping_version=version,mapping_tier=tier,source_id=source,source_version=source_version,
                 quality_flag='PARTIAL_STATION_SCOPE'+(';PROVISIONAL_MAPPING' if r['contains_provisional'] else ''),
                 scope_record_coverage=coverage['record_coverage'],pair_population_coverage=None,
                 verified_saleable_frequency=r['frequency'] if r['evidence_status']=='VERIFIED' else None)
    return rows,coverage
