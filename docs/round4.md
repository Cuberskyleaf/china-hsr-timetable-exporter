# CRTDS 0.4 第四轮：当前快照范围的分层研究数据库

本轮核心成果是可复核的车站候选归属、可信等级隔离、真实异常分类和独立核验工作流。**尚未形成完整、已权威核验的全国铁路城市网络。** 严格层仍只有3个已核验站；自动匹配没有提升VERIFIED数量。

## 现状检查与实施取舍

开始前复跑CRTDS111项和旧程序32项，共143项，全部通过。读取0.3规划、交付、模型、迁移与真实库。增量备份位于backups/pre_round4；第三轮真实库和原始资料不覆盖。第四轮复制到crtds_workspace/round4，再事务迁移schema3→4；原表行数和整行哈希聚合保持一致。新表station_candidates、independent_reviews、snapshot_versions均为追加版本/不可变记录。

实施次序：编码精确匹配→显式行政层级对照→审查过的别名回退→有来源坐标的空间候选→人工复核队列。未以站名包含城市字符串判定归属。数据库代码在src/crtds/research.py；CLI在cli_round4.py；实际数据复现脚本tools/build_round4.py。

## 数据与许可

|来源|本轮使用|许可/版本限制|
|---|---|---|
|[pomerun/china-railway-station](https://github.com/pomerun/china-railway-station)|从公开发布文件按稳定电报码精确关联车站名与铁路城市分组|BSD-3-Clause，保留许可；当前发布状态不等于2026-10-12历史状态；铁路城市编码不是行政代码|
|[modood行政层级数据](https://github.com/modood/Administrative-divisions-of-China)|明确铁路城市分组名称与行政名称精确对照，县级标签上溯所属地级单位|仓库WTFPL；数据截止2023-06-30，已停止更新；不宣称2026边界已经验证。直辖市统一使用110000/120000/310000/500000，省直辖县级集合不冒充地级市|
|[geoBoundaries CHN ADM2元数据](https://www.geoboundaries.org/api/current/gbOpen/CHN/ADM2/)|保留有来源坐标的县界空间候选和边界邻近标记|元数据标PDDL，代表2017年；2391个面，shapeID/拼音名称没有行政代码。**没有猜测拼音对应关系，也没有用于本轮城市归属晋级**|
|第三轮GTFS及原坐标清单|固定始发日、原代码/名称/坐标；排除原审计标记为缺坐标来源的22站及坐标不一致项|CC BY 4.0第三方计划快照；原文件hash不改变；部分坐标未获独立验证|
|第三轮政府位置资料审核|保留北京南、南京南、上海虹桥3站独立文档证据|每条已有mapping_source保留。没有把其他自动候选伪装为独立审核|

上述公开仓库文件可在本地处理，不代表获得了向12306在线批量请求的许可。本轮没有调用铁路在线接口。文件哈希、源码提交信息、许可副本和地址见reports/round4/source_manifest.json及sources/；网络文件位于.research/round4。几何坐标按数据声明WGS84；2017空间候选仅供复核。

## 字典和覆盖率定义

字典总计3177站：VERIFIED=3、PROVISIONAL=2793、UNMATCHED=381、CONFLICT=0。成功获得候选城市的2796站占88.0076%；已核验仅3/3177=0.09443%，其余3174均未达到核验门槛。零冲突只表示已实施规则未发现，不等于不存在错误。编码精确匹配统计中method=EXACT_CODE为2892条，其中包括不能解析行政城市的记录；另3条已核验记录使用独立文档方法，不能把2892等同成功城市映射数。

county_name/county_adcode仅在铁路分组明确到县级且行政层级可唯一回溯时填写。spatial_county_id/label是另一来源的2017县界候选，绝不冒充县级行政代码。history/alias字段保留；没有独立别名资料时history为空。编码一致而名称变化会进入CONFLICT，不自动把当前名当作已验证历史别名。

空间候选3134站，103站落在0.005度边界邻近警戒范围；该阈值是角度警戒，不是固定米数。边界多重命中进入冲突。所有这些空间结果仍非独立核验。本轮未自动使用空间点生成城市归属，避免把过时边界与无代码属性强接到2023行政版本。

省份统计分母是“当前样本中已能归到该省的站”，UNMATCHED省份放UNKNOWN；全国每省真实车站总数未知。列车类别覆盖分母为该类别在本快照中的唯一停靠站，不能相加（车站可属于多个类别）。不同省份与车类完整列表见province_coverage.csv及train_type_coverage.csv。

复核优先级=停靠唯一服务数×可直连唯一站点数，仅为网络影响代理值，不冒充介数中心性或关键性证明。郑州东、成都东、广州南、石家庄、深圳北排在前列；完整队列附服务数、连接站数、状态、来源。未映射/冲突不会为提高覆盖率自动接纳。

## 城市OD可信等级和实证结果

版本round4-candidates-2023-hierarchy-v1是**固定候选规则与来源组合版本**，不声称是全国统一权威2026边界。候选投影到2023层级，3个已有核验城市代码与该层级兼容；全国历史边界一致性仍需后续权威对照。每条候选明确service_date=2026-10-12，valid_from/to未知保持NULL；不能用于另一个运行日。类型、来源、证据分别保存。

|指标|VERIFIED严格层|EXPLORATORY探索层|
|---|---:|---:|
|全部原站点OD|670043|670043|
|两端均可映射站点OD|548|630197|
|其中同城站点OD|0|74382|
|因缺映射遗漏站点OD|669495|39846|
|站点记录覆盖率|0.081786%|94.053217%|
|所有站点对均不能映射的服务|10594|128|
|上述服务占10990趟比例|96.3967%|1.1647%|
|没有可输出跨城市OD的服务|10594|927|
|存在至少一个遗漏区间的服务|10989|1851|

“无跨城市输出”包括已映射但仅同城的服务，不能全部归因缺映射；因此额外提供所有区间均无法映射与部分缺失计数。遗漏明细独立Parquet输出。默认排除同城，未观测城市对在矩阵中为空，不补0。

每层均先按始发日、来源/版本、证据状态、城市对、service_id去重，再计班次。同一服务经过同城多个站只计一次；展示车次不能当唯一实体。时长先取每服务该城市对最短已知区间，再算跨服务最短/均值；duration_service_count提供已知分母。G/D/C及其余类型分别计数。不同证据层不相加；VERIFIED售票证据不存在时verified_saleable_frequency为NULL，不能填0或将POTENTIAL改成实际可售。

scope_record_coverage是整个筛选范围的站点记录覆盖率，不是该城市对真实总体覆盖率；pair_population_coverage始终NULL。quality_flag明确PARTIAL_STATION_SCOPE及是否含PROVISIONAL。该网络只能表示计划运行供给；不代表实际开行、全区间售票或客流。

## 独立核验：工具已可用，权威样本仍未达标

分层选择150个真实服务，覆盖C/D/G/K/P/S/T/Y/Z九类、30个候选省级归属及UNKNOWN，23个跨日、43个时长≥8小时、121个存在同城多站候选的服务。长时长不冒充已确认长距离；地区归属采用候选字典并明确标记。每个服务包有车次、始发日、起终点、完整站序、各到发时刻、端点时长八组原始字段，共1200组待比较字段。

**独立权威完成0/100，150份均UNVERIFIED。** 它们是可追踪的真实核验任务，不是150条通过证明。没有把第三轮1770项同源检查计入本轮权威指标。各字段权威准确率/差异率为NULL；参考资料缺失比例150/150=100%。

公开G1资料筛查的实例：

- [hao86](https://train.hao86.com/G1/)显示07:00至上海11:29及滚动日期表；具体时刻适用运行图和权威性未证实，不能把差异直接判作源错误。
- [Gaotie Kaki](https://gaotiekaki.app/train/g1/)明确17 Oct快照，虽与本源7站06:30—11:24一致，不能转作12 Oct证据。
- [gaotie.com.cn](https://www.gaotie.com.cn/checi/G1.html)时刻一致，但适用日期、上游独立性不明。

三条均另记NOT_COMPARABLE，既不计通过也不计错误。没有对这些网页进行批量采集。

research import-reviews要求MATCH/MISMATCH提供参考来源家族、独立证据文件及SHA256、审核者、带时区日期、SERVICE_ORIGIN_DATE语义、涵盖目标日的有效期、原值/参考值。原值与数据库核对、字段结果与声明状态核对；同来源家族、错日期、改动证据文件均拒绝。不同运行图可保留NOT_COMPARABLE。系统验证输入契约，不能自动鉴定上传文件是否权威，审核者仍负责证据真实性。

## 159趟异常专项

逐条重读隔离原文，以独立时分秒算术检查，不只统计原异常字符串。159/159均有TIME_ANOMALY（非递增时序）；缺停站、重复站序、标识缺失、站码缺失、语法解析失败、缺时间字段等规则在这159趟中未发现，重复经停站代码0。日期错误不能独立判定，“检测0”不是日期正确证明。

这说明倒序已经存在于源GTFS字节，尚无证据归因CRTDS；不排除上游生成程序问题。D1的47:59到达/24:05发车仍保留。解除隔离0、自动修复0；处置REMAIN_QUARANTINED。anomaly_details同时保留源payload、原parser错误、定位站序、字段与原值、分类和空修复记录。

## 日期和历史版本

独立保存数据发布2026-10-12T06:55:51Z、实测本地归档日期、feed声明2026-09-27至12-31、所选计划始发日10-12。具体运行图生效/结束日、实际运营状态、票价查询时刻均未知。calendar_dates有23781行且exception_type全为1；无calendar.txt与独立停运证明。枚举日期不是实际开行证明，未列日期也不能直接判为全国停运。

snapshot_versions将计划快照版本与行政候选版本分离；未来历史比较应加入可比较的运行图版本、有效区间和权威行政版本，不能直接比较不同覆盖率快照的班次变化。

## 性能对照

同一机器、同一个第三轮10万合成停站/95万站点OD库，两个独立Python进程：原Python城市聚合9.5795秒、峰值1,599,184,896字节；SQL分层聚合0.1950秒、峰值451,117,056字节。45城市对、每对5000服务，12项可比指标整表hash相同，未删除站点OD。此为城市聚合优化，不替代第三轮百万停站导入31秒/OD构建93秒的基准，也不宣称百万写入或内存已经优化。没有为了做性能数字扩展非核心功能。

## 操作与交付

```powershell
python -X utf8 tools/build_round4.py
python -m crtds --config configs/round4.yaml research import-mappings --path reports/round4/station_candidates_input.json --version round4-candidates-2023-hierarchy-v1
python -m crtds --config configs/round4.yaml research import-reviews --path reports/round4/independent_review_packets.json
python -m crtds --config configs/round4.yaml research export-city --output reports/round4/cli_verified --version round4-candidates-2023-hierarchy-v1 --tier VERIFIED --service-date 2026-10-12 --source chinese_railway_gtfs --source-version gtfs-20261012-065400
python -m crtds --config configs/round4.yaml research export-city --output reports/round4/cli_exploratory --version round4-candidates-2023-hierarchy-v1 --tier EXPLORATORY --service-date 2026-10-12 --source chinese_railway_gtfs --source-version gtfs-20261012-065400 --format csv
python -X utf8 tools/benchmark_round4.py
python -m pytest -q
python -m unittest discover -s tests -v
```

新CLI输出manifest记录范围和缺失策略。数据库迁移只增表；两处旧迁移测试版本期望由3更新4，原业务计算预期未变。新增测试覆盖代码/别名门槛、名称变化、冲突、行政日期、分层同城去重、时长55分钟、证据分层、原值/证据hash/日期防护、迁移回滚与实际CLI导出。

reports/round4提供station_dictionary、station_city_mapping、province_coverage、train_type_coverage、review_priority、anomaly_details、station_od、city_od_VERIFIED/EXPLORATORY、两层frequency/min_duration矩阵、omitted_station_od、真实核验包、snapshot_version、来源manifest与验收报告。站点OD用Parquet；其他主要表CSV及Parquet。原始站点坐标只是候选，不据此提供权威铁路轨迹。GIS/NetworkX可按城市代码读取有向边表，但正式实证应首先核验高影响站点并控制覆盖差异。

剩余阻塞：目标日期独立权威时刻证据；全国车站历史名称/编码沿革；有效于2026的行政归属/坐标/边界；各省实际车站和全国服务分母；当前站点城市分组跨年份的变化核验。当前成果可用于审查、敏感性探索与后续核验，不能直接宣称全国可靠网络已完成。
