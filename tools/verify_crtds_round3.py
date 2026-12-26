# -*- coding: utf-8 -*-
"""Persist full test/CLI receipts and verify additive migration on a copy first."""
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
import duckdb
from crtds.storage import Store

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/round3/acceptance'


def fingerprint(path):
    conn=duckdb.connect(str(path),read_only=True)
    tables=[r[0] for r in conn.execute('SHOW TABLES').fetchall() if r[0]!='schema_meta']
    result={}
    for table in tables:
        rows=conn.execute('SELECT * FROM '+table).fetchall()
        result[table]=dict(count=len(rows),sha256=hashlib.sha256(json.dumps(sorted([repr(r) for r in rows])).encode()).hexdigest())
    conn.close();return result


def main():
    OUT.mkdir(parents=True,exist_ok=True);results=[]
    continuation=sys.argv[sys.argv.index('--continue-from')+1] if '--continue-from' in sys.argv else None
    source=ROOT/'crtds_workspace/crtds.duckdb'
    before=fingerprint(source)
    copy=OUT/'migration_copy';copy.mkdir(exist_ok=True)
    shutil.copy2(source,copy/'crtds.duckdb')
    with Store(copy) as store: version=store.conn.execute('SELECT version FROM schema_meta').fetchone()[0]
    after=fingerprint(copy/'crtds.duckdb')
    assert all(after[k]==v for k,v in before.items()) and version>=3
    with Store(source.parent): pass
    live=fingerprint(source);assert all(live[k]==v for k,v in before.items())
    if not (OUT/'migration.json').exists():
        (OUT/'migration.json').write_text(json.dumps(dict(before=before,after=after,original_tables_unchanged=True,copy_first=True,version=version),indent=2),encoding='utf-8')
    commands=[('pytest',['-m','pytest','-q'],0),('legacy_unittest',['-m','unittest','discover','-s','tests','-v'],0)]
    prefix=['-m','crtds','--config','configs/round3_real.yaml']
    commands += [
        ('gtfs_repeat',prefix+['ingest-gtfs','--path','reports/round3/real/licensed_gtfs_core.zip','--source','gtfs'],1),
        ('station_od',prefix+['build-od','--level','station','--summary-only'],0),
        ('city_od',prefix+['build-od','--level','city'],0),
        ('csv_export',prefix+['export','--metric','frequency','--format','csv','--output',str(OUT/'csv')],0),
        ('parquet_export',prefix+['export','--metric','min-duration','--format','parquet','--output',str(OUT/'parquet')],0),
        ('station_export',prefix+['stations','export','--output',str(OUT/'registry'),'--format','parquet','--service-date','2026-10-12'],0),
        ('gis_export',prefix+['export-gis','--output',str(OUT/'gis'),'--mapping-version','official-doc-subset-2026','--service-date','2026-10-12'],0),
        ('review_report',prefix+['reviews','report'],0),
        ('quality',prefix+['validate','--report'],0)]
    if continuation:
        previous=json.loads((OUT/'commands.json').read_text(encoding='utf-8'))
        index=[r[0] for r in commands].index(continuation)
        names={r[0] for r in commands[:index]}
        results=[r for r in previous if r['name'] in names]
        commands=commands[index:]
    for name,args,expected in commands:
        start=time.perf_counter();result=subprocess.run([sys.executable,'-X','utf8',*args],cwd=ROOT,capture_output=True,encoding='utf-8')
        (OUT/(name+'.log')).write_text(result.stdout+result.stderr,encoding='utf-8')
        receipt=dict(name=name,command=args,seconds=time.perf_counter()-start,exit_code=result.returncode,expected_exit=expected,passed=result.returncode==expected)
        results.append(receipt);print(json.dumps(receipt),flush=True)
        (OUT/'commands.json').write_text(json.dumps(results,indent=2),encoding='utf-8')
        if result.returncode!=expected: raise RuntimeError(name+' failed: '+result.stdout[-2000:]+result.stderr[-2000:])
    repeat=json.loads((OUT/'gtfs_repeat.log').read_text(encoding='utf-8'))
    assert repeat['inserted']==0 and repeat['quarantined_rows']==159
    import pyarrow.parquet as pq
    city=pq.read_table(OUT/'parquet/city_od.parquet').to_pylist()
    assert {(r['origin_city'],r['destination_city']):r['frequency'] for r in city}=={('110000','310000'):40,('110000','320100'):67,('310000','110000'):39,('310000','320100'):168,('320100','110000'):67,('320100','310000'):167}
    assert pq.read_table(OUT/'parquet/station_od.parquet').num_rows==670043
    assert pq.read_table(OUT/'parquet/train_stops.parquet').num_rows==103875
    print('All acceptance checks passed',flush=True)

if __name__=='__main__': main()
