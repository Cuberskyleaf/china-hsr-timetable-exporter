# -*- coding: utf-8 -*-
from pathlib import Path
import datetime,json,hashlib,duckdb,pyarrow as pa,collections,csv,re
from crtds.gtfs import parse_gtfs,tables,calendar_services
from crtds.config import load_config
O=Path('reports/schedule_refresh')
import sys
base=O
p=Path('reports/round6_sources/source_documents/gtfs-20261024-052143.zip') if '--oct' in sys.argv else next(O.glob('gtfs-????????-??????.zip'))
O=base/p.stem
O.mkdir(exist_ok=True)
tag=p.stem;day=datetime.date.fromisoformat(tag[5:13])
raw=p.read_bytes();sha=hashlib.sha256(raw).hexdigest()
assert sha=='b498ed6e7c0c2f1c8828f8939762bdeff67793df63ab6a62debab0c926570076' if '--oct' in sys.argv else sha in (base/'assets.html').read_text(encoding='utf8').split('output_gtfs.zip',1)[1]
cfg=load_config(Path('configs/round3_real.yaml'))
src=cfg.sources['gtfs'].model_copy(update={'source_version':tag})
t=tables(raw);active=calendar_services(t,day)
N=sum(x['service_id'] in active for x in t['trips.txt'])
b,err=parse_gtfs(raw,dict(cfg.gtfs,service_date=str(day),acquired_at=datetime.datetime.fromisoformat(json.loads(Path(str(p)+'.receipt.json').read_bytes())['acquired_at'] if '--oct' in sys.argv else json.loads(Path(str(p)+'.json').read_bytes())['at']).astimezone(datetime.timezone(datetime.timedelta(hours=8))).isoformat()),src)
print(N,len(b.train_services),len(err),str(err[0][2])[:160] if err else '',flush=True)
assert N==len(b.train_services)+len(err)
(O/'quarantine.json').write_text(json.dumps(err,ensure_ascii=False,default=str),encoding='utf8')
d=duckdb.connect()
for name,rr in [('services',b.train_services),('stops',b.train_stops)]:
 a=pa.Table.from_pylist([x.model_dump() for x in rr]);d.execute('create table '+name+' as select * from a')
old=duckdb.connect('crtds_workspace/research_usability/crtds.duckdb',read_only=True)
prior={k.split(':')[-1]:json.loads(v) for k,v in old.execute("select station_id,payload from station_candidates where mapping_version='round5-evidence-audit-v1'").fetchall()}
ref={x['code']:x for x in json.loads(Path('reports/round7_prices/station_map_archive.json').read_bytes())[0]['stations']}
admin=dict(x.split(maxsplit=1) for x in Path('reports/evidence_pilot/sources/admin2025.txt').read_text(encoding='utf8').splitlines() if x.strip())
idx=collections.defaultdict(set)
for k,n in admin.items():
 parent=k[:2]+'0000' if k[:2] in ('11','12','31','50') else k[:4]+'00'
 if parent not in admin or (parent.endswith('0000') and parent[:2] not in ('11','12','31','50')) or '直辖县' in admin[parent]:continue
 for label in [n,n[:-1] if n.endswith(('市','县')) else n]:idx[label].add(parent)
assert any(s['payload']['data'].get('map',{}).get('XWQ')=='广州新塘' for s in map(json.loads,open('reports/round7_prices/response_archive.jsonl',encoding='utf8')) if 'queryG' in s['source'])
rr=[]
for x in b.stations:
 k=x.station_code;n=x.station_name
 if x.station_id.endswith(':UUH/') and n=='徐州东':k='UUH'
 v=prior.get(k,{});r=ref.get(k,{});prev=v.get('city_adcode');group=r.get('city');options=idx.get(group,set());city=None
 if not r or (r['name']!=n and (k,n)!=('XWQ','广州新塘')):reason='CODE_NAME_REVIEW'
 elif len(options)!=1:reason='AMBIGUOUS_OR_MISSING'
 elif prev and prev not in options:reason='CITY_CONFLICT'
 else:city=next(iter(options));reason='RECONFIRMED_CANDIDATE' if prev else 'NEW_CANDIDATE'
 rr.append(dict(station_id=x.station_id,code=k,station_name=n,reference_name=r.get('name'),service_city=group,previous_code=prev,city=city,city_name=admin.get(city),reason=reason,status='PROVISIONAL' if city else 'CONFLICT' if reason=='CITY_CONFLICT' else 'UNMATCHED',admin_version='2025',temporal_validity='UNVERIFIED'))
a=pa.Table.from_pylist(rr);d.execute('create table mapping as select * from a')
d.execute("""create table links as select service_id,stop_sequence::int seq,station_id,city,arrival_datetime arr,departure_datetime dep from stops join mapping using(station_id);
create table pairs as select a.service_id,a.city orig,b.city dest,a.station_id fs,b.station_id ts,epoch(b.arr-a.dep)/60 mins from links a join links b on a.service_id=b.service_id and a.seq<b.seq;
create table instances as select orig,dest,service_id,train_type,case when train_type='P' then 'NUMERIC' when train_type='OTHER' and left(display_code,1) in ('N','V') then left(display_code,1) else train_type end kind,min(mins) mins from pairs join services using(service_id) where orig<>dest group by all;
create table edges as select orig,dest,coalesce(kind,'ALL') category,count(*) frequency,min(mins) shortest,avg(mins) average,count(mins) timed from instances group by grouping sets ((orig,dest,kind),(orig,dest))""")
def output(name,sql):
 q=d.sql(sql);q.write_csv(str(O/(name+'.csv')),header=True);q.write_parquet(str(O/(name+'.parquet')))

output('mapping','select * from mapping order by code')
output('services','select * from services order by train_no')
output('stops','select * from stops order by service_id,stop_sequence::int')
output('cities','select distinct city,city_name from mapping where city is not null order by city')
output('city_od',f"select *,date '{day}' service_date,'{tag}' source_version,'PROVISIONAL' mapping_status,'POTENTIAL' evidence from edges order by category,orig,dest")
output('pending','select code,station_name,service_city,reason,count(distinct service_id) affected from mapping left join stops using(station_id) where city is null group by all order by affected desc')
output('instances','select * from instances order by orig,dest,service_id')
cities=[x[0] for x in d.sql('select distinct city from mapping where city is not null order by city').fetchall()]
stats={}
for kind, in d.sql('select distinct category from edges order by category').fetchall():
 rows=d.execute('select orig,dest,frequency,shortest,average from edges where category=?',[kind]).fetchall()
 stats[kind]=[len(rows),sum(x[2] for x in rows)]
 for i,key in enumerate(['frequency','min_minutes','mean_minutes'],2):
  vals={(x[0],x[1]):x[i] for x in rows}
  f=O/f'{day}_{kind}_{key}.csv'
  with f.open('w',encoding='utf-8-sig',newline='') as h:
   w=csv.writer(h);w.writerow(['origin_city']+cities)
   for u in cities:w.writerow([u]+[vals.get((u,v)) for v in cities])
  with f.open(encoding='utf-8-sig') as h:
   m=csv.reader(h);next(m);assert {(r[0],v):float(x) for r in m for v,x in zip(cities,r[1:]) if x}=={k:v for k,v in vals.items() if v is not None}
assert sum(n[1] for k,n in stats.items() if k!='ALL')==stats['ALL'][1]
assert d.sql('select count(*) from pairs').fetchone()[0]==d.sql('select sum(n*(n-1)//2) from (select count(*) n from stops group by service_id)').fetchone()[0]
summary=dict(tag=tag,sha256=sha,day=str(day),feed_trips=len(t['trips.txt']),calendar=N,accepted=len(b.train_services),quarantine=len(err),stops=len(b.train_stops),stations=len(rr),mapping=dict(collections.Counter(x['reason'] for x in rr)),cities=len(cities),types=d.sql('select train_type,count(*) from services group by all').fetchall(),pairs_total_missing_intra=d.sql('select count(*),count(*) filter(orig is null or dest is null),count(*) filter(orig=dest) from pairs').fetchone(),participating_services=d.sql('select count(distinct service_id) from instances').fetchone()[0],pairs_and_frequency=stats)
summary['raw_active_types']=dict(collections.Counter(x['trip_short_name'][0] for x in t['trips.txt'] if x['service_id'] in active))
summary['active_cities']=d.sql('select count(*) from (select orig from instances union select dest from instances)').fetchone()[0]
summary['issues']=dict(collections.Counter(x[2].splitlines()[1][:70] for x in err))
print(summary);(O/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf8')



