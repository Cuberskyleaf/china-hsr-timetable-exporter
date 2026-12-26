# 数据规范 v1

0.4当前schema版本为4；在v3基础上新增station_candidates（站点+候选版本主键，状态/城市代码/完整证据JSON）、independent_reviews（不可变review_id及原值/参考值/日期/证据hash）、snapshot_versions（独立计划快照版本）。字段语义与范围见round4.md，旧业务模型字段保持兼容。

0.3/schema3新增站点历史、审核、映射评估、服务来源追踪、上下车约束、分层字段核验与城市坐标表，详情见round3.md及round3_technical_audit.md。

0.2新增job_inputs保存格式/映射；quarantined_rows保存错误行；city_mappings保存带有效期的行政版本；od_evidence保存人工核验来源；reference_imports归档参考文件；od_builds记录算法版本。station_od已实装生成，键不变。下表保留第一轮背景，不能将其中“本轮不生成”解读为当前未实现。

标准JSON根键：stations、train_services、train_stops、ticket_prices（可空）；其余键拒绝。完整样本见 tests/fixtures/sample.json。所有时间为含UTC偏移的ISO8601；本轮统一 +08:00。service_date 为始发日；travel_date 为票价所对应上车日。跨日偏移必须显式提供，未知为NULL，不从时分回绕猜测。

|表|主键|字段/语义|
|---|---|---|
|stations|station_id|station_name、station_code（可空，非空为3位大写电报码）、longitude/latitude（成对可空）、city_name/adcode/province、mapping_source/confidence/version；映射版本参与station_id命名由提供者保证|
|train_services|service_id|train_no为内部运行标识；display_code为展示车次可含斜线别名；train_type；origin/destination_station；service_date；collected_at；source_id/version；validation_status 固定 VALIDATED（仅规则校验）|
|train_stops|service_id+stop_sequence|stop_sequence 原始数字字符串含前导零；station_id；arrival/departure_datetime；arrival/departure_day_offset；source_id|
|ticket_prices|price_id|service_id、travel_date、origin/destination_station_id、seat_class、fare_type=PUBLISHED/EXECUTED、price十进制元或NULL、currency=CNY、collected_at、source_id、validation_status=UNVERIFIED|
|station_od|service_id+origin_sequence+destination_sequence|预留序位键以支持重复经停；起终站、始发日、上下车时间、duration_minutes、connection_type、evidence_status；本轮不生成|
|sources|source_id+source_version|usage_basis、source_type、归档许可；同版本禁止修改声明|
|collection_jobs|job_id|source_id/version、content_hash、parser_version、status、attempts、error、updated_at；哈希包括来源和解析器版本|
|raw_archives|job_id|source_id、source_type、collection_job_id、collected_at、travel_dates（本轮存服务始发日期列表，非所有上车日）、parser_version、source_version、content_hash、path、status|
|quality_issues|issue_id|job_id、message、created_at；异常原文在哈希归档文件|

服务主键必须区分来源、来源版本、内部标识、始发日期；另以这四字段建立唯一约束。同一业务键不同内容拒绝覆盖，需要新的来源版本和service_id。跨来源服务不自动合并；后续新增服务等价映射与冲突审查。每条业务记录另存首次导入job_id。

任务状态完整集合：PENDING、RUNNING、COMPLETED、RETRYABLE_ERROR、RATE_LIMITED、AUTH_REQUIRED、ACCESS_BLOCKED、PARSE_ERROR、NO_SERVICE、FAILED、CANCELLED。空本地包只表示导入0记录，不标NO_SERVICE。所有查询须把运行日、来源版本作为过滤条件，禁止直接把多来源记录累加成班次。
