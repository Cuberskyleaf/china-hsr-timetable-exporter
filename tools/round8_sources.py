# -*- coding: utf-8 -*-
"""Bounded public-document evidence acquisition; no ticket API calls."""
import json,hashlib,re,html
from pathlib import Path
from datetime import datetime,timezone
import requests
O=Path(__file__).resolve().parents[1]/'reports/round8_quotes/sources';O.mkdir(parents=True,exist_ok=True)
sources={
 'official_rules_static':'https://kyfw.12306.cn/otn/gonggao/saleTicketMeans.html',
 'official_rules':'https://mobile.12306.cn/otsmobile/h5/otsbussiness/info/transportationRules.html',
 'ndrc_soft_seats':'https://zfxxgk.ndrc.gov.cn/web/iteminfo.jsp?id=20008',
 'G6245_reference':'https://train.qunar.com/train/timetable/G6245?date=2026-10-21',
 'C7077_reference':'https://train.qunar.com/train/timetable/C7077?date=2026-10-21',
 'D21_reference':'https://train.qunar.com/train/timetable/D21?date=2026-10-08'}
receipts=[]
for name,url in sources.items():
    p=O/(name+'.html')
    if p.exists():continue
    rct=dict(id=name,url=url,client_audit_date='2026-10-29',retrieval_recorded_at=datetime.now(timezone.utc).isoformat(),independent_numeric_validation=False)
    try:
        r=requests.get(url,timeout=20);p.write_bytes(r.content);rct.update(status=r.status_code,sha256=hashlib.sha256(r.content).hexdigest(),bytes=len(r.content))
        txt=r.content.decode('utf8',errors='replace');txt=re.sub(r'<(script|style)\b[^>]*>.*?</\1>','',txt,flags=re.S|re.I);txt=html.unescape(re.sub('<[^>]+>','\n',txt));txt=re.sub(r'\n\s*\n','\n',txt)
        (O/(name+'.txt')).write_text(txt,encoding='utf8');rct['visible_dates']=sorted(set(re.findall(r'2026[-年/]\d{1,2}[-月/]\d{1,2}日?',txt)))
    except requests.RequestException as exc:rct['error']=str(exc)
    receipts.append(rct)
old=json.loads((O/'receipts.json').read_text(encoding='utf8')) if (O/'receipts.json').exists() else []
(O/'receipts.json').write_text(json.dumps(old+receipts,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps(receipts,ensure_ascii=False,indent=2))
