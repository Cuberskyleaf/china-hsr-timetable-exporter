# -*- coding: utf-8 -*-
import collections,json,sys,duckdb,pyarrow as pa
from pathlib import Path

def _asset(root, rel):
    name = Path(rel).name
    candidates = [root / rel, root / 'tools/bundled_assets' / name]
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        candidates.extend([Path(meipass) / rel, Path(meipass) / 'tools/bundled_assets' / name])
    for p in candidates:
        if p.exists():
            return p
    return candidates[0]

def station_mapping(stations,root):
    db_file = root/'crtds_workspace/research_usability/crtds.duckdb'
    prior_json = _asset(root, 'tools/bundled_assets/prior_candidates.json')
    if db_file.exists():
        old=duckdb.connect(str(db_file),read_only=True)
        prior={k.split(':')[-1]:json.loads(v) for k,v in old.execute("select station_id,payload from station_candidates where mapping_version='round5-evidence-audit-v1'").fetchall()}
        old.close()
    elif prior_json.exists():
        prior=json.loads(prior_json.read_bytes())
    else:
        prior={}
    ref={x['code']:x for x in json.loads(_asset(root,'reports/round7_prices/station_map_archive.json').read_bytes())[0]['stations']}
    admin=dict(x.split(maxsplit=1) for x in _asset(root,'reports/evidence_pilot/sources/admin2025.txt').read_text(encoding='utf8').splitlines() if x.strip())
    idx=collections.defaultdict(set)
    for k,n in admin.items():
     parent=k[:2]+'0000' if k[:2] in ('11','12','31','50') else k[:4]+'00'
     if parent not in admin or (parent.endswith('0000') and parent[:2] not in ('11','12','31','50')) or '直辖县' in admin[parent]:continue
     for label in [n,n[:-1] if n.endswith(('市','县')) else n]:idx[label].add(parent)
    resp_arch = root/'reports/round7_prices/response_archive.jsonl'
    if resp_arch.exists():
     assert any(s['payload']['data'].get('map',{}).get('XWQ')=='广州新塘' for s in map(json.loads,open(resp_arch,encoding='utf8')) if 'queryG' in s['source'])
    rr=[]
    for x in stations:
     k=x.station_code;n=x.station_name
     if x.station_id.endswith(':UUH/') and n=='徐州东':k='UUH'
     v=prior.get(k,{});r=ref.get(k,{});prev=v.get('city_adcode');group=r.get('city');options=idx.get(group,set());city=None
     if not r or (r['name']!=n and (k,n)!=('XWQ','广州新塘')):reason='CODE_NAME_REVIEW'
     elif len(options)!=1:reason='AMBIGUOUS_OR_MISSING'
     elif prev and prev not in options:reason='CITY_CONFLICT'
     else:city=next(iter(options));reason='RECONFIRMED_CANDIDATE' if prev else 'NEW_CANDIDATE'
     rr.append(dict(station_id=x.station_id,code=k,station_name=n,reference_name=r.get('name'),service_city=group,previous_code=prev,city=city,city_name=admin.get(city),reason=reason,status='PROVISIONAL' if city else 'CONFLICT' if reason=='CITY_CONFLICT' else 'UNMATCHED',admin_version='2025',temporal_validity='UNVERIFIED'))
    fresh=collections.defaultdict(set)
    fresh_by_name=collections.defaultdict(set)
    for line in _asset(root,'reports/gtfs_tracking/station.js').read_text(encoding='utf8').split('@')[1:]:
     parts=line.split('|')
     if len(parts)>=8:
      fresh[parts[2]].add((parts[1],parts[7]))
      fresh_by_name[parts[1]].add((parts[2],parts[7]))
    prov_direct_labels=set()
    prov_direct_map=collections.defaultdict(set)
    for k,n in admin.items():
     parent=k[:2]+'0000' if k[:2] in ('11','12','31','50') else k[:4]+'00'
     is_prov_direct=(parent not in admin and not k.endswith('0000') and not k.endswith('00')) or (parent in admin and '直辖县' in admin[parent])
     if is_prov_direct:
      labels={n}
      for suf in ('市','县','林区'):
       if n.endswith(suf) and len(n)>len(suf)+1:labels.add(n[:-len(suf)])
      if n.endswith('自治县'):
       base=n[:-3]
       for eth in ('黎族苗族','黎族','土家族苗族','苗族土家族','哈尼族彝族傣族','哈尼族彝族','哈尼族','彝族','傣族','土家族','苗族'):
        if base.endswith(eth):base=base[:-len(eth)]
       if len(base)>=2:
        labels.add(base)
        labels.add(base+'县')
      for lb in labels:
       prov_direct_labels.add(lb)
       prov_direct_map[lb].add(k)
    for lb,ks in prov_direct_map.items():
     if len(ks)==1:
      idx[lb]=set(ks)
    ETHNICS=('土家族苗族','苗族土家族','哈尼族彝族傣族','哈尼族彝族','蒙古族藏族','哈尼族','彝族','傣族','土家族','苗族','藏族','蒙古族','朝鲜族','回族','布依族','侗族','白族','壮族','瑶族','黎族','景颇族','傈僳族','怒族','独龙族','佤族','拉祜族','布朗族','纳西族','羌族','满族','畲族','水族','仡佬族','仫佬族','毛南族','京族','东乡族','保安族','撒拉族','裕固族','哈萨克族','塔吉克族','柯尔克孜族','锡伯族','维吾尔族','达斡尔族','鄂温克族','鄂伦春族','各族')
    for k,n in admin.items():
     parent=k[:2]+'0000' if k[:2] in ('11','12','31','50') else k[:4]+'00'
     if parent not in admin or (parent.endswith('0000') and parent[:2] not in ('11','12','31','50')) or '直辖县' in admin[parent]:continue
     extra=set()
     if k[:2] in ('11','12','31','50') and n.endswith('区') and len(n)>2:extra.add(n[:-1])
     for suf in ('盟','地区'):
      if n.endswith(suf) and len(n)>len(suf)+1:extra.add(n[:-len(suf)])
     for marker in ('自治县','自治州'):
      if n.endswith(marker):
       base=n[:-len(marker)]
       for eth in ETHNICS:
        if base.endswith(eth):base=base[:-len(eth)]
       if len(base)>=2:
        extra.add(base)
        if marker=='自治州':extra.add(base+'州')
        if marker=='自治县':extra.add(base+'县')
     for label in extra:
      if label not in prov_direct_labels:idx[label].add(parent)
    idx['延边'].add('222400')
    assert admin['222400']=='延边朝鲜族自治州'
    idx['加格达奇'].add('232700')
    assert admin['232700']=='大兴安岭地区'
    idx['香港'].add('810000')
    assert admin['810000']=='香港特别行政区'
    for r in rr:
     r['old_city']=r['city'];r['new_ref']=str(sorted(fresh.get(r['code'],set())))
     if r['city']:continue
     choices=fresh.get(r['code'],set())
     if len(choices)==1:
      name,group=next(iter(choices))
      if name==r['station_name'] and len(idx[group])==1:
       city=next(iter(idx[group]))
       if (not r['previous_code'] or r['previous_code']==city) and (not r['service_city'] or group==r['service_city']):
        r.update(city=city,city_name=admin[city],reason='V10121_EXACT_CODE_NAME_GROUP',status='PROVISIONAL',service_city=group)
        continue
     if r['service_city'] and len(idx[r['service_city']])==1:
      city=next(iter(idx[r['service_city']]))
      if not r['previous_code'] or r['previous_code']==city:
       r.update(city=city,city_name=admin[city],reason='ADMIN_ALIAS_EXACT_GROUP',status='PROVISIONAL')
       continue
     if not choices and not r['reference_name']:
      name_opts=fresh_by_name.get(r['station_name'],set())
      if len(name_opts)==1:
       alt_code,group=next(iter(name_opts))
       if len(idx[group])==1:
        city=next(iter(idx[group]))
        if not r['previous_code'] or r['previous_code']==city:
         r.update(city=city,city_name=admin[city],reason='V10121_EXACT_NAME_ALT_CODE',status='PROVISIONAL',service_city=group,new_ref=str(sorted(name_opts)))
    return rr

def build_tables(d,rr,regime):
    a=pa.Table.from_pylist(rr);d.execute('create table mapping as select * from a')
    macro_sql = (
     "case when kind in ('G','D','C') then 'EMU' when kind='S' then 'SUBURBAN' else 'CONV' end"
     if regime != 'post_20261228' else
     "case when kind in ('G','T','K','D','C') then 'EMU' when kind='S' then 'SUBURBAN' else 'CONV' end"
    )
    d.execute(f"""create table links as select service_id,stop_sequence::int seq,station_id,city,arrival_datetime arr,departure_datetime dep from stops join mapping using(station_id);
    create table pairs as select a.service_id,a.city orig,b.city dest,a.station_id fs,b.station_id ts,epoch(b.arr-a.dep)/60 mins from links a join links b on a.service_id=b.service_id and a.seq<b.seq;
    create table instances_raw as select orig,dest,service_id,train_type,case when train_type='P' then 'NUMERIC' when train_type='OTHER' and left(display_code,1) in ('N','V') then left(display_code,1) else train_type end kind,min(mins) mins from pairs join services using(service_id) where orig<>dest group by all;
    create table instances as select *, {macro_sql} macro_class from instances_raw;
    create table edges as select orig,dest,coalesce(kind,'ALL') category,count(*) frequency,min(mins) shortest,avg(mins) average,count(mins) timed from instances group by grouping sets ((orig,dest,kind),(orig,dest));
    create table macro_edges as select orig,dest,coalesce(macro_class,'ALL') macro_class,count(*) frequency,min(mins) shortest,avg(mins) average,count(mins) timed from instances group by grouping sets ((orig,dest,macro_class),(orig,dest))""")
