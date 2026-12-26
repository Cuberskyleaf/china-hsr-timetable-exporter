# -*- coding: utf-8 -*-
from pathlib import Path
import duckdb,json,collections
R=Path('reports');o=R/'seat_followup';d=duckdb.connect()
for n in ['review100','prices','priority']:d.read_parquet(str(R/'quote_validation'/(n+'.parquet'))).create_view(n)
print(d.sql('select * from review100 limit 1').columns)
d.read_parquet(str(R/'round8_quotes/historical_quotes_22538.parquet')).create_view('q')
d.execute("""create view pilot as select r.origin,r.dest,r.train,r.gtfs_display,r.day as origin_day,r.snapshot,r.official_stops,r.clock_fields,p.* exclude(train),q.local_departure_clock,q.local_arrival_clock,q.corridor_duration from review100 r join prices p on p.cid=r.cid and p.train=r.train join q on p.id=q.observation_id and q.local_schedule_snapshot_id=r.snapshot and q.origin_service_city=r.origin and q.destination_service_city=r.dest where r.review='RAW_MATCH' and r.day='2026-10-21' and (r.origin,r.dest) in (('深圳','广州'),('广州','深圳'),('惠州','深圳'),('深圳','惠州'))""")
t=d.sql('select * from pilot order by origin,dest,train,pid,seat')
t.write_csv(str(o/'pilot.csv'),header=True)
t.write_parquet(str(o/'pilot.parquet'))
print(d.sql("select origin,dest,count(distinct train),count(distinct pid),count(*),count(ratio),count(*) filter(result='EQUAL') from pilot group by all").fetchall())
print(d.sql('select count(distinct train),count(*) from pilot').fetchall())

