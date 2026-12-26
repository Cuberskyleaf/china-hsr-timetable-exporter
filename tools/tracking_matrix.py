# -*- coding: utf-8 -*-
from pathlib import Path
import datetime,json,hashlib,duckdb,pyarrow as pa,collections,csv,re
from crtds.gtfs import parse_gtfs,tables,calendar_services
from crtds.config import load_config
O=Path('reports/schedule_refresh')
import sys
base=O
p=Path('reports/round6_sources/source_documents/gtfs-20261024-052143.zip') if '--oct' in sys.argv else next(O.glob('gtfs-????????-??????.zip'))
tag=p.stem
day=datetime.date.fromisoformat(tag[5:13])
if '--day' in sys.argv:
 day=datetime.date.fromisoformat(sys.argv[sys.argv.index('--day')+1])
out_name=tag if day==datetime.date.fromisoformat(tag[5:13]) else f"{tag}_d{day.strftime('%Y%m%d')}"
O=Path('reports/gtfs_tracking')/out_name
O.mkdir(exist_ok=True)
regime='pre_20261125' if day<datetime.date(2026,11,25) else ('20261125_20261227' if day<datetime.date(2026,12,28) else 'post_20261228')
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
from gtfs_mapping import station_mapping, build_tables
rr=station_mapping(b.stations,Path.cwd())
build_tables(d,rr,regime)
def output(name,sql):
 q=d.sql(sql);q.write_csv(str(O/(name+'.csv')),header=True);q.write_parquet(str(O/(name+'.parquet')))

output('mapping','select * from mapping order by code')
output('services','select * from services order by train_no')
output('stops','select * from stops order by service_id,stop_sequence::int')
output('cities','select distinct city,city_name from mapping where city is not null order by city')
output('city_od',f"select *,date '{day}' service_date,'{tag}' source_version,'{regime}' renumbering_regime,'PROVISIONAL' mapping_status,'POTENTIAL' evidence from edges order by category,orig,dest")
output('city_od_macro',f"select *,date '{day}' service_date,'{tag}' source_version,'{regime}' renumbering_regime,'PROVISIONAL' mapping_status,'POTENTIAL' evidence from macro_edges order by macro_class,orig,dest")
output('additions','select * from mapping where old_city is null and city is not null order by code')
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
macro_stats={}
for mc, in d.sql("select distinct macro_class from macro_edges where macro_class<>'ALL' order by macro_class").fetchall():
 rows=d.execute('select orig,dest,frequency,shortest,average from macro_edges where macro_class=?',[mc]).fetchall()
 macro_stats[mc]=[len(rows),sum(x[2] for x in rows)]
 for i,key in enumerate(['frequency','min_minutes','mean_minutes'],2):
  vals={(x[0],x[1]):x[i] for x in rows}
  f=O/f'{day}_MACRO_{mc}_{key}.csv'
  with f.open('w',encoding='utf-8-sig',newline='') as h:
   w=csv.writer(h);w.writerow(['origin_city']+cities)
   for u in cities:w.writerow([u]+[vals.get((u,v)) for v in cities])
assert sum(n[1] for k,n in stats.items() if k!='ALL')==stats['ALL'][1]
assert sum(n[1] for n in macro_stats.values())==stats['ALL'][1]
assert d.sql('select count(*) from pairs').fetchone()[0]==d.sql('select sum(n*(n-1)//2) from (select count(*) n from stops group by service_id)').fetchone()[0]
summary=dict(tag=tag,sha256=sha,day=str(day),regime=regime,feed_trips=len(t['trips.txt']),calendar=N,accepted=len(b.train_services),quarantine=len(err),stops=len(b.train_stops),stations=len(rr),mapping=dict(collections.Counter(x['reason'] for x in rr)),cities=len(cities),types=d.sql('select train_type,count(*) from services group by all').fetchall(),pairs_total_missing_intra=d.sql('select count(*),count(*) filter(orig is null or dest is null),count(*) filter(orig=dest) from pairs').fetchone(),participating_services=d.sql('select count(distinct service_id) from instances').fetchone()[0],pairs_and_frequency=stats,macro_pairs_and_frequency=macro_stats)
summary['raw_active_types']=dict(collections.Counter(x['trip_short_name'][0] for x in t['trips.txt'] if x['service_id'] in active))
summary['active_cities']=d.sql('select count(*) from (select orig from instances union select dest from instances)').fetchone()[0]
summary['issues']=dict(collections.Counter(x[2].splitlines()[1][:70] for x in err))
print(summary);(O/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf8')



