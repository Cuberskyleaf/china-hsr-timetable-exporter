# -*- coding: utf-8 -*-
import requests,hashlib,json,datetime,re
from pathlib import Path
o=Path('reports/schedule_refresh')
tag=re.search(r'expanded_assets/(gtfs-[0-9-]+)',(o/'release.html').read_text(encoding='utf8'))[1]
repo='wensimehrp/chinese-railway-gtfs'
for name,url in [('LICENSE',f'https://raw.githubusercontent.com/{repo}/{tag}/LICENSE'),('source.md',f'https://raw.githubusercontent.com/{repo}/{tag}/README.md'),('assets.html',f'https://github.com/{repo}/releases/expanded_assets/{tag}'),(tag+'.zip',f'https://github.com/{repo}/releases/download/{tag}/output_gtfs.zip')]:
 p=o/name
 if p.exists():continue
 if name.endswith('.zip'):assert 'CC BY 4.0' in (o/'source.md').read_text(encoding='utf8') and b'Attribution 4.0' in (o/'LICENSE').read_bytes()
 r=requests.get(url,timeout=45);print(name,r.status_code,len(r.content),flush=True)
 if r.ok:
  p.write_bytes(r.content);(o/(name+'.json')).write_text(json.dumps(dict(url=url,sha256=hashlib.sha256(r.content).hexdigest(),at=datetime.datetime.now(datetime.timezone.utc).isoformat())))

