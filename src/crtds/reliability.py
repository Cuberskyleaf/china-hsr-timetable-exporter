# -*- coding: utf-8 -*-
"""Observed-network sensitivity, with missing edges kept distinct from zero."""
from collections import defaultdict
from .research import city_tier
from .od import dictionaries
from .exporters import write_table


def network_summary(rows):
    degree=defaultdict(int); graph=defaultdict(set); regions=defaultdict(int)
    for r in rows:
        a,b=r['origin_city'],r['destination_city']; weight=r['frequency']
        degree[a]+=weight; degree[b]+=weight
        graph[a].add(b); graph[b].add(a)
        regions[(a[:2],b[:2])]+=weight
    unseen=set(graph); components=[]
    while unseen:
        todo=[min(unseen)]; visited=set()
        while todo:
            n=todo.pop()
            if n in visited: continue
            visited.add(n); todo.extend(graph[n]-visited)
        unseen-=visited; components.append(len(visited))
    return dict(observed_nodes=len(graph),directed_pairs=len({(r['origin_city'],r['destination_city']) for r in rows}),
                unordered_pairs=len({tuple(sorted((r['origin_city'],r['destination_city']))) for r in rows}),
                weak_component_sizes=sorted(components,reverse=True),weighted_total_degree=dict(sorted(degree.items())),
                regional_frequency={a+'->'+b:v for (a,b),v in sorted(regions.items())},
                population_connectivity=None)


def compare_networks(strict,candidate):
    def indexed(rows):
        return {(str(r['service_date']),r['origin_city'],r['destination_city'],r['evidence_status']):r['frequency'] for r in rows}
    a,b=indexed(strict),indexed(candidate)
    differences=[dict(service_date=k[0],origin_city=k[1],destination_city=k[2],evidence_status=k[3],
                      strict_frequency=a.get(k),candidate_frequency=b.get(k),
                      difference=b[k]-a[k] if k in a and k in b else None) for k in sorted(a.keys()|b.keys())]
    return dict(STRICT=network_summary(strict),RESEARCH_CANDIDATE=network_summary(candidate),differences=differences,
                interpretation='Observed subgraphs only. Missing edges are unknown. High candidate coverage is not accuracy.')


def export_layers(store,version,day,source,source_version,output):
    output.mkdir(parents=True,exist_ok=True)
    results={}; metadata={}
    for label,tier in [('STRICT','VERIFIED'),('RESEARCH_CANDIDATE','EXPLORATORY')]:
        rows,coverage=city_tier(store,version,tier,day,source,source_version)
        results[label]=rows
        for fmt in ('csv','parquet'): write_table(output/(label+'.'+fmt),rows,['service_date','origin_city','destination_city','frequency'])
        counts=dictionaries(store.conn.execute('''SELECT count(DISTINCT service_id) services,count(*) station_od_records
          FROM research_links WHERE origin_city<>destination_city'''))[0]
        counts['stations']=store.conn.execute('''SELECT count(DISTINCT station_id) FROM (
          SELECT origin_station_id station_id FROM research_links WHERE origin_city<>destination_city UNION
          SELECT destination_station_id FROM research_links WHERE origin_city<>destination_city)''').fetchone()[0]
        metadata[label]=dict(coverage=coverage,city_od_rows=len(rows),**counts,**network_summary(rows))
    store.conn.execute('COPY (SELECT * FROM research_links WHERE origin_city IS NULL OR destination_city IS NULL ORDER BY service_id,origin_sequence,destination_sequence) TO ? (FORMAT PARQUET)',[str(output/'UNRESOLVED.parquet')])
    metadata['UNRESOLVED']=dictionaries(store.conn.execute('''SELECT count(*) station_od_records,count(DISTINCT service_id) services
       FROM research_links WHERE origin_city IS NULL OR destination_city IS NULL'''))[0]
    metadata['UNRESOLVED'].update(city_od_rows=None,directed_pairs=None,unordered_pairs=None)
    return metadata,compare_networks(results['STRICT'],results['RESEARCH_CANDIDATE'])


def service_instances(store,version,day,source,source_version,tier,service_ids=None):
    """Service-level sufficient statistics; mapping changes recompute whole affected services."""
    city_tier(store,version,tier,day,source,source_version)
    where=' AND service_id IN (SELECT unnest(?))' if service_ids is not None else ''
    return dictionaries(store.conn.execute('''SELECT service_id,service_date,origin_city,destination_city,train_type,evidence_status,
      min(duration_minutes) duration,min(departure_datetime) first_departure,max(departure_datetime) last_departure
      FROM research_links WHERE origin_city<>destination_city'''+where+''' GROUP BY ALL ORDER BY ALL''',
      [service_ids] if service_ids is not None else []))


def incremental_instances(store,parent_version,version,day,source,source_version,tier,previous):
    """Replace every city pair of affected services; preserves same-city dedup after reassignment.

    `previous` must be the complete service_instances result for the stated parent scope.
    The caller supplies its immutable manifest; this function checks the baseline itself.
    """
    from .research import digest
    baseline=service_instances(store,parent_version,day,source,source_version,tier)
    if digest(previous)!=digest(baseline):raise ValueError('Parent cache/scope mismatch')
    changed=[r[0] for r in store.conn.execute('''SELECT coalesce(a.station_id,b.station_id)
      FROM (SELECT * FROM station_candidates WHERE mapping_version=?) a FULL JOIN
      (SELECT * FROM station_candidates WHERE mapping_version=?) b USING(station_id)
      WHERE a.status IS DISTINCT FROM b.status OR a.city_adcode IS DISTINCT FROM b.city_adcode
      OR (a.payload->>'service_date') IS DISTINCT FROM (b.payload->>'service_date')
      OR (a.payload->>'valid_from') IS DISTINCT FROM (b.payload->>'valid_from')
      OR (a.payload->>'valid_to') IS DISTINCT FROM (b.payload->>'valid_to')''',[parent_version,version]).fetchall()]
    affected={r[0] for r in store.conn.execute('SELECT DISTINCT service_id FROM train_stops WHERE station_id IN (SELECT unnest(?))',[changed]).fetchall()}
    new=service_instances(store,version,day,source,source_version,tier,sorted(affected))
    rows=[r for r in previous if r['service_id'] not in affected]+new
    rows.sort(key=lambda r:tuple(str(r[k]) for k in ('service_id','service_date','origin_city','destination_city','train_type','evidence_status')))
    return rows,dict(changed_stations=len(changed),affected_services=len(affected),recomputed_instances=len(new),
                     validation='Parent cache verified by full baseline query; correctness-first, not a performance claim')
