# 第三轮技术检查与迁移记录

基线为CRTDS 0.2.0：74项pytest及旧railspider 32项unittest均通过。已阅读PLAN、TASKS、README、第二轮交付、模型、迁移和测试；增量代码备份于 `backups/pre_round3/`。当前目录无Git，未创建新项目或重建旧数据库。

|检查项|基线/风险|本轮处理与边界|
|---|---|---|
|展示车次与运行实体|已有source/version/train_no/service_date唯一约束；外部数据可能错误地把展示编号当实体|GTFS以原trip_id为train_no，service_id明确包含source、version、trip_id、始发日；展示车次缺失整趟隔离，不拿route_id猜测；不同来源版本共存，不自动认同为同一实际服务|
|跨日|原模型要求时间带+08:00与显式day_offset；简单HH:MM不足以证明跨日|GTFS按服务日加HH:MM:SS秒数，大于24小时保留偏移；不按时间倒退猜第二天。D1原文47:59→24:05被隔离；未知时刻保持NULL|
|城市频次|同城多站容易产生重复站点区间|先按日期/来源/版本/证据/城市对/内部service_id分组，每组1班；再聚合。SQL版与原Python算法逐指标对照，合成同城多站预期频次严格断言|
|同城与行政历史|旧内联城市字段没有生命周期审查；一个城市版本不可承载相互冲突的边界|新增来源站点历史、有效期、supersedes、审核记录和状态。发布默认只接纳VERIFIED；冲突/撤销/未开通不发布。行政版本显式选择；修改已发布归属要求新版本，不静默覆盖|
|票价|已有独立ticket_prices及seat/fare/区间/日期/时间；默认UNVERIFIED|本源无票价，不补价，不把GTFS无票价视为零票价；不将票价存在自动视为全区间可售|
|时间溯源|旧collected_at不足以区分计划快照发布时间与实际采集|新增service_provenance，分离发布时间、上游查询时间（未知NULL）、本次实测归档时间、始发日；原trip_id、calendar_id、来源地址、内容hash可追踪|
|规模|逐行SQL与每OD重复映射查询会随规模明显退化|Arrow批量写入仍检查同键异值与停站集合变更；站点OD集合连接、城市聚合SQL及映射缓存；不牺牲事务、隔离、日期/来源范围|

## schema v2 → v3

只新增 `station_registry / registry_reviews / mapping_assessments / service_provenance / stop_permissions / field_reviews / city_coordinates`；旧业务表字段与约束保持。每次迁移在事务中运行，出错回滚；未知版本拒绝自动猜测迁移。

迁移测试包括v1保留旧行、v2迁移故意中途失败后DDL与版本均回滚、再次迁移成功及幂等。对实际 `crtds_workspace/crtds.duckdb` 先复制到 `reports/round3/acceptance/migration_copy` 试迁移，比对所有旧表记录摘要，再应用到原CRTDS库；证据见同目录 `migration.json`。旧railspider SQLite和EXE不改动。

站点字典导入中的新基础站点、记录及任务在同一事务提交；错误supersedes不会留下半批站点。失败原始文件仍保留。来源注册可能预先存在，这不代表业务记录已成功。

## 不自动推定的事项

- 不跨来源合并运行实体；同展示编号不同trip_id不合并。真实多来源实体等价审查仍需人工规则与证据。
- 不把历史快照、计划日历、采集日、上车日混为同一日期。
- 不把验证状态VALIDATED解释成权威认证；该旧字段只表示结构与规则校验通过。
- 一版city_mappings每站只允许一个归属/有效期；边界或生命周期审查变化应发布新行政映射版本。发布状态按版本处理，不支持在同一发布版本里反复改变历史归属。
- 既有手工import-mappings保持兼容；新registry发布默认需VERIFIED，若显式允许PROVISIONAL，研究者必须将其作为敏感性范围说明。
- 正式全国完整性、实际开行、可售性、客流都不由本轮算法测试证明。
