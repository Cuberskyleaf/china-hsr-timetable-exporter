# -*- coding: utf-8 -*-
"""Reconcile existing local prices to archived source responses; no network."""
import sys,json,zlib,hashlib,sqlite3,csv
from pathlib import Path
from collections import Counter
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from railspider.api import parse_prices
OUT=ROOT/'reports/round6_sources';p=ROOT/'dist/高铁数据_v2.db'
before=hashlib.sha256(p.read_bytes()).hexdigest();c=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
snapshots={r['id']:dict(r) for r in c.execute("SELECT * FROM response_snapshots WHERE source LIKE '%queryTicketPrice%'")}
parsed={};checks=[]
for key,r in snapshots.items():
    raw=zlib.decompress(r['payload']);ok=hashlib.sha256(raw).hexdigest()==r['sha256'];error=None
    try:parsed[key]={seat:price for seat,name,price in parse_prices(json.loads(raw))}
    except Exception as exc:error=str(exc)
    checks.append(dict(snapshot_id=key,hash_ok=ok,parse_error=error))
rows=[]
for r in c.execute('SELECT * FROM prices ORDER BY date,train_no,fs,ts,seat_code'):
    r=dict(r);s=snapshots.get(r['snapshot_id']);params=json.loads(s['params']) if s else {}
    linked=c.execute('SELECT fs_no,ts_no FROM corridor_rows WHERE train_no=? AND date=? AND fs=? AND ts=?',(r['train_no'],r['date'],r['fs'],r['ts'])).fetchone()
    match=bool(s and params.get('train_no')==r['train_no'] and params.get('train_date')==r['date'] and linked and str(params.get('from_station_no'))==linked['fs_no'] and str(params.get('to_station_no'))==linked['ts_no'])
    r.update(query_at=s['fetched_at'] if s else None,source=s['source'] if s else None,raw_sha256=s['sha256'] if s else None,
      parsed_price_matches=parsed.get(r['snapshot_id'],{}).get(r['seat_code'])==r['price'] if s else None,
      query_segment_matches=match,published_fare=None,executed_fare=None,fare_kind='QUERY_RESPONSE_UNCLASSIFIED',ticket_saleability=None,rights='LOCAL_AUDIT_ONLY; external redistribution and future collection permission unestablished')
    rows.append(r)
with (OUT/'legacy_price_audit.csv').open('w',encoding='utf8',newline='') as f:
    w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
result=dict(total_prices=len(rows),prices_with_snapshot=sum(r['query_at'] is not None for r in rows),parsed_price_matches=sum(r['parsed_price_matches'] is True for r in rows),query_segment_matches=sum(r['query_segment_matches'] for r in rows),dates=dict(Counter(r['date'] for r in rows)),price_snapshots=len(snapshots),bad_hashes=sum(not r['hash_ok'] for r in checks),snapshot_parse_errors=sum(r['parse_error'] is not None for r in checks),published_vs_executed_unclassified=True,actual_saleability=None,original_unchanged=hashlib.sha256(p.read_bytes()).hexdigest()==before,original_sha256=before)
result['query_time_range']=[min(r['query_at'] for r in rows if r['query_at']),max(r['query_at'] for r in rows if r['query_at'])]
result['unresolved_seat_labels']=sum(r['seat_code']==r['seat_name'] for r in rows)
sample=[];used=set()
for r in rows:
    if r['parsed_price_matches'] and r['snapshot_id'] not in used and len(sample)<5:
        used.add(r['snapshot_id']);sample.append(r);s=snapshots[r['snapshot_id']]
        (OUT/('price_response_'+str(r['snapshot_id'])+'.json')).write_bytes(zlib.decompress(s['payload']))
(OUT/'legacy_price_examples.json').write_text(json.dumps(sample,ensure_ascii=False,indent=2),encoding='utf8')
(OUT/'legacy_price_summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
(OUT/'legacy_price_snapshot_checks.json').write_text(json.dumps(checks,ensure_ascii=False,indent=2),encoding='utf8')
c.close();print(json.dumps(result,ensure_ascii=False,indent=2))
