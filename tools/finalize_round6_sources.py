# -*- coding: utf-8 -*-
"""Independent read-back of this round's real sample and delivery hash manifest."""
import json,csv,hashlib
from pathlib import Path
from collections import defaultdict
from datetime import datetime
import duckdb
ROOT=Path(__file__).resolve().parents[1];OUT=ROOT/'reports/round6_sources';S=OUT/'real_sample'
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
c=duckdb.connect(str(ROOT/'crtds_workspace/round6_real_sample/crtds.duckdb'),read_only=True)
maps=dict(c.execute('SELECT station_id,city_adcode FROM station_candidates').fetchall());groups=defaultdict(list)
for sid,seq,station,arr,dep in c.execute('SELECT service_id,stop_sequence,station_id,arrival_datetime,departure_datetime FROM train_stops ORDER BY service_id,CAST(stop_sequence AS INTEGER)').fetchall():groups[sid].append((station,arr,dep))
pair_times=defaultdict(list)
for sid,stops in groups.items():
    per_service={}
    for i,(a,_,dep) in enumerate(stops):
        for b,arr,_ in stops[i+1:]:
            x,y=maps.get(a),maps.get(b)
            if not x or not y or x==y or dep is None or arr is None:continue
            minutes=(arr-dep).total_seconds()/60
            per_service[x,y]=min(per_service.get((x,y),float('inf')),minutes)
    for pair,minutes in per_service.items():pair_times[pair].append(minutes)
rows=list(csv.DictReader((S/'city_od.csv').open(encoding='utf8')))
assert len(rows)==len(pair_times)
for r in rows:
    values=pair_times[r['origin_city'],r['destination_city']]
    assert int(r['frequency'])==len(values) and float(r['min_duration'])==min(values) and abs(float(r['mean_duration'])-sum(values)/len(values))<1e-9
core=json.loads((OUT/'module_inventory.json').read_text(encoding='utf8'));unchanged=all(sha(ROOT/r['path'])==r['sha256'] for r in core if r['path'].startswith(('railspider','src')))
assert unchanged
old=json.loads((OUT/'local_database_inventory.json').read_text(encoding='utf8'));assert all(sha(Path(r['path']))==r['sha256'] for r in old)
validation=dict(checked_at=datetime.now().astimezone().isoformat(),independent_python_city_recomputation_rows=len(rows),city_frequency_min_mean_match=True,core_modules_unchanged=unchanged,original_sqlite_databases_unchanged=True,formal_version='0.4.0',new_core_features=0,new_synthetic_tests=0)
(OUT/'delivery_validation.json').write_text(json.dumps(validation,indent=2),encoding='utf8');c.close()
manifest=dict(generated_at=datetime.now().astimezone().isoformat(),files={str(p.relative_to(OUT)):sha(p) for p in OUT.rglob('*') if p.is_file() and p.name!='manifest.json'},scripts={str(p.relative_to(ROOT)):sha(p) for p in (ROOT/'tools').glob('*round6*.py')})
(OUT/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf8')
print(json.dumps(validation,ensure_ascii=False,indent=2))
