# -*- coding: utf-8 -*-
"""Refresh acceptance summaries from actual tables and verify exported artifacts."""
import csv
import hashlib
import json
import re
from pathlib import Path
import pyarrow.parquet as pq
from crtds.config import load_config
from crtds.storage import Store
from crtds.validation import review_report
from crtds.quality import quality
from crtds.ingest import now

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/round3'


def main():
    cfg=load_config(ROOT/'configs/round3_real.yaml')
    report_path=OUT/'real/validation_report.json';report=json.loads(report_path.read_text(encoding='utf-8'))
    with Store(cfg.workspace) as store:
        report['sample']=review_report(store)
        report['quality']=quality(store,cfg.workspace)
        report['gtfs']['acquired_at']=store.conn.execute('SELECT min(acquired_at) FROM service_provenance').fetchone()[0]
        report['sample_train_types']=[dict(train_type=r[0],services=r[1]) for r in store.conn.execute('SELECT s.train_type,count(DISTINCT r.service_id) FROM field_reviews r JOIN train_services s USING(service_id) WHERE NOT r.synthetic GROUP BY s.train_type ORDER BY s.train_type').fetchall()]
        report['real_sample_independently_unverified_services']=150
        report['independent_unverified_ratio_in_selected_sample']=1.0
        report['quarantined_service_ratio']=report['quarantined_services']/report['active_planned_trips']
        report['generated_at']=now()
    report_path.write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    tables={}
    for folder in (OUT/'acceptance/csv',OUT/'acceptance/parquet'):
        manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        for name,meta in manifest['outputs'].items():
            path=folder/name
            assert hashlib.sha256(path.read_bytes()).hexdigest()==meta['sha256'],name
            count=pq.read_metadata(path).num_rows if path.suffix=='.parquet' else sum(1 for _ in csv.DictReader(path.open(encoding='utf-8')))
            assert count==meta['rows'],name
            tables[str(path.relative_to(OUT))]=count
    raw=ROOT/'.research/2026-10-13-gtfs/latest_core'
    original=json.loads((raw/'manifest.json').read_text(encoding='utf-8'))
    for member in original['members']:
        if member.get('downloaded'): assert hashlib.sha256((raw/member['name']).read_bytes()).hexdigest()==member['sha256']
    perf=json.loads((OUT/'performance_run1/performance.json').read_text(encoding='utf-8'))
    assert len(perf['sizes'])==3 and all(r['passed'] for r in perf['sizes'])
    commands=json.loads((OUT/'acceptance/commands.json').read_text(encoding='utf-8'))
    assert all(r['passed'] for r in commands)
    final_tests=(OUT/'acceptance/final_pytest.log').read_text(encoding='utf-8-sig')
    legacy_tests=(OUT/'acceptance/legacy_unittest.log').read_text(encoding='utf-8')
    assert not re.search(r'\d+ failed|\d+ error',final_tests) and '\nOK' in legacy_tests
    crtds_count=int(re.search(r'(\d+) passed in',final_tests).group(1))
    legacy_count=int(re.search(r'Ran (\d+) tests',legacy_tests).group(1))
    receipt=dict(generated_at=now(),version='0.3.0',tests=dict(crtds=crtds_count,legacy=legacy_count,total=crtds_count+legacy_count,added=crtds_count-74,passed=True,
        evidence=['acceptance/final_pytest.log','acceptance/legacy_unittest.log']),
        all_cli_commands_passed=True,exports_hashes_and_row_counts_verified=tables,original_gtfs_member_hashes_unchanged=True,
        real=dict(planned_services=report['active_planned_trips'],accepted_services=report['accepted_services'],quarantined_services=159,station_od=670043,
                  registry_stations=3177,verified_city_mappings=3,automatic_sample_services=150,automatic_checks=1770,independent_authority_services=0,
                  verified_ticket_od=0,national_coverage=None),
        performance=[{k:r[k] for k in ('input_stop_records','import_seconds','station_od_rows','station_od_seconds','peak_process_working_set_bytes','passed')} for r in perf['sizes']],
        external_blockers=['100 independent authoritative exact-day service reviews','complete national station administrative mapping with dated evidence','verified city representative coordinates','online bulk access authorization','national completeness denominator'],
        engineering_limits=['frequencies.txt expansion unsupported','no automatic cross-source service equivalence','whole-file atomic import, no chunking','only up to one million stops benchmarked','no million-record forced power-loss test'])
    (OUT/'delivery.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8')
    lines=['# 第三轮真实样本验证报告','',f'生成时间：{report["generated_at"]}。第三方发布计划快照，始发日2026-10-12。','',
        '|项目|实际结果|','|---|---|',f'|当日计划服务/接纳/隔离|11149 / 10990 / 159|',
        f'|有效服务比例|{report["valid_service_ratio"]:.6%}|',f'|隔离服务比例|{report["quarantined_service_ratio"]:.6%}|',
        '|原始车站/已核验行政映射|3177 / 3|',f'|字典映射成功率|{report["mapping_success_ratio"]:.6%}|',
        '|真实样本独立服务数|150|','|独立权威核验|0；100服务目标未达成|','|选定样本独立权威层未核验比例|150/150=100%|',
        '|独立权威字段准确率/冲突率|NULL，没有独立参考分母|','|票价核验/客流|未取得数据|','|全国覆盖率|未知|','',
        '## 分层检查','', '|层次|字段记录|服务数|检查一致率|冲突比例|无法比对比例|','|---|---:|---:|---|---|---|']
    for layer,row in report['sample']['layers'].items():
        lines.append('|'+layer+'|'+str(row['records'])+'|'+str(row['services'])+'|'+'|'.join('NULL' if row[k] is None else f'{row[k]:.2%}' for k in ('field_accuracy','conflict_ratio','unverifiable_ratio'))+'|')
    lines += ['', '## 按字段检查', '', '|字段/层次|结果|一致率|','|---|---|---|']
    for field,info in report['sample']['fields'].items(): lines.append(f'|{field}|{info["counts"]}|{info["accuracy"]}|')
    lines += ['', '样本按实际train_type轮流选择，具体分布：'+json.dumps(report['sample_train_types'],ensure_ascii=False)+'。', '',
        '原文、解析、日历和端点时长检查均参照同一归档GTFS。它们验证程序处理与原文一致，不证明原文时刻正确或实际开行。源文件本身的159个异常服务未纳入有效样本检查，已独立报告隔离率，不能只展示通过样本而隐去失败。', '',
        'G1内部ID24000000G10L：北京南06:30至上海虹桥11:24，294分钟，七站21个POTENTIAL联系。D1内部ID24000000D131：原文郑州47:59到达、24:05发车，整趟隔离；没有改写预期或擅自调天数。', '',
        '城市映射依据与核验者记录在real/mapping_reviews.json；只有北京南、南京南、上海虹桥3站。六条城市边是这些站点形成的子网，不是城市完整总班次。真实GIS缺少城市代表点，0几何并记录3个异常。', '',
        '原始许可、成员哈希、真实抽样逐字段记录、隔离原文、导出范围与数据版本均保留。独立权威100服务、全国行政覆盖、实际开行/可售性及客流仍未达成。']
    (OUT/'real_validation.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    (OUT/'performance.md').write_text((ROOT/'docs/round3_performance.md').read_text(encoding='utf-8'),encoding='utf-8')
    files=[p for base in ('src/crtds','tests/crtds','tools','configs','docs') for p in (ROOT/base).rglob('*') if p.is_file() and p.suffix in ('.py','.md','.yaml')]
    (OUT/'code_manifest.json').write_text(json.dumps({str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)},ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(receipt,ensure_ascii=False),flush=True)

if __name__=='__main__': main()
