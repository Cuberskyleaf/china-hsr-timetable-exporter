# -*- coding: utf-8 -*-
"""Compare two held source releases under one parser; no independent validation claims."""
import sys,json,hashlib
from pathlib import Path
from collections import defaultdict,Counter
from datetime import date,timedelta
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from crtds.gtfs import tables,calendar_services
from crtds.exporters import write_table
OUT=ROOT/'reports/round7_prices/gtfs_diff';OUT.mkdir(exist_ok=True)
PATHS={'old':ROOT/'reports/evidence_pilot/sources/gtfs_data.zip','new':ROOT/'reports/round6_sources/source_documents/gtfs-20261024-052143.zip'}
def emit(name,rows):
    for fmt in ('csv','parquet'):write_table(OUT/(name+'.'+fmt),rows,list(rows[0]) if rows else ['trip_id'])
def seconds(x):
    if not x:return None
    a=list(map(int,x.split(':')));return a[0]*3600+a[1]*60+a[2]
def load(path):
    data=tables(path.read_bytes());trips={r['trip_id']:r for r in data['trips.txt']};stops={r['stop_id']:r for r in data['stops.txt']};times=defaultdict(list)
    assert len(trips)==len(data['trips.txt']) and len(stops)==len(data['stops.txt'])
    for r in data['stop_times.txt']:times[r['trip_id']].append(r)
    calendar=defaultdict(set)
    for r in data.get('calendar.txt',[]):
        day=date.fromisoformat(r['start_date']);end=date.fromisoformat(r['end_date'])
        while day<=end:
            if r[['monday','tuesday','wednesday','thursday','friday','saturday','sunday'][day.weekday()]]=='1':calendar[r['service_id']].add(day.strftime('%Y%m%d'))
            day+=timedelta(days=1)
    for r in data.get('calendar_dates.txt',[]):
        if r['exception_type']=='1':calendar[r['service_id']].add(r['date'])
        elif r['exception_type']=='2':calendar[r['service_id']].discard(r['date'])
        else:raise ValueError('Unknown exception')
    anomalies=[]
    for tid,rr in times.items():
        rr.sort(key=lambda r:int(r['stop_sequence']));prev=None;flags=set()
        if len(rr)<2:flags.add('FEWER_THAN_TWO_STOPS')
        if len({r['stop_sequence'] for r in rr})!=len(rr):flags.add('DUPLICATE_SEQUENCE')
        for r in rr:
            if r.get('timepoint')=='0':flags.add('SOURCE_ESTIMATED_TIME')
            for k in ('arrival_time','departure_time'):
                t=seconds(r[k])
                if t is None:flags.add('MISSING_TIME');continue
                if prev is not None and t<prev:flags.add('TIME_REVERSAL')
                prev=t
        if flags:anomalies.append(dict(trip_id=tid,display_code=trips[tid].get('trip_short_name'),flags=sorted(flags)))
    dates=sorted(set.union(set(),*calendar.values()))
    summary=dict(path=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest(),table_rows={k:len(v) for k,v in data.items()},calendar_range=[dates[0],dates[-1]] if dates else [],exceptions=dict(Counter(r['exception_type'] for r in data.get('calendar_dates.txt',[]))),
        anomaly_services=len(anomalies),anomaly_flags=dict(Counter(f for r in anomalies for f in r['flags'])),missing_arrivals=sum(not r['arrival_time'] for r in data['stop_times.txt']),missing_departures=sum(not r['departure_time'] for r in data['stop_times.txt']),timepoint_values=dict(Counter(r.get('timepoint','ABSENT') for r in data['stop_times.txt'])))
    return data,trips,stops,times,calendar,anomalies,summary
def main():
    a,b=[load(p) for p in PATHS.values()];ad,at,ass,ax,ac,aa,ast=a;bd,bt,bs,bx,bc,ba,bst=b
    shared=sorted(at.keys()&bt.keys());added=sorted(bt.keys()-at.keys());removed=sorted(at.keys()-bt.keys());rows=[]
    overlap_start=max(ast['calendar_range'][0],bst['calendar_range'][0]);overlap_end=min(ast['calendar_range'][1],bst['calendar_range'][1])
    for tid in shared:
        old,new=ax[tid],bx[tid];os=[r['stop_id'] for r in old];ns=[r['stop_id'] for r in new]
        oc,nc=ac[at[tid]['service_id']],bc[bt[tid]['service_id']]
        rows.append(dict(trip_id=tid,old_display=at[tid].get('trip_short_name'),new_display=bt[tid].get('trip_short_name'),old_origin=os[0] if os else None,new_origin=ns[0] if ns else None,old_destination=os[-1] if os else None,new_destination=ns[-1] if ns else None,
          endpoint_changed=(os[:1]+os[-1:])!=(ns[:1]+ns[-1:]),stop_sequence_changed=os!=ns,
          times_changed=[(r['stop_id'],r['arrival_time'],r['departure_time']) for r in old]!=[(r['stop_id'],r['arrival_time'],r['departure_time']) for r in new],
          display_changed=at[tid].get('trip_short_name')!=bt[tid].get('trip_short_name'),calendar_changed=oc!=nc,old_active_dates=len(oc),new_active_dates=len(nc),added_dates=sorted(nc-oc),removed_dates=sorted(oc-nc),old_stops=len(old),new_stops=len(new),business_change_verified=False))
        rows[-1]['calendar_changed_within_common_window']={d for d in oc if overlap_start<=d<=overlap_end}!={d for d in nc if overlap_start<=d<=overlap_end}
        rows[-1]['times_changed_with_unchanged_stops']=rows[-1]['times_changed'] and os==ns
    emit('shared_trip_changes',rows)
    emit('added_services',[dict(bt[t],classification='ADDED_TO_SOURCE_RELEASE_NOT_PROVEN_NEW_OPERATION') for t in added])
    emit('removed_services',[dict(at[t],classification='REMOVED_FROM_SOURCE_RELEASE_NOT_PROVEN_CANCELLED') for t in removed])
    emit('old_anomalies',aa);emit('new_anomalies',ba)
    sd=[]
    for code in sorted(ass.keys()|bs.keys()):
        old,new=ass.get(code),bs.get(code)
        if old!=new:sd.append(dict(stop_id=code,change='ADDED' if old is None else ('REMOVED' if new is None else 'ATTRIBUTES_CHANGED'),old=json.dumps(old,ensure_ascii=False),new=json.dumps(new,ensure_ascii=False)))
    emit('station_changes',sd)
    same_days=[]
    for day in ('2026-10-12','2026-10-21','2026-10-24'):
        da=calendar_services(ad,date.fromisoformat(day));db=calendar_services(bd,date.fromisoformat(day))
        oa={k for k,v in at.items() if v['service_id'] in da};nb={k for k,v in bt.items() if v['service_id'] in db}
        same_days.append(dict(day=day,old=len(oa),new=len(nb),shared=len(oa&nb),only_old=len(oa-nb),only_new=len(nb-oa),actual_operation_verified=False))
    emit('same_day_calendar_comparison',same_days)
    both_anomaly={r['trip_id'] for r in aa}&{r['trip_id'] for r in ba}
    summary=dict(old=ast,new=bst,shared_trip_ids=len(shared),added_trip_ids=len(added),removed_trip_ids=len(removed),changes={k:sum(r[k] for r in rows) for k in ('endpoint_changed','stop_sequence_changed','times_changed','display_changed','calendar_changed')},station_changes=dict(Counter(r['change'] for r in sd)),same_day_calendar=same_days,anomaly_overlap=len(both_anomaly),source_family_independent=False,business_change_attribution='UNRESOLVED: schedule revision / upstream coverage / upstream parsing; same local comparison code for both releases')
    summary.update(common_calendar_window=[overlap_start,overlap_end],calendar_changes_within_common_window=sum(r['calendar_changed_within_common_window'] for r in rows),time_changes_with_unchanged_stops=sum(r['times_changed_with_unchanged_stops'] for r in rows))
    (OUT/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps(summary,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
