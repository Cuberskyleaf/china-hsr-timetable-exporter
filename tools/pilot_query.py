# -*- coding: utf-8 -*-
"""Bounded 20-station pilot queries to public MCA and OSM; never queries 12306."""
import csv,json,time,hashlib
from pathlib import Path
from datetime import datetime,timezone
import requests
from pilot_fetch import ROOT
NAMES=['南京南','郑州东','上海虹桥','杭州东','广州南','长沙南','西安北','深圳北','成都东','石家庄','武汉','厦门北','合肥南','南昌西','郑州','济南西','长沙','汉口','沈阳北','重庆北']
def main():
    repo=Path(__file__).resolve().parents[1]
    rows=list(csv.DictReader((repo/'reports/round5/review_queue.csv').open(encoding='utf-8-sig')))
    selected=[dict(r,rank=i+1) for i,r in enumerate(rows) if r['station_name'] in NAMES and r['candidate_city']]
    assert len(selected)==20
    (ROOT/'selection.json').write_text(json.dumps(selected,ensure_ascii=False,indent=2),encoding='utf-8')
    out=ROOT/'sources'
    requests_to_make=[]
    for code in sorted({r['candidate_city'] for r in selected}):
        requests_to_make.append(('mca_'+code+'.json','https://dmfw.mca.gov.cn/xzqh/getCodeList',dict(parentCode='',placeCode=code,title='',tableName='Xzqh20251231',type='',pageNum=1,pageSize=20)))
    query='[out:json][timeout:25];nwr["railway"="station"]["name"~"^('+ '|'.join(NAMES)+')(站)?$"](18,73,54,135);out center meta;'
    requests_to_make.append(('osm_stations.json','https://overpass-api.de/api/interpreter',dict(data=query)))
    for name,url,data in requests_to_make:
        if (out/(name+'.receipt.json')).exists():continue
        receipt=dict(url=url,request=data,acquired_at=datetime.now(timezone.utc).isoformat())
        try:
            r=requests.post(url,data=data,timeout=40);receipt.update(status=r.status_code,bytes=len(r.content),content_type=r.headers.get('Content-Type'))
            if r.status_code==200:
                (out/name).write_bytes(r.content);receipt['sha256']=hashlib.sha256(r.content).hexdigest()
        except requests.RequestException as exc:receipt['error']=str(exc)
        (out/(name+'.receipt.json')).write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8')
        print(name,receipt.get('status',receipt.get('error')),flush=True)
        # Any access denial stops this source, no retries or evasion.
        if receipt.get('status') in (401,403,429):break
        time.sleep(1)
if __name__=='__main__':main()
