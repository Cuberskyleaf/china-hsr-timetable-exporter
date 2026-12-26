# 旧项目技术审查报告

审查日：2026-10-23。检查实际 railspider/*.py、tests/test_integrity.py、requirements.txt、重新设计方案.md、完整性改进说明.md、tools 与 .research 目录。未发起在线请求；历史接口实测不作为当前可用性证明。

## 事实与基线

V3.2.0 Python 包以城市对 queryG 发现内部车次，再 queryByTrainNo 获取停站、queryTicketPrice 获取可选票价。CLI 和 tkinter GUI 共用 pipeline.collect，核心不依赖 GUI。requests/openpyxl/rich 为旧依赖；配置是默认字典及 JSON 覆盖。SQLite WAL，逐任务事务，失败续采，线程独立 session，有全局请求间隔、有限重试、取消事件和有界线程任务队列。

解析校验包括业务状态、截断行、始发日期、站序、端点、重复站序、非负有限票价；站序文本保留前导零；裸价格按角转元。站名映射来自12306第8列城市组，不能当作严格地级行政区划。导出四张工作表，按内部标识去重，矩阵合计与明细一致；缺失、范围外、失败和确认零分开。旧库增量模型已有 station_maps、response_snapshots、schedule_instances、instance_stops、quality_issues、price_tasks。

根目录库只读实查：stations=3399，tasks=227780，corridor_rows=6880，trains=1756，train_stops=10443，prices=254；response_snapshots、schedule_instances、quality_issues 均为0。任务：2026-08-10 done=1907、failed=30、pending=225841；2026-08-20 done=2。说明当前库有旧数据，但新追溯表尚无归档，不可因代码支持追溯便宣称旧数据可完整追溯。这些是库记录计数，不是全国实际班次或覆盖率。

当前旧测试32项全部通过，含事务回滚、矩阵去重、前导零、票价单位、取消、重试门控、缺失映射、旧库副本迁移。证据命令：`python -X utf8 -m unittest discover -s tests -v`。备份见根 PLAN.md。

## A/B/C/D 处置

|分类|对象|处置|
|---|---|---|
|A 可复用|离线测试样本、价格角/元规则、内部标识去重原则、原始站序保留、矩阵明细对账|保留原文件；未来适配器以契约测试复用，第一轮不引入网络依赖|
|B 重构|api、stations、integrity、crawl、db、pipeline、matrix|拆分来源适配/统一模型/持久任务/分析；保留原始快照与原子提交设计；增加规范关系、版本、细分状态|
|C 停止扩展|GUI、EXE打包、城市对穷举作为唯一全国发现方法|归档保留，不删除、不作为新系统依赖|
|D 新建|来源授权登记、通用本地导入、行政区划版本、独立OD证据、研究指标、人工核验表、跨源冲突与复现版本|按Phase 1–6实现|

## 根本不足

1. 数据获取依赖单一查询来源；城市对数量平方增长，无法从任务完成证明全国完整。
2. session.get_json 将403、429、HTML和解析问题归为 AntiBotError，最后又合并 FetchError；无法准确区分授权、封锁、限流、解析错误。旧冷却后自动继续，不符合新要求的封锁即暂停人工介入，不能原样搬入新系统。
3. 旧模型按查询日及站点区段组织，运行实例仅增量补充；缺失跨日字段虽标未知，但缺少统一绝对时间与历史版本关系约束。
4. 已有快照并不覆盖旧记录；字段规则校验也不等于独立来源核验。无人工抽样准确率、无全国总量分母。
5. 城市字典无行政版本/置信度，票价缺公布价与执行价类型，研究指标与潜在/可售OD证据未分层。

本轮不修改旧数据库，不宣称旧样本已获使用许可；导入新系统需显式提供来源版本与使用依据。
