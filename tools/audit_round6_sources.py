# -*- coding: utf-8 -*-
"""Bounded public-document retrieval and read-only local acquisition inventory."""
import json,hashlib,re,sqlite3,time
from pathlib import Path
from datetime import datetime,timezone
import requests
ROOT=Path(__file__).resolve().parents[1];OUT=ROOT/'reports/round6_sources';OUT.mkdir(parents=True,exist_ok=True)
DOC=OUT/'source_documents';DOC.mkdir(exist_ok=True)
URLS={
 'cnopen_railway':'https://www.cnopendata.com/data/m/geography_traffic/railway.html',
 'cnopen_help':'https://www.cnopendata.com/help',
 'cnopen_open_matrix':'https://www.cnopendata.com/data/m/geography_traffic/railway-passing-time.html',
 'jisu_train':'https://www.jisuapi.com/api/train/',
 'jisu_agreement':'https://www.jisuapi.com/about/agreement.html',
 'juhe_817':'https://www.juhe.cn/docs/api/id/817',
 'raillog_docs':'https://www.raillog.top/?api-docs=1',
 'gtfs_readme':'https://raw.githubusercontent.com/wensimehrp/chinese-railway-gtfs/main/README.md',
 'gtfs_latest':'https://api.github.com/repos/wensimehrp/chinese-railway-gtfs/releases/latest',
}
def save(name,obj): (OUT/name).write_text(json.dumps(obj,ensure_ascii=False,indent=2,default=str),encoding='utf8')
def main():
    receipts=[]
    for name,url in URLS.items():
        target=DOC/(name+'.bin')
        if target.exists():continue
        item=dict(name=name,url=url,requested_at=datetime.now(timezone.utc).isoformat(),purpose='Public documentation only; no authenticated service calls')
        try:
            r=requests.get(url,timeout=20);target.write_bytes(r.content)
            item.update(status=r.status_code,final_url=r.url,bytes=len(r.content),sha256=hashlib.sha256(r.content).hexdigest(),content_type=r.headers.get('Content-Type'))
            if r.status_code==200:
                links=re.findall(r'''(?:href|src)=["']([^"']+)["']''',r.text)
                item['visible_file_links']=[x for x in links if re.search(r'\.(?:zip|xlsx?|csv|pdf)(?:\?|$)',x,re.I)]
        except requests.RequestException as exc:item['error']=str(exc)
        receipts.append(item);save('request_receipts.json',receipts)
        print(name,item.get('status',item.get('error')),flush=True);time.sleep(1)
    inventory=[]
    for folder in ('railspider','src/crtds','tools'):
        for p in sorted((ROOT/folder).glob('*.py')):
            s=p.read_text(encoding='utf8');urls=re.findall(r'https?://[^\s\'"<>]+',s)
            inventory.append(dict(path=str(p.relative_to(ROOT)),sha256=hashlib.sha256(p.read_bytes()).hexdigest(),network_calls=bool(re.search(r'\b(?:requests|sess|session)\.(?:get|post|request)\(',s)),urls=urls))
    save('module_inventory.json',inventory)
    databases=[]
    for p in [ROOT/'高铁数据_v2.db',ROOT/'dist/高铁数据_v2.db']:
        if not p.exists():continue
        before=hashlib.sha256(p.read_bytes()).hexdigest();c=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)
        tables={}
        for (name,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
            q='"'+name.replace('"','""')+'"';cols=[r[1] for r in c.execute('PRAGMA table_info('+q+')')]
            entry=dict(rows=c.execute('SELECT count(*) FROM '+q).fetchone()[0],columns=cols)
            for field in ('date','travel_date','train_date','service_date','status'):
                if field in cols:entry[field+'_distribution']=c.execute('SELECT "'+field+'",count(*) FROM '+q+' GROUP BY 1 ORDER BY 1').fetchall()
            tables[name]=entry
        c.close();assert hashlib.sha256(p.read_bytes()).hexdigest()==before
        databases.append(dict(path=str(p),sha256=before,unchanged=True,tables=tables))
    save('local_database_inventory.json',databases)
    save('historical_file_inventory.json',[dict(path=str(p.relative_to(ROOT)),bytes=p.stat().st_size) for p in (ROOT/'.research').rglob('*') if p.is_file() and p.suffix in ('.db','.sqlite','.zip','.xlsx') and not any(x in str(p) for x in ('source','upstream'))])
if __name__=='__main__':main()
