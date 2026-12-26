# -*- coding: utf-8 -*-
"""Run final regressions, check delivery conservation and capture auditable receipts."""
import csv,hashlib,json,re,shutil,subprocess,sys
from pathlib import Path
import pyarrow.parquet as pq
from crtds.ingest import now
ROOT=Path(__file__).resolve().parents[1];OUT=ROOT/'reports/round4'


def main():
    tests=[]
    for name,args in [('pytest',['-m','pytest','-q']),('legacy_tests',['-m','unittest','discover','-s','tests','-v'])]:
        p=subprocess.run([sys.executable,'-X','utf8',*args],cwd=ROOT,capture_output=True,encoding='utf-8')
        text=p.stdout+p.stderr;(OUT/(name+'.log')).write_text(text,encoding='utf-8')
        assert p.returncode==0,text[-3000:]
        count=int(re.search(r'(\d+) passed in' if name=='pytest' else r'Ran (\d+) tests',text).group(1));tests.append(count)
        print(name,count,'passed',flush=True)
    quality=json.loads((OUT/'mapping_quality.json').read_text(encoding='utf-8'))
    assert sum(quality['statuses'].values())==3177
    inventory={}
    for file in OUT.glob('*.parquet'):
        count=pq.read_metadata(file).num_rows
        other=file.with_suffix('.csv')
        if other.exists():
            with other.open(encoding='utf-8',newline='') as f: assert sum(1 for _ in csv.DictReader(f))==count,file.name
        inventory[file.name]=dict(rows=count,sha256=hashlib.sha256(file.read_bytes()).hexdigest())
    for tier in ('VERIFIED','EXPLORATORY'):
        c=quality['tiers'][tier]
        assert c['mapped_station_od']+c['omitted_station_od']==670043
        assert inventory['omitted_station_od_'+tier+'.parquet']['rows']==c['omitted_station_od']
        cities=pq.read_table(OUT/('city_od_'+tier+'.parquet')).to_pylist()
        assert all(r['origin_city']!=r['destination_city'] and r['verified_saleable_frequency'] is None for r in cities)
        assert sum(r['frequency'] for r in cities)<=c['mapped_station_od']-c['intracity_station_od']
    assert inventory['station_od.parquet']['rows']==670043 and inventory['anomaly_details.parquet']['rows']==159
    assert inventory['real_service_review_packets.parquet']['rows']==150
    assert set(quality['sampling']['train_types'])>={'G','D','C','Z','T','K'}
    # Original GTFS members and new geospatial download must remain byte-identical.
    raw=ROOT/'.research/2026-10-13-gtfs/latest_core'
    for r in json.loads((raw/'manifest.json').read_text(encoding='utf-8'))['members']:
        if r.get('downloaded'): assert hashlib.sha256((raw/r['name']).read_bytes()).hexdigest()==r['sha256']
    assert hashlib.sha256((ROOT/'.research/round4/counties.geojson').read_bytes()).hexdigest()=='2b68d8a808742fc6d7acd769584db960d8fc2c25b9f1d20e3e98c72e9f1c4d34'
    sources=OUT/'sources';sources.mkdir(exist_ok=True)
    for name in ('station_LICENSE','admin_LICENSE','boundary_metadata.json','station_tree.json','admin_commit.json'):
        shutil.copy2(ROOT/'.research/round4'/name,sources/name)
    performance=json.loads((OUT/'performance/comparison.json').read_text(encoding='utf-8'));assert performance['all_compared_metrics_equal']
    receipt=dict(version='0.4.0',generated_at=now(),tests=dict(crtds=tests[0],legacy=tests[1],total=sum(tests),new=tests[0]-111,passed=True),
        outputs=inventory,station_statuses=quality['statuses'],tiers=quality['tiers'],independent_authority_verified=0,independent_target=100,
        anomalies_quarantined=159,anomalies_repaired=0,original_gtfs_member_hashes_unchanged=True,
        actual_national_coverage=None,performance=performance,
        limitations=['2023 hierarchy vs 2026 service date remains provisional','2017 spatial identifiers not joined to administrative codes','no new independently verified station mappings','150 review packets are UNVERIFIED, not passed reviews','no authoritative same-date operating or saleability population denominator'])
    (OUT/'acceptance.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8')
    (OUT/'delivery_manifest.json').write_text(json.dumps(dict(generated_at=now(),service_origin_date='2026-10-12',data_source='chinese_railway_gtfs:gtfs-20261012-065400',
         mapping_version='round4-candidates-2023-hierarchy-v1',scope='current 3177-station sample; not full verified national coverage',
         tiers=['VERIFIED','EXPLORATORY'],missing_policy='NULL',files={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in OUT.iterdir() if p.is_file() and p.suffix in ('.csv','.parquet','.json') and p.name!='delivery_manifest.json'}),ensure_ascii=False,indent=2),encoding='utf-8')
    summary=f'''# 第四轮验收报告

版本0.4.0；{sum(tests)}项测试通过，新增{tests[0]-111}项。第三轮原库保留，工作副本迁移schema4，原GTFS成员hash均不变。

3177站：3 VERIFIED、2793 PROVISIONAL、381 UNMATCHED、0规则检测CONFLICT。候选匹配率不等于权威核验率。

严格层城市OD {inventory['city_od_VERIFIED.parquet']['rows']} 行，探索层 {inventory['city_od_EXPLORATORY.parquet']['rows']} 行。两层明确隔离，遗漏站点OD分别669495和39846，均有Parquet明细。严格层可映射548条，探索层630197条（含74382同城区间）；站点OD670043条未丢弃。矩阵缺失保留空值。

159异常均原文时间倒退，解除隔离0。150真实核验包全部UNVERIFIED；公开参考资料的日期或独立性未建立，权威目标0/100。不得将核验包数量当作通过数。

原Python/新SQL在相同10万停站合成库的12项城市指标hash一致。性能原始记录performance/comparison.json。此为城市聚合对照，不是百万导入或站点OD构建提速。

完整规则、来源链接、日期含义、字段说明与外部阻塞见../../docs/round4.md。车站逐行记录见station_dictionary.csv；质量见mapping_quality.json、province_coverage.csv、train_type_coverage.csv；核验见independent_review_packets.json与reference_screening.json；异常见anomaly_report.json/anomaly_details.csv；版本见snapshot_version.json；科研表/矩阵及hash见delivery_manifest.json。
'''
    (OUT/'验收报告.md').write_text(summary,encoding='utf-8')
    print(json.dumps(dict(tests=receipt['tests'],city_rows={t:inventory['city_od_'+t+'.parquet']['rows'] for t in ('VERIFIED','EXPLORATORY')},all_checks_passed=True),ensure_ascii=False),flush=True)

if __name__=='__main__': main()
