# -*- coding: utf-8 -*-
import requests,re,json,hashlib
from pathlib import Path
from datetime import datetime,timezone
from urllib.parse import urljoin
O=Path(__file__).resolve().parents[1]/'reports/round7_prices/documents';O.mkdir(exist_ok=True)
receipts=[]
def fetch(url,name):
    try:
        r=requests.get(url,timeout=20);(O/name).write_bytes(r.content)
        receipts.append(dict(url=url,status=r.status_code,file=name,sha256=hashlib.sha256(r.content).hexdigest(),acquired_at=datetime.now(timezone.utc).isoformat()))
        return r.text if r.status_code==200 else ''
    except requests.RequestException as e:receipts.append(dict(url=url,error=str(e)));return ''
u='https://kyfw.12306.cn/otn/leftTicket/init';text=fetch(u,'official_query_page.html')
scripts=re.findall(r'''<script[^>]+src=["']([^"']+)''',text)
print(scripts)
for src in scripts:
    if 'queryLeftTicket' in src:fetch(urljoin(u,src),src.split('/')[-1].split('?')[0])
fetch('https://www.cnopendata.com/data/m/geography_traffic/railway.html','cnopen_railway.html')
fetch('https://kyfw.12306.cn/otn/gonggao/saleTicketMeans.html?linktypeid=means1','official_fare_terms.html')
(O/'receipts.json').write_text(json.dumps(receipts,ensure_ascii=False,indent=2),encoding='utf8')
print(json.dumps(receipts,ensure_ascii=False))
