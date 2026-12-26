# -*- coding: utf-8 -*-
from pathlib import Path
import json,hashlib,duckdb,re,datetime
O=Path('reports/mileage')
src=O.parent/'path_review/review.parquet'
d=duckdb.connect();d.read_parquet(str(src)).create_view('q')
lines={'广深城际铁路':'广州东 石牌 广州新塘 仙村 东莞 常平 樟木头 平湖 深圳东 深圳','广深港高速铁路':'广州南 南沙北 虎门 光明城 深圳北 福田','广珠城际铁路':'广州南 碧江 北滘 顺德 顺德学院 容桂 南头 小榄 东升 中山北 中山 南朗 翠亨 珠海北 唐家湾 明珠 前山 珠海','杭深铁路':'饶平 潮汕 潮阳 普宁 葵潭 陆丰 汕尾 鲘门 惠东南 惠阳 深圳坪山 深圳北'}
d.execute('create table stations(line varchar,station varchar,km int,url varchar)')
for line,stations in lines.items():
 t=' '.join(re.sub('<[^>]*>',' ',(O/(line+'.html')).read_text(encoding='utf8',errors='replace')).split()).split('站点及计价里程')[1].split('function A(')[0]
 km={n:int(re.search(r'(\d+) km '+n+r'(?: |$)',t)[1]) for n in stations.split()}
 assert list(km.values())==sorted(set(km.values()))
 lines[line]=km
 for n,k in km.items():d.execute('insert into stations values (?,?,?,?)',[line,n,k,'https://www.china-emu.cn/RailRoads/Line/?'+('Intercity' if line=='广深城际铁路' else 'LineName')+'='+line])
d.execute('create table links(sid bigint,line varchar,reference_km int,reason varchar)')
out=[]
for sid,pattern,h1,h2,region in d.sql('select distinct sid,pattern,h1,h2,region from q').fetchall():
 ns=pattern.split('→');matches=[]
 for line,km in lines.items():
  if all(n in km for n in ns):
   x=[km[n] for n in ns]
   if x==sorted(set(x)) or x==sorted(set(x),reverse=True):matches.append((line,abs(x[-1]-x[0])))
 reason='OUTSIDE' if region!='广东省内' else 'SHAPE_UNCONFIRMED' if not h1 or h1!=h2 else 'NO_INTERMEDIATE' if len(ns)<3 else 'NO_UNIQUE_LINE' if len(matches)!=1 else 'REFERENCE_ONLY'
 out.append((sid,*(matches[0] if reason=='REFERENCE_ONLY' else (None,None)),reason))
d.executemany('insert into links values (?,?,?,?)',out)
d.execute('create view v as select * from q join links using(sid)')
def export(n,sql):
 a=d.sql(sql);a.write_csv(str(O/(n+'.csv')),header=True);a.write_parquet(str(O/(n+'.parquet')))
 assert d.read_parquet(str(O/(n+'.parquet'))).count('*').fetchone()==a.count('*').fetchone()
export('stations','select * from stations order by line,km')
export('review','select * from v order by observation_id')
export('coverage','select reason,line,count(*) n,count(distinct sid) intervals,count(distinct (fs,ts)) pairs from v group by all')
export('path_groups',"""select line,reference_km,day,kind,seat,fs,ts,pattern,h1,count(*) n,min(minutes) shortest,max(minutes) longest,min(price) low,max(price) high from v where reason='REFERENCE_ONLY' group by all""")
print((O/'coverage.csv').read_text(encoding='utf8'))
print(d.sql("select seat,sum(n),sum(n) filter(longest>shortest),count(*) filter(longest>shortest),count(*) filter(longest>shortest and high>low) from read_parquet(?) group by all",params=[str(O/'path_groups.parquet')]).fetchall())
print(d.sql('select pattern,reference_km,shortest,longest,low from read_parquet(?) where longest>shortest order by longest-shortest desc limit 3',params=[str(O/'path_groups.parquet')]).fetchall())
assert d.sql('select count(distinct observation_id),count(actual_rail_km),count(fare_km) from v').fetchone()==(13177,0,0)
(O/'manifest.json').write_text(json.dumps(dict(generated=datetime.datetime.now(datetime.timezone.utc).isoformat(),sha256={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in [src,Path(__file__)]+list(O.glob('*')) if p.suffix!='.json'}),ensure_ascii=False,indent=2),encoding='utf8')
