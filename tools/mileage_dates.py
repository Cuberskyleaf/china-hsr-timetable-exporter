# -*- coding: utf-8 -*-
from pathlib import Path
import duckdb,json,hashlib,datetime
o=Path('reports/mileage_dates');p=o.parent/'mileage/review.parquet'
d=duckdb.connect();d.read_parquet(str(p)).create_view('raw')
d.execute("""create view q as select *, 'HISTORICAL_VERSION_UNCONFIRMED' fare_table_status,'NO_DATED_OPERATION_RECORD' actual_route_status from raw where reason='REFERENCE_ONLY'""")
assert d.sql("select count(*),count(distinct observation_id),count(distinct sid),count(actual_rail_km),count(fare_km),min(day),max(day) from q").fetchone()==(3986,3986,1390,0,0,'2026-10-21','2026-10-21')
for n,sql in [('review','select * from q order by observation_id'),('pairs',"""select line,fs,ts,reference_km,count(*) n,count(distinct sid) segments,count(distinct train_no) trains,min(pattern) example from q group by all order by n desc"""),('trains',"""select train_no,planned_origin_date,string_agg(distinct train_display_code,',') codes,string_agg(distinct line,',') corridors,count(*) n,count(distinct sid) segments,min(local_schedule_snapshot_id) schedule from q group by train_no,planned_origin_date order by n desc,train_no""")]:
 t=d.sql(sql);t.write_csv(str(o/(n+'.csv')),header=True);t.write_parquet(str(o/(n+'.parquet')))
 print(n,t.count('*').fetchone(),t.limit(3).fetchall() if n!='review' else '')
print(d.sql("select line,count(distinct train_no),count(distinct reference_km),min(reference_km),max(reference_km) from q group by line").fetchall())
print(d.sql("select sum(n) from (select count(*) n from q group by train_no,planned_origin_date order by n desc limit 10)").fetchall())
(o/'manifest.json').write_text(json.dumps(dict(generated=datetime.datetime.now(datetime.timezone.utc).isoformat(),sha256={str(f):hashlib.sha256(f.read_bytes()).hexdigest() for f in [p,Path(__file__)]+list(o.iterdir()) if f.name!='manifest.json'}),ensure_ascii=False,indent=2),encoding='utf8')
