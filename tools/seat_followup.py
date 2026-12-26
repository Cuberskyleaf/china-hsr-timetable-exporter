# -*- coding: utf-8 -*-
from pathlib import Path
import sys,json,sqlite3,tempfile,shutil,zlib,hashlib,collections,csv
from unittest.mock import Mock
R=Path(__file__).resolve().parents[1];sys.path.insert(0,str(R))
from railspider import api
from railspider.db import TrainDB
from railspider.crawl import Crawler
from railspider.stations import StationIndex
from railspider.config import DEFAULTS
P=R/'reports/round7_prices';O=R/'reports/seat_followup';O.mkdir(exist_ok=True)
src=P/'legacy_copy.sqlite'
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
files=[src,R/'dist/高铁数据_v2.db'];before=list(map(sha,files))
s=sqlite3.connect(src.as_uri()+'?mode=ro',uri=True);s.row_factory=sqlite3.Row
def snap(i):
 r=s.execute('select * from response_snapshots where id=?',(i,)).fetchone()
 b=zlib.decompress(r['payload']);assert hashlib.sha256(b).hexdigest()==r['sha256']
 return json.loads(r['params']),json.loads(b),r['fetched_at']
rows=[];targets=collections.defaultdict(set);stats=collections.Counter()
for x in csv.DictReader((R/'reports/queryg_replay/differences.csv').open(encoding='utf-8-sig')):
 pid=int(x['price']);cid=int(x['corridor']);p,b,pt=snap(pid);cp,cb,ct=snap(cid)
 l,=[v.split('|') for v in cb['data']['result'] if v.split('|')[2]==p['train_no'] and v.split('|')[16:18]==[p['from_station_no'],p['to_station_no']]]
 q=api.parse_queryg_quotes(l[39],l[54],l[35]);k=x['seat'];v=float(x['queryTicketPrice'])
 assert dict((a,c) for a,_,c in api.parse_prices(b))[k]==v
 assert cp['leftTicketDTO.train_date']==p['train_date'] and p['seat_types']==l[35]
 if k in q:
  assert q[k]['price']!=v
  reason='CONFLICT_KEEP_BOTH'
 elif k=='A6':
  reason='A_NOT_ASSUMED_A6';assert 'A' in q
  stats['A_equal_A6']+=q['A']['price']==v
 else:
  reason='MISSING_'+k
  targets[pid].add(k)
 stats[reason]+=1
 rows.append(dict(**x,day=p['train_date'],train=p['train_no'],fs=l[6],ts=l[7],raw=l[39],discount=l[54],recorded_G=ct,recorded_price=pt,reason=reason))
with (O/'audit.csv').open('w',encoding='utf-8-sig',newline='') as h:
 w=csv.DictWriter(h,fieldnames=rows[0]);w.writeheader();w.writerows(rows)
print(stats,len(targets),flush=True)
with tempfile.TemporaryDirectory() as tmp:
 dest=Path(tmp)/'test.db';shutil.copyfile(src,dest);db=TrainDB(str(dest))
 crawler=Crawler(db,StationIndex(json.loads((P/'station_map_archive.json').read_bytes())[0]['stations']),dict(DEFAULTS,workers=1))
 try:
  crawler._session=Mock(return_value=None)
  for pid in list(targets)+[7151,7152]:
   p,b,_=snap(pid)
   cur=s.execute('select c.*,ss.station_map_id from corridor_rows c join price_tasks t using(train_no,date,fs,ts) join response_snapshots ss on ss.id=c.snapshot_id where t.snapshot_id=?',(pid,))
   rec=dict(cur.fetchone());l=rec['raw'].split('|');q=api.parse_queryg_quotes(l[39],l[54],l[35])
   db.commit_prices(rec['date'],rec,[(k,v['seat_name'],v['price']) for k,v in q.items()],'queryG',None,None,rec['station_map_id'],corridor_id=rec['snapshot_id'])
   crawler._get_json=Mock(return_value=b)
   if pid in targets:
    result=crawler.supplement_prices(rec,targets[pid])
    assert crawler._get_json.call_args.args[2]==p and result['added']==len(targets[pid])
    assert not crawler.supplement_prices(rec,targets[pid])['missing'] and crawler._get_json.call_count==1
    stats['filled']+=result['added']
   else:
    assert not crawler.supplement_prices(rec,['WZ'])['missing'] and not crawler._get_json.called
    assert api.reconcile_quotes(q,b,p['train_no'],['WZ'])[1]['WZ']==(69,111)
   stored=dict(db.conn.execute('select seat_code,price from prices where train_no=? and date=? and fs=? and ts=?',tuple(rec[k] for k in ('train_no','date','fs','ts'))))
   assert all(stored[k]==v['price'] for k,v in q.items())
 finally:crawler.close();db.close()
assert before==list(map(sha,files))
stats.update(replayed_requests=len(targets),network_calls=0)
(O/'summary.json').write_text(json.dumps(dict(stats=stats,original_hashes=before),indent=2))
print(stats)
