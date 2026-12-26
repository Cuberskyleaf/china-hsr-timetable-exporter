# -*- coding: utf-8 -*-
from pathlib import Path
import duckdb,json,hashlib,csv
o=Path('reports/quote_validation');d=duckdb.connect()
for n in ['checks','prices','raw_fields','stop_check','corridors','selection']:d.read_parquet(str(o/(n+'.parquet'))).create_view(n)
def save(n,sql):
 t=d.sql(sql);t.write_csv(str(o/(n+'.csv')),header=True);t.write_parquet(str(o/(n+'.parquet')))
save('exceptions',"""select p.*,r.yp_info_new,r.seat_discount_info,case when result='DIFFERENT' then 'DIFFERENT_TIMES_DIFFERENT_AMOUNTS' when code='6' then 'CHECK_A_VS_A6' else 'NO_CORRESPONDING_SEAT_BLOCK' end reason from prices p join raw_fields r using(cid,train,fs,ts) where result<>'EQUAL'""")
save('seat_summary','select seat,result,count(*) n,count(ratio) rate_observed from prices group by all order by 1,2')
save('review100',"""select c.*,s.cid,s.origin as selected_from,s.dest as selected_to,case discrepancies when '' then 'RAW_MATCH' when 'NAME' then 'WHITESPACE_ONLY' when 'SEQ' then 'SEQUENCE_NUMBER_DIFF' else 'REVIEW' end review,'UNVERIFIED' independent_status from checks c join selection s using(train,day)""")
save('priority',"""select c.*,coalesce(a.sampled,0) sampled from corridors c left join (select day,origin,dest,count(*) sampled from selection group by all) a using(day,origin,dest) order by services desc,day,origin,dest""")
print(d.sql("select * from priority limit 5").fetchall() if False else (o/'priority.csv').read_text(encoding='utf-8-sig')[:180])
assert d.sql("select count(*),count(distinct train),sum(clock_fields) from checks").fetchone()==(100,100,1940)
assert d.sql("select count(*) from stop_check where flags like '%NAME%' and replace(official_name,' ','')<>gtfs_name").fetchone()[0]==0
assert d.sql("select count(*),count(distinct id) from prices").fetchone()==(22538,22538)
assert d.sql("select count(*) from prices where ratio is not null and (ratio<=0 or ratio>1)").fetchone()[0]==0
for f in o.glob('*.parquet'):
 with f.with_suffix('.csv').open(encoding='utf-8-sig',newline='') as h:assert sum(1 for _ in csv.DictReader(h))==d.read_parquet(str(f)).count('*').fetchone()[0]
a=json.loads((o/'manifest.json').read_bytes())
for f in [Path(__file__),*o.glob('*.csv'),*o.glob('*.parquet'),*o.glob('*.md')]:a[str(f)]=hashlib.sha256(f.read_bytes()).hexdigest()
(o/'manifest.json').write_text(json.dumps(a,indent=2),encoding='utf8')
