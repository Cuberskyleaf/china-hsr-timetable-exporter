# -*- coding: utf-8 -*-
from pathlib import Path
import duckdb,hashlib,json,datetime
R=Path(__file__).resolve().parents[1]/'reports'
O=R/'quote_duration_v1';O.mkdir(exist_ok=True)
d=duckdb.connect()
files=[R/'round8_recheck/origin_5927.parquet',R/'round8_dates/conservative.parquet',R/'round8_quotes/historical_quotes_22538.parquet']
for n,p in zip('abq',files):d.read_parquet(str(p)).create_view(n)
def export(name,sql):
 t=d.sql(sql)
 for ext in ['csv','parquet']:
  p=str(O/(name+'.'+ext))
  if ext=='csv':t.write_csv(p,header=True)
  else:t.write_parquet(p)
  assert d.sql(f"select count(*) from '{p}'").fetchone()==t.count('*').fetchone()
d.execute("""create view selected as select observation_id,train_no,fs,ts,date as day,price,normalized_seat_name as seat,snapshot_id as sid,source_duration_minutes as minutes,'ORIGIN' as basis from a
union all select observation_id,train_no,fs,ts,requested_day,price,normalized_seat_name,price_id,confirmed_offset*0+cast(split_part(duration,':',1) as int)*60+cast(split_part(duration,':',2) as int),'INTERMEDIATE_ANCHORED' from b where confirmed_offset=0 and local_status='DURATION_ANCHORED'""".replace('confirmed_offset*0+',''))
d.execute("""create view sample as select s.*,q.train_display_code,q.train_type as kind,q.origin_service_city as city_from,q.destination_service_city as city_to,
case when '上海' in (city_from,city_to) then '沪粤双向' else '广东省内' end as region,q.planned_origin_date,q.local_departure_clock,q.local_arrival_clock,q.normalized_seat_code,q.currency,q.price_semantic_status,q.execution_fare,q.ticket_saleability,q.snapshot_recorded_at,q.source_url,q.response_sha256,q.corridor_snapshot_id,q.local_schedule_snapshot_id,q.request_from_sequence,q.request_to_sequence,q.data_version as source_version
from selected s join q using(observation_id,train_no,fs,ts,price) where q.date=s.day and q.snapshot_id=s.sid and s.seat=q.normalized_seat_name and q.price_semantic_status='QUOTED_FARE_UNKNOWN_TYPE' and q.execution_fare is null and q.ticket_saleability is null and minutes>0 and minutes=cast(split_part(q.corridor_duration,':',1) as int)*60+cast(split_part(q.corridor_duration,':',2) as int)""")
assert d.sql('select count(*),count(distinct observation_id) from sample').fetchone()==(13177,13177)
assert not d.sql('select 1 from sample group by train_no,day,fs,ts,seat having count(*)>1').fetchall()
export('quotes','select * from sample order by observation_id')
export('coverage',"""select region,day,kind,seat,count(*) n,count(distinct (fs,ts)) pairs,median(minutes) median_minutes,median(price) median_quote,quantile_cont(price,.25) q25,quantile_cont(price,.75) q75 from sample group by all order by 1,2,3,4""")
d.execute("""create view cells as select region,day,kind,seat,fs,ts,count(*) n,count(distinct minutes) durations,count(distinct price) prices, regr_sxx(price,minutes) xx,regr_sxy(price,minutes) xy,regr_syy(price,minutes) yy, min(minutes) shortest,max(minutes) longest from sample group by all""")
export('cells','select * from cells order by 1,2,3,4,5,6')
for name,keys in [('within','region,day,seat'),('by_type','region,day,seat,kind')]:
 sql=f"""with stats as (select {keys},sum(n) total,count(*) filter(durations>1) informative_groups,sum(if(durations>1,n,0)) usable,count(*) filter(durations>1 and prices>1) varying_both,
  round(10*sum(xy)/nullif(sum(xx),0),3) yuan_per_10min,round(sum(xy)/nullif(sqrt(sum(xx)*sum(yy)),0),4) within_r,round(max(xx)/nullif(sum(xx),0),4) max_weight,
  round(10*sum(xy) filter(n>=3)/nullif(sum(xx) filter(n>=3),0),3) min3_slope,
  round(10*sum(xy/nullif(xx,0)) /nullif(count(*) filter(durations>1),0),3) equal_group_slope from cells group by all),
  raw as (select {keys},round(10*regr_sxy(price,minutes)/nullif(regr_sxx(price,minutes),0),3) raw_slope from sample group by all)
 select * from stats join raw using({keys}) order by 1,2,3"""
 export(name,sql)
export('paired',"""select x.region,x.day,x.kind,x.seat seat_a,y.seat seat_b,count(*) pairs,median(x.price-y.price) median_gap,median(x.price/y.price) median_ratio from sample x join sample y using(sid,train_no,fs,ts,day) where (x.seat,y.seat) in (('一等座','二等座'),('二等座','无座'),('商务座','二等座'),('一等卧','二等卧')) group by all order by 1,2,3,4""")
import sqlite3,zlib
db=R/'round7_prices/legacy_copy.sqlite'
files.append(db)
c=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)
st={}
for sid,payload,h in c.execute("select id,payload,sha256 from response_snapshots where source like '%queryByTrainNo'"):
 raw=zlib.decompress(payload)
 assert hashlib.sha256(raw).hexdigest()==h
 st[sid]=sorted((int(x['station_no']),x['station_name']) for x in json.loads(raw)['data']['data'])
d.execute('create table paths(sid bigint,pattern varchar)')
paths=[]
for sid,ss,i,j in d.sql('select distinct sid,local_schedule_snapshot_id,request_from_sequence,request_to_sequence from sample').fetchall():
 v=[n for k,n in st[ss] if int(i)<=k<=int(j)]
 assert len(v)>=2
 paths.append((sid,'→'.join(v)))
d.executemany('insert into paths values (?,?)',paths)
assert len(paths)==4122
export('stop_patterns','select * from paths order by sid')
export('sensitivity',"""with groups as (select region,day,kind,seat,fs,ts,pattern,count(*) n,regr_sxx(price,minutes) xx,regr_sxy(price,minutes) xy from sample join paths using(sid) group by all)
select region,day,seat,sum(if(xx>0,n,0)) usable,count(*) filter(xx>0) groups_used,round(10*sum(xy)/nullif(sum(xx),0),3) same_stops_slope from groups group by all order by 1,2,3""")
print((O/'sensitivity.csv').read_text(encoding='utf8'))
print(d.sql('select region,day,count(*),count(distinct sid),count(distinct (fs,ts)),count(distinct train_no),count(distinct (city_from,city_to)) from sample group by all').fetchall())
print((O/'within.csv').read_text(encoding='utf8'))
print(d.sql("select * from read_csv_auto(?) where seat='二等座'",params=[str(O/'by_type.csv')]).fetchall())
print(d.sql("select region,kind,seat,count(*) from sample where seat='二等座' group by all").fetchall())
print(d.sql("select region,fs,ts,kind,n,shortest,longest,prices from cells where seat='二等座' order by xx desc limit 4").fetchall())
(O/'manifest.json').write_text(json.dumps(dict(generated=datetime.datetime.now(datetime.timezone.utc).isoformat(),version='quote_duration_v1',hashes={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in files+[Path(__file__)]+list(O.glob('*.csv'))+list(O.glob('*.parquet'))}),ensure_ascii=False,indent=2),encoding='utf8')

