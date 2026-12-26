# -*- coding: utf-8 -*-
import sqlite3,hashlib,json,shutil,zlib
from pathlib import Path
R=Path(__file__).resolve().parents[1];O=R/'reports/round7_prices';O.mkdir(exist_ok=True)
p=R/'dist/高铁数据_v2.db';t=O/'legacy_copy.sqlite'
if not t.exists():
    with sqlite3.connect(p.as_uri()+'?mode=ro',uri=True) as source,sqlite3.connect(t) as dest:source.backup(dest)
(O/'copy_receipt.json').write_text(json.dumps(dict(original=str(p),sha256=hashlib.sha256(p.read_bytes()).hexdigest(),copy=str(t),copy_sha256=hashlib.sha256(t.read_bytes()).hexdigest()),ensure_ascii=False,indent=2),encoding='utf8')
c=sqlite3.connect(t);c.row_factory=sqlite3.Row
for table in ['prices','corridor_rows','schedule_instances','instance_stops','price_tasks','response_snapshots']:
    print(table,[tuple(x) for x in c.execute('pragma table_info('+table+')')])
print('seats',[tuple(x) for x in c.execute('select seat_code,seat_name,count(*),min(price),max(price) from prices group by 1,2')])
print('source',[tuple(x) for x in c.execute('select source,count(*) from response_snapshots group by 1')])
for r in c.execute("select * from response_snapshots where source like '%queryTicketPrice%' limit 3"):
    print(dict(r, payload=json.loads(zlib.decompress(r['payload']))))
c.close()
