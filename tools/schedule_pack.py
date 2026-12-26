# -*- coding: utf-8 -*-
from pathlib import Path
import zipfile,hashlib,json,duckdb
o=Path('reports/schedule_refresh')
for p in o.glob('gtfs-*'):
 if not p.is_dir():continue
 d=duckdb.connect()
 for f in ['instances','city_od','mapping','stops','services']:d.read_parquet(str(p/(f+'.parquet'))).create_view(f)
 assert d.sql('select count(*) from (select orig,dest,service_id from instances group by all having count(*)>1 or orig=dest)').fetchone()[0]==0
 assert d.sql("select count(*) from (select orig,dest,count(*) n,min(mins) m,avg(mins) a from instances group by all) full join (select * from city_od where category='ALL') using(orig,dest) where n is distinct from frequency or m is distinct from shortest or abs(a-average)>0.00001").fetchone()[0]==0
 assert d.sql('select count(*) from instances where mins<0 or mins is null').fetchone()[0]==0
 print(p,len(list(p.glob('202*.csv'))),d.sql("select count(*) from mapping where city is not null and station_id in (select station_id from stops)").fetchone())
 with zipfile.ZipFile(o/(p.name+'-matrices.zip'),'w',zipfile.ZIP_DEFLATED) as z:
  for f in list(p.glob('202*.csv'))+[p/n for n in ['cities.csv','summary.json','mapping.csv','pending.csv','city_od.parquet']]+[o/'说明.md',o/'LICENSE']:
   z.write(f,f.name)
 with zipfile.ZipFile(o/(p.name+'-matrices.zip')) as z:assert z.testzip() is None
(o/'checksums.json').write_text(json.dumps({str(f):hashlib.sha256(f.read_bytes()).hexdigest() for f in [*o.glob('gtfs-*/*'),*o.glob('*.zip'),Path('tools/schedule_refresh.py')] if f.is_file()},indent=2),encoding='utf8')
