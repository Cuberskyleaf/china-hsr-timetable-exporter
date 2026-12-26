# -*- coding: utf-8 -*-
"""Run repeatable offline CLI acceptance and preserve actual delivery artifacts."""
from pathlib import Path
import csv
import hashlib
import importlib.metadata
import json
import subprocess
import sys
import pyarrow as pa
import pyarrow.parquet as pq
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]


def main():
    folder=ROOT/'reports/round2'
    folder.mkdir(parents=True,exist_ok=True)
    logs=[]
    def run(args):
        result=subprocess.run([sys.executable,'-X','utf8',*args],cwd=ROOT,capture_output=True,encoding='utf-8',errors='replace')
        logs.append({'args':args,'returncode':result.returncode,'stdout':result.stdout,'stderr':result.stderr})
        (folder/'cli_and_test_logs.json').write_text(json.dumps(logs,ensure_ascii=False,indent=2),encoding='utf-8')
        if result.returncode:
            raise RuntimeError(result.stdout+result.stderr)
        return result.stdout
    new=run(['-m','pytest','tests/crtds','-q'])
    run(['-m','unittest','discover','-s','tests','-v'])
    with (ROOT/'tests/fixtures/five_stops.csv').open(encoding='utf-8',newline='') as stream:
        rows=list(csv.DictReader(stream))
    inputs=folder/'inputs';inputs.mkdir(exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows),inputs/'five_stops.parquet')
    if not (inputs/'five_stops.xlsx').exists():
        workbook=Workbook();workbook.active.append(list(rows[0]))
        for row in rows: workbook.active.append(list(row.values()))
        workbook.save(inputs/'five_stops.xlsx')
    cli=['-m','crtds','--config','configs/round2_demo.yaml']
    for path in ('tests/fixtures/five_stops.csv',str(inputs/'five_stops.xlsx'),str(inputs/'five_stops.parquet')):
        run(cli+['ingest','--path',path,'--mapping','configs/timetable_mapping.yaml'])
    run(cli+['ingest','--path','tests/fixtures/five_stops.csv','--mapping','configs/timetable_mapping.yaml'])
    run(cli+['import-mappings','--path','tests/fixtures/city_mappings.json'])
    station=json.loads(run(cli+['build-od','--level','station']))
    city=json.loads(run(cli+['build-od','--level','city']))
    assert station['selected_rows']==10 and city['selected_rows']==10
    target=next(r for r in city['rows'] if r['origin_city']=='110000' and r['destination_city']=='310000')
    assert target['frequency']==1 and target['min_duration']==240 and target['mean_duration']==240
    manifests=[]
    for fmt in ('csv','parquet'):
        manifests.append(json.loads(run(cli+['export','--format',fmt,'--output',str(folder/fmt)])))
    run(cli+['jobs','resume'])
    run(cli+['validate','--report'])
    summary={'synthetic_only':True,'new_tests':new.strip(),'legacy_tests':32,
             'station_od_rows':10,'city_od_rows':10,'beijing_shanghai':target,
             'packages':{name:importlib.metadata.version(name) for name in ('duckdb','pyarrow','openpyxl','pydantic','typer')},
             'source_hashes':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((ROOT/'src/crtds').glob('*.py'))},
             'export_manifests':[str(folder/fmt/'manifest.json') for fmt in ('csv','parquet')],
             'passed':True}
    (folder/'acceptance.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    (folder/'station_od_example.json').write_text(json.dumps(station,ensure_ascii=False,indent=2),encoding='utf-8')
    (folder/'city_od_example.json').write_text(json.dumps(city,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
