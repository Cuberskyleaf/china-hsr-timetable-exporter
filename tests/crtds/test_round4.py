# -*- coding: utf-8 -*-
import json,hashlib
import pytest
import duckdb
from crtds.research import match_station,classify_anomaly,import_independent_reviews,service_snapshot,save_candidates,city_tier
from crtds.storage import Store,SCHEMA
from crtds import migrations
from test_round2 import seed
from crtds.od import select_services,build_station

STATION=dict(station_id='x',station_code='AAA',station_name='Unrelated name')
REF=[dict(code='AAA',name='Unrelated name',city_group='Alpha')]
ADMIN={'Alpha':[dict(city_adcode='110000',city_name='Alpha',province='Province',province_adcode='110000',county_name=None,county_adcode=None)]}


def test_code_exact_is_provisional():
    r=match_station(STATION,REF,ADMIN)
    assert r['status']=='PROVISIONAL' and r['city_adcode']=='110000'


def test_station_substring_never_matches():
    assert match_station(dict(STATION,station_code='BBB',station_name='Alpha station'),REF,ADMIN)['status']=='UNMATCHED'


def test_unreviewed_alias_not_used():
    refs=[dict(REF[0],code='BBB',aliases=['Unrelated name'],alias_verified=False)]
    assert match_station(STATION,refs,ADMIN)['status']=='UNMATCHED'
    refs[0]['alias_verified']=True
    assert match_station(STATION,refs,ADMIN)['method']=='REVIEWED_ALIAS'


def test_ambiguous_code_city_is_conflict():
    ref=REF+[dict(code='AAA',name='Unrelated name',city_group='Beta')]
    admin=dict(ADMIN,Beta=[dict(ADMIN['Alpha'][0],city_adcode='120000')])
    assert match_station(STATION,ref,admin)['status']=='CONFLICT'


def test_code_name_change_requires_review():
    assert match_station(dict(STATION,station_name='Old name'),REF,ADMIN)['status']=='CONFLICT'


def test_independent_mapping_conflict_not_overridden():
    assert match_station(STATION,REF,ADMIN,dict(city_adcode='120000',mapping_source='independent'))['status']=='CONFLICT'


@pytest.mark.parametrize('payload,category',[
    ({'trip':{'trip_id':'x'},'stop_times':[]},'MISSING_STOPS'),
    ({'trip':{'trip_id':'x'},'stop_times':[(2,dict(stop_id='AAA',stop_sequence='1',arrival_time='25:00:00',departure_time='01:00:00'))]},'TIME_ANOMALY'),
    ({'trip':{},'stop_times':[]},'IDENTIFIER_CONFLICT'),
    ({'trip':{'trip_id':'x'},'stop_times':[(2,dict(stop_id='',stop_sequence='x',arrival_time='garbage',departure_time=''))]},'PARSE_FAILURE')])
def test_anomaly_classification(payload,category):
    r=classify_anomaly(payload);assert category in r['categories'] and r['repair'] is None


def path(tmp,name,rows):
    p=tmp/name;p.write_text(json.dumps(rows),encoding='utf-8');return p


def candidates(store,tmp):
    rows=[dict(station_id=f'S{i}',status='VERIFIED' if i<3 else 'PROVISIONAL',city_adcode='110000' if i<3 else '120000',verification_evidence='synthetic test evidence',service_date='2026-10-23') for i in range(1,6)]
    save_candidates(store,tmp,path(tmp,'m.json',rows),'test-v4')


def test_tier_separation_same_city_dedup_and_missing(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        build_station(store,select_services(store));candidates(store,tmp_path)
        strict,c=city_tier(store,'test-v4','VERIFIED','2026-10-23','synthetic_fixture','v2')
        assert strict==[] and c['mapped_station_od']==1 and c['omitted_station_od']==9
        broad,c=city_tier(store,'test-v4','EXPLORATORY','2026-10-23','synthetic_fixture','v2')
        assert len(broad)==1 and broad[0]['frequency']==1 and broad[0]['contains_provisional'] is True
        assert broad[0]['min_duration']==55 and broad[0]['mean_duration']==55
        assert c['total_station_od']==10 and c['mapped_station_od']==10 and c['intracity_station_od']==4
        assert broad[0]['verified_saleable_frequency'] is None


def test_candidate_immutable_and_dated(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        candidates(store,tmp_path)
        with pytest.raises(ValueError,match='Immutable'):
            save_candidates(store,tmp_path,path(tmp_path,'change.json',[dict(station_id='S1',city_adcode='120000',status='PROVISIONAL',service_date='2026-10-23')]),'test-v4')
        city_tier(store,'test-v4','EXPLORATORY','2026-10-24','synthetic_fixture','v2')
        assert store.conn.execute('SELECT count(*) FROM research_maps').fetchone()==(0,)


def review(store,tmp,**kw):
    s=select_services(store)[0];original=service_snapshot(store,s['service_id'])
    evidence=tmp/'evidence.txt';evidence.write_text('SYNTHETIC TEST REFERENCE; NOT REAL AUTHORITY')
    r=dict(review_id='test',service_id=s['service_id'],status='MATCH',reviewed_at='2026-10-23T12:00:00+08:00',reviewer='test',reference_source='SYNTHETIC TEST ONLY',
        independent_source_family='SYNTHETIC_REFERENCE',evidence_path='evidence.txt',evidence_sha256=hashlib.sha256(evidence.read_bytes()).hexdigest(),reference_date_basis='SERVICE_ORIGIN_DATE',reference_valid_from='2026-10-23',reference_valid_to='2026-10-23',checks=[dict(field='display_code',original=original['display_code'],reference=original['display_code'])])
    r.update(kw);return r


def test_review_requires_same_date_and_independent_family(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        r=review(store,tmp_path,reference_valid_from='2026-10-24',reference_valid_to='2026-10-24')
        with pytest.raises(ValueError,match='date'): import_independent_reviews(store,tmp_path,path(tmp_path,'r.json',[r]))
        r=review(store,tmp_path,independent_source_family='synthetic_fixture')
        with pytest.raises(ValueError,match='Independent'): import_independent_reviews(store,tmp_path,path(tmp_path,'r.json',[r]))


def test_review_original_and_artifact_guards(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        r=review(store,tmp_path,evidence_sha256='wrong')
        with pytest.raises(ValueError,match='hash'): import_independent_reviews(store,tmp_path,path(tmp_path,'r.json',[r]))
        r=review(store,tmp_path);r['checks'][0]['original']='invented'
        with pytest.raises(ValueError,match='Original'): import_independent_reviews(store,tmp_path,path(tmp_path,'r.json',[r]))


def test_unverified_and_noncomparable_retained(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        r=review(store,tmp_path,status='NOT_COMPARABLE',reason='different timetable version')
        assert import_independent_reviews(store,tmp_path,path(tmp_path,'r.json',[r]))['statuses']=={'NOT_COMPARABLE':1}


def test_review_matching_fields_and_immutability(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        r=review(store,tmp_path);p=path(tmp_path,'r.json',[r])
        assert import_independent_reviews(store,tmp_path,p)['statuses']=={'MATCH':1}
        import_independent_reviews(store,tmp_path,p)
        assert store.conn.execute('SELECT count(*) FROM independent_reviews').fetchone()==(1,)


def test_v3_migration_failure_atomic(tmp_path,monkeypatch):
    c=duckdb.connect(str(tmp_path/'test.duckdb'));c.execute(SCHEMA);c.execute(migrations.V2);c.execute(migrations.V3);c.execute('UPDATE schema_meta SET version=3')
    original=migrations.V4;monkeypatch.setattr(migrations,'V4',original+' SELECT * FROM missing_table;')
    with pytest.raises(duckdb.Error): migrations.migrate(c)
    assert c.execute('SELECT version FROM schema_meta').fetchone()==(3,)
    assert c.execute("SELECT count(*) FROM information_schema.tables WHERE table_name='station_candidates'").fetchone()==(0,)
    monkeypatch.setattr(migrations,'V4',original);migrations.migrate(c)
    assert c.execute('SELECT version FROM schema_meta').fetchone()==(6,)
    c.close()


def test_city_evidence_layers_never_summed(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        build_station(store,select_services(store));candidates(store,tmp_path)
        store.conn.execute("UPDATE station_od SET evidence_status='VERIFIED' WHERE origin_sequence='01' AND destination_sequence='03'")
        rows,_=city_tier(store,'test-v4','EXPLORATORY','2026-10-23','synthetic_fixture','v2')
        assert len(rows)==2 and {r['evidence_status']:r['frequency'] for r in rows}=={'POTENTIAL':1,'VERIFIED':1}
        assert [r['verified_saleable_frequency'] for r in rows if r['evidence_status']=='VERIFIED']==[1]
        wrong,coverage=city_tier(store,'test-v4','EXPLORATORY','2026-10-24','synthetic_fixture','v2')
        assert wrong==[] and coverage['record_coverage'] is None


def test_research_cli_real_logic(tmp_path):
    import yaml
    from typer.testing import CliRunner
    from crtds.cli import app
    from test_round2 import SOURCE
    seed(tmp_path)
    with Store(tmp_path) as store: build_station(store,select_services(store));candidates(store,tmp_path)
    cfg=tmp_path/'config.yaml';cfg.write_text(yaml.safe_dump(dict(workspace=str(tmp_path),sources={'local':SOURCE.model_dump()})))
    result=CliRunner().invoke(app,['--config',str(cfg),'research','export-city','--output',str(tmp_path/'out'),'--version','test-v4','--tier','EXPLORATORY','--service-date','2026-10-23','--source','synthetic_fixture','--source-version','v2','--format','csv'])
    assert result.exit_code==0,result.stdout
    assert json.loads(result.stdout)['rows']==1
    assert (tmp_path/'out/omitted.parquet').exists()
