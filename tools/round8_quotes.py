# -*- coding: utf-8 -*-
"""Frozen historical quote research release and sample-level matching re-audit."""
import sys,json,csv,sqlite3,hashlib,zlib,re,statistics
from pathlib import Path
from collections import defaultdict,Counter
from datetime import datetime,timedelta,timezone
import duckdb
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from crtds.exporters import write_table
O=ROOT/'reports/round8_quotes';O.mkdir(exist_ok=True)
P=ROOT/'reports/round7_prices';VERSION='historical-quotes-r8-20261029-v1';GENERATED=datetime.now(timezone.utc).isoformat()
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def save(name,x):(O/name).write_text(json.dumps(x,ensure_ascii=False,indent=2,default=str),encoding='utf8')
def emit(name,rows):
    rows=[dict(r,data_version=VERSION,generated_at=GENERATED,audit_date='2026-10-29',provenance='round7_prices/legacy_copy.sqlite; source business JSON, not raw HTTP') for r in rows]
    for fmt in ('csv','parquet'):write_table(O/(name+'.'+fmt),rows,list(rows[0]) if rows else ['observation_id','data_version','generated_at'])
def read(p):
    d=duckdb.connect();cur=d.execute('SELECT * FROM read_parquet(?)',[str(p)]);cols=[r[0] for r in cur.description];rr=[dict(zip(cols,r)) for r in cur.fetchall()];d.close();return rr
def minutes(x):
    if not re.fullmatch(r'\d{1,3}:[0-5]\d',x or ''):return None
    a,b=map(int,x.split(':'));return a*60+b
def main():
    receipt=json.loads((P/'copy_receipt.json').read_text(encoding='utf8'))
    assert sha(Path(receipt['original']))==receipt['sha256'] and sha(P/'legacy_copy.sqlite')==receipt['copy_sha256']
    c=sqlite3.connect((P/'legacy_copy.sqlite').as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
    snapshots={}
    for r in c.execute('SELECT * FROM response_snapshots'):
        s=dict(r);b=zlib.decompress(s.pop('payload'));assert hashlib.sha256(b).hexdigest()==s['sha256'];s['body']=json.loads(b);s['params']=json.loads(s['params']);snapshots[s['id']]=s
    maps={}
    for r in c.execute('SELECT * FROM station_maps'):
        b=zlib.decompress(r['payload']);assert hashlib.sha256(b).hexdigest()==r['id'];index=defaultdict(set)
        for st in json.loads(b):index[st['name']].add(st['code'])
        maps[r['id']]=index
    crs={(r['train_no'],r['date'],r['fs'],r['ts']):dict(r) for r in c.execute('SELECT * FROM corridor_rows')}
    allrows=read(P/'price_audit.parquet');quotes=read(P/'research_query_observations.parquet');prior=read(P/'same_day_local_schedule_subset.parquet')
    assert len(quotes)==22538 and len(prior)==5718
    for r in quotes:
        body=snapshots[r['snapshot_id']]['body']['data'];raw_value=body[r['normalized_seat_code']]
        expected=float(raw_value[1:]) if raw_value.startswith('¥') else float(raw_value)/10
        assert expected==r['price'] and body['train_no']==r['train_no']
    alias_proofs=[]
    for r in allrows:
        if not r['redundant_alias_row']:continue
        body=snapshots[r['snapshot_id']]['body']['data'];base=r['original_seat_code'];standard='A'+base;label={'I':'一等卧','J':'二等卧'}[base]
        assert base in ('I','J') and float(body[base])/10==float(body[standard].removeprefix('¥'))==r['price']
        assert any(label in t and body[standard] in t for t in body['OT'])
        alias_proofs.append(dict(snapshot_id=r['snapshot_id'],observation_id=r['observation_id'],raw_field=base,standard_field=standard,raw_value=body[base],standard_value=body[standard],ot=body['OT'],basis='SAME_RESPONSE_FIELD_ALIAS_AND_EXPLICIT_OT_SEAT_LABEL',not_equal_amount_only=True))
    assert len(alias_proofs)==34;emit('alias_revalidation_34',alias_proofs)
    ids={r['observation_id'] for r in quotes};assert len(ids)==len(quotes)
    trace=[]
    for r in allrows:
        rawkey=[r[k] for k in ('train_no','date','fs','ts','original_seat_code','snapshot_id')]
        trace.append(dict(raw_record_id=hashlib.sha256(json.dumps(rawkey).encode()).hexdigest(),raw_primary_key=json.dumps(rawkey),observation_id=r['observation_id'] if r['observation_id'] in ids else None,relationship='PROVEN_SAME_RESPONSE_ALIAS' if r['redundant_alias_row'] else ('CANONICAL' if r['observation_id'] in ids else 'NO_RESPONSE_UNRESOLVED'),snapshot_id=r['snapshot_id'],raw_seat=r['original_seat_code']))
    emit('raw_to_quote_lineage',trace)
    matches=[]
    for r in prior:
        cr=crs[r['train_no'],r['date'],r['fs'],r['ts']];ps=snapshots[r['snapshot_id']];ss=snapshots[r['local_schedule_snapshot_id']];cs=snapshots[r['corridor_snapshot_id']]
        raw=ss['body']['data']['data'];sp=ss['params'];pp=ps['params'];cp=cs['params'];index=maps[ss['station_map_id']]
        a=[v for v in raw if int(v['station_no'])==int(r['request_from_sequence'])];b=[v for v in raw if int(v['station_no'])==int(r['request_to_sequence'])]
        unique=len(a)==len(b)==1;ac=index.get(a[0]['station_name'],set()) if len(a)==1 else set();bc=index.get(b[0]['station_name'],set()) if len(b)==1 else set()
        checks=dict(unique_endpoint_sequences=unique,unique_station_code_mapping=ac=={r['fs']} and bc=={r['ts']},
          train_identity=pp.get('train_no')==sp.get('train_no')==r['train_no']==ps['body']['data'].get('train_no'),
          date_identity=pp.get('train_date')==r['date']==sp.get('depart_date')==cr['start_train_date'],
          origin_boarding=int(r['request_from_sequence'])==1 and sp.get('from_station_telecode')==r['fs']==cr['start_station'],
          interval_sequence=int(r['request_from_sequence'])<int(r['request_to_sequence']),
          corridor_raw_preserved=cr['raw'] in cs['body']['data']['result'],
          raw_seat_and_amount=r['normalized_seat_code'] in ps['body']['data'] and r['unit_verified'],
          departure_clock_agrees=unique and a[0]['start_time']==cr['start_time'],arrival_clock_agrees=unique and b[0]['arrive_time']==cr['arrive_time'])
        dep=minutes(cr['start_time']);arr=minutes(cr['arrive_time']);dur=minutes(cr['duration'])
        checks['duration_clock_consistent']=dep is not None and arr is not None and dur is not None and 0<dur<=7*1440 and (dep+dur)%1440==arr
        bad=[k for k,v in checks.items() if not v]
        status='EXACT_MATCH' if not bad else ('CANDIDATE_MATCH' if bad==['unique_station_code_mapping'] else 'INFORMATION_CONFLICT')
        departure=datetime.fromisoformat(r['date'])+timedelta(minutes=dep) if dep is not None else None
        arrival=departure+timedelta(minutes=dur) if departure and dur is not None else None
        gap=abs((datetime.fromisoformat(ps['fetched_at'])-datetime.fromisoformat(ss['fetched_at'])).total_seconds())
        matches.append(dict(observation_id=r['observation_id'],status=status,failed_checks=bad,**checks,train_no=r['train_no'],display_code=r['train_display_code'],travel_date=r['date'],origin_code=r['fs'],destination_code=r['ts'],origin_name=a[0]['station_name'] if len(a)==1 else None,destination_name=b[0]['station_name'] if len(b)==1 else None,origin_name_candidate_codes=sorted(ac),destination_name_candidate_codes=sorted(bc),origin_sequence=r['request_from_sequence'],destination_sequence=r['request_to_sequence'],
          price_snapshot_id=ps['id'],schedule_snapshot_id=ss['id'],corridor_snapshot_id=cs['id'],price_sha256=ps['sha256'],schedule_sha256=ss['sha256'],corridor_sha256=cs['sha256'],station_map_id=ss['station_map_id'],price_params=pp,schedule_params=sp,corridor_params=cp,
          schedule_origin_departure=a[0]['start_time'] if unique else None,schedule_destination_arrival=b[0]['arrive_time'] if unique else None,corridor_departure=cr['start_time'],corridor_arrival=cr['arrive_time'],duration_minutes=dur,
          derived_departure_local=departure.isoformat()+'+08:00' if departure else None,derived_arrival_local=arrival.isoformat()+'+08:00' if arrival else None,arrival_date_basis='DERIVED_FROM_CORRIDOR_DURATION_NOT_EXPLICIT_SCHEDULE_DAY_OFFSET',snapshot_gap_seconds=gap,independent_verification=False,actual_operation=None))
    emit('match_details_5718',matches);byid={r['observation_id']:r for r in matches}
    for r in quotes:
        r.update(currency='CNY',currency_basis='DOMESTIC_RAIL_CONTEXT_AND_YUAN_DISPLAY_NOT_ISO_FIELD_IN_RESPONSE',price_semantic_status='QUOTED_FARE_UNKNOWN_TYPE',published_fare=None,execution_fare=None,independent_numeric_verified=False,dedup_rule='SAME_RESPONSE_PROVEN_AI_I_AJ_J_ALIASES_ONLY; NEVER_EQUAL_AMOUNT_ALONE',statistical_unit='SOURCE_SNAPSHOT_INTERNAL_TRAIN_REQUEST_DATE_STATION_PAIR_STANDARD_SEAT',revalidated_match_status=byid[r['observation_id']]['status'] if r['observation_id'] in byid else 'NOT_IN_PRIOR_MATCHED_SUBSET',validated_duration_minutes=byid[r['observation_id']]['duration_minutes'] if r['observation_id'] in byid and byid[r['observation_id']]['status']=='EXACT_MATCH' else None)
    emit('historical_quotes_22538',quotes);emit('matched_subset_5718',[r for r in quotes if r['observation_id'] in byid]);emit('exact_matching_subset',[r for r in quotes if r['revalidated_match_status']=='EXACT_MATCH'])
    emit('matching_conflicts',[r for r in matches if r['status']!='EXACT_MATCH'])
    emit('unresolved_without_response',[dict(r,price_semantic_status='UNRESOLVED') for r in allrows if not r['source_verified']])
    # Compare seats only inside one actual response, preserving distinct seats with equal amounts.
    grouped=defaultdict(dict)
    for r in quotes:grouped[r['snapshot_id']][r['normalized_seat_code']]=r
    comparisons=[]
    for sid,g in grouped.items():
        for a,b in [('M','O'),('AI','AJ'),('O','WZ')]:
            if a in g and b in g:
                x,y=g[a],g[b];comparisons.append(dict(snapshot_id=sid,travel_date=x['date'],train_no=x['train_no'],origin_code=x['fs'],destination_code=x['ts'],seat_a=x['normalized_seat_name'],seat_b=y['normalized_seat_name'],amount_a=x['price'],amount_b=y['price'],difference=x['price']-y['price'],ratio=x['price']/y['price'],observation_a=x['observation_id'],observation_b=y['observation_id'],price_type='QUOTED_FARE_UNKNOWN_TYPE'))
    emit('within_response_seat_comparisons',comparisons)
    # Stratified summaries; every missing city-pair cell remains NULL.
    coverage={};summaries=[];edges=[]
    for label,rr in [('ALL_QUOTES',quotes),('PRIOR_MATCHED_5718',[r for r in quotes if r['observation_id'] in byid]),('EXACT_MATCH',[r for r in quotes if r['revalidated_match_status']=='EXACT_MATCH'])]:
        cities=sorted({r['origin_service_city'] for r in rr}|{r['destination_service_city'] for r in rr});cities=[v for v in cities if v]
        coverage[label]=dict(rows=len(rr),cities=cities,city_count=len(cities),station_pairs=len({(r['fs'],r['ts']) for r in rr}),city_pairs=len({(r['origin_service_city'],r['destination_service_city']) for r in rr}),types=dict(Counter(r['train_type'] for r in rr)),seats=dict(Counter(r['normalized_seat_name'] for r in rr)),dates=dict(Counter(r['date'] for r in rr)),shanghai_link=sum('上海' in (r['origin_service_city'],r['destination_service_city']) for r in rr),guangdong_internal=sum('上海' not in (r['origin_service_city'],r['destination_service_city']) for r in rr))
        gg=defaultdict(list)
        for r in rr:gg[r['date'],r['normalized_seat_name']].append(r['price'])
        for k,vals in sorted(gg.items()):summaries.append(dict(dataset=label,travel_date=k[0],seat=k[1],n=len(vals),minimum=min(vals),median=statistics.median(vals),mean=statistics.mean(vals),maximum=max(vals)))
        gg=defaultdict(list)
        for r in rr:gg[r['date'],r['normalized_seat_name'],r['origin_service_city'],r['destination_service_city']].append(r['price'])
        for k,v in sorted(gg.items()):edges.append(dict(dataset=label,travel_date=k[0],seat=k[1],origin_city=k[2],destination_city=k[3],quote_count=len(v),mean_quote=statistics.mean(v),median_quote=statistics.median(v),scope='SERVICE_CITY_NOT_VERIFIED_ADMIN',price_type='QUOTED_FARE_UNKNOWN_TYPE'))
        cells=[]
        for day,seat in sorted({(k[0],k[1]) for k in gg}):
            for origin in cities:
                for dest in cities:
                    v=gg.get((day,seat,origin,dest));cells.append(dict(travel_date=day,seat=seat,origin_city=origin,destination_city=dest,quote_count=len(v) if v else None,mean_quote=statistics.mean(v) if v else None,missing_reason=None if v else 'NO_OBSERVATION_NOT_NO_SERVICE'))
        emit('city_matrix_'+label.lower(),cells)
    emit('quote_distribution',summaries);emit('city_quote_edges',edges);save('coverage.json',coverage)
    # Deterministic pilot: observed seats and all train categories, no fabricated verification.
    selected={}
    for field in ('normalized_seat_name','train_type','date'):
        for value in sorted({r[field] for r in quotes}):
            r=next(r for r in quotes if r[field]==value);selected[r['observation_id']]=r
    for code in ('G6245','C7077','D21'):
        rr=[r for r in quotes if r['train_display_code']==code]
        if rr:selected[rr[0]['observation_id']]=rr[0]
    receipts=json.loads((O/'sources/receipts.json').read_text(encoding='utf8')) if (O/'sources/receipts.json').exists() else []
    pilots=[]
    for r in selected.values():
        sid=r['train_display_code']+'_reference';ref=next((x for x in receipts if x['id']==sid),None)
        pilots.append(dict(observation_id=r['observation_id'],train_no=r['train_no'],display_code=r['train_display_code'],travel_date=r['date'],origin_code=r['fs'],destination_code=r['ts'],seat=r['normalized_seat_name'],quote=r['price'],reference_id=sid if ref else None,reference_url=ref['url'] if ref else None,reference_sha256=ref.get('sha256') if ref else None,reference_visible_dates=ref.get('visible_dates') if ref else None,verification_status='UNVERIFIED',reference_class='THIRD_PARTY_REFERENCE_INDEPENDENCE_AND_DATE_NOT_ESTABLISHED' if ref else 'NO_CONTEMPORANEOUS_INDEPENDENT_REFERENCE',reference_amount=None,numeric_agreement=None,reason='No complete same-date same-entity same-section same-seat independent price evidence; current or dynamic page cannot validate historical quote'))
    for pilot in pilots:
        pilot['search_scope']='TARGETED_PUBLIC_PAGE_AND_ARCHIVES' if pilot['reference_id'] else 'LOCAL_ARCHIVES_AND_GENERAL_RULES_ONLY'
        if pilot['reference_id']:
            pilot['reference_class']='CROSS_PERIOD_REFERENCE_BODY_20261030_NOT_REQUESTED_DAY'
            pilot['reason']='Actual fetched page body shows 2026-10-30; URL history parameter and search index snippet do not establish historical price; upstream independence also unproven'
    emit('independent_pilot',pilots)
    counts=Counter(r['status'] for r in matches);failed=Counter(k for r in matches for k in r['failed_checks'])
    summary=dict(data_version=VERSION,audit_date='2026-10-29',generated_at=GENERATED,normalized_quotes=len(quotes),trace_rows=len(trace),alias_links=sum(r['relationship']=='PROVEN_SAME_RESPONSE_ALIAS' for r in trace),prior_matches=len(matches),match_status=dict(counts),failed_checks=dict(failed),price_semantics={'QUOTED_FARE_UNKNOWN_TYPE':len(quotes),'PUBLISHED_FARE':0,'EXECUTION_FARE':0,'UNRESOLVED_NO_RESPONSE':451},field_level_seat_unit_supported=len(quotes),independent_numeric_verified=0,pilot_count=len(pilots),same_response_seat_comparisons=len(comparisons),max_snapshot_gap_seconds=max(r['snapshot_gap_seconds'] for r in matches),original_unchanged=sha(Path(receipt['original']))==receipt['sha256'],copy_unchanged=sha(P/'legacy_copy.sqlite')==receipt['copy_sha256'])
    assert summary['original_unchanged'] and summary['copy_unchanged'];assert len(trace)==23023 and sum(r['observation_id'] is not None for r in trace)==22572
    assert all(r['price']>0 and r['price_semantic_status']=='QUOTED_FARE_UNKNOWN_TYPE' for r in quotes)
    save('summary.json',summary)
    # Actual written data acceptance, not inference from no exceptions.
    check=[]
    for p in O.glob('*.parquet'):
        rr=read(p)
        with p.with_suffix('.csv').open(encoding='utf-8-sig',newline='') as f:n=sum(1 for _ in csv.DictReader(f))
        assert len(rr)==n;check.append(dict(file=p.name,rows=n,csv_parquet_count_equal=True))
    save('acceptance.json',dict(checks=check,unique_observation_ids=len(ids),original_and_copy_unchanged=True,raw_lineage_conservation=True,actual_saleability=None,independent_accuracy=None))
    save('input_manifest.json',[dict(path=str(p),sha256=sha(p),bytes=p.stat().st_size) for p in [P/'legacy_copy.sqlite',P/'price_audit.parquet',P/'research_query_observations.parquet',P/'same_day_local_schedule_subset.parquet',ROOT/'railspider/api.py',ROOT/'railspider/crawl.py',ROOT/'railspider/integrity.py']])
    print(json.dumps(summary,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
