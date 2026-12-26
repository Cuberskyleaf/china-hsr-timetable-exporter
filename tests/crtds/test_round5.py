# -*- coding: utf-8 -*-
import copy
import hashlib
import json
import pytest
from crtds.evidence import mapping_verdict,import_batch,rollback_batch,timetable_outcome,export_review_queue
from crtds.reliability import compare_networks,export_layers,service_instances,incremental_instances
from crtds.storage import Store
from crtds.od import build_station,select_services
from test_round2 import seed
from test_round4 import candidates


def evidence():
    return [dict(evidence_id=t,evidence_type=t,station_id='S1',city_adcode='110000',administrative_version='v2026',
                 valid_from='2026-01-01',valid_to='2026-12-31',authority_reviewed=True,verifier='synthetic reviewer',
                 claim='SYNTHETIC TEST ONLY',official_explicit=True,source_family='synthetic-government')
            for t in ['IDENTITY','MEMBERSHIP','ADMIN_CODE','HISTORICAL']]


def verdict(es): return mapping_verdict('S1','110000','v2026','2026-10-23',es)


def test_complete_synthetic_evidence(): assert verdict(evidence())=='VERIFIED'


@pytest.mark.parametrize('key,value,expected',[
    ('valid_to','2023-12-31','PROVISIONAL'),('administrative_version','2023','CONFLICT'),
    ('boundary_conflict',True,'CONFLICT'),('identity_conflict',True,'CONFLICT'),
    ('city_adcode','120000','CONFLICT'),('authority_reviewed',False,'PROVISIONAL')])
def test_evidence_gates(key,value,expected):
    es=evidence()
    for e in es: e[key]=value
    assert verdict(es)==expected


def test_mirrors_not_independent():
    es=evidence()
    for e in es:e['official_explicit']=False
    es.append(dict(es[1],evidence_id='mirror'))
    assert verdict(es)=='PROVISIONAL'


def test_conflicting_membership():
    es=evidence()+[dict(evidence()[1],city_adcode='120000')]
    assert verdict(es)=='CONFLICT'


def packet():
    return dict(batch_id='b1',parent_version='test-v4',result_version='v5',evidence=[],decisions=[
        dict(station_id='S1',status='PROVISIONAL',city_adcode='110000',administrative_version='v2026',
             service_date='2026-10-23',verifier='test',verified_at='2026-10-24T00:00:00+08:00',verification_notes='Downgrade pending evidence')])


def test_batch_idempotence_rollback_and_parent_preserved(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        candidates(store,tmp_path)
        result=import_batch(store,tmp_path,packet())
        assert len(result['affected_services'])==1
        assert import_batch(store,tmp_path,packet())['duplicate']
        rollback_batch(store,'b1','restored','test','incorrect review')
        states=dict(store.conn.execute("SELECT mapping_version,status FROM station_candidates WHERE station_id='S1'").fetchall())
        assert states=={'test-v4':'VERIFIED','v5':'PROVISIONAL','restored':'VERIFIED'}
        assert store.conn.execute('SELECT count(*) FROM mapping_batches').fetchone()[0]==2


def test_batch_rejects_unproven_promotion_atomically(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        candidates(store,tmp_path);p=packet();p['decisions'][0]['status']='VERIFIED'
        with pytest.raises(ValueError,match='Insufficient'): import_batch(store,tmp_path,p)
        assert store.conn.execute("SELECT count(*) FROM station_candidates WHERE mapping_version='v5'").fetchone()[0]==0


def test_artifact_tamper(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        candidates(store,tmp_path);p=packet();e=evidence()[0]
        (tmp_path/'proof').write_text('changed')
        e.update(source_url='synthetic',accessed_at='2026-10-24',usage_basis='test',artifact_path='proof',artifact_sha256='0'*64)
        p['evidence']=[e]
        with pytest.raises(ValueError,match='hash'):import_batch(store,tmp_path,p)


@pytest.mark.parametrize('reference,expected',[(None,'NOT_CHECKED'),({},'INSUFFICIENT_EVIDENCE'),
    ({'valid_from':'2026-10-17','valid_to':'2026-10-17'},'DATE_MISMATCH')])
def test_reference_dates(reference,expected):
    assert timetable_outcome({'service_date':'2026-10-12'},reference)==expected


def test_network_missing_not_zero():
    row=dict(service_date='2026-10-12',origin_city='110000',destination_city='310000',frequency=3,evidence_status='POTENTIAL')
    report=compare_networks([], [row])
    assert report['differences'][0]['difference'] is None
    assert report['RESEARCH_CANDIDATE']['weak_component_sizes']==[2]
    assert report['RESEARCH_CANDIDATE']['weighted_total_degree']=={'110000':3,'310000':3}


def test_queue_and_layers_repeat(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        candidates(store,tmp_path);build_station(store,select_services(store))
        result=export_review_queue(store,'test-v4',tmp_path/'queue')
        assert result['rows']==3
        first,comparison=export_layers(store,'test-v4','2026-10-23','synthetic_fixture','v2',tmp_path/'a')
        second,_=export_layers(store,'test-v4','2026-10-23','synthetic_fixture','v2',tmp_path/'b')
        assert first==second
        assert first['STRICT']['city_od_rows']==0
        assert first['RESEARCH_CANDIDATE']['city_od_rows']==1
        assert first['UNRESOLVED']['station_od_records']==0
        assert (tmp_path/'a/RESEARCH_CANDIDATE.csv').read_bytes()==(tmp_path/'b/RESEARCH_CANDIDATE.csv').read_bytes()


def test_incremental_matches_full_after_city_reassignment(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        candidates(store,tmp_path);build_station(store,select_services(store))
        scope=('2026-10-23','synthetic_fixture','v2','EXPLORATORY')
        previous=service_instances(store,'test-v4',*scope)
        p=packet();p['decisions'][0]['city_adcode']='130000';import_batch(store,tmp_path,p)
        rows,counts=incremental_instances(store,'test-v4','v5',*scope,previous)
        full=service_instances(store,'v5',*scope)
        assert rows==full and len(rows)==3 and counts['affected_services']==1
        assert {r['duration'] for r in rows}=={30,55,90}


def test_v5_migration_failure_rolls_back(tmp_path):
    from crtds.migrations import migrate
    with Store(tmp_path) as store:
        c=store.conn
        c.execute('DROP TABLE dimension_evidence');c.execute('DROP TABLE research_admission_maps')
        c.execute('DROP TABLE mapping_batches');c.execute('DROP TABLE station_evidence');c.execute('UPDATE schema_meta SET version=4')
        class Fault:
            def execute(self,sql):
                if 'CREATE TABLE IF NOT EXISTS station_evidence' in sql:raise RuntimeError('simulated failure')
                return c.execute(sql)
        with pytest.raises(RuntimeError):migrate(Fault())
        assert c.execute('SELECT version FROM schema_meta').fetchone()==(4,)
        assert c.execute("SELECT count(*) FROM information_schema.tables WHERE table_name='mapping_batches'").fetchone()==(0,)
        migrate(c)
        assert c.execute('SELECT version FROM schema_meta').fetchone()==(6,)


def test_empty_spreadsheet_does_not_approve(tmp_path):
    from crtds.evidence import read_review_table
    seed(tmp_path)
    with Store(tmp_path) as store:
        candidates(store,tmp_path);export_review_queue(store,'test-v4',tmp_path/'queue')
        p=dict(packet(),decision_defaults={})
        for fmt in ('csv','xlsx'):
            assert read_review_table(tmp_path/('queue/review_queue.'+fmt),p)['decisions']==[]
