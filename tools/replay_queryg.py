# -*- coding: utf-8 -*-
from pathlib import Path
import sqlite3,hashlib,zlib,json,sys,collections,tempfile,shutil,csv
from unittest.mock import Mock
R=Path(__file__).resolve().parents[1];sys.path.insert(0,str(R))
from railspider import api
from railspider.db import TrainDB
from railspider.stations import StationIndex
from railspider.crawl import Crawler
from railspider.config import DEFAULTS
O=R/'reports/queryg_replay';O.mkdir(exist_ok=True)
P=R/'reports/round7_prices';src=P/'legacy_copy.sqlite'
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
files=[src,R/'dist/高铁数据_v2.db'];before=[sha(p) for p in files]
c=sqlite3.connect(src.as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
S={}
for r in c.execute('select * from response_snapshots'):
 raw=zlib.decompress(r['payload']);assert hashlib.sha256(raw).hexdigest()==r['sha256']
 S[r['id']]=json.loads(raw)
tot=collections.Counter();diff=[];out={}
for r in c.execute("select c.*,p.snapshot_id pid from corridor_rows c left join price_tasks p using(train_no,date,fs,ts) where c.snapshot_id is not null"):
 assert r['raw'] in S[r['snapshot_id']]['data']['result']
 f=api.parse_queryg_row(r['raw'].split('|'));tot['corridors']+=1
 try:q=api.parse_queryg_quotes(f['yp_info_new'],f['seat_discount_info'],r['seat_types'])
 except api.ReviewRequired as e:tot[str(e)]+=1;continue
 tot['direct']+=1
 if not r['pid'] or not S[r['pid']]['data']:continue
 tot['paired']+=1
 pp=api.parse_prices(S[r['pid']]);tot['canonical']+=len(pp)
 for k,n,v in pp:
  x=q.get(k);state='absent' if not x else 'equal' if x['price']==v else 'different'
  tot[state]+=1
  if state!='equal':diff.append([r['snapshot_id'],r['pid'],r['station_train_code'],k,x['price'] if x else None,v,state])
  if x and x['discount_ratio'] is not None:tot['discount']+=1
with (O/'differences.csv').open('w',encoding='utf-8-sig',newline='') as h:
 w=csv.writer(h);w.writerow(['corridor','price','display','seat','queryG','queryTicketPrice','status']);w.writerows(diff)
print(tot,flush=True)
with tempfile.TemporaryDirectory() as tmp:
 dest=Path(tmp)/'replay.db';shutil.copyfile(src,dest)
 db=TrainDB(str(dest));idx=StationIndex(json.loads((P/'station_map_archive.json').read_bytes())[0]['stations'])
 crawler=Crawler(db,idx,dict(DEFAULTS,workers=1))
 for day in ('2026-10-08','2026-10-21'):
  scope=db.conn.execute("select task_type,f,t from tasks where date=? and task_type='city'",(day,)).fetchall()
  legacy=db.research_data(day,scope,('G','D','C'))[3]
  tot['historical_export']+=len(legacy)
  assert not any(r['seat_code'] in ('I','J') for r in legacy)
 crawler._session=Mock(side_effect=AssertionError('offline only'))
 day='2026-10-21';tasks=[('city','深圳','汕尾')]
 jobs=db.price_jobs(day,tasks,('G','D','C'),True)
 print(len(jobs),jobs[0]['task_status'])
 result=crawler.crawl_prices(day,tasks=tasks,refresh=True)
 print(result)
 rr=db.research_data(day,tasks,('G','D','C'))[3]
 assert rr and all(x['source'].endswith('queryG') for x in rr)
 pending=db.price_jobs(day,tasks,('G','D','C'))
 assert not crawler._session.called and len(pending)==result['review']==3
 assert result['done']==127 and all(not x['seat_types'] for x in pending)
 from railspider.matrix import export_city_excel
 from openpyxl import load_workbook
 path=export_city_excel(db,day,['深圳'],['汕尾'],('G','D','C'),tmp,tasks=tasks)
 wb=load_workbook(path,read_only=True)
 records=list(wb['票价表'].values)[1:];wb.close()
 assert len(records)==len(rr) and all(x[-1]==api.QUOTE_TYPE and x[-2] for x in records)
 assert any(x[-4] is not None for x in records)
 tot.update(done=result['done'],review=result['review'],excel=len(records))
 tot.update(replayed=len(jobs),saved_rows=len(rr),network_calls=crawler._session.call_count)
 crawler.close();db.close()
assert before==[sha(p) for p in files]
assert (tot['canonical'],tot['equal'],tot['absent'],tot['different'])==(22538,22127,409,2)
(O/'summary.json').write_text(json.dumps(dict(totals=tot,unchanged_sha256=before),indent=2,ensure_ascii=False),encoding='utf8')
