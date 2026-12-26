# -*- coding: utf-8 -*-
"""Materialize audit statistics and research limitations from real held artifacts."""
import sys,json,csv,hashlib,sqlite3,zlib,shutil,re,html
from pathlib import Path
from collections import Counter,defaultdict
from datetime import datetime,timezone
import duckdb
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from railspider.provinces import CITY_PROVINCE
from crtds.exporters import write_table
O=ROOT/'reports/round7_prices'
def save(name,x):(O/name).write_text(json.dumps(x,ensure_ascii=False,indent=2,default=str),encoding='utf8')
def emit(name,rr):
    for f in ('csv','parquet'):write_table(O/(name+'.'+f),rr,list(rr[0]) if rr else ['id'])
def main():
    d=duckdb.connect();cur=d.execute('SELECT * FROM read_parquet(?)',[str(O/'price_audit.parquet')]);names=[r[0] for r in cur.description];rows=[dict(zip(names,r)) for r in cur.fetchall()]
    obs=[r for r in rows if r['source_verified'] and r['request_segment_verified'] and r['normalized_seat_name'] and not r['redundant_alias_row']]
    local=[r for r in obs if r['od_matched']]
    c=sqlite3.connect((O/'legacy_copy.sqlite').as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
    failures=[dict(r) for r in c.execute("SELECT * FROM price_tasks WHERE status!='done'")]
    emit('price_task_failures',failures)
    sm=[]
    for r in c.execute('SELECT * FROM station_maps'):
        v=dict(r);raw=zlib.decompress(v.pop('payload'));v['hash_ok']=hashlib.sha256(raw).hexdigest()==v['id'];v['stations']=json.loads(raw);sm.append(v)
    save('station_map_archive.json',sm);assert all(r['hash_ok'] for r in sm)
    archived={r['id']:r for r in [json.loads(x) for x in (O/'response_archive.jsonl').open(encoding='utf8')]}
    dategroups=Counter((r['date'],bool(r['source_verified'])) for r in rows)
    rg=Counter((CITY_PROVINCE.get(r['origin_service_city'],'UNKNOWN'),CITY_PROVINCE.get(r['destination_service_city'],'UNKNOWN')) for r in obs)
    emit('regional_coverage',[dict(origin_province_candidate=k[0],destination_province_candidate=k[1],observations=v,mapping_basis='LEGACY_SERVICE_CITY_PROVINCE_NOT_VERIFIED_ADMIN') for k,v in sorted(rg.items())])
    discounts=Counter();detailed=[]
    for r in c.execute('SELECT * FROM corridor_rows'):
        values=r['raw'].split('|');x=values[54] if len(values)>54 else None
        if r['snapshot_id']:
            discounts['archived_corridor_rows']+=1;discounts['nonempty_discount_field']+=bool(x)
        if x:detailed.append(dict(train_no=r['train_no'],date=r['date'],fs=r['fs'],ts=r['ts'],corridor_snapshot_id=r['snapshot_id'],raw_discount_field=x,execution_price_verified=False))
    emit('discount_context',detailed)
    exceptions=[dict(snapshot_id=k,params=v['params'],payload=v['payload']) for k,v in archived.items() if 'queryTicketPrice' in v['source'] and not v['payload'].get('data',{}).get('train_no')];save('empty_price_responses.json',exceptions)
    # Observations of the same business fare key across stored timestamps, not seat duplicates.
    repeat=defaultdict(list)
    for r in obs:repeat[(r['train_no'],r['date'],r['fs'],r['ts'],r['normalized_seat_code'])].append(r)
    repeats=[dict(key=list(k),times=sorted({r['snapshot_recorded_at'] for r in rr}),amounts=sorted({r['price'] for r in rr})) for k,rr in repeat.items() if len({r['snapshot_recorded_at'] for r in rr})>1];save('repeated_quote_times.json',repeats)
    stats=dict(dates=[dict(date=k[0],source_verified=k[1],rows=v) for k,v in sorted(dategroups.items())],type_counts=dict(Counter(r['train_type'] for r in obs)),cities=sorted({r['origin_service_city'] for r in obs}|{r['destination_service_city'] for r in obs}),
      unique_train_numbers=len({r['train_no'] for r in obs}),unique_train_date_entities=len({(r['train_no'],r['date']) for r in obs}),station_pairs=len({(r['fs'],r['ts']) for r in obs}),service_city_pairs=len({(r['origin_service_city'],r['destination_service_city']) for r in obs}),
      province_candidates=[dict(origin=k[0],destination=k[1],observations=v) for k,v in sorted(rg.items())],local_od_observations=len(local),local_od_services=len({(r['train_no'],r['date']) for r in local}),
      local_od_station_pairs=len({(r['fs'],r['ts']) for r in local}),amount_recompute_matches=sum(r['parsed_amount_consistent'] is True for r in rows),amount_recompute_mismatches=sum(r['parsed_amount_consistent'] is False for r in rows),discount_context=dict(discounts),repeated_quote_time_groups=len(repeats),price_task_status=dict(c.execute('SELECT status,count(*) FROM price_tasks GROUP BY status').fetchall()),price_min=min(r['price'] for r in obs),price_max=max(r['price'] for r in obs),authoritative_price_accuracy=None,national_coverage=None)
    stats['price_failure_reasons']=dict(Counter(r['last_error'] for r in failures))
    save('quality_detail.json',stats)
    samples=[]
    for wanted in ('D21','G1','G6113'):
        rr=[r for r in obs if r['train_display_code']==wanted]
        for r in rr[:4]:samples.append({k:r[k] for k in ('observation_id','train_no','train_display_code','date','fs','ts','normalized_seat_name','price','snapshot_id','response_sha256','snapshot_recorded_at','local_schedule_status','local_departure_clock','local_arrival_clock','corridor_duration','price_type','od_matched')})
    emit('reviewable_examples',samples)
    # Explicit field-level statuses; total business semantics remain unresolved.
    emit('evidence_states',[dict(observation_id=r['observation_id'],raw_seat_code=r['original_seat_code'],SOURCE_VERIFIED=r['source_verified'],SEAT_IDENTIFIED=r['normalized_seat_name'] is not None,UNIT_VERIFIED=r['unit_verified'],SEMANTIC_VERIFIED=r['semantic_verified'],OD_MATCHED=r['od_matched'],OD_MATCH_SCOPE=r['od_match_scope'],INDEPENDENTLY_VERIFIED=False,UNRESOLVED=True) for r in rows])
    schema=json.loads((O/'original_schema.json').read_text(encoding='utf8'))
    meaning={'train_no':'铁路内部服务标识；不等于展示车次，须结合日期和版本','date':'旧程序传入的查询乘车日期，缺原响应时仅为库字段','fs':'查询区段出发站电报码','ts':'查询区段到达站电报码','seat_code':'原响应键；存在I/AI及J/AJ别名，不等于唯一席别','seat_name':'旧程序映射名称；I/J等存在已证实错误，不作为权威字段','price':'旧解析器输出元值；¥去前缀，其余除10，业务价格类型未知','snapshot_id':'归档业务JSON外键；NULL表示未留存，不补造','source':'记录的请求接口地址，不是授权凭据','params':'保存的等价请求参数JSON，非网络请求原字节','fetched_at':'_snapshot写入前本地now_iso时间，不是已记录的请求/响应边界','parser_version':'当次归档声明的解析器版本','station_map_id':'站名代码字典归档哈希','sha256':'规范化业务JSON字节SHA256，不是原始HTTP报文字节哈希','payload':'zlib压缩的规范化业务JSON，UTF-8、sort_keys=True','origin_date':'走廊start_train_date派生的计划始发日','updated_at':'本地任务更新标记，不是精确事务提交时刻','fs_no':'车次内出发站序，保留前导零','ts_no':'车次内到达站序，保留前导零','start_train_date':'走廊声明的计划始发日，不是实绩','arrive_day_diff':'显式到达日期偏移，NULL不自动设0','depart_day_diff':'显式出发日期偏移，NULL不自动设0','raw':'原queryG业务记录字符串，可追溯至快照result','from_city':'旧官方字典服务城市分组，非已核验行政市','to_city':'旧官方字典服务城市分组，非已核验行政市'}
    emit('field_dictionary',[dict(table=t,field=r['name'],sqlite_type=r['type'],primary_key_position=r['pk'],nullable=not bool(r['notnull']),audit_definition=meaning.get(r['name'],'原表技术/时刻字段；参见original_schema.json和归档代码，非价格类型证据')) for t,rr in schema.items() for r in rr])
    codes=O/'code_evidence';codes.mkdir(exist_ok=True)
    for p in ('railspider/api.py','railspider/integrity.py','railspider/crawl.py','railspider/provinces.py','src/crtds/gtfs.py'):
        shutil.copyfile(ROOT/p,codes/Path(p).name)
    s=json.loads((O/'summary.json').read_text(encoding='utf8'));g=json.loads((O/'gtfs_diff/summary.json').read_text(encoding='utf8'))
    quality=f'''# 历史票价专项审计与科研可用性结论

审计日期：2026-10-24。CRTDS保持0.4.0。分析仅使用SQLite备份副本；原库与副本读取前后SHA256不变，见copy_receipt.json与acceptance.json。未调用12306业务查询，未购买或联系供应商。本次在线访问仅为公开说明页及官方静态前端。

## 八项验收结论

|问题|实际结论|
|---|---|
|23,023条是什么|旧prices表中的席别金额行，来自queryTicketPrice解析；不是订单、成交或实际开行记录。价格性质统一PRICE_TYPE_UNKNOWN。|
|完整响应证据多少|22,572行关联6,788份有内容的业务JSON快照；另451行缺快照。全部8,590份归档快照SHA256重算通过。归档是响应解析后规范化JSON，**不是原始HTTP字节、头部或服务端签名**。|
|价格类型可判定多少|公布价/执行价可靠判定0；独立权威验证0，准确率NULL。可以识别席别和金额单位，不能据此识别票价类型。|
|指定日期和OD可匹配多少|现有CRTDS的10月12日及10月24日已导入OD同日完整匹配0。旧库同批停站资料中，从始发站上车且日期/实体/站序核对成立的原行5,742，别名去重后**5,718**。这是旧库日期明确的计划区段连接，不是GTFS同期验证，也不是可售证明。|
|研究观测多少|22,538条唯一可追溯的查询报价观测；其中22,521原字段显式¥，另17条D字段由同响应OT明确元值佐证。34条I/J别名行另存不重复计数。|
|能否交付部分数据|可以。research_query_observations.csv/parquet为未知价格类型的查询报价；same_day_local_schedule_subset为5,718条较强日期/区段证据子集。每行包含来源、时间、哈希、证据状态和未知值。|
|全国城市票价矩阵缺什么|完整全国抽样框、同日同席别区段覆盖、明确价格类型/铺位/票种、动态查询时点、可靠行政映射、有效日历与可售证据。未采到不能填0。当前不能发布全国执行票价矩阵。|
|是否需要购买|当前不建议购买。用户已明确不采购；先利用本地档案、免费授权样本或学校已有许可。普通历史时刻表不能自动解决票价字段语义与动态执行价缺口。|

## 实际质量与覆盖

- 原始行数23,023；可追溯22,572（{22572/23023:.2%}）；缺证据451（均为2026-08-10库标签）。席别代码可解释22,979（{22979/23023:.2%}），其中无源记录仍只算代码识别，不算来源验证。
- 请求乘车日期可追溯22,572（{22572/23023:.2%}），具体为10月8日767行、10月21日21,805行。去重后分别747、21,791。不是10月7日乘车，也不是10月12日票价。
- 全部可追溯金额按旧解析器重算一致22,572，无负数/非有限值/零值。该一致性不叫权威准确率。
- 去重后G={stats['type_counts'].get('G',0)}、D={stats['type_counts'].get('D',0)}、C={stats['type_counts'].get('C',0)}；无Z/T/K等普速观测，不具代表性。
- 共{stats['unique_train_numbers']}个内部车次标识、{stats['unique_train_date_entities']}个内部车次×请求日期组合、{stats['station_pairs']}个有向站点对、{stats['service_city_pairs']}个旧服务城市对、{len(stats['cities'])}个服务城市。城市与省份仅用于描述采集偏向，非严格行政归属认证。
- 本地日期/区段子集覆盖{stats['local_od_services']}个车次×日期、{stats['local_od_station_pairs']}个站点对；不是全国代表样本。
- archived price responses共6,789份，1份data={{}}（snapshot_id=8543）未成为价格行。空响应不是0元、无票或无班次。
- 未发现相同请求参数的多份归档，也未发现同车次/乘车日/区间/席别多个查询时点的重复报价组。旧commit_prices会先删除该区间旧行再写新行，故当前表不能证明从未发生刷新，更不能据此研究动态调价。
- 已登记价格任务6,860个，done 6,788、review 72（{72/6860:.2%}）；失败/待复核明细见price_task_failures。该分母仅为本地已登记请求范围，不是全国应有价格数；缺报价、未知席别组合均不能填0。

区域明细见regional_coverage.csv；服务城市对见coverage_by_service_city.csv。高频观测集中广州—深圳及广东省内其他联系。全国完整覆盖率、地区准确率均NULL；样本内份额不能称全国覆盖率。

## 已证实的解析与语义问题

1. 旧SEAT_PRICE_NAMES把I/J标成硬卧/硬座。17份原响应同时含AI/I、AJ/J及OT明确的一等卧/二等卧标签，元值与裸数除10一致。因此有34条可证实冗余行；保留AI/AJ作为唯一观测。其他无响应的同类记录不擅自升级。
2. D字段17条裸数由同响应OT“优选一等座”及¥金额复核。例如snapshot3162：D=1650、OT对应165元；此处MIN=165元，却高于O=74.5元，因此旧注释“MIN=最低票价”**不能解释成所有席别最低价**。MIN/OT作为元数据保留，不作为独立席别价格。
3. 2026-10-24官方前端seatTypeCodeForName支持上述I/J席别解释；aV函数直接展示A9/M/O等报价。它未说明queryTicketPrice是公布价还是执行价，也未提供历史生效规则。官方一般购票说明的“购票时价格”不能直接套用到未成交接口响应。
4. queryG保留了折扣相关原字段，见discount_context.csv。它是另一个快照的上下文，不能由其非空就把本次queryTicketPrice全数改标执行价。特殊票种、铺位、公布价基准及折扣适用规则仍缺证据。

本轮仅修正审计派生表，原prices、既有核心解析器和CRTDS引擎均未改。以后若恢复旧采集，必须先处理已发现的别名/席别缺陷，不能把本报告当成旧采集器已修复。

## 日期与证据链

快照标记范围为**2026-10-07 21:16:48—22:53:10 +08:00**。年份和时区来自保存的完整ISO时间戳；integrity.now_iso明确使用UTC+8。fetched_at由_snapshot生成，故本报告改称snapshot_recorded_at，不能精确称请求发出或响应到达。机器时钟没有独立校准证据。

|时间|证据与处理|
|---|---|
|请求发送、响应获取|未单独保存，NULL|
|查询乘车日|params.train_date，可追溯行保留；未留快照时不把库date当原请求证据|
|计划始发日|queryG的start_train_date与price_tasks.origin_date核对，非实际运行|
|票价适用日|响应缺少独立明确说明，NULL；请求日期不自动等于正式适用范围|
|数据库写入|fetched_at和updated_at是本地写入过程标记，不是精确commit时间|

旧停站响应无显式start_day_diff/arrive_day_diff。只对站序01、出发站=始发站、内部train_no相同、归档停站请求depart_date=origin_date的记录采用始发日即上车日；其余不以“时钟没倒退”推断同日。原行中15,342条保留DEPARTURE_DAY_OFFSET_UNKNOWN，1,939条无同日停站实例。5,718个规范观测的OD_MATCHED仅表示**旧库日期计划区段匹配**，独立权威验证和价格类型仍未知。

与已有CRTDS OD匹配以内部train_no、日期、站码为基础，结果22,255原行为CROSS_DATE_REFERENCE、768为UNMATCHED，其中451缺来源。FULL_MATCH、MULTIPLE_CANDIDATES、INFORMATION_CONFLICT本次均0。没有以展示车次强连其他日期，没有将跨日参考当同期验证。

## 数据文件与使用边界

price_audit、date_audit、field_dictionary、evidence_states、research_query_observations、same_day_local_schedule_subset、unresolved_source_records、alias_duplicate_records、coverage_by_service_city、regional_coverage、reviewable_examples均提供CSV/Parquet。原业务JSON见response_archive.jsonl，索引snapshot_index.json；站名代码快照另存station_map_archive.json。SQLite备份完整保留原异常与任务状态。

SOURCE_VERIFIED仅指本地保存的来源及JSON可追溯，不是服务端签名认证；SEMANTIC_VERIFIED要求价格业务类型成立，本次全部false；OD_MATCHED单独限定上述旧库日期区段；INDEPENDENTLY_VERIFIED全部false；UNRESOLVED全部true。这些状态可以并存。

适合研究：这批已知请求区间的报价分布、席别差异和采集/解析偏差，且明确价格类型未知；对5,718子集可研究指定请求日计划区段的报价。不能研究全国平均执行票价、成交价、售票可达性、客流、实际开行或历史年度调价趋势。报价公开发表、再分发的权限仍须另行确认，持有本地文件不是开放再分发许可。

## 复现与审计通过范围

先运行tools/round7_inspect.py创建一次SQLite备份，再依次运行tools/audit_round7_prices.py、tools/compare_round7_gtfs.py、tools/report_round7_prices.py。不要为离线复现重新运行在线文档获取脚本。acceptance.json记录CSV/Parquet读回、行数守恒、金额与哈希核查；无新增模拟样本。文档原件与获取凭据在documents，代码依据副本在code_evidence。

本轮完成的是有限范围的真实档案审计，不是价格业务语义或全国票价数据验收。GTFS比较见GTFS版本差异报告.md；外部缺口和无采购路线见数据获取与授权验收.md。

既有离线回归已运行：CRTDS 154项通过、旧程序32项通过，新增测试0；运行记录见regression.json。软件测试未覆盖并证明本轮发现的旧席别业务缺陷，也不作为价格准确率。
'''
    (O/'专项审计报告.md').write_text(quality,encoding='utf8')
    gtfs=f'''# GTFS新旧发布包差异

旧包：gtfs-20261012-065400（本地gtfs_data.zip）；新包：gtfs-20261024-052143。完整路径及SHA256见gtfs_diff/summary.json。均为同一发布项目/共同上游，互相比对不构成独立权威核验。

|量|旧包|新包|
|---|---:|---:|
|trip|11,740|11,981|
|停站行|109,580|110,679|
|站码条目|3,177|3,165|
|全包原始时间倒序服务|167|202|
|日历组—日期行|23,781|25,930|

11,408个内部trip_id相同，新包新增573、旧包未再出现332。名称相同但内部ID变化不自动合并，也不把新增/消失判为新开/停运。

共同ID中始终站改变8、停站序列改变114、站点/时刻组合改变229，其中站序完全相同而时刻不同115。展示车次改变0。全部计数可由shared_trip_changes复核。站码集合减少12，无新增；另外9个相同站码属性改变。没有权威站码更名对照，不能把集合变化直接解释成真实车站撤销。

日历范围从2026-09-27—12-31移为2026-10-09—2027-01-12。共同服务中11,349个日期集合不同；限制到共同范围10月9日—12月31日仍有{g['calendar_changes_within_common_window']}个不同。calendar_dates仅type=1，不含明确type=2记录；不代表没有取消。比较实际日期集合，不比较不稳定的S1/S2服务组编号。

|相同计划日期|旧包列入|新包列入|共同|仅旧|仅新|
|---|---:|---:|---:|---:|---:|
'''+''.join(f"|{r['day']}|{r['old']}|{r['new']}|{r['shared']}|{r['only_old']}|{r['only_new']}|\n" for r in g['same_day_calendar'])+'''
10月12日的旧包11,149与新包10月24日11,415不直接当作同口径增量。上述同日比较也只证明各版日历声明有差异，不证明哪个版本符合实际开行。

两包时间字段空字符串均0；timepoint字段均缺失，不能据此排除估计值。已归档旧生成器对不能解析的时分默认0，并把同一day加到到达/出发小时；未取得两版完整上游原始railgo.sqlite，因此不能统计所有默认补零或区分上游修订原因。旧代码的插值是坐标插值，不能据此声称全部中途时刻都被插值。新旧包均按同一本地算法保留>24小时，不把所有停站当同日，也不自动修复时间倒序。

全包异常共同156个，旧包另11个、新包另46个；这是集合差异，包含ID及覆盖变化，不能说46条全部新产生、11条全部已修复。167/202是全包统计，不与旧10月12日目标日隔离159直接混用。明细old_anomalies/new_anomalies保留原trip ID。

归因：已证实的是发布内容变化；本地比较器相同，故不是本次换解析代码造成的差异。真实调图、日期运行差异、上游覆盖及上游解析修订仍需要逐条外部证据。所有business_change_verified=false。不由两包一致性推导价格准确或售票有效。

来源与许可：wensimehrp及贡献者，Chinese Railway GTFS，CC BY 4.0；本轮对已持有文件做统计与差异处理，非官方背书。发布项目：https://github.com/wensimehrp/chinese-railway-gtfs 。不因此取得12306批量访问许可。
'''
    (O/'GTFS版本差异报告.md').write_text(gtfs,encoding='utf8')
    # Independent persisted-format acceptance, not only successful script execution.
    checks=[]
    for file in O.rglob('*.parquet'):
        csvfile=file.with_suffix('.csv');pq=d.execute('SELECT count(*) FROM read_parquet(?)',[str(file)]).fetchone()[0]
        with csvfile.open(encoding='utf-8-sig',newline='') as f:cc=sum(1 for _ in csv.DictReader(f))
        assert pq==cc;checks.append(dict(file=str(file.relative_to(O)),rows=pq,csv_rows=cc))
    assert len(rows)==23023 and len(obs)==22538 and len(local)==5718
    assert sum(r['source_verified'] for r in rows)+sum(not r['source_verified'] for r in rows)==len(rows)
    assert len(obs)+sum(r['redundant_alias_row'] for r in rows)==sum(r['source_verified'] for r in rows)
    assert all(r['unit_verified'] and r['corridor_source_verified'] and r['parsed_amount_consistent'] for r in obs)
    assert len({r['observation_id'] for r in obs})==len(obs)
    receipt=json.loads((O/'copy_receipt.json').read_text(encoding='utf8'))
    original_ok=hashlib.sha256(Path(receipt['original']).read_bytes()).hexdigest()==receipt['sha256'];copy_ok=hashlib.sha256(Path(receipt['copy']).read_bytes()).hexdigest()==receipt['copy_sha256'];assert original_ok and copy_ok
    save('acceptance.json',dict(audited_at=datetime.now(timezone.utc).isoformat(),original_unchanged=original_ok,copy_unchanged=copy_ok,formats=checks,raw_row_conservation=True,alias_row_conservation=True,canonical_unique=True,unit_and_corridor_evidence_all_canonical=True,independent_accuracy=None,formal_version_upgraded=False))
    save('manifest.json',[dict(path=str(p.relative_to(O)),bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in sorted(O.rglob('*')) if p.is_file() and p.name!='manifest.json'])
    print(json.dumps(stats,ensure_ascii=False,indent=2));print('Artifact acceptance passed:',len(checks),'CSV/Parquet pairs')
if __name__=='__main__':main()
