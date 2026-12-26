# -*- coding: utf-8 -*-
from pathlib import Path
import duckdb,collections,json,hashlib,zipfile,csv,io,datetime
from crtds.gtfs import tables,calendar_services
R=Path(__file__).resolve().parents[1]/'reports'
O=R/'path_review';O.mkdir(exist_ok=True)
D=duckdb.connect()
files=[R/'quote_duration_v1/quotes.parquet',R/'quote_duration_v1/stop_patterns.parquet',R/'round7_prices/response_archive.jsonl',R/'round7_prices/station_map_archive.json',R/'evidence_pilot/sources/gtfs_data.zip',R/'round6_sources/source_documents/gtfs-20261024-052143.zip']
for p,n in zip(files,['q','paths']):D.read_parquet(str(p)).create_view(n)
ss={};fields=collections.Counter();widths=collections.Counter()
for s in map(json.loads,files[2].open(encoding='utf8')):
 b=s['payload']['data']
 if 'queryByTrainNo' in s['source']:
  ss[s['id']]=sorted(b.get('data',[]),key=lambda x:int(x['station_no']))
  for x in ss[s['id']]:fields.update(x.keys())
 elif 'queryG' in s['source']:widths.update(len(x.split('|')) for x in b['result'])
print(fields,widths)
names={x['code']:x['name'] for a in json.loads(files[3].read_bytes()) for x in a['stations']}
rows=D.sql('select distinct sid,train_no,planned_origin_date,fs,ts,local_schedule_snapshot_id,request_from_sequence,request_to_sequence,minutes from q').fetchall()
assert len(rows)==4122
def mins(t):
 h,m,s=map(int,t.split(':'));assert s==0
 return h*60+m
data={}
for tag,p in zip(['old','new'],files[4:]):
 t=tables(p.read_bytes());tr={x['trip_id']:x for x in t['trips.txt']};st=collections.defaultdict(list)
 for x in t['stop_times.txt']:st[x['trip_id']].append(x)
 active={day:calendar_services(t,datetime.date.fromisoformat(day)) for day in set(v[2] for v in rows)}
 for sid,tid,day,f,to,ss_id,i,j,dur in rows:
  a=ss[ss_id];g=sorted(st[tid],key=lambda x:int(x['stop_sequence']));trip=tr.get(tid,{})
  sh=trip.get('shape_id','');status='NO_ACTIVE_TRIP'
  if trip.get('service_id') in active[day]:
   status='STOP_DIFF'
   if len(a)==len(g) and all(names.get(y['stop_id'])==x['station_name'] or (y['stop_id']=='XWQ' and x['station_name']=='广州新塘') for x,y in zip(a,g)):
    u,v=[next(k for k,x in enumerate(a) if int(x['station_no'])==int(z)) for z in (i,j)]
    clocks=[mins(y[k]) for y in g for k in ('arrival_time','departure_time')]
    status='TIME_OR_SECTION_DIFF'
    if g[u]['stop_id']==f and g[v]['stop_id']==to and clocks==sorted(clocks) and clocks[2*u+1]<1440 and clocks[2*v]-clocks[2*u+1]==dur and all(x[k] in ('----',f'{(mins(y[h])//60)%24:02}:{mins(y[h])%60:02}') for x,y in zip(a,g) for k,h in [('start_time','departure_time'),('arrive_time','arrival_time')]):
     status='MATCH' if sh else 'NO_SHAPE'
  data.setdefault(sid,[]).extend([status,sh])
 print(tag,collections.Counter(v[-2] for v in data.values()),len(set(v[-1] for v in data.values() if v[-2]=='MATCH')))
D.execute('create table audit(sid bigint,old_status varchar,old_shape varchar,new_status varchar,new_shape varchar)')
D.executemany('insert into audit values (?,?,?,?,?)',[(k,*v) for k,v in data.items()])
D.execute("create view sample as select q.*,pattern,audit.* exclude(sid),null::double actual_rail_km,null::double fare_km from q join paths using(sid) join audit using(sid)")
def out(name,sql):
 t=D.sql(sql)
 t.write_csv(str(O/(name+'.csv')),header=True);t.write_parquet(str(O/(name+'.parquet')))
out('review','select * from sample order by observation_id')
out('counts','select region,old_status,new_status,count(*) n,count(distinct sid) intervals from sample group by all')
print((O/'counts.csv').read_text(encoding='utf8'))
geom=[]
for n,p in zip([0,2],files[4:]):
 wanted={v[n+1] for v in data.values() if v[n]=='MATCH'}
 hashes={};cnt=collections.Counter()
 with zipfile.ZipFile(p) as z:
  reader=csv.reader(io.TextIOWrapper(z.open('shapes.txt'),encoding='utf-8-sig'))
  assert next(reader)==['shape_id','shape_pt_lat','shape_pt_lon','shape_pt_sequence']
  for k,x,y,j in reader:
   if k not in wanted:continue
   cnt[k]+=1
   assert int(j)==cnt[k]
   if k not in hashes:hashes[k]=hashlib.sha256()
   hashes[k].update(f'{x},{y}|'.encode())
 geom.append({k:h.hexdigest() for k,h in hashes.items() if cnt[k]>1})
D.execute('create table shapes(sid bigint,h1 varchar,h2 varchar)')
D.executemany('insert into shapes values (?,?,?)',[(k,geom[0].get(a) if x=='MATCH' else None,geom[1].get(b) if y=='MATCH' else None) for k,(x,a,y,b) in data.items()])
D.execute('create view final as select * from sample join shapes using(sid)')
out('review','select * from final order by observation_id')
print(D.sql('select region,count(*),count(coalesce(h1,h2)),count(*) filter(h1=h2),count(*) filter(h1<>h2) from final group by all').fetchall())
out('models',"""with stacked as (select *, 'both' as scope,h1 as pathkey from final where h1=h2 union all select *,'old',h1 from final where h1 is not null union all select *,'new',h2 from final where h2 is not null),
groups as (select scope,region,day,seat,fs,ts,kind,pattern,case when control then pathkey else '' end as shape,control,count(*) n,count(distinct price) np,regr_sxx(price,minutes) xx,regr_sxy(price,minutes) xy from stacked cross join (values(true),(false)) v(control) group by all)
select scope,region,day,seat,control,sum(n) total,sum(if(xx>0,n,0)) usable,count(*) filter(xx>0) groups_used,count(*) filter(xx>0 and np>1) varying_both,round(10*sum(xy)/nullif(sum(xx),0),4) slope10,round(max(xx)/nullif(sum(xx),0),4) max_weight from groups group by all order by 1,2,4,5""")
print(D.sql("select * from read_parquet(?) where seat in ('一等座','二等座','商务座') and (scope='both' or control)",params=[str(O/'models.parquet')]).fetchall())
assert D.read_parquet(str(O/'review.parquet')).aggregate('count(distinct observation_id)').fetchone()[0]==13177
(O/'manifest.json').write_text(json.dumps({str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in files+[Path(__file__)]+list(O.glob('*.csv'))+list(O.glob('*.parquet'))},ensure_ascii=False,indent=2),encoding='utf8')
