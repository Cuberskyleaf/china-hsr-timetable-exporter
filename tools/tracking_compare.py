# -*- coding: utf-8 -*-
from pathlib import Path
import collections,csv,zipfile,io,json,hashlib
o=Path('reports/gtfs_tracking')
files=[next(Path('reports/round6_sources/source_documents').glob('gtfs-*.zip'))]+sorted((o/'archive').glob('*/output_gtfs.zip'))+[next(Path('reports/schedule_refresh').glob('gtfs-????????-??????.zip'))]
counts=[];matches=[];versions=[];prior={}
def save(name,rows):
 with (o/name).open('w',encoding='utf-8-sig',newline='') as f:
  w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
for p in files:
 tag=p.parent.name if p.name=='output_gtfs.zip' else p.stem
 z=zipfile.ZipFile(p)
 def read(n):return csv.DictReader(io.TextIOWrapper(z.open(n+'.txt'),encoding='utf-8-sig'))
 dates=collections.defaultdict(set)
 for r in read('calendar_dates'):
  assert r['exception_type']=='1'
  dates[r['date']].add(r['service_id'])
 trips=list(read('trips'));st=collections.defaultdict(list)
 for r in read('stop_times'):st[r['trip_id']].append((int(r['stop_sequence']),r['stop_id'],r['arrival_time'],r['departure_time']))
 for v in st.values():v.sort()
 def active(day):return {x['trip_id']:x['trip_short_name'] for x in trips if x['service_id'] in dates[day]}
 for day in ['20261024','20261124','20261125','20261225','20261227','20261228','20270101']:
  if day not in dates:continue
  a=active(day);c=collections.Counter(v[0] if not v[0].isdigit() else 'NUM' for v in a.values())
  counts.append(dict(tag=tag,day=day,total=len(a),**{k:c[k] for k in ['T','K','NUM','N','V','Z','G','D','C']}))
  cur={k:(v,tuple(x[1] for x in st[k]),tuple(x[2:] for x in st[k])) for k,v in a.items()}
  if day in prior:
   oldtag,b=prior[day];common=b.keys()&cur.keys()
   versions.append(dict(day=day,old=oldtag,new=tag,common=len(common),old_only=len(b)-len(common),new_only=len(cur)-len(common),sequence_diff=sum(b[k][1]!=cur[k][1] for k in common),time_diff_same_stops=sum(b[k][1]==cur[k][1] and b[k][2]!=cur[k][2] for k in common)))
  prior[day]=(tag,cur)
 if tag.startswith('gtfs-20261024') or tag.startswith('gtfs-20261225'):
  def index(day):
   m=collections.defaultdict(list)
   for k,v in active(day).items():
    if len(st[k])>=2:m[tuple(st[k])].append((k,v))
   return m
  if tag.startswith('gtfs-20261024'):
   x=index('20261024');continue
  y=index('20261225')
  for key,l in x.items():
   if len(l)!=1 or len(y[key])!=1:continue
   k,v=l[0];j,w=y[key][0]
   if v[0] in 'TK' or v[0].isdigit():matches.append(dict(tag=tag,old_id=k,old=v,new_id=j,new=w,stops=len(key),origin=key[0][1],dest=key[-1][1],basis='unique identical stops and clocks; candidate only'))
save('calendar.csv',counts);save('same_day.csv',versions)
if matches:save('renumber.csv',matches)
print([(x['tag'],x['day'],x['total'],x['T'],x['K'],x['NUM'],x['N'],x['V']) for x in counts]);print(collections.Counter((m['tag'],m['old'][0] if m['old'][0].isalpha() else 'NUM',m['new'][0]) for m in matches))

