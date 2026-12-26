# -*- coding: utf-8 -*-
"""Finite public-document retrieval for the evidence pilot, not a railway API crawler."""
import hashlib,json,sys
from pathlib import Path
from datetime import datetime,timezone
import requests
ROOT=Path(__file__).resolve().parents[1]/'reports/evidence_pilot'
ROOT.mkdir(parents=True,exist_ok=True)
def fetch(name,url):
    folder=ROOT/'sources';folder.mkdir(exist_ok=True)
    receipt=dict(name=name,url=url,acquired_at=datetime.now(timezone.utc).isoformat())
    try:
        r=requests.get(url,timeout=25)
        receipt.update(status=r.status_code,final_url=r.url,content_type=r.headers.get('Content-Type'),bytes=len(r.content))
        if r.status_code==200:
            (folder/name).write_bytes(r.content)
            receipt['sha256']=hashlib.sha256(r.content).hexdigest()
    except requests.RequestException as exc:receipt['error']=str(exc)
    (folder/(name+'.receipt.json')).write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(receipt,ensure_ascii=False))
if __name__=='__main__':fetch(sys.argv[1],sys.argv[2])
