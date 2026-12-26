# -*- coding: utf-8 -*-
"""Reproducible licensed local-feed acceptance. Never queries railway services."""
import csv
import hashlib
import json
import shutil
import sys
from datetime import date
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from crtds.config import load_config
from crtds.storage import Store
from crtds.gtfs import pack_directory,tables,calendar_services
from crtds.ingest import ingest
from crtds.od import select_services,build_station,dictionaries
from crtds.od_sql import materialize_city
from crtds.registry import import_registry,review_registry,publish_mappings,registry_rows
from crtds.validation import audit_gtfs_sample
from crtds.exporters import write_table
from crtds.gis import export_gis
from crtds.quality import quality


def dump(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str),encoding='utf-8')


def main():
    config=load_config(ROOT/'configs/round3_real.yaml');source=config.sources['gtfs']
    output=ROOT/'reports/round3/real';output.mkdir(parents=True,exist_ok=True)
    folder=ROOT/'.research/2026-10-13-gtfs/latest_core'
    archive=pack_directory(folder,output/'licensed_gtfs_core.zip');raw=archive.read_bytes();data=tables(raw)
    create_fixture(data)
    for name in ('release_LICENSE','gtfs-20261012-065400_README.md','manifest.json'):
        original=folder/name if name=='manifest.json' else folder.parent/name
        if original.exists(): shutil.copy2(original,output/name)
    with Store(config.workspace) as store:
        result=ingest(archive,source,config.workspace,mapping=config.gtfs,store=store)
        dump(output/'import_receipt.json',result)
        if store.conn.execute('SELECT count(*) FROM train_services').fetchone()[0]==0: raise RuntimeError(result)
        services=select_services(store,'2026-10-12',source.source_id,source.source_version)
        od_count=build_station(store,services)
        # These three links were reviewed against separate government location/code publications.
        refs={
          'VNP':('北京市','110000','北京市','https://www.beijing.gov.cn/ywdt/gqrd/202601/t20260109_4414248.html','https://mzj.beijing.gov.cn/art/2026/7/16/art_9984_692516.html'),
          'NKH':('南京市','320100','江苏省','https://www.nanjing.gov.cn/msxx/202604/t20260424_5829160.html','https://amr.nanjing.gov.cn/ztzl/bzhzl/tzgg/202501/P020250122587543353955.pdf'),
          'AOH':('上海市','310000','上海市','https://www.shanghai.gov.cn/nw15343/20261008/269555d68fea4876bd41495248f27894.html','https://mzj.sh.gov.cn/MZ_zhuzhan1539_0-2-8-1459/20260727/535996b5abd045baac0c65552f4527d9.html')}
        records=[];reviews=[]
        for r in data['stops.txt']:
            code=r['stop_id']; sid=f'{source.source_id}:{source.source_version}:{code}'
            item=dict(record_id=sid+':snapshot',station_id=sid,station_code=code,station_name=r['stop_name'],
                      source_id=source.source_id,source_version=source.source_version,valid_from='2026-10-12',valid_to='2026-10-12',
                      mapping_status='UNMATCHED',lifecycle='UNKNOWN')
            if r.get('stop_lon') and r.get('stop_lat'):
                item.update(longitude=float(r['stop_lon']),latitude=float(r['stop_lat']),coordinate_source=config.gtfs['source_url']+'; upstream OSM/interpolation not independently validated',coordinate_status='PROVISIONAL')
            if code in refs:
                city,adcode,province,location,admin=refs[code]
                evidence=location+' ; '+admin
                item.update(city_name=city,city_adcode=adcode,province=province,mapping_source=evidence,mapping_version='official-doc-subset-2026',mapping_status='PROVISIONAL')
                reviews.append(dict(review_id=code+':government-doc-check',record_id=item['record_id'],status='VERIFIED',evidence=evidence,
                                    reviewer='agent:government_location_and_code_document_review',reviewed_at='2026-10-23T19:30:00+08:00'))
            records.append(item)
        dump(output/'station_registry_input.json',records);dump(output/'mapping_reviews.json',reviews)
        import_registry(store,config.workspace,output/'station_registry_input.json',source)
        review_registry(store,config.workspace,output/'mapping_reviews.json')
        mapping=publish_mappings(store,'2026-10-12','official-doc-subset-2026')
        rows=registry_rows(store,'2026-10-12');write_table(output/'station_registry.csv',rows,[]);write_table(output/'station_registry.parquet',rows,[])
        sample=audit_gtfs_sample(store,config.workspace,raw,150)
        materialize_city(store,services,'official-doc-subset-2026')
        city=dictionaries(store.conn.execute('SELECT * FROM city_result'))
        for fmt in ('csv','parquet'): write_table(output/('city_od.'+fmt),city,[])
        for name,query in {
            'station_od': 'SELECT o.*,s.display_code,s.train_no,s.train_type,s.source_id,s.source_version FROM station_od o JOIN train_services s USING(service_id) ORDER BY service_id,CAST(origin_sequence AS INTEGER),CAST(destination_sequence AS INTEGER)',
            'train_stops': 'SELECT t.*,s.service_date,s.display_code,s.source_version FROM train_stops t JOIN train_services s USING(service_id) ORDER BY service_id,CAST(stop_sequence AS INTEGER)',
            'quarantine': 'SELECT * FROM quarantined_rows'}.items():
            for fmt in ('csv','parquet'):
                dest=str((output/(name+'.'+fmt)).resolve()).replace("'","''")
                store.conn.execute(f"COPY ({query}) TO '{dest}' (FORMAT {fmt.upper()},"+('HEADER TRUE)' if fmt=='csv' else "COMPRESSION ZSTD)"))
        cities=sorted({r[k] for r in city for k in ('origin_city','destination_city')})
        for name,field in [('frequency','frequency'),('min-duration','min_duration')]:
            index={(r['origin_city'],r['destination_city']):r[field] for r in city}
            matrix=[dict(origin_city=a,**{b:index.get((a,b)) for b in cities}) for a in cities]
            for fmt in ('csv','parquet'): write_table(output/(name+'_matrix.'+fmt),matrix,[])
        gis=export_gis(store,city,output/'gis','official-doc-subset-2026','2026-10-12')
        active=calendar_services(data,date(2026,10,12));expected=sum(t['service_id'] in active for t in data['trips.txt'])
        g1=dictionaries(store.conn.execute("SELECT o.*,s.display_code FROM station_od o JOIN train_services s USING(service_id) WHERE s.display_code='G1' ORDER BY CAST(origin_sequence AS INTEGER),CAST(destination_sequence AS INTEGER)"))
        dump(output/'g1_od_example.json',g1)
        measured_options=dict(config.gtfs,acquired_at=store.conn.execute('SELECT min(acquired_at) FROM service_provenance').fetchone()[0])
        report=dict(source=source.model_dump(),gtfs=measured_options,content_sha256=hashlib.sha256(raw).hexdigest(),
            raw_stations=len(data['stops.txt']),raw_trips=len(data['trips.txt']),active_planned_trips=expected,accepted_services=len(services),
            valid_service_ratio=len(services)/expected,quarantined_services=expected-len(services),station_od=od_count,city_od_rows=len(city),
            mapping=mapping,mapping_success_ratio=mapping['published']/len(records),sample=sample,gis=gis,
            national_coverage='unknown; feed is a third-party planned snapshot, not a national census',
            independent_authority_blocker='No independent authoritative timetable for this exact origin service date has been acquired; 100-service authority target NOT met',
            verified_ticket_od=store.conn.execute("SELECT count(*) FROM station_od WHERE evidence_status='VERIFIED'").fetchone()[0],
            quality=quality(store,config.workspace))
        dump(output/'validation_report.json',report)
        dump(output/'export_manifest.json',dict(generated_at=__import__('crtds.ingest',fromlist=['now']).now(),service_date='2026-10-12',source=source.model_dump(),
            mapping_version='official-doc-subset-2026',evidence='station OD includes POTENTIAL/NOT_SALEABLE; city OD POTENTIAL only',
            train_types=sorted({s['train_type'] for s in services}),input_sha256=report['content_sha256'],attribution=config.gtfs['attribution'],
            files={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in output.iterdir() if p.suffix in ('.csv','.parquet')}))
        print(json.dumps({k:report[k] for k in ('raw_stations','active_planned_trips','accepted_services','quarantined_services','station_od','city_od_rows','mapping_success_ratio','sample')},ensure_ascii=False),flush=True)


def create_fixture(data):
    fixture=ROOT/'tests/fixtures/gtfs_real';fixture.mkdir(parents=True,exist_ok=True)
    trips=[r for r in data['trips.txt'] if r['trip_id'] in ('24000000G10L','24000000D131')]
    ids={r['trip_id'] for r in trips};times=[r for r in data['stop_times.txt'] if r['trip_id'] in ids];codes={r['stop_id'] for r in times}
    subset={'trips.txt':trips,'stop_times.txt':times,'stops.txt':[r for r in data['stops.txt'] if r['stop_id'] in codes],
        'agency.txt':data['agency.txt'],'calendar_dates.txt':[r for r in data['calendar_dates.txt'] if r['date']=='20261012' and r['service_id'] in {t['service_id'] for t in trips}]}
    for name,rows in subset.items():
        with (fixture/name).open('w',encoding='utf-8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    (fixture/'README.md').write_text('# Real published GTFS subset\n\nSource: https://github.com/wensimehrp/chinese-railway-gtfs/releases/tag/gtfs-20261012-065400\n\nCC BY 4.0, wensimehrp and contributors. Unmodified selected rows from locally archived release; subset made by CRTDS. G1 is a published planned timetable; D1 deliberately retains source time inversion. Neither is proof of actual operation or saleability. No synthetic records. Full member SHA256 manifest: reports/round3/real/manifest.json.\n',encoding='utf-8')

if __name__=='__main__':
    if '--fixture-only' in sys.argv:
        create_fixture(tables((ROOT/'reports/round3/real/licensed_gtfs_core.zip').read_bytes()))
    else: main()
