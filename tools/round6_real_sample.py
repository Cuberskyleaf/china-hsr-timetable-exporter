# -*- coding: utf-8 -*-
"""Retrieve one CC-BY release and reuse existing adapters for a bounded real sample."""
import csv,io,json,hashlib,zipfile,sqlite3
from collections import defaultdict
from pathlib import Path
from datetime import date,datetime,timezone
import requests,duckdb
from crtds.config import load_config
from crtds.gtfs import tables,calendar_services,gtfs_time
from crtds.ingest import ingest
from crtds.storage import Store
from crtds.od import build_station,select_services,dictionaries
from crtds.research import city_tier,digest
from crtds.exporters import write_table
from crtds.quality import quality
ROOT=Path(__file__).resolve().parents[1];OUT=ROOT/'reports/round6_sources';DOC=OUT/'source_documents';SAMPLE=OUT/'real_sample';SAMPLE.mkdir(exist_ok=True)
def save(path,obj):path.write_text(json.dumps(obj,ensure_ascii=False,indent=2,default=str),encoding='utf8')
def fetch(url,path):
    if path.exists():return path.read_bytes()
    r=requests.get(url,timeout=60);r.raise_for_status();path.write_bytes(r.content)
    save(path.with_suffix(path.suffix+'.receipt.json'),dict(url=url,final_url=r.url,status=r.status_code,acquired_at=datetime.now(timezone.utc).isoformat(),sha256=hashlib.sha256(r.content).hexdigest(),bytes=len(r.content)))
    return r.content
def main():
    release=json.loads((DOC/'gtfs_latest.bin').read_bytes());tag=release['tag_name']
    license=fetch(f'https://raw.githubusercontent.com/wensimehrp/chinese-railway-gtfs/{tag}/LICENSE',DOC/'new_gtfs_LICENSE.txt')
    readme=fetch(f'https://raw.githubusercontent.com/wensimehrp/chinese-railway-gtfs/{tag}/README.md',DOC/'new_gtfs_README.md')
    assert b'Attribution 4.0 International' in license and b'CC BY 4.0' in readme
    asset=next(a for a in release['assets'] if a['name']=='output_gtfs.zip')
    raw=fetch(asset['browser_download_url'],DOC/(tag+'.zip'));sha=hashlib.sha256(raw).hexdigest()
    assert len(raw)==asset['size']
    if asset.get('digest'):assert asset['digest']=='sha256:'+sha
    data=tables(raw);active=calendar_services(data,date(2026,10,24));group=defaultdict(list)
    for r in data['stop_times.txt']:group[r['trip_id']].append(r)
    old=duckdb.connect(str(ROOT/'crtds_workspace/research_usability/crtds.duckdb'),read_only=True)
    candidates={r[0].split(':')[-1]:json.loads(r[1]) for r in old.execute("SELECT station_id,payload FROM station_candidates WHERE mapping_version='round5-evidence-audit-v1'").fetchall()}
    selected=[];typecounts=defaultdict(int)
    for trip in sorted(data['trips.txt'],key=lambda t:t.get('trip_short_name','')):
        display=trip.get('trip_short_name') or trip['route_id'];kind=display[0]
        if trip['service_id'] not in active or kind not in 'GDCKTZ' or typecounts[kind]>=2:continue
        stops=sorted(group[trip['trip_id']],key=lambda r:int(r['stop_sequence']))
        cities={candidates.get(s['stop_id'],{}).get('city_adcode') for s in stops}
        if '110000' not in cities or not cities.intersection({'310000','120000'}):continue
        selected.append(trip);typecounts[kind]+=1
    ids={r['trip_id'] for r in selected};routes={r['route_id'] for r in selected};cal={r['service_id'] for r in selected}
    stopids={s['stop_id'] for tid in ids for s in group[tid]}
    filters={'trips.txt':lambda r:r['trip_id'] in ids,'routes.txt':lambda r:r['route_id'] in routes,'stop_times.txt':lambda r:r['trip_id'] in ids,
      'stops.txt':lambda r:r['stop_id'] in stopids,'calendar_dates.txt':lambda r:r['service_id'] in cal,'calendar.txt':lambda r:r['service_id'] in cal}
    subset=SAMPLE/'selected_real_gtfs.zip'
    with zipfile.ZipFile(subset,'w',zipfile.ZIP_DEFLATED) as z:
        for name,rows in data.items():
            if not rows:continue
            rows=[r for r in rows if filters.get(name,lambda r:True)(r)]
            if not rows:continue
            stream=io.StringIO(newline='');w=csv.DictWriter(stream,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
            z.writestr(zipfile.ZipInfo(name,(1980,1,1,0,0,0)),stream.getvalue().encode('utf8'),compress_type=zipfile.ZIP_DEFLATED)
    config=load_config(ROOT/'configs/round3_real.yaml');source=config.sources['gtfs'].model_copy(update={'source_version':tag})
    options=dict(config.gtfs,service_date='2026-10-24',snapshot_published_at=release['published_at'],source_url=release['html_url'],attribution=f'wensimehrp and contributors; {tag}; CC BY 4.0; selected rows/normalization by CRTDS')
    workspace=ROOT/'crtds_workspace/round6_real_sample'
    with Store(workspace) as store:
        receipt=ingest(subset,source,workspace,store=store,mapping=options);save(SAMPLE/'import_receipt.json',receipt)
        services=select_services(store);build_station(store,services)
        for code in stopids:
            if code not in candidates:continue
            p=dict(candidates[code],station_id=f'{source.source_id}:{tag}:{code}',mapping_version='round6-exploratory-carried-candidates',service_date='2026-10-24',status='PROVISIONAL' if candidates[code]['city_adcode'] else 'UNMATCHED',temporal_validity='UNVERIFIED',note='Previous candidate reused for sensitivity only; no new evidence or administrative approval')
            store.conn.execute('INSERT INTO station_candidates VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING',[p['station_id'],p['mapping_version'],p['status'],p['city_adcode'],json.dumps(p,ensure_ascii=False),digest(p)])
        cities,coverage=city_tier(store,'round6-exploratory-carried-candidates','EXPLORATORY','2026-10-24',source.source_id,tag)
        stops=dictionaries(store.conn.execute('SELECT t.*,s.display_code FROM train_stops t JOIN train_services s USING(service_id) ORDER BY service_id,CAST(stop_sequence AS INTEGER)'))
        od=dictionaries(store.conn.execute('SELECT * FROM station_od ORDER BY service_id,origin_sequence,destination_sequence'))
        for name,rows in [('services',services),('train_stops',stops),('station_od',od),('city_od',cities)]:
            for fmt in ('csv','parquet'):write_table(SAMPLE/(name+'.'+fmt),rows,[])
        q=quality(store,workspace);save(SAMPLE/'quality.json',q)
        checks=[]
        for s in services:
            original=sorted(group[s['train_no']],key=lambda r:int(r['stop_sequence']));actual=[r for r in stops if r['service_id']==s['service_id']]
            assert len(original)==len(actual)
            for a,b in zip(original,actual):
                assert a['stop_id']==b['station_id'].split(':')[-1] and int(a['stop_sequence'])==int(b['stop_sequence'])
                for raw_field,normalized in [('arrival_time','arrival_datetime'),('departure_time','departure_datetime')]:
                    expected,_=gtfs_time(a[raw_field],date(2026,10,24))
                    assert datetime.fromisoformat(expected)==b[normalized]
            checks.append(dict(display_code=s['display_code'],train_no=s['train_no'],service_id=s['service_id'],stops=len(actual),origin=actual[0]['station_id'],destination=actual[-1]['station_id'],departure=actual[0]['departure_datetime'],arrival=actual[-1]['arrival_datetime'],source_version=tag,planned_origin_date='2026-10-24',same_source_parse_check=True,independent_authority=False))
        save(SAMPLE/'service_checks.json',checks)
        save(SAMPLE/'quarantine.json',dictionaries(store.conn.execute('SELECT * FROM quarantined_rows')))
        assert len(od)==sum(r['stops']*(r['stops']-1)//2 for r in checks)
        result=dict(release=tag,published_at=release['published_at'],full_zip_sha256=sha,total_feed_trips=len(data['trips.txt']),target_calendar_trips=sum(t['service_id'] in active for t in data['trips.txt']),selected_trips=len(selected),accepted=len(services),types=dict(typecounts),stop_rows=len(stops),station_od=len(od),city_od=len(cities),coverage=coverage,crossday_services=sum(any(r['arrival_day_offset'] or r['departure_day_offset'] for r in stops if r['service_id']==s['service_id']) for s in services),actual_operation=None,ticket_saleability=None,independent_authority=False)
        save(SAMPLE/'summary.json',result);print(json.dumps(result,ensure_ascii=False),flush=True)
    old.close()
    (SAMPLE/'ATTRIBUTION.md').write_text(f'# Real source subset\n\nSource: {release["html_url"]}\n\nCC BY 4.0, wensimehrp and contributors. License: https://creativecommons.org/licenses/by/4.0/ . Original rows selected and CSV serialization/normalization changed by CRTDS; not synthetic. No official endorsement. Coordinates have OSM provenance and are not independently verified. Source license does not authorize querying 12306. Candidate cities are carried forward solely as exploratory labels; no target-date administrative verification.\n',encoding='utf8')
if __name__=='__main__':main()
