# -*- coding: utf-8 -*-
from pathlib import Path
import sqlite3,json,zlib,hashlib,duckdb,collections,re,csv
from datetime import date,datetime,timezone
from crtds.gtfs import tables,calendar_services
from crtds.exporters import write_table
R=Path(__file__).resolve().parents[1];O=R/'reports/round8_dates';O.mkdir(exist_ok=True)
db=R/'reports/round7_prices/legacy_copy.sqlite'
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
assert sha(db)==json.loads((db.parent/'copy_receipt.json').read_bytes())['copy_sha256']
c=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
S={};edges=collections.defaultdict(list)
maps={}
for row in c.execute('select * from station_maps'):
 raw=zlib.decompress(row['payload'])
 assert hashlib.sha256(raw).hexdigest()==row['id']
 maps.update({v['code']:v['name'] for v in json.loads(raw)})
for r in c.execute('select * from response_snapshots'):
 raw=zlib.decompress(r['payload']);assert hashlib.sha256(raw).hexdigest()==r['sha256']
 p=json.loads(r['params']);b=json.loads(raw)['data'];S[r['id']]=(p,b)
 if 'queryG' in r['source']:
  for line in b['result']:
   l=line.split('|')
   if len(l)>17 and l[16].isdigit() and l[17].isdigit():edges[l[2],l[13]].append((l,r['id']))
def m(t):
 h,v=map(int,t.split(':')[:2]);assert 0<=v<60
 return 60*h+v
d=duckdb.connect()
inputs=[R/'reports/round8_recheck/review.parquet',R/'reports/round8_quotes/historical_quotes_22538.parquet']
for n,p in zip(['r','q'],inputs):d.read_parquet(str(p)).create_view(n)
cur=d.sql("select q.* from q join r using(observation_id) where review='INTERMEDIATE_REQUEST_DATE' order by snapshot_id,observation_id")
rows=[dict(zip(cur.columns,v)) for v in cur.fetchall()]
assert len(rows)==16611
feeds=[R/'reports/evidence_pilot/sources/gtfs_data.zip',R/'reports/round6_sources/source_documents/gtfs-20261024-052143.zip']
groups=[]
for path in feeds:
 data=tables(path.read_bytes());idx=collections.defaultdict(list)
 for x in data['stop_times.txt']:idx[x['trip_id']].append(x)
 service={x['trip_id']:x['service_id'] for x in data['trips.txt']}
 active={day:calendar_services(data,date.fromisoformat(day)) for day in {x['planned_origin_date'] for x in rows}}
 groups.append((service,active,idx))
results=[];cache={}
for q in rows:
 pid=q['snapshot_id']
 if pid not in cache:
  sid=q['local_schedule_snapshot_id'];cid=q['corridor_snapshot_id'];sp,sb=S[sid];pp,pb=S[pid];cp,cb=S[cid]
  tid=q['train_no'];orig=q['planned_origin_date'];day=q['date'];off=(date.fromisoformat(day)-date.fromisoformat(orig)).days
  assert sp['train_no']==tid==pp['train_no']==pb['train_no'] and cp['leftTicketDTO.train_date']==pp['train_date']==day and sp['depart_date']==orig
  st=sorted(sb['data'],key=lambda x:int(x['station_no']))
  pos={int(x['station_no']):k for k,x in enumerate(st,1)};assert len(pos)==len(st) and pos.get(1)==1
  i=pos[int(pp['from_station_no'])];j=pos[int(pp['to_station_no'])];assert 1<i<j<=len(st)
  clocks=[m(st[0]['start_time'])];arr={};dep={1:0};roll=[]
  for k,x in enumerate(st[1:],2):
   for field,target in [('arrive_time',arr),('start_time',dep)]:
    if field=='start_time' and k==len(st):continue
    val=m(x[field]);target[k]=len(clocks)
    if val<clocks[-1]:roll.append(str(k)+field)
    clocks.append(val)
  low=[0]
  for a,b in zip(clocks,clocks[1:]):low.append(low[-1]+(b-a)%1440)
  lower=(clocks[0]+low[dep[i]])//1440
  fixed=set();bad=[];anchor=[];target=[]
  for l,eid in edges[tid,orig.replace('-','')]:
   u,v=pos.get(int(l[16])),pos.get(int(l[17]))
   if not (u in dep and v in arr and u<v and l[4]==sp['from_station_telecode'] and l[5]==sp['to_station_telecode'] and l[8]==st[u-1]['start_time'] and l[9]==st[v-1]['arrive_time']):continue
   if any(st[k-1]['station_name'] not in (maps.get(code),S[eid][1]['map'].get(code)) for k,code in [(u,l[6]),(v,l[7])]):continue
   extra=m(l[10])-(low[arr[v]]-low[dep[u]])
   if eid==cid and u==i and v==j and l[6:8]==[q['fs'],q['ts']]:target.append(l)
   if extra<0 or extra%1440:bad.append(eid)
   if extra==0 and u<i:
    fixed.update(range(dep[u],min(arr[v],dep[i])));anchor.append(f'{eid}/{l[16]}-{l[17]}/{l[10]}')
  assert len(target)==1
  # An exact dwell duration can close the arrival-to-departure gap.
  for k in range(2,i+1):
   wait=st[k-1].get('stopover_time','')
   if re.fullmatch(r'\d+分钟',wait) and int(wait[:-2])==low[dep[k]]-low[arr[k]]:fixed.add(arr[k])
  missing=set(range(dep[i]))-fixed
  status='CONFLICT' if bad or lower>off or (not missing and lower!=off) else ('DURATION_ANCHORED' if not missing and max(pos)==len(st) else 'MINIMUM_ONLY')
  refs=[]
  for services,active,idx in groups:
   if services.get(tid) not in active[orig]:refs.append('NO_ACTIVE_TRIP');continue
   seq=sorted(idx[tid],key=lambda x:int(x['stop_sequence']))
   if len(seq)!=len(st) or seq[0]['stop_id']!=sp['from_station_telecode'] or seq[-1]['stop_id']!=sp['to_station_telecode'] or seq[i-1]['stop_id']!=q['fs'] or seq[j-1]['stop_id']!=q['ts']:refs.append('STRUCTURE_DIFF');continue
   times=[m(seq[0]['departure_time'])]
   for k,x in enumerate(seq[1:],2):
    times.append(m(x['arrival_time']))
    if k<len(seq):times.append(m(x['departure_time']))
   if times!=sorted(times) or [t%1440 for t in times]!=clocks or any(not x[f].endswith(':00') for x in seq for f in ['arrival_time','departure_time']):refs.append('CLOCK_OR_ORDER_DIFF');continue
   refs.append('AGREES' if times[0]<1440 and times[dep[i]]//1440==off and times[arr[j]]-times[dep[i]]==m(target[0][10]) else 'OFFSET_OR_DURATION_DIFF')
  cache[pid]=dict(train_no=tid,display=q['train_display_code'],fs=q['fs'],ts=q['ts'],origin_date=orig,requested_day=day,request_offset=off,minimum_offset=lower,departure=st[i-1]['start_time'],arrival=st[j-1]['arrive_time'],duration=target[0][10],from_seq=pp['from_station_no'],to_seq=pp['to_station_no'],sequence_gap=max(pos)!=len(st),schedule_id=sid,corridor_id=cid,price_id=pid,rollovers_before_departure='|'.join(roll[:lower]),anchor_intervals='|'.join(sorted(set(anchor))),unbounded_steps=len(missing),conflict_ids=str(bad),local_status=status,confirmed_offset=lower if status=='DURATION_ANCHORED' else None,gtfs12=refs[0],gtfs24=refs[1])
 results.append(dict(observation_id=q['observation_id'],**cache[pid]))
for name,rr in [('detail',results),('intervals',list(cache.values())),('overnight',[x for x in results if x['request_offset']]),('anchored',[x for x in results if x['local_status']=='DURATION_ANCHORED'])]:
 for fmt in ['csv','parquet']:write_table(O/(name+'.'+fmt),rr,list(results[0]))
d.read_parquet(str(O/'detail.parquet')).create_view('v')
print(d.sql('select local_status,request_offset,minimum_offset,gtfs12,gtfs24,count(*),count(distinct price_id) from v group by all order by 6 desc').fetchall())
print(d.sql('select distinct display,departure,arrival,duration,rollovers_before_departure from v where request_offset=1').fetchall())
assert d.sql('select count(distinct observation_id) from v').fetchone()[0]==16611
for f in O.glob('*.parquet'):
 with f.with_suffix('.csv').open(encoding='utf-8-sig',newline='') as stream:assert sum(1 for _ in csv.DictReader(stream))==d.read_parquet(str(f)).count('*').fetchone()[0]
(O/'manifest.json').write_text(json.dumps(dict(time=datetime.now(timezone.utc).isoformat(),hashes={str(p):sha(p) for p in inputs+feeds+[db,Path(__file__)]+list(O.glob('*.csv'))+list(O.glob('*.parquet'))}),indent=2,ensure_ascii=False),encoding='utf8')


