# -*- coding: utf-8 -*-
"""Release documentation, field lineage, semantic dictionary and audit manifest."""
import sys,json,hashlib,shutil
from pathlib import Path
from datetime import datetime,timezone
from collections import Counter
import duckdb
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from crtds.exporters import write_table
O=ROOT/'reports/round8_quotes';P=ROOT/'reports/round7_prices';V='historical-quotes-r8-20261029-v1';NOW=datetime.now(timezone.utc).isoformat()
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def emit(name,rows):
    rows=[dict(r,data_version=V,generated_at=NOW,source='legacy SQLite and saved official documentation; see input_manifest.json') for r in rows]
    for f in ('csv','parquet'):write_table(O/(name+'.'+f),rows,list(rows[0]))
def md(name,text):
    (O/name).write_text(f'<!-- dataset={V}; audit_date=2026-10-29; generated_at={NOW}; provenance=input_manifest.json,sources/receipts.json; hashes=manifest.json -->\n\n'+text,encoding='utf8')
def main():
    s=json.loads((O/'summary.json').read_text(encoding='utf8'));cover=json.loads((O/'coverage.json').read_text(encoding='utf8'))
    code=O/'code_evidence';code.mkdir(exist_ok=True)
    for name in ('api','integrity','crawl','pipeline','cli','gui','matrix','db','stations'):
        shutil.copyfile(ROOT/f'railspider/{name}.py',code/f'{name}.py')
    for name in ('round8_quotes','round8_sources','report_round8_quotes','verify_round8_quotes'):
        shutil.copyfile(ROOT/f'tools/{name}.py',code/f'{name}.py')
    inputs=json.loads((O/'input_manifest.json').read_text(encoding='utf8'))
    for p in (P/'response_archive.jsonl',P/'snapshot_index.json',P/'documents/receipts.json'):
        if str(p) not in {r['path'] for r in inputs}:inputs.append(dict(path=str(p),sha256=sha(p),bytes=p.stat().st_size))
    (O/'input_manifest.json').write_text(json.dumps(inputs,ensure_ascii=False,indent=2),encoding='utf8')
    shutil.copyfile(P/'documents/queryLeftTicket_end_js.js',O/'sources/official_frontend_20261024.js')
    fields=[
      ('查询入口','CLI/GUI date、want_prices','cli.py:191; gui.py:396; pipeline.collect','用户选择日期及范围进入共同流水线','price_tasks.date','程序叫票价不证明执行价；仅G/D/C非全国抽样'),
      ('train_no','走廊train_no → params.train_no → data.train_no','crawl_prices; parse_prices; commit_prices','内部标识保持字符串','prices.train_no','单独使用不能跨日期/版本合并；展示车次另存'),
      ('区段','fs/ts、fs_no/ts_no','price_jobs; crawl_prices','请求使用车次内站序，站码来自归档走廊与字典','prices.fs/ts','响应未直接给出区段站码；需参数→走廊→停站证据链'),
      ('乘车日','date → params.train_date','crawl_prices','原样传递','prices.date','请求日期，不自动证明适用日或实际开行'),
      ('始发日','queryG.start_train_date','parse_corridor; price_jobs','YYYYMMDD规范化','price_tasks.origin_date','与乘车日分别保留，跨日不可随意合并'),
      ('席别','data.O/M/A9/AI/AJ/I/J等键','parse_prices; SEAT_PRICE_NAMES','旧字典或原键回退','prices.seat_code/seat_name','I/J旧名称错误；34别名由同响应OT及对应字段证明'),
      ('金额','data各席别值','parse_prices; _to_price','¥前缀去除；裸数除10','prices.price','单位规则不证明公布价或执行价；D由OT明确金额佐证'),
      ('元数据','data.OT/MIN/数字键','parse_prices','跳过独立价格入库，保留在JSON','response_snapshots.payload','MIN不能直接解释成全席别最低价；数字9与A9不重复算'),
      ('快照时间','now_iso()','IntegrityMixin._snapshot','本地UTC+8，秒精度','response_snapshots.fetched_at','不是精确请求/响应时间；数据库commit时刻未保存'),
      ('业务JSON','网络响应解析对象','session.get_json → _snapshot','sort_keys=True JSON UTF8后zlib压缩、SHA256','response_snapshots.payload/sha256','原始HTTP字节、头部、Cookie、服务端签名均未恢复'),
      ('写入更新','commit_prices','DELETE区间旧行→INSERT→任务完成，事务提交','保存snapshot_id，任务updated_at另记','prices; price_tasks.updated_at','覆盖式价格表不能直接作动态报价面板，历史需看快照'),
      ('展示导出','research_data → export_city_excel','integrity.py; matrix.py','加入城市、站名、来源列','旧Excel票价表','列名票价或元不构成官方价格类型证明')]
    emit('field_lineage',[dict(field=x[0],raw_source=x[1],code_path=x[2],transformation=x[3],stored_field=x[4],loss_or_limit=x[5]) for x in fields])
    seat_defs=[('AI','AI','一等卧','SAME_RESPONSE_OT_AND_AI_I_PAIR'),('I','硬卧','一等卧','ALIAS_OF_AI_ONLY_WITH_SAME_RESPONSE_OT'),('AJ','AJ','二等卧','SAME_RESPONSE_OT_AND_AJ_J_PAIR'),('J','硬座','二等卧','ALIAS_OF_AJ_ONLY_WITH_SAME_RESPONSE_OT'),('A3','A3','硬卧','OFFICIAL_FRONTEND_CODE_ONLY_NO_OBSERVATION'),('A1','A1','硬座','OFFICIAL_FRONTEND_CODE_ONLY_NO_OBSERVATION'),('A4','软卧','软卧','OFFICIAL_FRONTEND_CODE_ONLY_NO_OBSERVATION'),('M','一等座','一等座','LEGACY_CODE_AND_OFFICIAL_FRONTEND'),('O','二等座','二等座','LEGACY_CODE_AND_OFFICIAL_FRONTEND'),('A9','商务座','商务座','LEGACY_CODE_AND_OFFICIAL_FRONTEND'),('A6','高级软卧','高级软卧','LEGACY_CODE_AND_OFFICIAL_FRONTEND'),('F','动卧','动卧','LEGACY_CODE_AND_OFFICIAL_FRONTEND'),('P','特等座','特等座','LEGACY_CODE_AND_OFFICIAL_FRONTEND'),('D','优选一等座','优选一等座','SAME_RESPONSE_OT_YUAN_AND_OFFICIAL_FRONTEND'),('WZ','无座','无座','LEGACY_CODE_AND_OFFICIAL_FRONTEND')]
    d=duckdb.connect();n=dict(d.execute('SELECT original_seat_code,count(*) FROM read_parquet(?) WHERE source_verified GROUP BY 1',[str(P/'price_audit.parquet')]).fetchall())
    emit('seat_mapping',[dict(raw_field=k,raw_seat_code=k,old_parser_name=old,standard_seat=standard,evidence_basis=basis,traced_raw_rows=n.get(k,0),status='FIELD_LEVEL_SUPPORTED' if n.get(k,0) else 'DOCUMENTED_CODE_NO_OBSERVED_ROW',evidence='sources/official_frontend_20261024.js; round7_prices/response_archive.jsonl OT; sources/official_rules_static.html',scope='No published/execution fare validation; absent codes are not invented observations') for k,old,standard,basis in seat_defs])
    # Immutable evidence indices resolve original snapshot IDs without duplicating archives.
    idx=json.loads((P/'snapshot_index.json').read_text(encoding='utf8'));emit('evidence_index',[dict(snapshot_id=r['id'],source_url=r['source'],params=json.dumps(r['params'],ensure_ascii=False),sha256=r['sha256'],recorded_at=r['fetched_at'],archive_path=str(P/'response_archive.jsonl'),archive_format='NORMALIZED_BUSINESS_JSON_NOT_RAW_HTTP') for r in idx])
    sem=[dict(price_type=k,rule=rule,observed_rows=count) for k,rule,count in [
        ('PUBLISHED_FARE','Source explicitly identifies published fare with applicable date/section/seat; not inferred from maximum',0),
        ('EXECUTION_FARE','Source explicitly identifies execution fare with applicable conditions/time or comparable transaction; query amount alone insufficient',0),
        ('QUOTED_FARE_UNKNOWN_TYPE','Traceable price-query amount and seat; published/execution distinction unresolved',22538),
        ('UNRESOLVED','Missing response or essential provenance/meaning; not admitted as traced quote',451)]]
    emit('price_semantic_rules',sem)
    comp=d.execute('SELECT seat_a,seat_b,count(*),sum(CASE WHEN difference=0 THEN 1 ELSE 0 END),avg(difference),median(ratio) FROM read_parquet(?) GROUP BY ALL ORDER BY 1,2',[str(O/'within_response_seat_comparisons.parquet')]).fetchall()
    emit('paired_seat_summary',[dict(seat_a=r[0],seat_b=r[1],pairs=r[2],equal_amount_pairs=r[3],mean_difference=r[4],median_ratio=r[5],basis='Same archived response; no causal or national interpretation') for r in comp])
    md('字段血缘与价格语义.md','''# 字段血缘与价格语义审查

统计单位为“来源快照 × 内部列车标识 × 请求乘车日 × 精确站点区间 × 标准席别”的一次报价观测。来源快照/保存时点不同必须保留，不按同车次同金额合并；同一快照内只合并证据成立的字段别名。observation_id沿用第七轮，数据版本独立设为historical-quotes-r8-20261029-v1；币种CNY来自境内铁路元值上下文，原响应没有ISO币种字段。

## 完整生成链

CLI/GUI选择日期与价格阶段 → pipeline.collect → price_jobs限定已采走廊 → crawl_prices构造内部train_no、from_station_no、to_station_no、seat_types、train_date → get_json业务JSON → parse_prices/SEAT_PRICE_NAMES/_to_price → commit_prices事务 → prices、response_snapshots、price_tasks → 本轮规范报价及逐原行追溯表。

field_lineage.csv/parquet列出各字段的函数、变换、存储和信息损失。code_evidence保留本轮实际审查代码，文件哈希收入manifest；不能因当前代码版本号相同就证明过去程序的每个字节未变。核心程序没有修改。

原始业务JSON被重新排序序列化、压缩和哈希；参数与本地时间另列保存。没有原始HTTP字节及头部，不能说已恢复原始网络响应。fetched_at是在快照写入过程中产生的本地UTC+8时间，未保存请求发送/响应到达的边界。更新会替换prices中区间旧值，本次未发现多时点重复组，不等于证明历史从未刷新。

## 席别及别名

seat_mapping列出一等卧、二等卧、硬卧、硬座、软卧、一等座、二等座等字段。有效观测中没有A3硬卧、A1硬座、A4软卧；旧I/J错误标签不能填补这些席别的覆盖。AI/I与AJ/J同响应、同明确OT标签且金额单位对应的34条冗余已全部重新核对，见alias_revalidation_34；未以相同金额去重。

反例：6,786份响应中二等座与无座金额相同，仍是两种席别观测，全部保留。22,572可追溯原行→22,538唯一观测的链接见raw_to_quote_lineage；另451行无响应不进入规范报价。原表23,023行全部有原行ID，别名一对多关系不丢失。

## 官方依据与适用边界

[12306国铁客规](https://kyfw.12306.cn/otn/gonggao/saleTicketMeans.html)第二条分别列举硬卧、软卧、一等卧、二等卧等席别，第八条针对已购车票规定价格性质。该规则证明车票概念，不直接证明queryTicketPrice某历史响应的业务类型。2026-10-29取得的页面附2026年6月1日实施信息，保存原文及哈希。

[国家发改委2016年普通列车软座软卧定价文件](https://zfxxgk.ndrc.gov.cn/web/iteminfo.jsp?id=20008)区分公布与折扣后的执行票价，但适用范围是该文件所列普速席别；不能无条件扩展成所有G/D/C接口字段定义。当前公开前端仅支持代码/展示关系，不能证明10月7日实际服务端价型。

因此四种价型保持独立：PUBLISHED_FARE=0、EXECUTION_FARE=0、QUOTED_FARE_UNKNOWN_TYPE=22,538；缺响应451为UNRESOLVED。22,538有席别/金额字段级依据，不等于22,538有执行价语义。金额单位复算与席别解释成立，也不等于独立数值准确率。
''')
    a,b=cover['ALL_QUOTES'],cover['PRIOR_MATCHED_5718']
    md('匹配核查与科研可用性.md',f'''# 匹配核查与科研可用性

本轮在未修改原库及第七轮副本的条件下完成22,538条规范报价与5,718条子集复核，稳定版本仍0.4.0。

## 5,718条匹配的实际验收

**{s['match_status'].get('EXACT_MATCH',0):,}条通过全部本地证据链检查，未发现多候选或字段冲突。** EXACT_MATCH限定为同一采集档案内的计划区段连接，绝不表示售票、执行价或独立权威验证通过。

逐条检查：价格与停站请求内部train_no；响应train_no；乘车日=始发站上车日=停站请求depart_date=走廊始发日；上下车站序唯一且有向；当时字典中停站名称只对应一个所需站码；查询起站为始发站且站序01；原走廊字符串存在于哈希通过的业务JSON；到发钟点与停站响应相同；正区间历时与到达钟点的模24小时关系一致；原席别和金额一致。

到达日期仅按“始发日+出发钟点+源区间历时”推导，输出derived_arrival_local及推导依据，不冒充停站响应显式日偏移。中途全程停站的所有日期不在此证明范围。价格与时刻快照保存间隔最大4,064秒，不能叫同时采集或同一精确查询时点。

match_details_5718保留每条检查布尔值、参数、三个快照ID/哈希、字典ID、站名候选代码、原时刻、历时和日期推导依据；matching_conflicts为空。其他16,820条规范报价仍保留原来的候选/缺少日期依据状态，不因本次子集通过而升级。没有强连到10月12日或24日GTFS。

## 空间、日期和席别覆盖

|指标|全体报价|匹配子集|
|---|---:|---:|
|观测数|22,538|5,718|
|服务城市|{a['city_count']}|{b['city_count']}|
|有向站点对|{a['station_pairs']}|{b['station_pairs']}|
|有向服务城市对|{a['city_pairs']}|{b['city_pairs']}|
|10月8日|747|308|
|10月21日|21,791|5,410|
|广东省内联系占观测|{21791/22538:.2%}|{5410/5718:.2%}|
|上海—广东联系占观测|{747/22538:.2%}|{308/5718:.2%}|

两个日期与两类区域范围完全重合：10月8日为上海—广东，10月21日为广东省内。不能用日期间均值差异证明调价。样本只含G/D/C、10种有观测席别；无普速硬座硬卧，不能估全国平均价格。省市描述沿用旧服务城市分组，非严格行政核验结果。18城市之外没有规范报价，不表示没有铁路或票价。

quote_distribution分日期/席别给出样本量、最小、均值、中位数和最大；city_quote_edges和city_matrix按日期/席别分层，未观测城市对保留NULL，包括对角线。每条报价等权只是样本描述，不按旅客量加权；同车次多区间、多席别会影响总体分布。

同一响应内可比的一等座/二等座共5,877对，报价差均值58.44元、比值中位数约1.587；一等卧/二等卧17对，比值中位数约1.355。它们是这批区段的配对描述，不是全国统一加价率。二等座/无座6,786对金额相同，不合并席别。

## A—F研究用途判断

|用途|判断|必要条件与限制|
|---|---|---|
|A 特定日区间历史报价描述|有条件可用于正式研究的资料描述|命名为档案中指定请求乘车日的报价；说明本地时间、未知价型、采集范围和同源性质。5,718子集区段日期证据更强；不称当日实际成交价。公开原始数据权限仍须确认。|
|B 席别结构|可作样本内配对描述|优先同响应、同车次、区间、日期；不同席别不因同价合并。铺位及票种不足，不能推全国规律。|
|C 城市联系差异|探索性可用|按日期、席别、车型、站点/车次构成分层；服务城市不是严格行政边界；区间长度和采集选择性影响均值。|
|D 报价与计划历时|探索性可用|限本地精确匹配子集，采用源历时；按车次/区间聚类或分层，避免把多席别当独立服务样本；不能作因果或全国定价估计。|
|E 铁路出行机会|不足以正式衡量|无完整可售区间、余票状态与实际开行；只能描述报价档案中观察到的区间。|
|F 全国执行价或真实成本|不可用|执行价定义、全国代表性、实际交易、票种铺位和时间条件不足。|

## 八项最终回答与停止条件

1. 能恢复请求参数→字段→单位→席别→保存与追溯关系；不能恢复原始HTTP报文、精确请求时点和服务端价型。
2. 22,538条均有可追溯金额/席别解释；公布/执行价语义证据0，独立数值核验0。
3. 5,718条在明确的本地计划区段连接规则下没有歧义；这不扩张到真实开行和价格准确率。
4. 可以形成正式论文中范围明确的历史查询报价档案描述子集；若结论要求权威执行价、真实成本或全国代表性，则尚未达到准入标准。
5. 可以比较同响应席别及分层区间报价，不能忽视非随机样本构成或把跨期区域差异当调价。
6. 广东省内约占96.69%，上海—广东占其余，两个日期空间范围不同；不能全国外推。
7. 需来源对queryTicketPrice价型和适用条件的明确说明，或同日同区间同服务同席别/票种的独立交易/执行价证据；当前查询页或同源转存不够。
8. 暂停无新增证据的功能开发和采购。下一步只投入字段定义、少量同期独立凭据、免费或学校已有授权资料；没有这些就保持本次受限数据集，不重复扩表或搜索凑核验数。

证据试验见独立证据试验与下一步条件.md。数据来源、版本、生成时间与SHA256见manifest.json；每个数据表亦包含版本和生成时间。
''')
    md('独立证据试验与下一步条件.md',f'''# 独立证据试验与下一步条件

选取{s['pilot_count']}个实际报价观测，覆盖G/D/C、两请求日期及有观测席别。逐条见independent_pilot：其中G6245、C7077、D21进行定向公开参考页查验，其余只检查现有档案与一般规则，明确标注search_scope，不伪称全部完成外部检索。

本轮搜索了官方客规、公布/执行价规则及目标日期参考页。搜索索引曾出现10月21日摘要；实际获取G6245与C7077的date=2026-10-21、D21的date=2026-10-08页面，正文却显示2026-10-30及相应日期范围。故三个页面均为跨期参考，URL不能覆盖正文日期，不能作为历史同期核验。页面声明基于铁路资料，来源独立性也未确认。

实际URL、文件SHA256和获取时间见sources/receipts.json；参考价不填入已核验金额，numeric_agreement=NULL。14项全部UNVERIFIED；未使用当前12306报价倒证历史，也没有登录或业务API采集。

官方移动客规入口只返回脚本容器，未当作已取得全文；随后通过公开静态客规页取得正文。官方客规和发改委文件用于说明术语与适用范围，属于价格语义背景证据，不是某车次的同期独立数值依据。其具体内容边界见字段血缘与价格语义.md。

## 解除阻塞需要的最小材料

|缺口|合格材料|不接受的替代|
|---|---|---|
|queryTicketPrice业务类型|来源提供的可引用字段说明及历史适用版本；说明公布/执行价、折扣、票种、铺位、train_date含义|程序字段名、金额高低、当前页面可访问|
|同期独立数值|经许可且去除个人信息的同期车票/订单或明确同日适用的权威价表，服务、站码、席别、票种、金额均可匹配|不同日期动态页、共同上游镜像、只给全程价或最低价|
|非始发上车日期|同期来源明确的站点日期偏移或完整日期时刻|以时钟未倒退就填同日|
|全国与多期研究|相同空间抽样框、日期、席别、票种和来源版本，完整缺失记录及用途许可|18城市非随机样本、年份标签、未观测填零|

遵守不付费采购。不代发询问，不购买，不开发额外采集模块。可以在资料持有人许可范围内使用已有脱敏凭据或学校现有授权资料；没有明确新增证据时停止重复调查。数据本地可用不意味着可以公开再分发所有原始响应，论文公开范围仍需相应许可。
''')
    # A compact source-safe release card is the entry point.
    md('README.md','''# 历史铁路查询报价研究数据集

入口：[科研可用性与最终回答](匹配核查与科研可用性.md)、[血缘及语义](字段血缘与价格语义.md)、[独立证据试验](独立证据试验与下一步条件.md)。

- historical_quotes_22538：规范报价；matched_subset_5718：上轮子集；exact_matching_subset：本轮复核通过集合。三者不是独立样本，应按observation_id使用。
- match_details_5718：每条本地计划区段匹配依据；不能解释为独立权威核验。
- raw_to_quote_lineage与alias_revalidation_34：23,023原行、22,538规范观测和34别名追溯；451缺响应单列。
- field_lineage、seat_mapping、price_semantic_rules、evidence_index：字段定义和证据索引。
- quote_distribution、city_quote_edges、city_matrix_*、within_response_seat_comparisons：按日期/席别分层描述。空值均是未观察，不是零价或无服务。
- independent_pilot：14个代表观测的独立验证状态，全部未通过同期独立验证。

所有数据表均提供CSV和Parquet；JSON/列表字段按导出器保存，raw_primary_key为JSON字符串。每表含data_version、generated_at和provenance/source，文件哈希在manifest.json；原库和第七轮副本哈希在input_manifest与acceptance中核查。正式CRTDS版本不升级。

复现：在项目根目录运行`.venv-crtds/Scripts/python -X utf8 tools/round8_quotes.py`，然后运行`tools/report_round8_quotes.py`。离线复现不需要再次执行round8_sources.py。脚本只读已有SQLite副本及归档；输出独立在reports/round8_quotes，不改第七轮档案。

price_semantic_status为QUOTED_FARE_UNKNOWN_TYPE，不得改称EXECUTION_FARE；币种CNY是境内元值语境解释，不是原响应ISO字段。request_sent_at/response_received_at、执行/公布价格和可售状态等没有证据的字段保留NULL。
''')
    manifest=[]
    for p in sorted(O.rglob('*')):
        if p.is_file() and p.name not in ('manifest.json','manifest.sha256'):
            manifest.append(dict(path=str(p.relative_to(O)),bytes=p.stat().st_size,sha256=sha(p),data_version=V,generated_at=NOW,source='See input_manifest.json, evidence_index and sources/receipts.json'))
    (O/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf8');(O/'manifest.sha256').write_text(sha(O/'manifest.json')+'  manifest.json\n',encoding='ascii')
    print('Release documentation and manifest:',len(manifest),'files')
if __name__=='__main__':main()
