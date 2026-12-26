# -*- coding: utf-8 -*-
import requests,datetime,hashlib,json,re,sys,zipfile,io
from pathlib import Path
O=Path(__file__).resolve().parents[1]/'reports/gtfs_tracking/archive';O.mkdir(parents=True,exist_ok=True)
repo='wensimehrp/chinese-railway-gtfs'
base='https://github.com/'+repo+'/releases'
def get(url):
 r=requests.get(url,timeout=45);r.raise_for_status();return r.content
def sha(b):return hashlib.sha256(b).hexdigest()
tags=list(dict.fromkeys(re.findall(r'gtfs-\d{8}-\d{6}',get(base).decode())))
for tag in (sys.argv[1:] or tags):
 assert re.fullmatch(r'gtfs-\d{8}-\d{6}',tag)
 p=O/tag;p.mkdir(exist_ok=True);receipt=p/'receipt.json'
 if receipt.exists():
  assert all(sha((p/n).read_bytes())==h for n,h in json.loads(receipt.read_bytes())['hashes'].items());continue
 assets=get(base+'/expanded_assets/'+tag)
 h=re.search(rb'/output_gtfs.zip".*?sha256:([a-f0-9]{64})',assets,re.S)[1].decode()
 f={'assets.html':assets}
 for n in ['README.md','LICENSE']:f[n]=get('https://raw.githubusercontent.com/'+repo+'/'+tag+'/'+n)
 assert b'CC BY 4.0' in f['README.md'] and b'Attribution 4.0' in f['LICENSE']
 url=base+'/download/'+tag+'/output_gtfs.zip'
 raw=get(url);assert sha(raw)==h
 z=zipfile.ZipFile(io.BytesIO(raw));assert z.testzip() is None
 assert {'stop_times.txt','calendar_dates.txt','trips.txt','stops.txt'}<=set(z.namelist())
 f['output_gtfs.zip']=raw
 for n,b in f.items():(p/n).write_bytes(b)
 receipt.write_text(json.dumps(dict(tag=tag,url=url,at=datetime.datetime.now(datetime.timezone.utc).isoformat(),hashes={n:sha(b) for n,b in f.items()}),indent=2))
 print(tag,len(raw),flush=True)
