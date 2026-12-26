# -*- coding: utf-8 -*-
"""Actual-document pilot audit, no new model or network collector."""
import csv,json,hashlib,re,html,shutil,zipfile
from pathlib import Path
from collections import Counter
import duckdb
from crtds.storage import Store
from crtds.research import city_tier,digest
from crtds.evidence import mapping_verdict,check_artifact,import_batch
from crtds.exporters import write_table
from pilot_fetch import ROOT
from pilot_references import REFERENCES
REPO=Path(__file__).resolve().parents[1]
S=ROOT/'sources'
def save(name,data):
    (ROOT/name).write_text(json.dumps(data,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
def clean(s):return html.unescape(re.sub('<[^>]+>','',s)).strip()
def main():
    selected=json.loads((ROOT/'selection.json').read_text(encoding='utf-8'))
    raw=(S/'official_station_city.html').read_text(encoding='utf-8')
    pairs=[]
    for tr in re.findall(r'<tr[^>]*>(.*?)</tr>',raw,re.S|re.I):
        cells=[clean(c) for c in re.findall(r'<td[^>]*>(.*?)</td>',tr,re.S|re.I)]
        if len(cells)==2:pairs.append(cells)
    official={station:city for city,station in pairs}
    code_rows=[x.split('|') for x in (S/'official_station_codes.js').read_text(encoding='utf8').split('@')]
    official_codes={x[2]:x[1] for x in code_rows if len(x)>7}
    def admin(year):return dict(line.split(maxsplit=1) for line in (S/('admin'+year+'.txt')).read_text(encoding='utf-8').splitlines() if line.strip())
    a23,a24,a25=admin('2023'),admin('2024'),admin('2025')
    diffs={year:(S/('admin_'+year+'.diff')).read_text(encoding='utf8') for year in ('2023_2024','2024_2025')}
    coordinates=list(csv.DictReader((S/'gtfs_coordinates.csv').open(encoding='utf8')))
    parent=REPO/'crtds_workspace/round5/crtds.duckdb'
    parent_hash=hashlib.sha256(parent.read_bytes()).hexdigest()
    connection=duckdb.connect(str(parent),read_only=True)
    station_reviews=[];ledger=[]
    for r in selected:
        p=json.loads(r['evidence_json']);code=r['candidate_city'];name=r['station_name']
        mca=json.loads((S/('mca_'+code+'.json')).read_text(encoding='utf-8'))
        exact=[x for x in mca['data'] if x['code']==code+'000']
        assert len(exact)==1
        mca_city=exact[0]['name'];same=official.get(name)==mca_city
        aliases=connection.execute('SELECT station_id,station_code FROM stations WHERE station_name=? ORDER BY station_id',[name]).fetchall()
        findings=dict(station_id=r['station_id'],station_name=name,station_code=p['station_code'],city_adcode=code,city_name=mca_city,
          sample_rank=r['rank'],affected_services=int(r['affected_services']),affected_station_od=int(r['affected_station_od']),
          official_name_city_match=same,official_city_source='sources/official_station_city.html',
          admin_2025_source='sources/mca_'+code+'.json',admin_2023_name=a23.get(code),admin_2025_name=a25.get(code),
          code_name_2023_2025_equal=a23.get(code)==a25.get(code)==mca_city,
          admin_2024_name=a24.get(code),code_name_three_years_equal=a23.get(code)==a24.get(code)==a25.get(code)==mca_city,
          annual_change_entries={year:[line for line in text.splitlines() if code in line] for year,text in diffs.items()},
          code_evidence='Exact code/name in downloaded official 12306 static dictionary; retrieved-date observation',
          official_code_name_match=official_codes.get(p['station_code'])==name,
          same_name_ids=aliases,identity_disambiguation_required=len(aliases)>1,
          longitude=p['longitude'],latitude=p['latitude'],coordinate_reference_system='WGS84 as declared by GTFS publisher',
          coordinate_independent_verification=False,position_source='Existing OSM-derived publisher coordinates; OSM pilot request HTTP 406',
          coordinate_conversion='Publisher gen_gtfs.py formats lat/lon to six decimals; comparison reproduces that exact formatting',
          publisher_coordinate_matches=[c for c in coordinates if c['station_name']==name and float(format(float(c['lon']),'.6f'))==p['longitude'] and float(format(float(c['lat']),'.6f'))==p['latitude']],
          historical_assessment='2023 and 2025 code/name continuity supports stability; 2026 target-date boundary and station-change chain not complete. Different years alone are not rejection.',
          agent_reviewer='Codex source-document inspection',human_verifier=None,status='PROVISIONAL',
          target_date='2026-10-12',promotion=False,
          gaps=['Target-date historical continuity not fully evidenced','Original OSM object/version absent'])
        assert same and findings['official_code_name_match']
        station_reviews.append(findings)
        for typ,file,claim,valid_from,valid_to,authority in [
            ('MEMBERSHIP','official_station_city.html','Official page directly pairs station name with city; retrieved-date observation only',None,None,True),
            ('IDENTITY','official_station_codes.js','Official static dictionary exact telecode/name; retrieved-date observation only',None,None,True),
            ('ADMIN_CODE','mca_'+code+'.json','Official 2025-12-31 city code/name record','2025-12-31','2025-12-31',True)]:
            receipt=json.loads((S/(file+'.receipt.json')).read_text(encoding='utf8'))
            e=dict(evidence_id=digest([r['station_id'],typ,receipt['sha256']]),station_id=r['station_id'],city_adcode=code,
              administrative_version='MCA-2025-12-31',evidence_type=typ,source_url=receipt['url'],
              source_family='ChinaRailway' if typ in ('MEMBERSHIP','IDENTITY') else 'MCA',accessed_at=receipt['acquired_at'],
              artifact_path='sources/'+file,artifact_sha256=receipt['sha256'],claim=claim,
              valid_from=valid_from,valid_to=valid_to,authority_reviewed=authority,official_explicit=True,
              verifier='Codex source-document inspection',usage_basis='Public factual reference, local review; no bulk/republication license inferred')
            check_artifact(e,ROOT);ledger.append(e)
        verdict=mapping_verdict(r['station_id'],code,'MCA-2025-12-31','2026-10-12',ledger[-3:])
        assert verdict=='PROVISIONAL'
    save('station_reviews.json',station_reviews);save('station_evidence.json',ledger)
    write_table(ROOT/'station_reviews.csv',[{k:v for k,v in r.items() if not isinstance(v,(list,dict))} for r in station_reviews],[])
    # Human-inspected reference values are factual transcriptions, NOT comparable authority.
    values={
      'G1':('北京南','上海虹桥','06:30','11:24',294,'2026-10-17','DATE_MISMATCH','Reference explicitly uses 12306 times: shared upstream and later snapshot'),
      'G4':('苏州北','北京南','07:24','11:40',256,'2026-10-24','DATE_MISMATCH','Fetched page differs from search cached date and warns no recent running data'),
      'G140':('长白山','北京朝阳','09:57','14:31',274,'2026-10-25','DATE_MISMATCH','Actual page ignores URL requested date; source independence unknown'),
      'D535':('长白山','牡丹江','14:22','20:16',354,None,'INSUFFICIENT_EVIDENCE','Calendar shown Oct 3-9; timetable effective period and independent origin unknown'),
      'C1037':('敦化','珲春','06:40','08:16',96,'2026-10-25','DATE_MISMATCH','Actual page date differs from requested URL and cached search result'),
      'K271':('上海松江','井冈山','07:51','20:03',732,None,'INSUFFICIENT_EVIDENCE','Rolling calendar Oct24 onward; general public-data source statement, no dated authority'),
      'T110':(None,None,None,None,None,None,'NOT_CHECKED','Reference download HTTP403; search identifies 2024 timetable, not target-day evidence'),
      'T5601':('北京','秦皇岛','08:48','12:04',196,'2026-10-23','DATE_MISMATCH','Different-date nonauthoritative reference'),
      'Z601':('北京','菏泽','08:52','14:10',318,None,'INSUFFICIENT_EVIDENCE','Page updated Sep11; applicable interval and original authority unestablished'),
      '6245':('加格达奇','古莲','06:40','17:50',670,'2026-05-15','DATE_MISMATCH','Reference table dated May15 and includes internal time inconsistency; cannot validate October')}
    sequences={
      'G4':['苏州北','无锡东','南京南','济南西','北京南'],
      'G140':['长白山','白山东','通化','抚顺','沈阳北','北京朝阳'],
      'C1037':['敦化','大石头南','安图西','延吉西','图们北','珲春'],
      'D535':['长白山','永庆','敦化','蛟河西','吉林','长春','德惠西','哈尔滨西','阿城北','尚志南','亚布力西','牡丹江'],
      'K271':['上海松江','嘉兴','杭州南','诸暨','义乌','金华','衢州','上饶','鹰潭','吉安','井冈山'],
      'T5601':['北京','唐山北','滦县','昌黎','北戴河','秦皇岛'],
      'Z601':['北京','北京丰台','饶阳','衡水','临清','聊城','菏泽']}
    reviews=[]
    for train,ref in values.items():
        services=connection.execute('SELECT service_id,train_type,service_date FROM train_services WHERE display_code=?',[train]).fetchall()
        assert len(services)==1,(train,len(services))
        sid,kind,day=services[0]
        stops=connection.execute('''SELECT s.station_name,t.arrival_datetime,t.departure_datetime,t.stop_sequence FROM train_stops t
            JOIN stations s USING(station_id) WHERE service_id=? ORDER BY CAST(stop_sequence AS INTEGER)''',[sid]).fetchall()
        dep,arr=stops[0][2],stops[-1][1]
        observed=dict(display_code=train,origin=stops[0][0],destination=stops[-1][0],departure=dep.strftime('%H:%M'),arrival=arr.strftime('%H:%M'),
          duration_minutes=(arr-dep).total_seconds()/60,stop_sequence=[s[0] for s in stops],service_date=str(day),source_version='gtfs-20261012-065400')
        reference=dict(display_code=train if ref[6]!='NOT_CHECKED' else None,origin=ref[0],destination=ref[1],departure=ref[2],arrival=ref[3],duration_minutes=ref[4],stop_sequence=sequences.get(train),service_date=ref[5],source_version=None)
        checks=[dict(field=k,original=v,reference=reference[k],raw_equal=(v==reference[k]) if reference[k] is not None else None,
                     authoritative_comparable=False) for k,v in observed.items()]
        receipt=json.loads((S/('train_'+train+'.html.receipt.json')).read_text(encoding='utf8'))
        reviews.append(dict(service_id=sid,display_code=train,train_type=kind,cross_day=arr.date()>dep.date(),reference_url=REFERENCES[train],
           retrieved_at=receipt['acquired_at'],artifact='sources/train_'+train+'.html' if receipt.get('sha256') else None,
           artifact_sha256=receipt.get('sha256'),status=ref[6],reason=ref[7],independent_authority_established=False,checks=checks,
           distance_stratum='UNKNOWN; duration is not distance',actual_operation_verified=False))
    save('train_reviews.json',reviews)
    write_table(ROOT/'train_field_comparisons.csv',[dict(service_id=r['service_id'],display_code=r['display_code'],review_status=r['status'],**c) for r in reviews for c in r['checks']],[])
    connection.close()
    # Preserve the original and run the existing strict algorithm on a separate copy.
    ws=REPO/'crtds_workspace/evidence_pilot';ws.mkdir(exist_ok=True)
    if not (ws/'crtds.duckdb').exists():shutil.copy2(parent,ws/'crtds.duckdb')
    (ws/'sources').mkdir(exist_ok=True)
    for e in ledger:shutil.copy2(ROOT/e['artifact_path'],ws/e['artifact_path'])
    with Store(ws) as store:
        before,coverage=city_tier(store,'round5-evidence-audit-v1','VERIFIED','2026-10-12','chinese_railway_gtfs','gtfs-20261012-065400')
        packet=dict(batch_id='evidence-pilot-20261024-documents',parent_version='round5-evidence-audit-v1',
                    result_version='evidence-pilot-20261024-no-promotions',evidence=ledger,decisions=[])
        save('evidence_import_packet.json',packet)
        save('evidence_import_result.json',import_batch(store,ws,packet))
        after,after_coverage=city_tier(store,packet['result_version'],'VERIFIED','2026-10-12','chinese_railway_gtfs','gtfs-20261012-065400')
        assert before==after and coverage==after_coverage
        assert store.conn.execute('SELECT count(*) FROM station_evidence').fetchone()[0]==60
        for label in ['before','after']:
            write_table(ROOT/('strict_'+label+'.csv'),before,['service_date','origin_city','destination_city','frequency','min_duration'])
        affected=store.conn.execute('SELECT count(DISTINCT service_id) FROM train_stops WHERE station_id IN (SELECT unnest(?))',[[r['station_id'] for r in selected]]).fetchone()[0]
    assert hashlib.sha256(parent.read_bytes()).hexdigest()==parent_hash
    save('od_comparison.json',dict(promoted_stations=0,strict_before=len(before),strict_after=len(before),unique_directed_pairs_before=0,
         unique_directed_pairs_after=0,coverage_before=coverage,coverage_after=coverage,changed_services=0,pilot_touching_services=affected,
         frequency_matrix_changes=None,duration_matrix_changes=None,reason='No admissible promotions; empty matrices represent missing verified coverage, not zero supply',source_database_unchanged=True,source_sha256=parent_hash))
    # Verify released file bytes against previously used local members.
    with zipfile.ZipFile(S/'gtfs_data.zip') as z:
        assert z.testzip() is None
        members=[]
        for name in z.namelist():
            h=hashlib.sha256(z.read(name)).hexdigest();old=REPO/'.research/2026-10-13-gtfs/latest_core'/name
            members.append(dict(name=name,bytes=z.getinfo(name).file_size,sha256=h,existing_core_equal=(hashlib.sha256(old.read_bytes()).hexdigest()==h) if old.exists() else None))
    save('gtfs_members.json',members)
    receipts=[dict(file=p.name,**json.loads(p.read_text(encoding='utf8'))) for p in sorted(S.glob('*.receipt.json'))]
    save('source_receipts.json',receipts)
    save('summary.json',dict(stations=20,official_station_city_matches=sum(r['official_name_city_match'] for r in station_reviews),
        official_admin_matches=20,official_telecode_matches=20,admin2023_2025_name_code_matches=sum(r['code_name_three_years_equal'] for r in station_reviews),
        publisher_coordinate_matches=sum(bool(r['publisher_coordinate_matches']) for r in station_reviews),
        ambiguous_station_names=sum(r['identity_disambiguation_required'] for r in station_reviews),station_promotions=0,
        services=10,train_statuses=dict(Counter(r['status'] for r in reviews)),independent_authoritative_pass=0,
        cross_day_services=sum(r['cross_day'] for r in reviews),stage_complete=False))
    for r in receipts:
        if r.get('sha256'):assert hashlib.sha256((S/r['file'].removesuffix('.receipt.json')).read_bytes()).hexdigest()==r['sha256']
    save('manifest.json',{str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(ROOT.rglob('*')) if p.is_file() and p.name!='manifest.json'})
    print((ROOT/'summary.json').read_text(encoding='utf8'))
if __name__=='__main__':main()
