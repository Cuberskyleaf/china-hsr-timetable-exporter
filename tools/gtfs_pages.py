import requests,re
from pathlib import Path
o=Path('reports/gtfs_tracking')
url='https://github.com/wensimehrp/chinese-railway-gtfs/releases'
for i in range(6):
 r=requests.get(url,timeout=12);tags=list(dict.fromkeys(re.findall(r'gtfs-\d{8}-\d{6}',r.text)));print(tags,flush=True)
 if not tags:break
 (o/f'page{i}.html').write_bytes(r.content)
 if tags[-1]<'gtfs-20261123':break
 url='https://github.com/wensimehrp/chinese-railway-gtfs/releases?page='+str(i+2)

