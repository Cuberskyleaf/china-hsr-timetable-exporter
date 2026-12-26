from pathlib import Path
import duckdb,json,hashlib
o=Path('reports/round8_recheck')
d=duckdb.connect()
d.read_parquet(str(o/'review.parquet')).create_view('r')
d.read_parquet('reports/round8_quotes/historical_quotes_22538.parquet').create_view('q')
for name,cond,n in [('origin_5927',"review='ORIGIN'",5927),('restored_1488',"r.local_schedule_status='NO_SAME_DATE_SCHEDULE'",1488)]:
 t=d.sql("select q.* exclude(od_matched,revalidated_match_status,validated_duration_minutes,boarding_date_confirmed),r.review,r.code_basis,r.stop_names,r.schedule_sha256,r.source_duration_minutes,r.request_minus_origin_days,'r8-recheck-v1' as revision from q join r using(observation_id) where "+cond)
 t.write_parquet(str(o/(name+'.parquet')))
 t.write_csv(str(o/(name+'.csv')),header=True)
 for ext in ('csv','parquet'):
  assert d.sql(f"select count(distinct observation_id) from 'reports/round8_recheck/{name}.{ext}'").fetchone()[0]==n
p=o/'receipt.json'
a=json.loads(p.read_bytes())
a['outputs']={x.name:hashlib.sha256(x.read_bytes()).hexdigest() for x in o.iterdir() if x!=p}
p.write_text(json.dumps(a,ensure_ascii=False,indent=2),encoding='utf8')
