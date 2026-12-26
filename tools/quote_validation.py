# -*- coding: utf-8 -*-
from pathlib import Path
import sqlite3,json,hashlib,zlib,collections,datetime,duckdb,pyarrow as pa,re
from crtds.gtfs import tables,calendar_services
R=Path('reports');O=R/'quote_validation';O.mkdir(exist_ok=True)
db=R/'round7_prices/legacy_copy.sqlite'
c=sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
S={}
for r in c.execute('select * from response_snapshots'):
 b=zlib.decompress(r['payload']);assert hashlib.sha256(b).hexdigest()==r['sha256']
 S[r['id']]=(json.loads(r['params']),json.loads(b)['data'],r['fetched_at'],r['sha256'])
d=duckdb.connect()
def save(n,rows):
 a=pa.Table.from_pylist(rows);d.execute('create or replace table '+n+' as select * from a')
 q=d.table(n);q.write_csv(str(O/(n+'.csv')),header=True);q.write_parquet(str(O/(n+'.parquet')))
 assert d.read_parquet(str(O/(n+'.parquet'))).count('*').fetchone()[0]==len(rows)
quotes=R/'round8_quotes/historical_quotes_22538.parquet'
cur=d.read_parquet(str(quotes));Q=[dict(zip(cur.columns,v)) for v in cur.fetchall()]
C={};groups=collections.defaultdict(list);segments=collections.defaultdict(set)
for r in c.execute('select * from corridor_rows where snapshot_id is not null'):
 sid=r['snapshot_id'];p,b,t,h=S[sid];assert r['raw'] in b['result']
 l=r['raw'].split('|');assert p['leftTicketDTO.train_date']==r['date']
 key=(sid,l[2],l[6],l[7]);C[key]=l
 segments[l[2],r['start_train_date']].add((r['from_city'],r['to_city'],l[6],l[7],l[16],l[17],r['date'],sid))
def decode(l):
 amounts=collections.defaultdict(list);discounts=collections.defaultdict(list)
 assert len(l[39])%10==len(l[54])%5==0
 for j in range(0,len(l[39]),10):
  s=l[39][j:j+10];code='W' if s[6]=='3' else s[0]
  amounts[code].append((s,int(s[1:6])/10 if int(s[1:6]) else None))
 for j in range(0,len(l[54]),5):
  s=l[54][j:j+5];discounts[s[0]].append(s)
 return amounts,discounts
rows=[];raw=[]
for key,l in C.items():
 a,b=decode(l)
 raw.append(dict(cid=key[0],train=key[1],fs=key[2],ts=key[3],yp_info_new=l[39],seat_discount_info=l[54],bed_info=l[53],amounts=json.dumps(a),discounts=json.dumps(b)))
save('raw_fields',raw)
for q in Q:
 cid=q['corridor_snapshot_id'];pid=q['snapshot_id'];l=C[cid,q['train_no'],q['fs'],q['ts']]
 p=S[pid][0];assert (p['train_date'],p['from_station_no'],p['to_station_no'])==(q['date'],l[16],l[17])
 a,b=decode(l);code={'WZ':'W','AI':'I','AJ':'J','A9':'9','A6':'6'}.get(q['normalized_seat_code'],q['normalized_seat_code'])
 v=a[code];amt=v[0][1] if len(v)==1 else None
 disc=b[code];rate=int(disc[0][2:])/100 if len(disc)==1 and disc[0][1]=='0' else None
 rows.append(dict(id=q['observation_id'],train=q['train_no'],day=q['date'],fs=q['fs'],ts=q['ts'],seat=q['normalized_seat_name'],code=code,raw_blocks=json.dumps(v),discount_blocks=json.dumps(disc),ratio=rate,discount_display=round(rate*10,1) if rate is not None and rate!=1 else None,queryG_amount=amt,queryTicketPrice=q['price'],result='UNRESOLVED' if amt is None else 'EQUAL' if amt==q['price'] else 'DIFFERENT',cid=cid,pid=pid,ctime=S[cid][2],ptime=S[pid][2],corridor_sha=S[cid][3],price_sha=S[pid][3],execution_verified=False))
save('prices',rows)
print(d.sql('select result,count(*),count(ratio),min(ratio),max(ratio) from prices group by all').fetchall())
print(d.sql("select seat,result,count(*) from prices group by all").fetchall())
print(d.sql("select train,fs,ts,seat,raw_blocks,discount_blocks,ratio,queryG_amount,queryTicketPrice from prices where ratio<1 limit 3").fetchall())
print(len(C),sum(bool(l[54]) for l in C.values()))
gt=R/'evidence_pilot/sources/gtfs_data.zip'
t=tables(gt.read_bytes());tr={x['trip_id']:x for x in t['trips.txt']}
st=collections.defaultdict(list)
for x in t['stop_times.txt']:st[x['trip_id']].append(x)
for v in st.values():v.sort(key=lambda r:int(r['stop_sequence']))
stations={x['stop_id']:x['stop_name'] for x in t['stops.txt']}
schedules={(r['train_no'],r['origin_date']):r['snapshot_id'] for r in c.execute("select * from schedule_instances where status='done'")}
pool=[];corr=collections.defaultdict(set)
for day in sorted({k[1] for k in schedules}):
 active=calendar_services(t,datetime.date.fromisoformat(day))
 for tid,x in tr.items():
  if x['service_id'] not in active or (tid,day) not in schedules:continue
  g=st[tid];codes=[v['stop_id'] for v in g]
  options=[e for e in segments[tid,day] if e[2] in codes and e[3] in codes and codes.index(e[2])<codes.index(e[3]) and e[0]!=e[1]]
  if not options:continue
  for e in options:corr[day,e[0],e[1]].add(tid)
  pool.append((day,tid,x['trip_short_name'],options))
save('corridors',[dict(day=k[0],origin=k[1],dest=k[2],services=len(v)) for k,v in sorted(corr.items(),key=lambda i:-len(i[1]))])
bins=collections.defaultdict(list)
for day,tid,name,options in pool:
 e=max(sorted(options),key=lambda x:len(corr[day,x[0],x[1]]))
 bins[day,name[0],e[0],e[1]].append((day,tid,name,e))
for v in bins.values():v.sort(key=lambda x:hashlib.sha256(x[1].encode()).hexdigest())
selected=[];seen=set()
while len(selected)<100:
 prev=len(selected)
 for k in sorted(bins,key=lambda k:(-len(corr[k[0],k[2],k[3]]),k)):
  if len(selected)==100:break
  if bins[k]:
   v=bins[k].pop()
   if v[1] not in seen:selected.append(v);seen.add(v[1])
 assert len(selected)>prev
save('selection',[dict(day=x,train=t,display=n,origin=e[0],dest=e[1],cid=e[-1]) for x,t,n,e in selected])
checks=[];detail=[]
for day,tid,name,e in selected:
 g=st[tid];sid=schedules[tid,day];p,b,at,h=S[sid];a=sorted(b['data'],key=lambda x:int(x['station_no']))
 assert p['depart_date']==day and p['train_no']==tid
 bad=[];compared=0
 if p['from_station_telecode']!=g[0]['stop_id'] or p['to_station_telecode']!=g[-1]['stop_id']:bad.append('ENDPOINT')
 for i in range(max(len(a),len(g))):
  u=a[i] if i<len(a) else {};v=g[i] if i<len(g) else {};n=stations.get(v.get('stop_id'));flags=[]
  if not u or not v:flags.append('MISSING_STOP')
  elif n!=u['station_name']:flags.append('NAME')
  if int(u.get('station_no',-1))!=int(v.get('stop_sequence',-2)):flags.append('SEQ')
  for k,f in [('arrive_time','arrival_time'),('start_time','departure_time')]:
   if (i==0 and k=='arrive_time') or (i==len(g)-1 and k=='start_time'):continue
   if u and v:
    hh,mm,sec=map(int,v[f].split(':'));compared+=1
    if u[k]!=f'{hh%24:02}:{mm:02}' or sec:flags.append(k)
  bad.extend(flags)
  detail.append(dict(train=tid,day=day,position=i+1,gtfs_name=n,official_name=u.get('station_name'),gtfs_arr=v.get('arrival_time'),official_arr=u.get('arrive_time'),gtfs_dep=v.get('departure_time'),official_dep=u.get('start_time'),flags='|'.join(flags)))
 checks.append(dict(train=tid,day=day,gtfs_display=name,official_origin_display=a[0].get('station_train_code'),origin=e[0],dest=e[1],snapshot=sid,sha=h,recorded=at,gtfs_stops=len(g),official_stops=len(a),clock_fields=compared,same_sequence_and_clock=not bad,discrepancies='|'.join(sorted(set(bad))),day_offset_verified=False,upstream_independence='UNPROVEN',actual_operation_verified=False))
save('checks',checks);save('stop_check',detail)
print('pool',len(pool),len(corr),collections.Counter((r['day'],r['gtfs_display'][0]) for r in checks),collections.Counter(r['discrepancies'] for r in checks))
print(d.sql('select count(*),count(distinct (origin,dest)),sum(clock_fields),sum(official_stops),sum((gtfs_display=official_origin_display)::int) from checks').fetchall())
(O/'manifest.json').write_text(json.dumps({str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in [db,gt,quotes,Path(__file__),R/'round7_prices/documents/queryLeftTicket_end_js.js',*O.glob('*.csv'),*O.glob('*.parquet')]},indent=2),encoding='utf8')

