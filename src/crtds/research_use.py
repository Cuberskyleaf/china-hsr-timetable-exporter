# -*- coding: utf-8 -*-
"""Research-specific admission without promoting strict station verification."""
import json
import pyarrow as pa
from collections import Counter
from pathlib import Path
from .research import digest,city_tier
from .exporters import write_table
from .od import dictionaries
from .reliability import network_summary
from .evidence import applies

DIMENSIONS=('STATION_IDENTITY','CITY_SERVICE_MAPPING','ADMIN_MAPPING','GEOLOCATION','TEMPORAL_VALIDITY','TIMETABLE_VALIDITY','TICKET_VALIDITY')


def field_records(station,pilot,evidence,documents=None,config=None):
    documents=documents or {};config=config or {}
    records=[]
    for dim in DIMENSIONS:
        status='UNVERIFIED';scope='No field-level authority established';ids=[]
        if pilot:
            if dim=='STATION_IDENTITY' and pilot['official_code_name_match']:
                status='SUPPORTED_OBSERVATION';scope='Official telecode/name, observed 2026-10-24; not a historical identity interval'
                ids=[e['evidence_id'] for e in evidence if e['evidence_type']=='IDENTITY']
            elif dim=='CITY_SERVICE_MAPPING' and pilot['official_name_city_match']:
                status='SUPPORTED_OBSERVATION';scope='Official service-city label observed 2026-10-24; not physical administrative membership'
                ids=[e['evidence_id'] for e in evidence if e['evidence_type']=='MEMBERSHIP']
            elif dim=='ADMIN_MAPPING':
                status='CODE_REFERENCE_ONLY';scope='City code supported at 2025-12-31; station physical membership and target-date continuity unverified'
                ids=[e['evidence_id'] for e in evidence if e['evidence_type']=='ADMIN_CODE']
            elif dim=='GEOLOCATION' and pilot.get('publisher_coordinate_matches'):
                status='SOURCE_CONSISTENT';scope='Publisher coordinate CSV rounded to six decimals; no independent OSM object or physical-location verification'
        if dim=='TIMETABLE_VALIDITY':
            status='PUBLISHED_PLAN_ONLY';scope='Included in source snapshot; calendar checked separately per service; no independent operational confirmation'
        if dim=='TICKET_VALIDITY':scope='No ticket/seat/fare evidence; potential OD is not saleability'
        r=dict(entity_id=station['station_id'],entity_type='STATION_IN_SNAPSHOT',dimension=dim,status=status,
          scope=scope,evidence_ids=ids,source_id=config.get('source_id','chinese_railway_gtfs'),source_version=config.get('source_version','gtfs-20261012-065400'),
          observed_date='2026-10-24' if pilot else None,target_date=config.get('planned_origin_date','2026-10-12'),target_date_verified=False,
          administrative_version='MCA-2025-12-31' if dim=='ADMIN_MAPPING' and pilot else None,
          document_references=documents.get(dim,[]) if status!='UNVERIFIED' else [],
          evidence_records=[dict(evidence_id=e['evidence_id'],source_url=e['source_url'],source_family=e['source_family'],
             accessed_at=e['accessed_at'],valid_from=e.get('valid_from'),valid_to=e.get('valid_to'),artifact_path=e['artifact_path'],artifact_sha256=e['artifact_sha256']) for e in evidence if e['evidence_id'] in ids],
          actual_operation=None,ticket_saleability=None,fare=None)
        r['record_id']=digest(r);records.append(r)
    return records


def prepare_admission(store,config,pilot_rows,evidence,documents=None):
    pilots={r['station_id']:r for r in pilot_rows};by_station={}
    for e in evidence:by_station.setdefault(e['station_id'],[]).append(e)
    candidates=[json.loads(r[0]) for r in store.conn.execute('SELECT payload FROM station_candidates WHERE mapping_version=? ORDER BY station_id',[config['candidate_version']]).fetchall()]
    if not candidates:raise ValueError('Missing candidate version')
    fields=[]
    for c in candidates:fields.extend(field_records(c,pilots.get(c['station_id']),by_station.get(c['station_id'],[]),documents,config))
    with store.transaction():
        store.conn.register('field_batch',pa.Table.from_pylist([dict(record_id=r['record_id'],entity_id=r['entity_id'],dimension=r['dimension'],status=r['status'],payload=json.dumps(r,ensure_ascii=False),content_hash=digest(r)) for r in fields]))
        store.conn.execute('INSERT INTO dimension_evidence SELECT * FROM field_batch ON CONFLICT DO NOTHING')
        store.conn.unregister('field_batch')
        for purpose,policy in config['uses'].items():
            version=config['rule_version']+':'+purpose
            existing=dict(store.conn.execute('SELECT station_id,content_hash FROM research_admission_maps WHERE mapping_version=?',[version]).fetchall())
            batch=[]
            for c in candidates:
                p=pilots.get(c['station_id']);method=policy['mapping_policy']
                date_applies=c.get('service_date')==config['planned_origin_date'] or applies(c,config['planned_origin_date'])
                admitted=(method=='EXISTING_STRICT' and c['status']=='VERIFIED' and date_applies) or (method=='CANDIDATE' and c['status'] in ('VERIFIED','PROVISIONAL') and date_applies) or (method=='OFFICIAL_OBSERVED_SERVICE_CITY' and p and p['official_code_name_match'] and p['official_name_city_match'])
                if not admitted:continue
                if not c.get('city_adcode'):raise ValueError('Admitted mapping has no city identifier')
                payload=dict(c,purpose=purpose,mapping_version=version,analysis_origin_date=config['planned_origin_date'],
                             service_date=config['planned_origin_date'],date_is_analysis_join_key=True,
                             temporal_validity='UNVERIFIED',mapping_semantics=method,rule_hash=digest(config),
                             service_city_identifier_note='Administrative code identifies city label, not station physical location' if method=='OFFICIAL_OBSERVED_SERVICE_CITY' else None)
                previous=existing.get(c['station_id'])
                if previous and previous!=digest(payload):raise ValueError('Immutable admission version; change rule_version')
                batch.append(dict(station_id=c['station_id'],mapping_version=version,status='VERIFIED' if method=='EXISTING_STRICT' else 'PROVISIONAL',city_adcode=c['city_adcode'],payload=json.dumps(payload,ensure_ascii=False),content_hash=digest(payload)))
            if batch:
                store.conn.register('admission_batch',pa.Table.from_pylist(batch))
                store.conn.execute('INSERT INTO research_admission_maps SELECT * FROM admission_batch ON CONFLICT DO NOTHING')
                store.conn.unregister('admission_batch')
    return fields


def export_purpose(store,config,purpose,output):
    if purpose not in config['uses']:raise ValueError('Unknown research purpose')
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    version=config['rule_version']+':'+purpose
    rows,coverage=city_tier(store,version,'EXPLORATORY',config['planned_origin_date'],config['source_id'],config['source_version'],'research_admission_maps')
    for r in rows:
        r.update(research_purpose=purpose,network_semantics=config['network_semantics'],actual_operation=None,
                 verified_saleable_frequency=None,fare=None,temporal_validity='UNVERIFIED',timetable_validity='PUBLISHED_PLAN_ONLY')
        r['mapping_tier']=purpose;r['quality_flag']=config['uses'][purpose]['mapping_policy']+';PARTIAL_SCOPE;NO_OPERATION_OR_SALES_EVIDENCE'
    nodes=sorted({r['origin_city'] for r in rows}|{r['destination_city'] for r in rows})
    degree=network_summary(rows)['weighted_total_degree']
    node_rows=[dict(city_id=n,weighted_total_degree=degree[n],research_purpose=purpose,longitude=None,latitude=None,geometry_status='NO_VERIFIED_CITY_COORDINATE') for n in nodes]
    for fmt in ('csv','parquet'):
        write_table(output/('city_od.'+fmt),rows,['service_date','origin_city','destination_city','frequency','min_duration','mean_duration','research_purpose'])
        write_table(output/('gis_nodes.'+fmt),node_rows,['city_id','weighted_total_degree','research_purpose'])
        # Absence of a city pair is NULL, never zero supply.
        for metric,field in [('frequency','frequency'),('min_duration','min_duration')]:
            values={(r['origin_city'],r['destination_city']):r[field] for r in rows if r['evidence_status']=='POTENTIAL'}
            matrix=[dict(origin_city=a,**{b:values.get((a,b)) for b in nodes}) for a in nodes]
            write_table(output/(metric+'_matrix.'+fmt),matrix,['origin_city'])
        for label,condition in [('station_od','origin_city IS NOT NULL AND destination_city IS NOT NULL'),('unresolved','origin_city IS NULL OR destination_city IS NULL')]:
            store.conn.execute('COPY (SELECT *,$purpose research_purpose,$semantics network_semantics, NULL::BOOLEAN actual_operation, NULL::BOOLEAN ticket_saleability, NULL::DOUBLE fare FROM research_links WHERE '+condition+' ORDER BY service_id,origin_sequence,destination_sequence) TO $destination ('+('FORMAT CSV,HEADER' if fmt=='csv' else 'FORMAT PARQUET')+')',
                               dict(purpose=purpose,semantics=config['network_semantics'],destination=str(output/(label+'.'+fmt))))
    counts=dictionaries(store.conn.execute('''SELECT count(DISTINCT service_id) participating_services,
      count(*) intercity_station_od FROM research_links WHERE origin_city<>destination_city'''))[0]
    counts['participating_stations']=store.conn.execute('''SELECT count(*) FROM (SELECT origin_station_id FROM research_links WHERE origin_city<>destination_city
      UNION SELECT destination_station_id FROM research_links WHERE origin_city<>destination_city)''').fetchone()[0]
    counts['admitted_stations']=store.conn.execute('SELECT count(*) FROM research_maps').fetchone()[0]
    by_type=dictionaries(store.conn.execute('''SELECT train_type,count(*) station_od,count(*) FILTER(WHERE origin_city IS NOT NULL AND destination_city IS NOT NULL) mapped,
      count(DISTINCT service_id) services FROM research_links GROUP BY train_type ORDER BY train_type'''))
    summary=dict(**counts,**network_summary(rows),coverage=coverage,city_od_rows=len(rows),sum_pair_service_frequency=sum(r['frequency'] for r in rows),
       research_purpose=purpose,network_semantics=config['network_semantics'],rule_hash=digest(config),train_types=by_type,
       source_id=config['source_id'],source_version=config['source_version'],planned_origin_date=config['planned_origin_date'],
       actual_operation=None,ticket_saleability=None,fare=None,national_coverage=None)
    (output/'manifest.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2,default=str),encoding='utf8')
    return rows,summary
