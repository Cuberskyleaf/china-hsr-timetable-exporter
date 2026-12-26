# -*- coding: utf-8 -*-
import csv
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path
from datetime import datetime, timedelta
import duckdb
import pytest
import yaml
import pyarrow as pa
import pyarrow.parquet as pq
from openpyxl import Workbook
from typer.testing import CliRunner
from crtds.config import Source
from crtds.ingest import ingest
from crtds.jobs import resume
from crtds.storage import Store, SCHEMA
from crtds.od import select_services, build_station, station_rows, city_rows, potential_pairs
from crtds.stations import import_reference, mapping_report
from crtds.exporters import export_dataset
from crtds.cli import app

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / 'tests/fixtures'
MAPPING = yaml.safe_load((ROOT / 'configs/timetable_mapping.yaml').read_text(encoding='utf-8'))
SOURCE = Source(source_id='synthetic_fixture',source_version='v2',usage_basis='Synthetic software tests',allow_archive=True)


def table_rows():
    return list(csv.DictReader(io.StringIO((FIXTURES/'five_stops.csv').read_text(encoding='utf-8'))))


def write_rows(tmp_path, rows, fmt='csv'):
    path = tmp_path / ('input.' + fmt)
    if fmt == 'csv':
        with path.open('w',encoding='utf-8',newline='') as stream:
            writer = csv.DictWriter(stream,fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    elif fmt == 'xlsx':
        wb = Workbook()
        wb.active.append(list(rows[0]))
        for row in rows:
            wb.active.append(list(row.values()))
        wb.save(path)
    else:
        pq.write_table(pa.Table.from_pylist(rows),path)
    return path


def seed(tmp_path):
    assert ingest(FIXTURES/'five_stops.csv',SOURCE,tmp_path,mapping=MAPPING)['status']=='COMPLETED'
    with Store(tmp_path) as store:
        import_reference(store,tmp_path,FIXTURES/'city_mappings.json','mapping')


@pytest.mark.parametrize('fmt',['csv','xlsx','parquet'])
def test_formats_and_duplicate_rows(tmp_path,fmt):
    rows=table_rows()
    rows.append(rows[1].copy())
    path=write_rows(tmp_path,rows,fmt)
    assert ingest(path,SOURCE,tmp_path,mapping=MAPPING)['inserted']==11
    assert ingest(path,SOURCE,tmp_path,mapping=MAPPING)['inserted']==0
    with Store(tmp_path) as store:
        assert store.conn.execute('SELECT count(*) FROM train_stops').fetchone()[0]==5
        assert build_station(store,select_services(store))==10
        # Hand arithmetic from the fixed CSV: origin departure -> destination arrival.
        expected={('01','02'):30, ('01','03'):90, ('01','04'):180, ('01','05'):240,
                  ('02','03'):55, ('02','04'):145, ('02','05'):205,
                  ('03','04'):85, ('03','05'):145, ('04','05'):55}
        assert {(r['origin_sequence'],r['destination_sequence']):r['duration_minutes']
                for r in station_rows(store,select_services(store))}==expected


def test_five_station_expected_pairs(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        services=select_services(store)
        assert build_station(store,services)==10
        rows=station_rows(store,services)
        assert {(r['origin_station_id'],r['destination_station_id']) for r in rows}=={(f'S{i}',f'S{j}') for i in range(1,6) for j in range(i+1,6)}
        assert all(r['evidence_status']=='POTENTIAL' for r in rows)
        assert len(city_rows(store,rows,'synthetic-2026'))==10
        first=next(r for r in rows if r['origin_station_id']=='S1' and r['destination_station_id']=='S5')
        assert first['duration_minutes']==240
        assert first['arrival_datetime'].day==24 and first['departure_datetime'].day==23
        assert build_station(store,services)==10
        assert store.conn.execute('SELECT count(*) FROM station_od').fetchone()[0]==10


@pytest.mark.parametrize('n,expected',[(0,0),(1,0),(2,1),(5,10)])
def test_pure_short_sequences(n,expected):
    rows=[dict(stop_sequence=str(i+1),station_id=str(i),arrival_datetime=None,departure_datetime=None) for i in range(n)]
    assert len(potential_pairs(rows))==expected


@pytest.mark.parametrize('seqs',[['2','1'],['1','1'],['0','1']])
def test_wrong_sequences(seqs):
    with pytest.raises(ValueError,match='ordered'):
        potential_pairs([dict(stop_sequence=s,station_id=s) for s in seqs])


@pytest.mark.parametrize('minutes',[0,-1,10081])
def test_duration_anomaly(minutes):
    stamp=datetime.fromisoformat('2026-10-23T00:00:00+08:00')
    with pytest.raises(ValueError):
        potential_pairs([dict(stop_sequence='1',station_id='A',departure_datetime=stamp),
                         dict(stop_sequence='2',station_id='B',arrival_datetime=stamp+timedelta(minutes=minutes))])


def test_bad_row_isolates_entire_service(tmp_path):
    rows=table_rows()
    extra=[dict(r,runtime_id='bad') for r in rows]
    extra[2]['arrival']='impossible'
    path=write_rows(tmp_path,rows+extra)
    result=ingest(path,SOURCE,tmp_path,mapping=MAPPING)
    assert result['status']=='PARSE_ERROR' and result['quarantined_rows']==5
    with Store(tmp_path) as store:
        assert len(select_services(store))==1
        assert store.conn.execute('SELECT count(*) FROM quarantined_rows').fetchone()[0]==5
        assert resume(store,tmp_path)==[]
        assert resume(store,tmp_path,retry_parse=True)[0]['inserted']==0


@pytest.mark.parametrize('change',['missing_column','missing_offset','bad_date','corrupt_file','single_stop'])
def test_format_failure_not_no_service(tmp_path,change):
    rows=table_rows()
    if change=='missing_column':
        for row in rows: del row['sequence']
    elif change=='missing_offset': rows[1]['arrival_day']=''
    elif change=='bad_date':
        for row in rows: row['service_date']='2026-02-30'
    elif change=='single_stop': rows=rows[:1]
    path=write_rows(tmp_path,rows)
    if change=='corrupt_file':
        path=tmp_path/'bad.xlsx'; path.write_bytes(b'broken zip')
    assert ingest(path,SOURCE,tmp_path,mapping=MAPPING)['status'] in ('PARSE_ERROR','FAILED')
    with Store(tmp_path) as store:
        assert len(select_services(store))==0
        assert store.jobs()[0]['status']!='NO_SERVICE'


def test_same_display_different_instances_and_dates(tmp_path):
    rows=table_rows()
    path=write_rows(tmp_path,rows+[dict(r,runtime_id='other') for r in rows]+[dict(r,service_date='2026-10-24') for r in rows])
    assert ingest(path,SOURCE,tmp_path,mapping=MAPPING)['status']=='COMPLETED'
    with Store(tmp_path) as store:
        assert len(select_services(store))==3
        assert build_station(store,select_services(store))==30
        import_reference(store,tmp_path,FIXTURES/'city_mappings.json','mapping')
        city=city_rows(store,station_rows(store,select_services(store)),'synthetic-2026')
        assert {r['frequency'] for r in city if r['service_date']=='2026-10-23'}=={2}
        assert {r['frequency'] for r in city if r['service_date']=='2026-10-24'}=={1}
        with pytest.raises(ValueError,match='exactly one'):
            export_dataset(store,tmp_path,select_services(store),tmp_path/'out',mapping_version='synthetic-2026')


def test_intracity_dedup_duration_mean(tmp_path):
    rows=table_rows()
    second=[dict(r,runtime_id='second') for r in rows]
    second[-1]['arrival']='04:00'
    assert ingest(write_rows(tmp_path,rows+second),SOURCE,tmp_path,mapping=MAPPING)['status']=='COMPLETED'
    maps=json.loads((FIXTURES/'city_mappings.json').read_text(encoding='utf-8'))
    maps[1]['city_adcode']='110000'; maps[1]['city_name']='北京'
    path=tmp_path/'maps.json'; path.write_text(json.dumps(maps),encoding='utf-8')
    with Store(tmp_path) as store:
        import_reference(store,tmp_path,path,'mapping')
        services=select_services(store); build_station(store,services)
        city=city_rows(store,station_rows(store,services),'synthetic-2026')
        target=next(r for r in city if r['origin_city']=='110000' and r['destination_city']=='310000')
        assert target['frequency']==2 and target['frequency_G']==2
        assert target['min_duration']==205 and target['mean_duration']==235
        assert target['earliest_departure'].hour==23 and target['earliest_departure'].minute==0
        assert target['latest_departure'].minute==35
        assert not any(r['intracity'] for r in city)
        intra=city_rows(store,station_rows(store,services),'synthetic-2026',True)
        assert next(r for r in intra if r['intracity'])['frequency']==2


def test_unmapped_and_missing_time_retained(tmp_path):
    rows=table_rows(); rows[-1]['arrival']=''; rows[-1]['arrival_day']=''
    ingest(write_rows(tmp_path,rows),SOURCE,tmp_path,mapping=MAPPING)
    with Store(tmp_path) as store:
        services=select_services(store); build_station(store,services)
        od=station_rows(store,services)
        assert len(od)==10 and sum(r['duration_minutes'] is None for r in od)==4
        assert city_rows(store,od,'unknown')==[]
        assert all(r['status']=='PENDING_REVIEW' for r in mapping_report(store,services,'unknown'))


def test_evidence_separate_and_rebuild(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        services=select_services(store); sid=services[0]['service_id']
        records=[dict(service_id=sid,origin_sequence='01',destination_sequence='05',status='VERIFIED',reference='synthetic reviewed fixture only',reviewed_by='test',reviewed_at='2026-10-23T12:00:00+08:00'),
                 dict(service_id=sid,origin_sequence='01',destination_sequence='02',status='NOT_SALEABLE',reference='synthetic prohibition',reviewed_by='test',reviewed_at='2026-10-23T12:00:00+08:00')]
        path=tmp_path/'evidence.json'; path.write_text(json.dumps(records),encoding='utf-8')
        import_reference(store,tmp_path,path,'evidence'); import_reference(store,tmp_path,path,'evidence')
        build_station(store,services)
        assert len(station_rows(store,services,'VERIFIED'))==1
        assert len(station_rows(store,services,'POTENTIAL'))==8
        assert len(station_rows(store,services,'NOT_SALEABLE'))==1
        assert city_rows(store,station_rows(store,services,'VERIFIED'),'synthetic-2026')[0]['verified_connection'] is True


@pytest.mark.parametrize('fmt',['csv','parquet'])
def test_export_values_and_reproducible_bytes(tmp_path,fmt):
    seed(tmp_path)
    with Store(tmp_path) as store:
        services=select_services(store)
        a=export_dataset(store,tmp_path,services,tmp_path/'out',fmt,mapping_version='synthetic-2026')
        b=export_dataset(store,tmp_path,services,tmp_path/'out2',fmt,mapping_version='synthetic-2026')
        assert a['outputs']==b['outputs']
        assert a['outputs']['station_od.'+fmt]['rows']==10
        path=tmp_path/'out'/('frequency_POTENTIAL_matrix.'+fmt)
        if fmt=='csv':
            with path.open(encoding='utf-8') as stream: matrix=list(csv.DictReader(stream))
            row=next(r for r in matrix if r['origin_city']=='110000')
            assert row['310000']=='1' and row['110000']==''
        else:
            matrix=pq.read_table(path).to_pylist()
            row=next(r for r in matrix if r['origin_city']=='110000')
            assert row['310000']==1 and row['110000'] is None


def test_v1_migration_preserves_record(tmp_path):
    conn=duckdb.connect(str(tmp_path/'crtds.duckdb')); conn.execute(SCHEMA)
    conn.execute("INSERT INTO collection_jobs VALUES ('j','s','v','hash','p','COMPLETED',1,NULL,'stamp')")
    conn.execute("INSERT INTO stations(station_id,station_name,job_id) VALUES ('s','原始站','j')")
    before=conn.execute('SELECT * FROM stations').fetchall(); conn.close()
    with Store(tmp_path) as store:
        assert store.conn.execute('SELECT * FROM stations').fetchall()==before
        assert store.conn.execute('SELECT version FROM schema_meta').fetchall()==[(6,)]
    with Store(tmp_path) as store: assert store.conn.execute('SELECT count(*) FROM stations').fetchone()[0]==1


def test_restart_resume_uses_archive_and_frozen_mapping(tmp_path,monkeypatch):
    original=Store.insert_bundle
    def interrupted(self,bundle,job_id):
        original(self,bundle,job_id); raise KeyboardInterrupt()
    monkeypatch.setattr(Store,'insert_bundle',interrupted)
    with pytest.raises(KeyboardInterrupt): ingest(FIXTURES/'five_stops.csv',SOURCE,tmp_path,mapping=MAPPING)
    monkeypatch.setattr(Store,'insert_bundle',original)
    code="from pathlib import Path; from crtds.storage import Store; from crtds.jobs import resume; p=Path(__import__('sys').argv[1]); s=Store(p); r=resume(s,p); assert r[0]['status']=='COMPLETED'; s.conn.close()"
    result=subprocess.run([sys.executable,'-c',code,str(tmp_path)],capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    with Store(tmp_path) as store:
        assert store.jobs()[0]['attempts']==2
        assert len(select_services(store))==1


def test_cli_full_workflow(tmp_path):
    config=tmp_path/'config.yaml'
    config.write_text(yaml.safe_dump(dict(workspace='work',sources={'local':SOURCE.model_dump()},mapping=MAPPING,
        analysis={'service_date':'2026-10-23','mapping_version':'synthetic-2026'})),encoding='utf-8')
    runner=CliRunner(); prefix=['--config',str(config)]
    commands=[['ingest','--path',str(FIXTURES/'five_stops.csv')],['import-mappings','--path',str(FIXTURES/'city_mappings.json')],
        ['build-od','--level','station'],['build-od','--level','city'],['export','--metric','frequency','--format','csv'],
        ['export','--metric','min-duration','--format','parquet'],['jobs','resume'],['validate','--report']]
    for command in commands:
        result=runner.invoke(app,prefix+command)
        assert result.exit_code==0,result.output
    city=json.loads((tmp_path/'work/data/processed/city_od.json').read_text(encoding='utf-8'))
    assert len(city['rows'])==10


def test_partial_bad_date_cannot_shorten_service(tmp_path):
    rows=table_rows(); rows[-1]['service_date']='bad'
    result=ingest(write_rows(tmp_path,rows),SOURCE,tmp_path,mapping=MAPPING)
    assert result['quarantined_rows']==5
    with Store(tmp_path) as store: assert select_services(store)==[]


def test_gap_sequence_is_quarantined(tmp_path):
    rows=table_rows(); del rows[2]
    result=ingest(write_rows(tmp_path,rows),SOURCE,tmp_path,mapping=MAPPING)
    assert result['quarantined_rows']==4


def test_explicit_absolute_times(tmp_path):
    rows=table_rows()
    for r in rows:
        for prefix in ('arrival','departure'):
            if r[prefix]:
                day='2026-10-23' if r[prefix+'_day']=='0' else '2026-10-24'
                r[prefix]=day+'T'+r[prefix]+':00+08:00'; r[prefix+'_day']=''
    assert ingest(write_rows(tmp_path,rows),SOURCE,tmp_path,mapping=MAPPING)['status']=='COMPLETED'


def test_mapping_expiry_does_not_fall_back(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        services=select_services(store)
        services[0]['service_date']=__import__('datetime').date(2027,1,1)
        assert all(r['status']=='PENDING_REVIEW' for r in mapping_report(store,services,'synthetic-2026'))


def test_invalid_reference_does_not_commit(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        sid=select_services(store)[0]['service_id']
        r=dict(service_id=sid,origin_sequence='05',destination_sequence='01',status='VERIFIED',reference='test',reviewed_by='test',reviewed_at='2026-10-23T12:00:00+08:00')
        path=tmp_path/'bad_evidence.json';path.write_text(json.dumps([r]),encoding='utf-8')
        with pytest.raises(ValueError): import_reference(store,tmp_path,path,'evidence')
        assert store.conn.execute('SELECT count(*) FROM od_evidence').fetchone()[0]==0


@pytest.mark.parametrize('damage',['missing','hash'])
def test_resume_archive_failure(tmp_path,damage):
    seed(tmp_path)
    with Store(tmp_path) as store:
        job=store.jobs()[0]['job_id']
        store.conn.execute("UPDATE collection_jobs SET status='RUNNING' WHERE job_id=?",[job])
        path=tmp_path/store.conn.execute('SELECT path FROM raw_archives WHERE job_id=?',[job]).fetchone()[0]
        if damage=='missing': path.unlink()
        else: path.write_bytes(b'corruption')
        result=resume(store,tmp_path)
        assert result[0]['status'] in ('FAILED','PARSE_ERROR')
        assert 'Archive' in result[0]['error']


def test_auth_and_blocked_never_automatically_resumed(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        for status in ('AUTH_REQUIRED','ACCESS_BLOCKED','RATE_LIMITED'):
            store.conn.execute('UPDATE collection_jobs SET status=?',[status])
            assert resume(store,tmp_path,retry_parse=True)==[]


def test_mapping_change_is_part_of_import_identity(tmp_path):
    first=ingest(FIXTURES/'five_stops.csv',SOURCE,tmp_path,mapping=MAPPING)
    mapping=json.loads(json.dumps(MAPPING)); mapping['defaults']['collected_at']='2026-10-22T13:00:00+08:00'
    second=ingest(FIXTURES/'five_stops.csv',SOURCE,tmp_path,mapping=mapping)
    assert first['job_id']!=second['job_id'] and second['status']=='PARSE_ERROR'


def test_classification_and_filters(tmp_path):
    rows=table_rows()
    combined=[]
    for kind,code in [('G','G100'),('D','D100'),('C','C100'),('K','K100')]:
        combined += [dict(r,runtime_id=kind,train_code=code,train_type=kind) for r in rows]
    ingest(write_rows(tmp_path,combined),SOURCE,tmp_path,mapping=MAPPING)
    with Store(tmp_path) as store:
        import_reference(store,tmp_path,FIXTURES/'city_mappings.json','mapping')
        services=select_services(store);build_station(store,services)
        row=city_rows(store,station_rows(store,services),'synthetic-2026')[0]
        assert [row['frequency'],row['frequency_G'],row['frequency_D'],row['frequency_C'],row['frequency_conventional']]==[4,1,1,1,1]
        assert len(select_services(store,train_types='G,D'))==2
        assert select_services(store,source_id='absent')==[]


def test_migration_rollback(tmp_path,monkeypatch):
    import crtds.migrations as migration
    conn=duckdb.connect(str(tmp_path/'crtds.duckdb'));conn.execute(SCHEMA)
    monkeypatch.setattr(migration,'V2',migration.V2+' INVALID SQL;')
    with pytest.raises(Exception): migration.migrate(conn)
    assert conn.execute('SELECT version FROM schema_meta').fetchall()==[(1,)]
    assert conn.execute("SELECT count(*) FROM information_schema.tables WHERE table_name='job_inputs'").fetchone()[0]==0
    conn.close()


@pytest.mark.parametrize('offset',[1.5,True])
def test_fractional_or_boolean_offsets_rejected(offset):
    from datetime import date
    from crtds.tabular import standard_time
    with pytest.raises(ValueError,match='offset'):
        standard_time('2026-10-24T03:00:00+08:00',offset,date(2026,10,23))
