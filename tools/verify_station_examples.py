# -*- coding: utf-8 -*-
from pathlib import Path
from openpyxl import load_workbook
from collections import Counter,defaultdict
from statistics import mean
from math import isclose
from crtds.gtfs import tables,calendar_services
from datetime import date
t=tables(next(Path('reports/schedule_refresh').glob('gtfs-20261225-??????.zip')).read_bytes())
tr={r['trip_id']:r for r in t['trips.txt']}
active=[calendar_services(t,date(2026,12,25-i)) for i in range(4)]
g=defaultdict(list)
for r in t['stop_times.txt']:g[r['trip_id']].append(r)
def minute(x):
 h,m,s=map(int,x.split(':'));return h*60+m
expected=set();direct=set()
for k,rr in g.items():
 rr.sort(key=lambda x:int(x['stop_sequence']))
 for i,r in enumerate(rr):
  if r['stop_id']!='IZQ':continue
  for f in (['arrival_time'] if i else [])+(['departure_time'] if i<len(rr)-1 else []):
   off=minute(r[f])//1440
   if tr[k]['service_id'] in active[off]:
    ident=(k,'2026-12-'+str(25-off));expected.add(ident)
    if f=='departure_time' and tr[k]['trip_short_name'][0] in 'GDC' and any(x['stop_id']=='IOQ' for x in rr[i+1:]):direct.add(ident)
for mode in ('车站时刻表','站到站','站到城市'):
 p=next(f for f in Path('导出/GTFS').glob('2026-12-25_'+mode+'_广州南_*gtfs-20261225-083118.xlsx') if '广州东' not in f.name)
 w=load_workbook(p,read_only=True,data_only=True)
 board=list(w['本站时刻表'].values)[1:]
 actual={(r[3],r[4]) for r in board}
 if mode=='车站时刻表':assert actual==expected
 if mode=='站到站':assert actual==direct
 pair=defaultdict(list);seen=set()
 for r in list(w['车次明细'].values)[1:]:
  key=(r[1],r[11],r[6],r[7]);assert key not in seen and r[8].startswith('2026-12-25');seen.add(key)
  pair[r[4] if mode=='站到城市' else r[2]+' ['+r[3]+']'].append(r[10])
 for name,fn in [('班次矩阵',len),('最短时间_分钟',min),('平均时间_分钟',mean)]:
  head,row=list(w[name].values)
  values={k:v for k,v in zip(head[1:],row[1:]) if v is not None}
  assert set(values)==set(pair) and all(isclose(v,fn(pair[k])) for k,v in values.items())
 print(mode,len(board),Counter(r[8] for r in board),len(pair),len(seen),[(k,len(v),min(v),mean(v)) for k,v in pair.items() if k.startswith('深圳')][:4])
 w.close()

