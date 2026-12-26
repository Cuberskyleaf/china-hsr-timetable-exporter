# -*- coding: utf-8 -*-
"""Same-dataset, same-host Python vs SQL city aggregation equivalence benchmark."""
import json,sys,time,shutil,subprocess,platform,importlib.util
from pathlib import Path
from crtds.storage import Store
from crtds.od import select_services,station_rows,city_rows
from crtds.research import city_tier,digest
ROOT=Path(__file__).resolve().parents[1];OUT=ROOT/'reports/round4/performance'


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    if '--worker' in sys.argv:
        mode=sys.argv[-1];folder=OUT/mode;folder.mkdir(exist_ok=True)
        if not (folder/'crtds.duckdb').exists(): shutil.copy2(ROOT/'reports/round3/performance_run1/100000/crtds.duckdb',folder/'crtds.duckdb')
        with Store(folder) as store:
            for sid,code in store.conn.execute('SELECT station_id,city_adcode FROM city_mappings').fetchall():
                store.conn.execute("INSERT OR REPLACE INTO station_candidates VALUES (?,'SYNTHETIC','VERIFIED',?,?,'synthetic')",[sid,code,json.dumps({'service_date':'2000-01-01'})])
            start=time.perf_counter()
            if mode=='python': rows=city_rows(store,station_rows(store,select_services(store)),'SYNTHETIC')
            else: rows,_=city_tier(store,'SYNTHETIC','VERIFIED','2000-01-01','SYNTHETIC_BENCHMARK','v1')
            elapsed=time.perf_counter()-start
            keys=['origin_city','destination_city','frequency','min_duration','mean_duration','duration_service_count','frequency_G','frequency_D','frequency_C','frequency_conventional','earliest_departure','latest_departure']
            result=[{k:str(r[k]) if hasattr(r[k],'isoformat') else r[k] for k in keys} for r in rows]
            result.sort(key=lambda r:(r['origin_city'],r['destination_city']))
            assert len(result)==45 and all(r['frequency']==5000 for r in result)
        spec=importlib.util.spec_from_file_location('bench',ROOT/'tools/benchmark_crtds.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        receipt=dict(mode=mode,seconds=elapsed,peak_bytes=module.peak_memory(),result_hash=digest(result),rows=len(result),input_stops=100000,station_od=950000)
        (OUT/(mode+'.json')).write_text(json.dumps(receipt,indent=2));print(json.dumps(receipt),flush=True)
    else:
        results=[]
        for mode in ('python','sql'):
            proc=subprocess.run([sys.executable,'-X','utf8',__file__,'--worker',mode],capture_output=True,encoding='utf-8');(OUT/(mode+'.log')).write_text(proc.stdout+proc.stderr,encoding='utf-8')
            if proc.returncode: raise RuntimeError(proc.stderr)
            results.append(json.loads((OUT/(mode+'.json')).read_text()));print(proc.stdout,flush=True)
        assert results[0]['result_hash']==results[1]['result_hash']
        report=dict(hardware=platform.uname()._asdict(),python=sys.version,results=results,all_compared_metrics_equal=True,
                    scope='100000-stop same immutable synthetic database, 950000 station OD; city aggregation only, no import/OD reconstruction; one fresh process per mode',
                    note='Existing million-stop import and OD-build results are not replaced by this city-only comparison')
        (OUT/'comparison.json').write_text(json.dumps(report,indent=2),encoding='utf-8')

if __name__=='__main__': main()
