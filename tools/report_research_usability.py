# -*- coding: utf-8 -*-
"""Recheck delivered files, quantify admission sensitivity, render empirical report."""
import csv,json,hashlib,zipfile,io
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime
import duckdb
import pyarrow.parquet as pq
from crtds.research import city_tier
from crtds.exporters import write_table
ROOT=Path(__file__).resolve().parents[1]; OUT=ROOT/'reports/research_usability'
def save(name,data):
    (OUT/name).write_text(json.dumps(data,ensure_ascii=False,indent=2,default=str),encoding='utf8')
def main():
    summary=json.loads((OUT/'summary.json').read_text(encoding='utf8'));net=summary['networks']
    rules=json.loads((OUT/'rules.json').read_text(encoding='utf8'))
    pilot=json.loads((ROOT/'reports/evidence_pilot/station_reviews.json').read_text(encoding='utf8'))
    c=duckdb.connect(str(ROOT/'crtds_workspace/research_usability/crtds.duckdb'),read_only=True)
    c.execute("SET TimeZone='Asia/Shanghai'")
    checks=[]
    for purpose,s in net.items():
        rows=pq.read_table(OUT/purpose/'city_od.parquet').to_pylist()
        assert sum(r['frequency'] for r in rows)==s['sum_pair_service_frequency']
        assert all(r['actual_operation'] is None and r['fare'] is None and r['verified_saleable_frequency'] is None for r in rows)
        assert len({(r['origin_city'],r['destination_city'],r['evidence_status']) for r in rows})==len(rows)
        cov=s['coverage'];assert cov['mapped_station_od']+cov['omitted_station_od']==670043
        for file,key in [('station_od','mapped_station_od'),('unresolved','omitted_station_od')]:
            assert pq.ParquetFile(OUT/purpose/(file+'.parquet')).metadata.num_rows==cov[key]
        with (OUT/purpose/'frequency_matrix.csv').open(encoding='utf8',newline='') as f:matrix=list(csv.DictReader(f))
        assert sum(int(v) for r in matrix for k,v in r.items() if k!='origin_city' and v!='')==s['sum_pair_service_frequency']
        # Recompute through existing engine and compare every OD measure, not merely totals.
        expected,_=city_tier(SimpleNamespace(conn=c),rules['rule_version']+':'+purpose,'EXPLORATORY',rules['planned_origin_date'],rules['source_id'],rules['source_version'],'research_admission_maps')
        for actual,exp in zip(rows,expected):
            for key in ('origin_city','destination_city','frequency','min_duration','mean_duration','frequency_G','frequency_D','frequency_C','frequency_conventional'):
                assert actual[key]==exp[key],(purpose,key)
        assert len(rows)==len(expected)
        checks.append(dict(purpose=purpose,rows=len(rows),frequency_sum=s['sum_pair_service_frequency'],passed=True))
    fields=pq.read_table(OUT/'dimension_evidence.parquet').to_pylist()
    assert len(fields)==3177*7 and len({(r['entity_id'],r['dimension']) for r in fields})==len(fields)
    # research_links currently contains the exploratory mapping. Remove one pilot hub at a time;
    # service deduplication retains an OD if another same-city stop still supplies it.
    hubs=[]
    for p in pilot:
        sid=p['station_id']
        row=c.execute('''WITH instances AS (
          SELECT origin_city,destination_city,service_id,evidence_status,min(duration_minutes) duration
          FROM research_links WHERE origin_city<>destination_city AND origin_station_id<>? AND destination_station_id<>?
          GROUP BY ALL)
          SELECT count(*),count(DISTINCT (origin_city,destination_city)) FROM instances''',[sid,sid]).fetchone()
        touched=c.execute('SELECT count(*),count(DISTINCT service_id) FROM research_links WHERE origin_station_id=? OR destination_station_id=?',[sid,sid]).fetchone()
        hubs.append(dict(station_id=sid,station_name=p['station_name'],candidate_city=p['city_name'],station_links_touching=touched[0],services_touching=touched[1],
          remaining_pair_service_frequency=row[0],lost_pair_service_frequency=net['EXPLORATORY_SCHEDULE_NETWORK']['sum_pair_service_frequency']-row[0],
          remaining_directed_pairs=row[1],lost_directed_pairs=net['EXPLORATORY_SCHEDULE_NETWORK']['directed_pairs']-row[1],
          experiment='Exclude only this station from exploratory mapping; other stations unchanged'))
    hubs.sort(key=lambda r:-r['lost_pair_service_frequency']);write_table(OUT/'hub_exclusion_sensitivity.csv',hubs,[])
    exposure=c.execute('''SELECT substr(coalesce(origin_city,destination_city),1,2) mapped_partner_city_region,
      count(*) omitted_links,count(DISTINCT service_id) services
      FROM research_links WHERE (origin_city IS NULL)<>(destination_city IS NULL) GROUP BY ALL ORDER BY omitted_links DESC''').fetchall()
    save('missingness_exposure.json',dict(columns=['mapped_partner_city_region','omitted_links','services'],rows=exposure,note='Region of known candidate city endpoint; NOT inferred location of unknown station.'))
    ranks={}
    for purpose,s in net.items():ranks[purpose]={city:i for i,(city,_) in enumerate(sorted(s['weighted_total_degree'].items(),key=lambda x:(-x[1],x[0])),1)}
    off='OFFICIAL_SERVICE_CITY_NETWORK';ex='EXPLORATORY_SCHEDULE_NETWORK'
    rankdiff=[dict(city_id=city,official_rank=ranks[off][city],exploratory_rank=ranks[ex].get(city),rank_shift=ranks[ex].get(city,0)-ranks[off][city],official_degree=net[off]['weighted_total_degree'][city],exploratory_degree=net[ex]['weighted_total_degree'].get(city)) for city in ranks[off]]
    write_table(OUT/'common_city_rank_changes.csv',rankdiff,[])
    # Midnight is an ambiguity flag, never an automatic error or correction.
    with zipfile.ZipFile(ROOT/'reports/evidence_pilot/sources/gtfs_data.zip') as z:
        times=list(csv.DictReader(io.TextIOWrapper(z.open('stop_times.txt'),encoding='utf-8-sig')))
    midnight=[]
    for r in times:
        for field in ('arrival_time','departure_time'):
            h,m,s=map(int,r[field].split(':'))
            if h%24==m==s==0:midnight.append(dict(r,field=field,judgment='UNRESOLVED_ORIGIN; may be real midnight, not proven substitution'))
    save('midnight_review_flags.json',midnight)
    save('acceptance_checks.json',dict(network_checks=checks,current_dimension_rows=len(fields),dimension_unique=True,original_database_unchanged=json.loads((OUT/'migration_receipt.json').read_text())['original_unchanged'],midnight_flags=len(midnight),hub_experiments=len(hubs)))
    c.close()
    header='|网络|准入站/参与站|城市|参与服务|映射站点OD（含同城）|城市对|城市对×服务合计|未映射站点OD|\n|---|---:|---:|---:|---:|---:|---:|---:|\n'
    names={'STRICT_ADMIN_NETWORK':'严格行政','OFFICIAL_SERVICE_CITY_NETWORK':'官方服务城市','EXPLORATORY_SCHEDULE_NETWORK':'探索性计划'}
    table=header+'\n'.join(f"|{names[k]}|{v['admitted_stations']}/{v['participating_stations']}|{v['observed_nodes']}|{v['participating_services']}|{v['coverage']['mapped_station_od']}|{v['directed_pairs']}|{v['sum_pair_service_frequency']}|{v['coverage']['omitted_station_od']}|" for k,v in net.items())
    top='\n'.join(f"- {h['station_name']}：仅排除该站后，城市对×服务减少 {h['lost_pair_service_frequency']}，有向城市对减少 {h['lost_directed_pairs']}。" for h in hubs[:5])
    text=f'''# CRTDS 现有数据的科研可用性评估

生成时间：{datetime.now().astimezone().isoformat()}。正式版本仍为 0.4.0，副本数据库迁移至 schema 6；不据此宣称完成 0.5.0 的真实数据验收。

## 核心判断

当前可以复核的是：给定第三方发布包和明确准入条件，停站序列所隐含的潜在直达供给拓扑、计划时间指标以及映射选择的敏感性。可以作探索性描述、算法复现和方法附录；尚不能作为全国真实开行、严格行政归属、实际购票可达、客流、票价或多期因果分析的已核验数据库。

## 实际计算结果

{table}

零准入表示现有严格证据不足，不表示没有铁路服务。参与服务指至少产生一条跨城联系的唯一运行实体；城市对×服务合计不是全国列车总数。同城站点 OD 单列，不进入跨城班次数。三个目录均输出 CSV/Parquet 的城市边、站点 OD、未映射记录、班次与最短时间矩阵和 GIS 节点属性。没有可靠城市坐标，节点坐标为 NULL，不生成虚构几何。城市边可用 origin_city/destination_city 连接节点，用于 NetworkX/QGIS 属性表。

官方服务城市层使用 10 月 24 日实际读取的官方关系，与 10 月 12 日发布包计划服务相连；这是跨日期的服务城市语义分析，不是已确认的 10 月 12 日行政或服务归属网络。探索层的候选映射不能改称行政事实。

## 七个独立维度

当前 dimension_evidence.csv/parquet 共 22,239 行（3,177×7），每站每维度一行，是本次当前状态表。数据库保留按内容哈希标识的历史评估记录，不应直接将其全部行数当作当前车站数。60 条既有证据的文件哈希全部重新核对；未重新开展重复站点核验。

20 站的身份、官方服务城市分别为 SUPPORTED_OBSERVATION；20 站的行政代码为 CODE_REFERENCE_ONLY，不能证明车站物理归属；20 站坐标为 SOURCE_CONSISTENT，仅复现发布者坐标文件的六位小数格式。目标日期适用性全部 UNVERIFIED；时刻表层为 PUBLISHED_PLAN_ONLY；可售性/票价全部 UNVERIFIED。各维度保存来源、有效区间（未知留空）、适用范围及引用。现有严格 VERIFIED 规则与原 station_candidates 未修改，字段支持不触发升级。

## 计算定义与可复核性

对同一始发计划日期、来源版本、运行实体、方向城市对和证据状态，先对多站组合去重。一趟列车服务同一城市对只计一次；单服务时长取允许映射端点间的最短计划时长，再对服务求最短值和等权平均值，不按区段重复加权。运行实体沿用来源内 train_no/service_id，不能仅按展示编号合并。G/D/C 与其他类别分别统计。跨午夜沿用 GTFS 大于 24 小时的偏移，时间不是全部同一天。最早/最晚出发是已纳入站点组合中的时间边界，并非任意城市中心出发时间。

加权总度定义为该城市出边与入边的潜在班次数之和，不是客流量。矩阵无观测联系、对角线均留空；可售班次、实际开行和票价保留 NULL。acceptance_checks.json 复核所有城市 OD 的频次、类型计数、最短/平均时长，检查矩阵合计及站点记录守恒，不以“命令成功”代替结果核验。

## 覆盖与空间偏差

探索层车站准入率为 {2796/3177:.2%}，站点 OD 两端映射率为 {net[ex]['coverage']['record_coverage']:.2%}，这两个比例均不是准确率，也不是全国覆盖率。381 个未匹配站涉及 1,851 个服务，仍有 39,846 条站点 OD 无法城市化；它们未被当作零。未知站无法可靠分配到省份，因此不能编造各省“漏站率”。province_missingness.json 列示候选省份构成；missingness_exposure.json 仅统计缺失联系中已知候选城市端的地区暴露。

官方层是有意选取的高影响 20 站，具有枢纽选择偏差。其 17 城市不能代表全国随机样本；与探索层的排名变化来自准入范围变化，并非交通真实变化。common_city_rank_changes.csv 保留共同城市的精确排名与度数差；weighted_degree_rankings.csv 保存全量排名；network_comparison.json 保存城市对频次差。不同层城市对集合不同，不能用总量差估计误差或准确率。

高频枢纽敏感性：每次只从探索层排除一个试点站，其他站不变，重新按运行服务去重，共 20 个实算实验；同城其他站能支撑的联系保留。

{top}

结果是条件敏感性而非纠错结论。候选映射是否正确需要外部证据，不能由网络中心性反向证明。

## 日期与真实性

详见 GTFS运行日期核查.md。第三方包 11,740 条 trip 中，11,149 条在运行日历中列入 10 月 12 日；隔离 159 条后导入 10,990 条，全部有发布者日历支持。其中 938 条跨日，逐停站对照转换后的时间戳差异为 0。这只证明解析一致，不证明日历为真实开行或完整停运记录。独立同期权威核验仍未取得；现有十服务试点不升级通过。

## 后续投入

优先取得有明确研究归档许可、有效日期/版本、完整停站、原始运行日历及停运例外的同期来源，先在十条跨类别服务上完成真正独立核验，再考虑扩大规模。正式行政空间研究还需独立站点身份—物理位置—历史行政边界链；仅增加服务城市关系不解决该问题。票价另取日期、席别、区间、执行金额/币种和查询时刻，不从 GTFS 推算。详见 数据缺口与获取路线.md / data_gaps.csv。

## 复现与产物

在项目根目录运行 `.venv-crtds/Scripts/python tools/assess_research_networks.py`，再运行 `.venv-crtds/Scripts/python tools/report_research_usability.py`。原 evidence_pilot 数据库 SHA-256 保持不变；新副本在 crtds_workspace/research_usability。当前字段表及三层输出由 manifest.json 固定哈希。底层 city_tier 算法未重写，仅允许读取独立研究准入关系。正式版本不提升。
'''
    (OUT/'科研可用性评估.md').write_text(text,encoding='utf8')
    manifest=json.loads((OUT/'manifest.json').read_text(encoding='utf8'))
    manifest['generated_at']=datetime.now().astimezone().isoformat()
    manifest['files']={str(p.relative_to(OUT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(OUT.rglob('*')) if p.is_file() and p!=OUT/'manifest.json'}
    manifest['implementation_sha256']={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in [Path(__file__),ROOT/'tools/assess_research_networks.py',ROOT/'src/crtds/research_use.py',ROOT/'src/crtds/research.py']}
    save('manifest.json',manifest)
    print(json.dumps(dict(checks=checks,top_hubs=hubs[:3]),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
