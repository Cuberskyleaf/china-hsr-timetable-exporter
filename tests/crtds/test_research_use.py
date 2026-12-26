# -*- coding: utf-8 -*-
import json
import pyarrow.parquet as pq
import pytest
from pathlib import Path
from crtds.research_use import field_records,prepare_admission,export_purpose
from crtds.storage import Store
from crtds.od import build_station,select_services
from test_round2 import seed
from test_round4 import candidates


def rules():
    r=json.loads((Path(__file__).resolve().parents[2]/'configs/research_uses.json').read_text(encoding='utf8'))
    r.update(source_id='synthetic_fixture',source_version='v2',planned_origin_date='2026-10-23',candidate_version='test-v4')
    return r


def test_field_support_never_implies_admin_temporal_or_ticket():
    pilot=dict(official_code_name_match=True,official_name_city_match=True,publisher_coordinate_matches=[{}])
    records=field_records({'station_id':'S1'},pilot,[])
    states={r['dimension']:r['status'] for r in records}
    assert states['STATION_IDENTITY']=='SUPPORTED_OBSERVATION'
    assert states['CITY_SERVICE_MAPPING']=='SUPPORTED_OBSERVATION'
    assert states['ADMIN_MAPPING']=='CODE_REFERENCE_ONLY'
    assert states['TEMPORAL_VALIDITY']==states['TICKET_VALIDITY']=='UNVERIFIED'
    assert all(r['actual_operation'] is None and r['fare'] is None for r in records)


def test_three_purposes_same_service_different_station_scope(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        candidates(store,tmp_path);build_station(store,select_services(store))
        original=store.conn.execute('SELECT * FROM station_candidates ORDER BY station_id').fetchall()
        pilot=[dict(station_id=s,official_code_name_match=True,official_name_city_match=True) for s in ['S1','S3']]
        r=rules();prepare_admission(store,r,pilot,[])
        result={p:export_purpose(store,r,p,tmp_path/p) for p in r['uses']}
        for purpose,(_,summary) in result.items():
            for label,key in [('station_od','mapped_station_od'),('unresolved','omitted_station_od')]:
                path=tmp_path/purpose/(label+'.parquet')
                assert pq.ParquetFile(path).metadata.num_rows==summary['coverage'][key]
                data=pq.read_table(path).to_pylist()
                assert all(row['research_purpose']==purpose and row['fare'] is None for row in data)
        assert result['STRICT_ADMIN_NETWORK'][0]==[]
        official=result['OFFICIAL_SERVICE_CITY_NETWORK'][0];candidate=result['EXPLORATORY_SCHEDULE_NETWORK'][0]
        assert len(official)==len(candidate)==1
        assert official[0]['frequency']==candidate[0]['frequency']==1
        assert official[0]['min_duration']==90 and candidate[0]['min_duration']==55
        assert official[0]['fare'] is None and official[0]['verified_saleable_frequency'] is None
        assert store.conn.execute('SELECT * FROM station_candidates ORDER BY station_id').fetchall()==original


def test_strict_does_not_relabel_old_dates(tmp_path):
    seed(tmp_path)
    with Store(tmp_path) as store:
        candidates(store,tmp_path)
        r=rules();r['planned_origin_date']='2026-10-24'
        prepare_admission(store,r,[],[])
        assert store.conn.execute('SELECT count(*) FROM research_admission_maps').fetchone()==(0,)


def test_v6_migration_is_atomic_and_preserves_candidates(tmp_path):
    from crtds.migrations import migrate
    seed(tmp_path)
    with Store(tmp_path) as store:
        candidates(store,tmp_path)
        c=store.conn;before=c.execute('SELECT * FROM station_candidates ORDER BY station_id').fetchall()
        c.execute('DROP TABLE dimension_evidence');c.execute('DROP TABLE research_admission_maps');c.execute('UPDATE schema_meta SET version=5')
        class Fault:
            def execute(self,sql):
                if sql.startswith('CREATE TABLE research_admission_maps'):raise RuntimeError('injected interruption')
                return c.execute(sql)
        with pytest.raises(RuntimeError):migrate(Fault())
        assert c.execute('SELECT version FROM schema_meta').fetchone()==(5,)
        assert c.execute("SELECT count(*) FROM information_schema.tables WHERE table_name='dimension_evidence'").fetchone()==(0,)
        migrate(c)
        assert c.execute('SELECT version FROM schema_meta').fetchone()==(6,)
        assert c.execute('SELECT * FROM station_candidates ORDER BY station_id').fetchall()==before
