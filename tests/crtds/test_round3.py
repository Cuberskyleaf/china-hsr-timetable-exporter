# -*- coding: utf-8 -*-
import csv
import io
import json
import zipfile
from datetime import date
from pathlib import Path
import duckdb
import pytest
from crtds.config import Source
from crtds.gtfs import pack_directory,parse_gtfs,gtfs_time,calendar_services,tables
from crtds.ingest import ingest
from crtds.storage import Store,SCHEMA
from crtds.od import select_services,build_station,station_rows,city_rows,dictionaries,potential_pairs
from crtds.od_sql import materialize_city
from crtds.registry import import_registry,review_registry,publish_mappings,registry_rows
from crtds.validation import FieldReview,import_reviews,review_report
from crtds.gis import import_coordinates,export_gis
from crtds import migrations

FIX=Path(__file__).resolve().parents[1]/'fixtures/gtfs_real'
SOURCE=Source(source_id='licensed_test',source_version='release1',usage_basis='CC BY 4.0 real GTFS subset',allow_archive=True)
OPTIONS=dict(service_date='2026-10-12',acquired_at='2026-10-23T12:00:00+08:00',license_url='https://creativecommons.org/licenses/by/4.0/',attribution='wensimehrp and contributors')


def feed(tmp_path):
    return pack_directory(FIX,tmp_path/'feed.zip')


def transform(raw,name,fn):
    source=tables(raw);source[name]=fn(source.get(name,[]));stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w') as z:
        for key,rows in source.items():
            if not rows: continue
            text=io.StringIO();writer=csv.DictWriter(text,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows);z.writestr(key,text.getvalue())
    return stream.getvalue()


def real_seed(tmp_path):
    result=ingest(feed(tmp_path),SOURCE,tmp_path,mapping=OPTIONS)
    assert result['status']=='PARSE_ERROR' and result['quarantined_rows']==1
    return result


def test_real_g1_and_source_d1_inversion(tmp_path):
    bundle,issues=parse_gtfs(feed(tmp_path).read_bytes(),OPTIONS,SOURCE)
    assert len(bundle.train_services)==1 and bundle.train_services[0].display_code=='G1'
    assert bundle.train_services[0].train_no=='24000000G10L'
    assert len(bundle.train_stops)==7 and len(issues)==1
    assert issues[0][1]['trip']['trip_id']=='24000000D131'
    assert any(r[1]['arrival_time']=='47:59:00' for r in issues[0][1]['stop_times'])
    real_seed(tmp_path)
    with Store(tmp_path) as store:
        services=select_services(store);assert build_station(store,services)==21
        od=station_rows(store,services)
        last=next(r for r in od if int(r['origin_sequence'])==1 and int(r['destination_sequence'])==7)
        assert last['duration_minutes']==294 and last['evidence_status']=='POTENTIAL'
        assert store.conn.execute('SELECT upstream_collected_at FROM service_provenance').fetchone()==(None,)


@pytest.mark.parametrize('clock,offset,day',['25:05:00,1,13'.split(','),'49:00:00,2,14'.split(',')])
def test_explicit_gtfs_cross_day(clock,offset,day):
    stamp,actual=gtfs_time(clock,date(2026,10,12))
    assert actual==int(offset) and stamp.startswith('2026-10-'+day)


@pytest.mark.parametrize('clock',['-1:00:00','24:60:00','169:00:00','25:00'])
def test_bad_gtfs_time(clock):
    with pytest.raises(ValueError): gtfs_time(clock,date(2026,10,12))


def test_missing_time_not_invented():
    assert gtfs_time('',date(2026,10,12))==(None,None)


def test_calendar_weekday_exceptions():
    data={'calendar.txt':[dict(service_id='base',start_date='20260101',end_date='20261231',monday='1')],
          'calendar_dates.txt':[dict(service_id='base',date='20261012',exception_type='2'),dict(service_id='extra',date='20261012',exception_type='1')]}
    assert calendar_services(data,date(2026,10,12))=={'extra'}
    data['calendar_dates.txt'].append(data['calendar_dates.txt'][0])
    with pytest.raises(ValueError,match='Duplicate'): calendar_services(data,date(2026,10,12))


def test_no_calendar_no_invented_date():
    with pytest.raises(ValueError,match='calendar'): calendar_services({},date(2026,10,12))


def test_frequency_feed_rejected(tmp_path):
    raw=transform(feed(tmp_path).read_bytes(),'frequencies.txt',lambda r:[dict(trip_id='24000000G10L',start_time='06:00:00',end_time='20:00:00',headway_secs='600')])
    with pytest.raises(ValueError,match='Frequency'): parse_gtfs(raw,OPTIONS,SOURCE)


def test_license_required(tmp_path):
    with pytest.raises(ValueError,match='license'): parse_gtfs(feed(tmp_path).read_bytes(),{},SOURCE)


def test_unknown_stop_is_quarantined(tmp_path):
    raw=transform(feed(tmp_path).read_bytes(),'stop_times.txt',lambda rows:[dict(r,stop_id='BAD') if r['trip_id']=='24000000G10L' else r for r in rows])
    bundle,issues=parse_gtfs(raw,OPTIONS,SOURCE)
    assert not bundle.train_services and len(issues)==2


def test_no_pickup_does_not_become_saleable(tmp_path):
    path=feed(tmp_path);path.write_bytes(transform(path.read_bytes(),'stop_times.txt',lambda rows:[dict(r,pickup_type='1') if r['trip_id']=='24000000G10L' and r['stop_sequence']=='1' else r for r in rows]))
    ingest(path,SOURCE,tmp_path,mapping=OPTIONS)
    with Store(tmp_path) as store:
        build_station(store,select_services(store))
        assert store.conn.execute("SELECT count(*) FROM station_od WHERE evidence_status='NOT_SALEABLE'").fetchone()[0]==6
        assert store.conn.execute("SELECT count(*) FROM station_od WHERE evidence_status='VERIFIED'").fetchone()[0]==0


def test_multisource_versions_preserved(tmp_path):
    real_seed(tmp_path)
    second=SOURCE.model_copy(update={'source_version':'release2'})
    assert ingest(feed(tmp_path),second,tmp_path,mapping=OPTIONS)['quarantined_rows']==1
    with Store(tmp_path) as store:
        assert store.conn.execute('SELECT count(*),count(DISTINCT service_id),count(DISTINCT train_no) FROM train_services').fetchone()==(2,2,1)


def record(**kw):
    row=dict(record_id='r1',station_id='S1',station_code='ABC',station_name='Original',source_id=SOURCE.source_id,source_version=SOURCE.source_version,
        valid_from='2026-01-01',valid_to='2026-12-31',city_name='City A',city_adcode='110000',province='Province',mapping_source='test explicit evidence',mapping_version='v2026',mapping_status='PROVISIONAL')
    row.update(kw);return row


def write(tmp_path,name,rows):
    path=tmp_path/name;path.write_text(json.dumps(rows),encoding='utf-8');return path


def reviewed(store,tmp_path,records):
    import_registry(store,tmp_path,write(tmp_path,'registry.json',records),SOURCE)
    reviews=[dict(review_id=r['record_id']+'-review',record_id=r['record_id'],status='VERIFIED',evidence='explicit test evidence',reviewer='test',reviewed_at='2026-10-23T08:00:00+08:00') for r in records]
    review_registry(store,tmp_path,write(tmp_path,'review.json',reviews))


def test_registry_requires_review(tmp_path):
    with Store(tmp_path) as store:
        import_registry(store,tmp_path,write(tmp_path,'registry.json',[record()]),SOURCE)
        assert publish_mappings(store,'2026-10-12','v2026')['published']==0
        reviewed(store,tmp_path,[record()])
        assert publish_mappings(store,'2026-10-12','v2026')['published']==1


def test_registry_rename_keeps_history(tmp_path):
    with Store(tmp_path) as store:
        reviewed(store,tmp_path,[record(valid_to='2026-06-30')])
        reviewed(store,tmp_path,[record(record_id='r2',station_name='New name',valid_from='2026-07-01',supersedes='r1',lifecycle='RENAMED')])
        assert registry_rows(store,'2026-05-01')[0]['station_name']=='Original'
        assert registry_rows(store,'2026-10-12')[0]['station_name']=='New name'
        assert len(registry_rows(store))==2


def test_registry_conflict_not_published(tmp_path):
    with Store(tmp_path) as store:
        reviewed(store,tmp_path,[record(),record(record_id='r2',city_adcode='120000',city_name='City B')])
        assert {r['effective_status'] for r in registry_rows(store,'2026-10-12')}=={'CONFLICT'}
        assert publish_mappings(store,'2026-10-12','v2026')['published']==0


def test_closed_station_revokes_mapping(tmp_path):
    from crtds.stations import mapping_for
    with Store(tmp_path) as store:
        reviewed(store,tmp_path,[record()]);publish_mappings(store,'2026-10-12','v2026')
        reviewed(store,tmp_path,[record(record_id='closed',supersedes='r1',lifecycle='CLOSED')])
        assert publish_mappings(store,'2026-10-12','v2026')['published']==0
        assert mapping_for(store,'S1',date(2026,10,12),'v2026') is None


def test_coordinates_require_evidence(tmp_path):
    from crtds.registry import StationRecord
    with pytest.raises(ValueError): StationRecord.model_validate(record(coordinate_status='VERIFIED'))


def test_native_city_matches_python_and_no_double_count(tmp_path):
    from test_round2 import seed
    seed(tmp_path)
    with Store(tmp_path) as store:
        services=select_services(store);build_station(store,services)
        version=store.conn.execute('SELECT mapping_version FROM city_mappings LIMIT 1').fetchone()[0]
        expected=city_rows(store,station_rows(store,services),version)
        materialize_city(store,services,version)
        actual=dictionaries(store.conn.execute('SELECT * FROM city_result'))
        assert len(actual)==len(expected)
        for a,b in zip(actual,expected):
            for key in ('origin_city','destination_city','frequency','min_duration','mean_duration','frequency_G','frequency_D'): assert a[key]==b[key]
            assert a['frequency']==1


def test_layered_review_guards():
    args=dict(review_id='r',service_id='s',field='x',observed_value='a',reference_value='a',layer='INDEPENDENT_AUTHORITY',outcome='MATCH',reference_source='same file',reviewer='automated:test',reviewed_at='2026-10-23')
    with pytest.raises(ValueError,match='authority'): FieldReview.model_validate(args)
    args.update(layer='PARSER',reference_value='different')
    with pytest.raises(ValueError,match='equal'): FieldReview.model_validate(args)


def test_synthetic_reviews_excluded(tmp_path):
    real_seed(tmp_path)
    with Store(tmp_path) as store:
        sid=select_services(store)[0]['service_id']
        r=dict(review_id='synthetic',service_id=sid,field='x',observed_value='a',reference_value='a',layer='PARSER',outcome='MATCH',reference_source='synthetic',reviewer='test',reviewed_at='2026-10-23T08:00:00+08:00',synthetic=True)
        result=import_reviews(store,tmp_path,write(tmp_path,'field.json',[r]))
        assert result['synthetic_excluded']==1 and result['layers']['PARSER']['records']==0
        assert result['independent_100_target_met'] is False


@pytest.mark.parametrize('coordinates',[False,True])
def test_gis_roundtrip_and_missing_coordinates(tmp_path,coordinates):
    gpd=pytest.importorskip('geopandas')
    with Store(tmp_path) as store:
        if coordinates:
            rows=[dict(city_adcode=c,mapping_version='v',longitude=x,latitude=30,source='SYNTHETIC TEST ONLY',status='VERIFIED',valid_from='2026-01-01',valid_to='2026-12-31') for c,x in [('110000',110),('120000',120)]]
            import_coordinates(store,tmp_path,write(tmp_path,'coords.json',rows))
        rows=[dict(origin_city='110000',destination_city='120000',frequency=2),dict(origin_city='110000',destination_city='130000',frequency=1)]
        out=tmp_path/'gis';result=export_gis(store,rows,out,'v','2026-10-12')
        assert result['line_geometries']==int(coordinates) and result['edges']==2
        assert len(result['issues'])==(1 if coordinates else 3)
        lines=gpd.read_file(out/'railway_connections.gpkg',layer='city_connections')
        assert len(lines)==int(coordinates) and lines.crs.to_epsg()==4326
        if coordinates: assert lines.geometry.iloc[0].length==10
        assert 'STRAIGHT_CITY_CONNECTION_NOT_RAIL_TRACK' in (out/'directed_edges.csv').read_text()


def test_v2_migration_atomic_preserves_source(tmp_path,monkeypatch):
    path=tmp_path/'old.duckdb';conn=duckdb.connect(str(path));conn.execute(SCHEMA);conn.execute(migrations.V2);conn.execute('UPDATE schema_meta SET version=2')
    conn.execute("INSERT INTO sources VALUES ('keep','v','local','test',true)")
    original=migrations.V3
    monkeypatch.setattr(migrations,'V3',original+'; SELECT * FROM deliberately_missing_table;')
    with pytest.raises(duckdb.Error): migrations.migrate(conn)
    assert conn.execute('SELECT version FROM schema_meta').fetchone()==(2,)
    assert conn.execute("SELECT count(*) FROM information_schema.tables WHERE table_name='station_registry'").fetchone()==(0,)
    monkeypatch.setattr(migrations,'V3',original);migrations.migrate(conn);migrations.migrate(conn)
    assert conn.execute('SELECT source_id FROM sources').fetchone()==('keep',)
    assert conn.execute('SELECT version FROM schema_meta').fetchone()==(6,)
    conn.close()


def test_registry_failure_rolls_back_new_station(tmp_path):
    with Store(tmp_path) as store:
        with pytest.raises(ValueError,match='supersedes'):
            import_registry(store,tmp_path,write(tmp_path,'badregistry.json',[record(supersedes='nonexistent')]),SOURCE)
        assert store.conn.execute('SELECT count(*) FROM stations').fetchone()==(0,)
        assert store.conn.execute('SELECT count(*) FROM collection_jobs').fetchone()==(0,)


def test_missing_display_code_not_guessed(tmp_path):
    raw=transform(feed(tmp_path).read_bytes(),'trips.txt',lambda rows:[dict(r,trip_short_name='') for r in rows])
    bundle,issues=parse_gtfs(raw,OPTIONS,SOURCE)
    assert not bundle.train_services and len(issues)==2


def test_gtfs_repeat_partial_import_uses_measured_archive_time(tmp_path):
    first=real_seed(tmp_path);second=real_seed(tmp_path)
    assert first['job_id']==second['job_id'] and second['inserted']==0
    with Store(tmp_path) as store:
        assert store.conn.execute('SELECT count(*) FROM train_services').fetchone()==(1,)
        acquired=store.conn.execute('SELECT acquired_at FROM service_provenance').fetchone()[0]
        assert acquired==store.conn.execute('SELECT collected_at FROM raw_archives').fetchone()[0]
        assert acquired!=OPTIONS['acquired_at']


def test_gtfs_same_display_different_dates_and_internal_services(tmp_path):
    path=feed(tmp_path)
    raw=transform(path.read_bytes(),'calendar_dates.txt',lambda rows:rows+[dict(r,date='20261013') for r in rows])
    path.write_bytes(raw)
    ingest(path,SOURCE,tmp_path,mapping=OPTIONS)
    ingest(path,SOURCE,tmp_path,mapping=dict(OPTIONS,service_date='2026-10-13'))
    with Store(tmp_path) as store:
        assert store.conn.execute('SELECT count(*),count(DISTINCT service_date),count(DISTINCT display_code) FROM train_services').fetchone()==(2,2,1)
        assert build_station(store,select_services(store))==42


def test_gtfs_cli_real_workflow(tmp_path):
    import yaml
    from typer.testing import CliRunner
    from crtds.cli import app
    cfg=tmp_path/'config.yaml';cfg.write_text(yaml.safe_dump(dict(workspace=str(tmp_path/'ws'),sources={'gtfs':SOURCE.model_dump()},gtfs=OPTIONS)),encoding='utf-8')
    runner=CliRunner();prefix=['--config',str(cfg)]
    result=runner.invoke(app,prefix+['ingest-gtfs','--path',str(FIX),'--source','gtfs'])
    assert result.exit_code==1 and json.loads(result.stdout)['quarantined_rows']==1
    result=runner.invoke(app,prefix+['build-od','--level','station','--summary-only'])
    assert result.exit_code==0 and json.loads(result.stdout)['built_station_rows']==21
    result=runner.invoke(app,prefix+['export','--format','parquet','--mapping-version','unmatched-test','--output',str(tmp_path/'export')])
    assert result.exit_code==0, result.stdout
    import pyarrow.parquet as pq
    assert pq.read_table(tmp_path/'export/station_od.parquet').num_rows==21


def test_gtfs_archive_hash_guard(tmp_path):
    root=tmp_path/'feed';root.mkdir();(root/'stops.txt').write_text('tampered')
    (root/'manifest.json').write_text(json.dumps({'members':[dict(name='stops.txt',downloaded=True,sha256='incorrect')]}))
    with pytest.raises(ValueError,match='hash mismatch'): pack_directory(root,tmp_path/'out.zip')


def test_10000_stop_interruption_reopen_archive_resume(tmp_path,monkeypatch):
    import importlib.util
    from crtds.jobs import resume
    script=Path(__file__).resolve().parents[2]/'tools/benchmark_crtds.py'
    spec=importlib.util.spec_from_file_location('benchmark_generator',script);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    path=tmp_path/'SYNTHETIC_ONLY.json';module.generate(path,10000)
    source=Source(source_id='SYNTHETIC_BENCHMARK',source_version='v1',usage_basis='Synthetic pressure test only; not real railway data',allow_archive=True)
    original=Store.insert_bundle
    def interrupted(self,bundle,job):
        original(self,bundle,job)
        raise KeyboardInterrupt('controlled interruption before commit')
    monkeypatch.setattr(Store,'insert_bundle',interrupted)
    with pytest.raises(KeyboardInterrupt): ingest(path,source,tmp_path)
    monkeypatch.setattr(Store,'insert_bundle',original)
    with Store(tmp_path) as store:
        assert store.conn.execute('SELECT count(*) FROM train_stops').fetchone()==(0,)
        result=resume(store,tmp_path);assert result[0]['status']=='COMPLETED'
        assert store.conn.execute('SELECT count(*) FROM train_stops').fetchone()==(10000,)
        assert build_station(store,select_services(store))==95000
        assert resume(store,tmp_path)==[]


def test_corrupt_gtfs_classified_as_parse_error(tmp_path):
    path=tmp_path/'broken.zip';path.write_bytes(b'not a ZIP archive')
    result=ingest(path,SOURCE,tmp_path,mapping=OPTIONS)
    assert result['status']=='PARSE_ERROR'
    with Store(tmp_path) as store:
        assert store.conn.execute('SELECT count(*) FROM train_services').fetchone()==(0,)


def test_distinct_historical_mapping_versions(tmp_path):
    from crtds.stations import mapping_for
    with Store(tmp_path) as store:
        reviewed(store,tmp_path,[record(valid_from='2025-01-01',valid_to='2025-12-31',mapping_version='v2025')])
        reviewed(store,tmp_path,[record(record_id='r2',city_adcode='120000',city_name='New city',mapping_version='v2026')])
        publish_mappings(store,'2025-06-01','v2025');publish_mappings(store,'2026-06-01','v2026')
        assert mapping_for(store,'S1',date(2025,6,1),'v2025')['city_adcode']=='110000'
        assert mapping_for(store,'S1',date(2026,6,1),'v2026')['city_adcode']=='120000'
        assert mapping_for(store,'S1',date(2026,6,1),'v2025') is None


def test_registry_and_gis_cli_named_options(tmp_path):
    import yaml
    from typer.testing import CliRunner
    from crtds.cli import app
    cfg=tmp_path/'config.yaml';cfg.write_text(yaml.safe_dump(dict(workspace=str(tmp_path/'ws'),sources={'gtfs':SOURCE.model_dump()},gtfs=OPTIONS)),encoding='utf-8')
    runner=CliRunner();prefix=['--config',str(cfg)]
    registry=write(tmp_path,'registry.json',[record()])
    commands=[['stations','import','--path',str(registry),'--source','gtfs'],
              ['stations','publish','--service-date','2026-10-12','--mapping-version','v2026'],
              ['stations','export','--output',str(tmp_path/'registry_out'),'--format','csv']]
    for args in commands:
        result=runner.invoke(app,prefix+args);assert result.exit_code==0,result.stdout
    assert 'PROVISIONAL' in (tmp_path/'registry_out/station_registry.csv').read_text()
    runner.invoke(app,prefix+['ingest-gtfs','--path',str(FIX),'--source','gtfs'])
    result=runner.invoke(app,prefix+['export-gis','--output',str(tmp_path/'gis'),'--mapping-version','v2026','--service-date','2026-10-12'])
    assert result.exit_code==0,result.stdout
    assert json.loads(result.stdout)['line_geometries']==0


def test_review_downgrade_revokes_previously_published_mapping(tmp_path):
    from crtds.stations import mapping_for
    with Store(tmp_path) as store:
        reviewed(store,tmp_path,[record()]);publish_mappings(store,'2026-10-12','v2026')
        review_registry(store,tmp_path,write(tmp_path,'downgrade.json',[dict(review_id='later-review',record_id='r1',status='PROVISIONAL',evidence='previous evidence disputed',reviewer='test',reviewed_at='2026-10-24T08:00:00+08:00')]))
        assert publish_mappings(store,'2026-10-12','v2026')['published']==0
        assert mapping_for(store,'S1',date(2026,10,12),'v2026') is None
