# -*- coding: utf-8 -*-
import json,sqlite3,zlib,hashlib,collections,duckdb
from pathlib import Path
from datetime import datetime,timezone
root=Path(__file__).resolve().parents[1]
p=root/'reports/round7_prices'
o=root/'reports/round8_recheck'
o.mkdir(exist_ok=True)
def sha(x):return hashlib.sha256(x.read_bytes()).hexdigest()
db=p/'legacy_copy.sqlite'
assert sha(db)==json.loads((p/'copy_receipt.json').read_bytes())['copy_sha256']
c=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)
c.row_factory=sqlite3.Row
sn={}
for r in c.execute('select * from response_snapshots'):
 b=zlib.decompress(r['payload'])
 assert hashlib.sha256(b).hexdigest()==r['sha256']
 sn[r['id']]=(json.loads(r['params']),json.loads(b)['data'],r['sha256'])
maps={}
for r in c.execute('select * from station_maps'):
 b=zlib.decompress(r['payload'])
 assert hashlib.sha256(b).hexdigest()==r['id']
 maps.update({x['code']:x['name'] for x in json.loads(b)})
src=root/'reports/round8_quotes/historical_quotes_22538.parquet'
d=duckdb.connect()
d.read_parquet(str(src)).create_view('q')
def mins(t):
 h,m=map(int,t.split(':'))
 return h*60+m
rows=[]
for oid,tid,day,orig,f,t,i,j,ps,cs,ss,old in d.execute('select observation_id,train_no,date,planned_origin_date,fs,ts,request_from_sequence,request_to_sequence,snapshot_id,corridor_snapshot_id,local_schedule_snapshot_id,local_schedule_status from q').fetchall():
 pp,pb,_=sn[ps]
 cp,cb,_=sn[cs]
 sp,sb,sh=sn.get(ss,({},{},None))
 lines=[v.split('|') for v in cb['result'] if v.split('|')[2]==tid and v.split('|')[6:8]==[f,t] and v.split('|')[16:18]==[i,j]]
 stops=sb.get('data',[])
 a=[x for x in stops if x['station_no']==i]
 b=[x for x in stops if x['station_no']==j]
 status='NO_SCHEDULE' if not stops else 'NONUNIQUE_OR_MISSING_INTERVAL'
 names=[]; via=[]; offset=None;dur=None
 if len(lines)==len(a)==len(b)==1:
  l=lines[0];m=cb['map']
  for code,x in [(f,a[0]),(t,b[0])]:
   n=x['station_name'];names.append(n)
   via.append('DICTIONARY' if maps.get(code)==n else 'RESPONSE_MAP' if m.get(code)==n and list(m.values()).count(n)==1 else 'UNRESOLVED')
  dur=mins(l[10]);offset=(datetime.fromisoformat(day)-datetime.fromisoformat(orig)).days
  checks={'identity':pp['train_no']==pb['train_no']==tid==sp['train_no'],'dates':cp['leftTicketDTO.train_date']==pp['train_date']==day and sp['depart_date']==orig==datetime.strptime(l[13],'%Y%m%d').date().isoformat() and offset>=0,'sequence':pp['from_station_no']==i and pp['to_station_no']==j and int(i)<int(j),'clocks':l[8]==a[0]['start_time'] and l[9]==b[0]['arrive_time'],'duration':dur>0 and (mins(l[8])+dur)%1440==mins(l[9]),'names':'UNRESOLVED' not in via}
  status=','.join(k for k,v in checks.items() if not v) or ('ORIGIN' if int(i)==1 and f==l[4] and offset==0 else 'INTERMEDIATE_REQUEST_DATE')
 rows.append((oid,status,sh,'|'.join(names),'|'.join(via),offset,dur,len(lines),len(a),len(b)))
d.execute('create table audit(observation_id varchar,review varchar,schedule_sha256 varchar,stop_names varchar,code_basis varchar,request_minus_origin_days integer,source_duration_minutes integer,corridor_candidates integer,from_candidates integer,to_candidates integer)')
import pyarrow as pa
table=pa.Table.from_pylist([dict(zip([x[0] for x in d.execute('describe audit').fetchall()],r)) for r in rows[:1]]) if False else None
cols=[x[0] for x in d.execute('describe audit').fetchall()]
batch=pa.Table.from_pylist([dict(zip(cols,r)) for r in rows])
d.execute('insert into audit select * from batch')
d.execute('create view result as select q.observation_id,train_no,train_display_code,date,planned_origin_date,fs,ts,normalized_seat_name,price,price_semantic_status,snapshot_id,corridor_snapshot_id,local_schedule_snapshot_id,local_schedule_status,audit.* exclude(observation_id) from q join audit using(observation_id)')
assert d.execute('select count(distinct observation_id) from result').fetchone()[0]==22538
for name,sql in [('review','select * from result'),('summary','select local_schedule_status,review,request_minus_origin_days,count(*) n,count(distinct snapshot_id) intervals from result group by all order by 1,2,3'),('aliases',"""select fs,ts,stop_names,code_basis,count(*) n from result where local_schedule_status like 'NO%' group by all order by n desc""")]:
 for fmt in ['csv','parquet']:d.sql(sql).write_csv(str(o/(name+'.csv')),header=True) if fmt=='csv' else d.sql(sql).write_parquet(str(o/(name+'.parquet')))
print((o/'summary.csv').read_text())
print((o/'aliases.csv').read_text(encoding='utf8')[:350])
print(d.sql("select review,count(*) from result where code_basis like '%RESPONSE_MAP%' group by all").fetchall())
(o/'receipt.json').write_text(json.dumps(dict(generated=datetime.now(timezone.utc).isoformat(),inputs={str(x):sha(x) for x in [src,db,Path(__file__)]},outputs={x.name:sha(x) for x in o.glob('*') if x.suffix in ['.csv','.parquet']}),ensure_ascii=False,indent=2),encoding='utf8')
