# -*- coding: utf-8 -*-
"""Date-scoped evidence gates and append-only human mapping decisions.

Source authority and independence are reviewer attestations, not inferred from URLs.
"""
import csv
import hashlib
import json
from datetime import date, datetime
from pathlib import Path
from .research import digest

TYPES = {'IDENTITY', 'LOCATION', 'MEMBERSHIP', 'ADMIN_CODE', 'HISTORICAL'}
STATUSES = {'VERIFIED', 'PROVISIONAL', 'CONFLICT', 'UNMATCHED'}


def applies(e, day):
    return bool(e.get('valid_from') and e.get('valid_to') and
                date.fromisoformat(e['valid_from']) <= date.fromisoformat(day) <= date.fromisoformat(e['valid_to']))


def check_artifact(e, workspace):
    path = (Path(workspace) / e['artifact_path']).resolve()
    if not path.is_relative_to(Path(workspace).resolve()):
        raise ValueError('Evidence path outside workspace')
    if hashlib.sha256(path.read_bytes()).hexdigest() != e['artifact_sha256']:
        raise ValueError('Evidence hash mismatch')


def mapping_verdict(station_id, city, version, day, evidence):
    applicable = [e for e in evidence if
                  (e.get('station_id') == station_id or
                   (e.get('station_id') is None and e.get('evidence_type') in ('ADMIN_CODE','HISTORICAL')))
                  and applies(e, day)]
    membership = [e for e in applicable if e['evidence_type'] == 'MEMBERSHIP']
    if any(e.get('boundary_conflict') or e.get('identity_conflict') for e in applicable):
        return 'CONFLICT'
    if len({e.get('city_adcode') for e in membership}) > 1:
        return 'CONFLICT'
    if any(e.get('city_adcode') != city or e.get('administrative_version') != version for e in membership):
        return 'CONFLICT'
    reliable = [e for e in applicable if e.get('authority_reviewed') is True and e.get('verifier') and e.get('claim')]
    required = {'IDENTITY', 'MEMBERSHIP', 'ADMIN_CODE', 'HISTORICAL'}
    supported = {e['evidence_type'] for e in reliable if e.get('administrative_version') == version and e.get('city_adcode') == city}
    # One explicit official statement may establish membership; duplicate mirrors cannot vote it in.
    official = any(e['evidence_type'] == 'MEMBERSHIP' and e.get('official_explicit') is True for e in reliable)
    families = {e.get('source_family') for e in reliable if e['evidence_type'] == 'MEMBERSHIP'} - {None, ''}
    return 'VERIFIED' if required <= supported and (official or len(families) >= 2) else ('PROVISIONAL' if city else 'UNMATCHED')


def import_batch(store, workspace, packet):
    """Create an immutable mapping version in one transaction; never mutate its parent."""
    batch_id, parent, version = (packet[k] for k in ('batch_id', 'parent_version', 'result_version'))
    old = store.conn.execute('SELECT payload FROM mapping_batches WHERE batch_id=?', [batch_id]).fetchone()
    if old:
        if json.loads(old[0]) != packet: raise ValueError('Immutable batch ID')
        return {'duplicate': True, 'result_version': version}
    if store.conn.execute('SELECT count(*) FROM station_candidates WHERE mapping_version=?', [version]).fetchone()[0]:
        raise ValueError('Result version already exists')
    records = {sid: json.loads(p) for sid, p in store.conn.execute('SELECT station_id,payload FROM station_candidates WHERE mapping_version=?', [parent]).fetchall()}
    if not records: raise ValueError('Missing parent mapping version')
    evidence = packet.get('evidence', [])
    for e in evidence:
        if e['evidence_type'] not in TYPES: raise ValueError('Unknown evidence type')
        for k in ('source_url', 'source_family', 'accessed_at', 'usage_basis', 'claim'):
            if not e.get(k): raise ValueError('Missing evidence field: '+k)
        check_artifact(e, workspace)
    lookup = {e['evidence_id']: e for e in evidence}
    if len(lookup) != len(evidence): raise ValueError('Duplicate evidence ID')
    decisions = packet['decisions']
    if len({d['station_id'] for d in decisions}) != len(decisions): raise ValueError('Duplicate station decisions')
    for d in decisions:
        sid = d['station_id']
        if sid not in records or d['status'] not in STATUSES: raise ValueError('Unknown station or status')
        if not d.get('verifier') or not d.get('verification_notes'): raise ValueError('Reviewer and notes required')
        if datetime.fromisoformat(d['verified_at']).tzinfo is None: raise ValueError('Timezone required')
        date.fromisoformat(d['service_date'])
        chosen = [lookup[eid] for eid in d.get('evidence_ids', [])]
        verdict = mapping_verdict(sid, d.get('city_adcode'), d['administrative_version'], d['service_date'], chosen)
        if d['status'] == 'VERIFIED' and verdict != 'VERIFIED': raise ValueError('Insufficient or conflicting evidence')
        if verdict == 'CONFLICT' and d['status'] != 'CONFLICT': raise ValueError('Unresolved evidence conflict')
        if d['status'] in ('VERIFIED','PROVISIONAL') and not d.get('city_adcode'): raise ValueError('City required')
        records[sid].update(d, verification_evidence=d.get('evidence_ids', []), mapping_version=version,
                            valid_from=None, valid_to=None)
    with store.transaction():
        for e in evidence:
            previous = store.conn.execute('SELECT content_hash FROM station_evidence WHERE evidence_id=?', [e['evidence_id']]).fetchone()
            if previous and previous[0] != digest(e): raise ValueError('Immutable evidence')
            store.conn.execute('INSERT INTO station_evidence VALUES (?,?,?) ON CONFLICT DO NOTHING', [e['evidence_id'], json.dumps(e, ensure_ascii=False), digest(e)])
        for sid, r in records.items():
            r['mapping_version'] = version
            store.conn.execute('INSERT INTO station_candidates VALUES (?,?,?,?,?,?)', [sid, version, r['status'], r.get('city_adcode'), json.dumps(r, ensure_ascii=False), digest(r)])
        store.conn.execute('INSERT INTO mapping_batches VALUES (?,?,?,?)', [batch_id, parent, version, json.dumps(packet, ensure_ascii=False)])
    affected = store.conn.execute('SELECT DISTINCT service_id FROM train_stops WHERE station_id IN (SELECT unnest(?)) ORDER BY service_id', [[d['station_id'] for d in decisions]]).fetchall()
    return {'duplicate': False, 'result_version': version, 'affected_services': [r[0] for r in affected]}


def rollback_batch(store, batch_id, new_version, verifier, reason):
    """Append a restoration snapshot. Original decisions and evidence remain intact."""
    if not verifier or not reason: raise ValueError('Rollback attribution required')
    row = store.conn.execute('SELECT parent_version,result_version FROM mapping_batches WHERE batch_id=?', [batch_id]).fetchone()
    if not row: raise ValueError('Unknown batch')
    packet = dict(batch_id='rollback:'+batch_id+':'+new_version, parent_version=row[0], result_version=new_version,
                  decisions=[], evidence=[], rollback_of=batch_id, verifier=verifier, reason=reason)
    return import_batch(store, Path('.'), packet)


def export_review_queue(store, version, output):
    from openpyxl import Workbook
    output = Path(output); output.mkdir(parents=True, exist_ok=True)
    rows = store.conn.execute('''WITH impacts AS (
      SELECT station_id,count(DISTINCT service_id) services FROM train_stops GROUP BY station_id),
      endpoints AS (SELECT origin_station_id station_id FROM station_od UNION ALL SELECT destination_station_id FROM station_od),
      weights AS (SELECT station_id,count(*) od_records FROM endpoints GROUP BY station_id)
      SELECT c.station_id,s.station_name,c.status,c.city_adcode,c.payload,coalesce(i.services,0),coalesce(w.od_records,0)
      FROM station_candidates c JOIN stations s USING(station_id) LEFT JOIN impacts i USING(station_id)
      LEFT JOIN weights w USING(station_id) WHERE c.mapping_version=? AND c.status<>'VERIFIED'
      ORDER BY coalesce(w.od_records,0) DESC,coalesce(i.services,0) DESC,c.station_id''', [version]).fetchall()
    columns = ['station_id','station_name','current_status','candidate_city','evidence_json','affected_services','affected_station_od','decision','verifier','notes']
    data = [list(r)+['','',''] for r in rows]
    with (output/'review_queue.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer=csv.writer(f); writer.writerow(columns); writer.writerows(data)
    wb=Workbook(); ws=wb.active; ws.title='Review'; ws.append(columns)
    for row in data:
        ws.append(row)
        for cell in ws[ws.max_row]:
            if isinstance(cell.value,str): cell.data_type='s'
    ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions; wb.save(output/'review_queue.xlsx')
    return {'rows':len(data),'priority':'affected_station_od DESC, affected_services DESC; endpoint incidence, not centrality'}


def timetable_outcome(original, reference):
    if reference is None: return 'NOT_CHECKED'
    day=str(original['service_date'])
    if reference.get('valid_from') and reference.get('valid_to') and not applies(reference,day): return 'DATE_MISMATCH'
    if not applies(reference,day) or not reference.get('independence_reviewed') or not reference.get('authority_reviewed') or reference.get('date_basis')!='SERVICE_ORIGIN_DATE':
        return 'INSUFFICIENT_EVIDENCE'
    checks=reference.get('checks',[])
    if not checks or any(c.get('reference') is None or c.get('original') is None or original.get(c['field'])!=c['original'] for c in checks):
        return 'INSUFFICIENT_EVIDENCE'
    return 'VERIFIED_MATCH' if all(c['original']==c['reference'] for c in checks) else 'VERIFIED_MISMATCH'


def read_review_table(path, packet):
    """Merge only explicit decisions; blank spreadsheet rows do not constitute approval."""
    path=Path(path)
    if path.suffix.lower()=='.xlsx':
        from openpyxl import load_workbook
        wb=load_workbook(path,read_only=True,data_only=False)
        values=iter(wb.active.values);header=next(values)
        rows=[dict(zip(header,row)) for row in values];wb.close()
    elif path.suffix.lower()=='.csv':
        with path.open(encoding='utf-8-sig',newline='') as stream:rows=list(csv.DictReader(stream))
    else:raise ValueError('CSV or XLSX required')
    decisions=[]
    for r in rows:
        if not r.get('decision'):continue
        base=dict(packet['decision_defaults'])
        base.update(station_id=r['station_id'],status=r['decision'],city_adcode=str(r['candidate_city']),
                    verifier=r.get('verifier'),verification_notes=r.get('notes'),
                    evidence_ids=packet.get('station_evidence_ids',{}).get(r['station_id'],[]))
        decisions.append(base)
    result={k:v for k,v in packet.items() if k not in ('decision_defaults','station_evidence_ids')}
    result['decisions']=decisions
    return result
