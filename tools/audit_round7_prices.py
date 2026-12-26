# -*- coding: utf-8 -*-
"""Evidence-bounded analysis on a copied database; never changes price semantics in-place."""
import sys,json,csv,hashlib,sqlite3,zlib,re,math
from pathlib import Path
from collections import defaultdict,Counter
from datetime import datetime,timedelta,date
from urllib.parse import urlencode
import duckdb
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from railspider.api import parse_prices,SEAT_PRICE_NAMES
from crtds.exporters import write_table
O=ROOT/'reports/round7_prices';c=sqlite3.connect((O/'legacy_copy.sqlite').as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
def dump(name,x):(O/name).write_text(json.dumps(x,ensure_ascii=False,indent=2,default=str),encoding='utf8')
def output(name,rows):
    for fmt in ('csv','parquet'):write_table(O/(name+'.'+fmt),rows,list(rows[0]) if rows else ['observation_id'])
def key(r):return r['train_no'],r['date'],r['fs'],r['ts']
def hashobj(x):return hashlib.sha256(json.dumps(x,ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()
def main():
    schemas={t:[dict(r) for r in c.execute('PRAGMA table_info('+t+')')] for t in ('prices','response_snapshots','price_tasks','corridor_rows','schedule_instances','instance_stops')};dump('original_schema.json',schemas)
    snapshots={};snap_index=[];fields=Counter()
    with (O/'response_archive.jsonl').open('w',encoding='utf8') as f:
        for row in c.execute('SELECT * FROM response_snapshots ORDER BY id'):
            s=dict(row);raw=zlib.decompress(s.pop('payload'));s['hash_ok']=hashlib.sha256(raw).hexdigest()==s['sha256'];s['payload']=json.loads(raw);s['params']=json.loads(s['params']);snapshots[s['id']]=s
            f.write(json.dumps(s,ensure_ascii=False)+'\n')
            snap_index.append({k:v for k,v in s.items() if k!='payload'})
            if 'queryTicketPrice' in s['source']:fields.update(s['payload'].get('data',{}).keys())
    dump('snapshot_index.json',snap_index);dump('price_response_fields.json',dict(fields))
    corridors={key(dict(r)):dict(r) for r in c.execute('SELECT * FROM corridor_rows')}
    tasks={key(dict(r)):dict(r) for r in c.execute('SELECT * FROM price_tasks')}
    schedules={(r['train_no'],r['origin_date']):dict(r) for r in c.execute('SELECT * FROM schedule_instances')}
    stops=defaultdict(list)
    for r in c.execute('SELECT * FROM instance_stops ORDER BY seq'):stops[r['train_no'],r['origin_date']].append(dict(r))
    # Existing accepted CRTDS OD only: do not import a different date to manufacture matches.
    od_index=defaultdict(list)
    for workspace in ('research_usability','round6_real_sample'):
        db=duckdb.connect(str(ROOT/'crtds_workspace'/workspace/'crtds.duckdb'),read_only=True)
        for train,day,fs,ts,sid,os,ds in db.execute('SELECT s.train_no,s.service_date,o.origin_station_id,o.destination_station_id,o.service_id,o.origin_sequence,o.destination_sequence FROM station_od o JOIN train_services s USING(service_id)').fetchall():
            od_index[train,fs.split(':')[-1],ts.split(':')[-1]].append((str(day),sid,os,ds))
        db.close()
    prices=[dict(r) for r in c.execute('SELECT * FROM prices ORDER BY date,train_no,fs,ts,seat_code')]
    seen_business={key(r)+(r['seat_code'],):r for r in prices};assert len(seen_business)==len(prices)
    observations=[];canonical={};seat_counts=Counter();snapshot_pairs=Counter();unit_counter=Counter();alias_rows=[]
    parsed={}
    for sid,s in snapshots.items():
        if 'queryTicketPrice' not in s['source']:continue
        try:parsed[sid]=dict((k,p) for k,n,p in parse_prices(s['payload']))
        except Exception:parsed[sid]={}
    for r in prices:
        s=snapshots.get(r['snapshot_id']);cr=corridors.get(key(r));task=tasks.get(key(r));data=s['payload'].get('data',{}) if s else {};params=s['params'] if s else {}
        source_ok=bool(s and s['hash_ok'] and 'queryTicketPrice' in s['source'] and data.get('train_no')==r['train_no'])
        cs=snapshots.get(cr['snapshot_id']) if cr else None
        corridor_source_ok=bool(cs and cs['hash_ok'] and cr['raw'] in cs['payload'].get('data',{}).get('result',[]))
        segment_ok=bool(source_ok and cr and params.get('train_no')==r['train_no'] and params.get('train_date')==r['date'] and params.get('from_station_no')==cr['fs_no'] and params.get('to_station_no')==cr['ts_no'])
        raw=data.get(r['seat_code']);unit='EXPLICIT_YUAN' if isinstance(raw,str) and raw.startswith('¥') else ('LEGACY_DIVIDE_10' if raw is not None else 'NO_SOURCE_VALUE');unit_counter[unit]+=1
        seat=r['seat_code'];seat_name=SEAT_PRICE_NAMES.get(seat);seat_basis='LEGACY_DICTIONARY_WITH_CURRENT_OFFICIAL_FRONTEND'
        alias=False
        unit_verified=unit=='EXPLICIT_YUAN'
        if seat=='D' and raw is not None:
            ot=data.get('OT',[])
            unit_verified=isinstance(ot,list) and any(re.fullmatch(r'优选一等座:\s*¥([0-9.]+)',str(v)) and float(re.fullmatch(r'优选一等座:\s*¥([0-9.]+)',str(v))[1])==float(raw)/10 for v in ot)
            if unit_verified:unit='YUAN_CONFIRMED_BY_SAME_RESPONSE_OT'
        if seat in ('AI','AJ','I','J'):
            base=seat[-1];name={'I':'一等卧','J':'二等卧'}[base];a=data.get('A'+base);b=data.get(base)
            labels=data.get('OT',[])
            label_match=isinstance(labels,list) and any(str(v).split(':')[0].strip()==name and isinstance(a,str) and a in str(v) for v in labels)
            pair_match=isinstance(a,str) and a.startswith('¥') and isinstance(b,str) and float(a[1:])==float(b)/10
            if label_match and pair_match:
                seat='A'+base;seat_name=name;seat_basis='SAME_RESPONSE_OT_LABEL_AND_ALIAS_UNIT_PAIR';alias=r['seat_code']==base
                unit_verified=True
            else:seat_name=None;seat_basis='HISTORICAL_SEAT_SEMANTICS_UNRESOLVED'
        origin=task.get('origin_date') if task else None
        ref=od_index.get((r['train_no'],r['fs'],r['ts']),[])
        exact=[v for v in ref if origin and v[0]==origin]
        status='MULTIPLE_CANDIDATES' if len(exact)>1 else ('FULL_MATCH' if len(exact)==1 and segment_ok and seat_name else ('CROSS_DATE_REFERENCE' if ref and segment_ok else 'UNMATCHED'))
        if s and not segment_ok:status='INFORMATION_CONFLICT'
        # Separate local date/sequence confirmation; never labels it a current CRTDS OD match.
        seqs=stops.get((r['train_no'],origin),[]);sc=schedules.get((r['train_no'],origin));a=[];b=[]
        if cr:
            a=[v for v in seqs if v['station_code']==r['fs'] and v['seq']==int(cr['fs_no'])]
            b=[v for v in seqs if v['station_code']==r['ts'] and v['seq']==int(cr['ts_no'])]
        local='NO_SAME_DATE_SCHEDULE';boarding_confirmed=False;boarding_basis=None
        if len(a)==len(b)==1 and a[0]['seq']<b[0]['seq']:
            local='EXACT_ENTITY_ENDPOINT_SEQUENCE'
            offset=a[0]['depart_day_diff']
            schedule_raw=snapshots.get(sc['snapshot_id']) if sc else None
            # Origin boarding is day zero by definition, not a rollover guess for intermediate stops.
            if (offset is None and a[0]['seq']==1 and sc and sc['start_station']==r['fs']
                and cr['start_station']==r['fs'] and schedule_raw and schedule_raw['hash_ok']
                and schedule_raw['params'].get('depart_date')==origin
                and schedule_raw['params'].get('train_no')==r['train_no']):
                offset=0;boarding_basis='ORIGIN_STOP_SEQUENCE_01_AND_DATED_SCHEDULE_RESPONSE'
            if offset is not None and origin:
                boarding_confirmed=(date.fromisoformat(origin)+timedelta(days=offset)).isoformat()==r['date']
                local='BOARDING_DATE_CONFIRMED' if boarding_confirmed else 'BOARDING_DATE_CONFLICT'
            else:local='DEPARTURE_DAY_OFFSET_UNKNOWN'
        if len(a)>1 or len(b)>1:local='MULTIPLE_ENDPOINTS'
        origin_conflict=bool(task and cr and task['origin_date']!=cr['start_train_date'])
        if origin_conflict:local='ORIGIN_DATE_CONFLICT'
        record=dict(r,original_seat_code=r['seat_code'],normalized_seat_code=seat,normalized_seat_name=seat_name,seat_basis=seat_basis,redundant_alias_row=alias,
          source_verified=source_ok,request_segment_verified=segment_ok,corridor_source_verified=corridor_source_ok,corridor_snapshot_id=cr['snapshot_id'] if cr else None,corridor_sha256=cs['sha256'] if cs else None,parsed_amount_consistent=parsed.get(r['snapshot_id'],{}).get(r['seat_code'])==r['price'] if s else None,
          raw_price_value=raw,unit_basis=unit,unit_verified=unit_verified,price_type='PRICE_TYPE_UNKNOWN',semantic_verified=False,independently_verified=False,
          request_sent_at=None,response_received_at=None,snapshot_recorded_at=s['fetched_at'] if s else None,request_travel_date=params.get('train_date'),
          planned_origin_date=origin,fare_applicable_date=None,database_write_marker=task['updated_at'] if task else None,
          source_url=s['source'] if s else None,request_url_equivalent=s['source']+'?'+urlencode(params) if s else None,response_sha256=s['sha256'] if s else None,
          request_from_sequence=params.get('from_station_no'),request_to_sequence=params.get('to_station_no'),
          crtds_od_status=status,crtds_same_date_candidates=len(exact),cross_date_reference_count=len(ref),reference_dates=sorted({v[0] for v in ref}),
          local_schedule_status=local,boarding_date_confirmed=boarding_confirmed,boarding_date_basis=boarding_basis,local_schedule_snapshot_id=sc['snapshot_id'] if sc else None,
          od_matched=bool(boarding_confirmed and source_ok and segment_ok and corridor_source_ok),od_match_scope='LOCAL_LEGACY_DATED_SCHEDULE_NOT_EXISTING_CRTDS_SNAPSHOT',
          local_departure_clock=a[0]['start_time'] if len(a)==1 else None,local_arrival_clock=b[0]['arrive_time'] if len(b)==1 else None,corridor_duration=cr['duration'] if cr else None,
          train_display_code=cr['station_train_code'] if cr else None,train_type=(cr['station_train_code'][0] if cr else None),origin_service_city=cr['from_city'] if cr else None,destination_service_city=cr['to_city'] if cr else None,
          ticket_saleability=None,actual_operation=None,independent_accuracy=None,unresolved=True)
        record['observation_id']=hashobj([record['source_url'],r['snapshot_id'],r['train_no'],params.get('train_date'),r['fs'],r['ts'],seat,record['snapshot_recorded_at'],'PRICE_TYPE_UNKNOWN']) if source_ok else hashobj(['UNTRACEABLE',r])
        observations.append(record)
        if alias:alias_rows.append(record)
        if source_ok and segment_ok and seat_name and not alias:
            if record['observation_id'] in canonical:raise ValueError('Unexpected duplicate canonical observation')
            canonical[record['observation_id']]=record
    output('price_audit',observations);output('unresolved_source_records',[r for r in observations if not r['source_verified']]);output('alias_duplicate_records',alias_rows)
    output('research_query_observations',list(canonical.values()))
    output('explicit_yuan_query_observations',[r for r in canonical.values() if r['unit_basis']=='EXPLICIT_YUAN'])
    output('same_day_local_schedule_subset',[r for r in canonical.values() if r['boarding_date_confirmed']])
    dates=[{k:r[k] for k in ('observation_id','date','request_sent_at','response_received_at','snapshot_recorded_at','request_travel_date','planned_origin_date','fare_applicable_date','database_write_marker','boarding_date_confirmed')} for r in observations];output('date_audit',dates)
    # All archived price responses: detect repeat request snapshots, including superseded observations.
    requests=defaultdict(list)
    for sid,s in snapshots.items():
        if 'queryTicketPrice' in s['source']:requests[hashobj([s['source'],s['params']])].append(sid)
    repeated=[dict(request_key=k,snapshot_ids=v) for k,v in requests.items() if len(v)>1];dump('repeated_requests.json',repeated)
    seats=[]
    for seat in sorted({r['original_seat_code'] for r in observations}):
        rr=[r for r in observations if r['original_seat_code']==seat];seats.append(dict(raw_seat=seat,rows=len(rr),old_labels=sorted({r['seat_name'] for r in rr}),audit_labels=sorted({r['normalized_seat_name'] for r in rr if r['normalized_seat_name']}),identified=sum(r['normalized_seat_name'] is not None for r in rr),redundant_alias_rows=sum(r['redundant_alias_row'] for r in rr)))
    dump('seat_classification.json',seats)
    coverage=Counter((r['date'],r['train_type'],r['origin_service_city'] or 'UNKNOWN',r['destination_service_city'] or 'UNKNOWN') for r in canonical.values())
    output('coverage_by_service_city',[dict(travel_date=k[0],train_type=k[1],origin_service_city=k[2],destination_service_city=k[3],observations=v) for k,v in sorted(coverage.items(),key=lambda kv:str(kv[0]))])
    report=dict(raw_prices=len(prices),raw_unique_primary_keys=len(seen_business),source_verified=sum(r['source_verified'] for r in observations),price_response_snapshots=sum('queryTicketPrice' in s['source'] for s in snapshots.values()),linked_price_snapshots=len({r['snapshot_id'] for r in observations if r['source_verified']}),
      hash_failures=sum(not s['hash_ok'] for s in snapshots.values()),seat_identified=sum(r['normalized_seat_name'] is not None for r in observations),request_date_identified=sum(r['request_travel_date'] is not None for r in observations),boarding_date_confirmed=sum(r['boarding_date_confirmed'] for r in observations),price_type_identified=0,
      redundant_alias_rows=len(alias_rows),research_query_observations=len(canonical),same_day_local_schedule_observations=sum(r['boarding_date_confirmed'] for r in canonical.values()),
      explicit_yuan_query_observations=sum(r['unit_basis']=='EXPLICIT_YUAN' for r in canonical.values()),
      crtds_od_match_status=dict(Counter(r['crtds_od_status'] for r in observations)),local_schedule_status=dict(Counter(r['local_schedule_status'] for r in observations)),unit_basis=dict(Counter(r['unit_basis'] for r in observations)),unit_verified=sum(r['unit_verified'] for r in canonical.values()),corridor_source_verified=sum(r['corridor_source_verified'] for r in observations),
      negative_or_nonfinite=sum(r['price'] is None or not math.isfinite(r['price']) or r['price']<0 for r in prices),zero_prices=sum(r['price']==0 for r in prices),repeated_request_groups=len(repeated),
      source_time_range=[min(s['fetched_at'] for s in snapshots.values() if 'queryTicketPrice' in s['source']),max(s['fetched_at'] for s in snapshots.values() if 'queryTicketPrice' in s['source'])],
      independent_verified=0,independent_accuracy=None,actual_saleability=None,price_type='PRICE_TYPE_UNKNOWN')
    dump('summary.json',report);print(json.dumps(report,ensure_ascii=False,indent=2))
    original=json.loads((O/'copy_receipt.json').read_text(encoding='utf8'));assert hashlib.sha256(Path(original['original']).read_bytes()).hexdigest()==original['sha256']
    assert hashlib.sha256((O/'legacy_copy.sqlite').read_bytes()).hexdigest()==original['copy_sha256']
    c.close()
if __name__=='__main__':main()
