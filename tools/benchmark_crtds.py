# -*- coding: utf-8 -*-
"""Synthetic scaling benchmark through production import/OD/aggregation paths."""
import argparse
import ctypes
from ctypes import wintypes
import json
import platform
from pathlib import Path
import subprocess
import sys
import time
from crtds.config import Source
from crtds.storage import Store
from crtds.ingest import ingest
from crtds.od import build_station,select_services
from crtds.od_sql import materialize_city


def peak_memory():
    if sys.platform=='win32':
        class Counters(ctypes.Structure):
            _fields_=[('cb',wintypes.DWORD),('PageFaultCount',wintypes.DWORD)]+[(n,ctypes.c_size_t) for n in ('PeakWorkingSetSize','WorkingSetSize','QuotaPeakPagedPoolUsage','QuotaPagedPoolUsage','QuotaPeakNonPagedPoolUsage','QuotaNonPagedPoolUsage','PagefileUsage','PeakPagefileUsage')]
        counter=Counters();counter.cb=ctypes.sizeof(counter)
        kernel=ctypes.WinDLL('kernel32');kernel.GetCurrentProcess.restype=wintypes.HANDLE
        psapi=ctypes.WinDLL('psapi');psapi.GetProcessMemoryInfo.argtypes=[wintypes.HANDLE,ctypes.POINTER(Counters),wintypes.DWORD]
        if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(),ctypes.byref(counter),counter.cb): raise ctypes.WinError()
        return counter.PeakWorkingSetSize
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024


def generate(path,size):
    services=size//20
    stations=[dict(station_id=f'S{i}',station_name=f'SYNTHETIC_STATION_{i}') for i in range(20)]
    with path.open('w',encoding='utf-8') as f:
        f.write('{"stations":'+json.dumps(stations)+',"train_services":[')
        for i in range(services):
            row=dict(service_id=f'SYNTHETIC_{i}',train_no=f'INTERNAL_{i}',display_code='G1',train_type='G',origin_station='S0',destination_station='S19',service_date='2000-01-01',collected_at='2000-01-01T00:00:00+08:00',source_id='SYNTHETIC_BENCHMARK',source_version='v1')
            f.write((',' if i else '')+json.dumps(row))
        f.write('],"train_stops":[')
        for i in range(services):
            for j in range(20):
                clock=f'2000-01-01T{j*5//60:02}:{j*5%60:02}:00+08:00'
                row=dict(service_id=f'SYNTHETIC_{i}',stop_sequence=f'{j+1:02}',station_id=f'S{j}',arrival_datetime=clock,departure_datetime=clock,arrival_day_offset=0,departure_day_offset=0,source_id='SYNTHETIC_BENCHMARK')
                f.write((',' if i or j else '')+json.dumps(row))
        f.write(']}')


def worker(folder,size):
    folder.mkdir(parents=True,exist_ok=False)
    path=folder/'SYNTHETIC_ONLY.json';generate_start=time.perf_counter();generate(path,size)
    result={'synthetic_only':True,'input_stop_records':size,'services':size//20,'generation_seconds':time.perf_counter()-generate_start,'input_bytes':path.stat().st_size}
    source=Source(source_id='SYNTHETIC_BENCHMARK',source_version='v1',usage_basis='Synthetic pressure test only; not real railway data',allow_archive=True)
    start=time.perf_counter();receipt=ingest(path,source,folder);result['import_seconds']=time.perf_counter()-start
    if receipt['status']!='COMPLETED': raise RuntimeError(receipt)
    result.update(parse_seconds=receipt['parse_seconds'],write_seconds=receipt['transaction_seconds'])
    with Store(folder) as store:
        with store.transaction():
            for j in range(20):
                code=f'{900000+j//2:06}'
                store.conn.execute("INSERT INTO city_mappings VALUES (?,?,?,?,?,?,?,?,?,?)",[f'S{j}','SYNTHETIC',code,f'SYNTHETIC_CITY_{j//2}',None,'synthetic test',1,'2000-01-01','2000-01-01','synthetic'])
        services=select_services(store)
        start=time.perf_counter();count=build_station(store,services);result['station_od_seconds']=time.perf_counter()-start
        assert count==size//20*190
        result['station_od_rows']=count
        start=time.perf_counter();city_count=materialize_city(store,services,'SYNTHETIC');result['city_aggregation_seconds']=time.perf_counter()-start
        assert city_count==45
        assert store.conn.execute('SELECT min(frequency),max(frequency) FROM city_result').fetchone()==(size//20,size//20)
        result['city_od_rows']=city_count
        start=time.perf_counter()
        store.conn.execute("COPY (SELECT * FROM station_od ORDER BY service_id,origin_sequence,destination_sequence) TO ? (FORMAT PARQUET)",[str(folder/'station_od.parquet')])
        store.conn.execute("COPY city_result TO ? (FORMAT PARQUET)",[str(folder/'city_od.parquet')])
        result['export_seconds']=time.perf_counter()-start
        store.conn.execute('CHECKPOINT')
    result['database_bytes']=(folder/'crtds.duckdb').stat().st_size
    result['export_bytes']=(folder/'station_od.parquet').stat().st_size
    result['peak_process_working_set_bytes']=peak_memory()
    result['stop_records_per_second']=size/result['import_seconds']
    result['interruption_recovery']='covered by offline integration tests; no artificial interruption in throughput timing'
    result['passed']=True
    (folder/'result.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--worker',type=int);parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    if args.worker: worker(args.output,args.worker)
    else:
        args.output.mkdir(parents=True,exist_ok=True)
        report={'hardware':platform.uname()._asdict(),'python':sys.version,'sizes':[]}
        if sys.platform=='win32':
            command='Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors | ConvertTo-Json'
            report['cpu']=subprocess.check_output(['powershell','-NoProfile','-Command',command],encoding='utf-8').strip()
            command='(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory'
            report['physical_memory_bytes']=int(subprocess.check_output(['powershell','-NoProfile','-Command',command],encoding='utf-8').strip())
        for size in (10_000,100_000,1_000_000):
            run=subprocess.run([sys.executable,'-X','utf8',__file__,'--worker',str(size),'--output',str(args.output/str(size))],capture_output=True,encoding='utf-8')
            (args.output/f'{size}.log').write_text(run.stdout+run.stderr,encoding='utf-8')
            if run.returncode: report['sizes'].append({'size':size,'failed':True,'error':run.stderr[-3000:]})
            else: report['sizes'].append(json.loads((args.output/str(size)/'result.json').read_text(encoding='utf-8')))
            (args.output/'performance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            print(json.dumps(report['sizes'][-1]),flush=True)
            if run.returncode: break
