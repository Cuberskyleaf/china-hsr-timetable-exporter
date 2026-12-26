# -*- coding: utf-8 -*-
import requests,hashlib,json,datetime,re,html
from pathlib import Path
O=Path('reports/mileage');O.mkdir(exist_ok=True)
for name in ['广深城际铁路','广深港高速铁路','广珠城际铁路','厦深铁路']:
 url='https://www.china-emu.cn/RailRoads/Line/?'+('Intercity' if name=='广深城际铁路' else 'LineName')+'='+name
 try:
  r=requests.get(url,timeout=6)
  (O/(name+'.html')).write_bytes(r.content)
  t=' '.join(html.unescape(re.sub('<[^>]*>',' ',r.content.decode('utf8','replace'))).split())
  i=t.find('站点及计价里程')
  print(name,r.status_code,i,t[i:i+360])
 except Exception as e:print(str(e)[:80])
