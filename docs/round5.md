# 第五轮增量交付与未完成项

本轮为证据工作流增量，尚未满足全部第五轮验收，不升级正式版本为0.5.0。原0.4数据库和历史报告保持不变，新数据库位于 `crtds_workspace/round5/crtds.duckdb`。

已实现：schema 4→5增加不可变证据表和复核批次表；原表保留；证据文件SHA256、工作目录边界、类型、来源家族、核验人、目标日期与行政版本检查；同源镜像不能以多数票提升状态；明确冲突不得覆盖。VERIFIED要求身份、行政归属、行政代码、历史适用证据齐备，归属来自官方明确说明或至少两个经人工确认独立的家族。可信性布尔字段是可审计的人工声明，程序不能凭域名自动证明权威性。

批次复制父映射形成新版本，不覆盖父版本；重复相同批次幂等，不同内容拒绝。回滚复制该批次的父版本为新快照，不删除错误决定。它是“恢复至该批次前”的全量版本恢复，不是跨后续批次的选择性撤销。

复核CSV/XLSX包含原候选证据，按实际受影响站点OD端点出现次数降序、受影响服务数降序排序。排序是工作优先级，不是网络中心性或准确率。空白decision不产生批准。XLSX文本强制字符串。人工填写decision/verifier/notes；配套JSON manifest提供批次、时间、行政版本和证据引用。

```powershell
.\.venv-crtds\Scripts\python tools/build_round5.py
.\.venv-crtds\Scripts\python -m crtds --config configs/round5.yaml review queue --version round5-evidence-audit-v1 --output reports/round5/cli_queue
.\.venv-crtds\Scripts\python -m crtds --config configs/round5.yaml review apply --path reports/round5/mapping_audit_batch.json
# 人工复核结果需使用真实证据manifest，不提供预批准样本
python -m crtds --config configs/round5.yaml review import-table --path reviewed.xlsx --manifest reviewed.json
python -m crtds --config configs/round5.yaml review rollback --batch-id BATCH --new-version RESTORED --verifier REVIEWER --reason REASON
python -m crtds --config configs/round5.yaml review export --version round5-evidence-audit-v1 --service-date 2026-10-12 --source chinese_railway_gtfs --source-version gtfs-20261012-065400 --output reports/round5/cli_layers
```

`import-table` manifest需要batch_id、parent_version、result_version、evidence数组、station_evidence_ids字典和decision_defaults（administrative_version、service_date、verified_at，含时区）。证据字段参考evidence.py；归档路径相对配置工作目录。新映射更新后显式执行export生成全量成果，避免误把旧导出作为新版本。

增量计算API `incremental_instances`检测状态、城市和有效期变化，重算所有经过受影响站点的完整服务，再替换其全部城市联系，避免同城多站重复计数。父缓存需与完整基线查询一致；当前以正确性优先，仍执行基线验证和全范围临时链接构建，不宣称性能优化。尚未自动连接CLI批次提交与持久增量缓存。

STRICT仅纳入当前版本VERIFIED；RESEARCH_CANDIDATE纳入VERIFIED/PROVISIONAL；UNRESOLVED保留映射不足的站点联系。候选层仍含旧2023行政资料，并不已达到统一的“高质量候选证据”准入。分层文件不能混用。城市频次按日期、实际服务实体、城市对和售票证据去重；每服务取最短站点区间时长再求均值。暂无可售证据，相关值NULL。

网络比较：有向对是不同(起点,终点)组合；无向对将两城市排序；加权总度为入频次+出频次；连通性为观察子图弱连通分量，不推断全国连通性。缺失边的班次差值为NULL，不能当作0。

结果位置：reports/round5/quality.json、layers.json、network_comparison.json、station_dictionary.csv/parquet、review_queue.csv/xlsx、independent_reviews.json、anomaly_rechecks.json、manifest.json。源库SHA256在迁移前后检查，规则/代码哈希保留。

尚未完成：全国新权威站点证据取得；目标日期100服务独立核验；完整自动空间证据裁决（历史更名、同名异站、坐标转换和边界精度仍依赖旧模块及人工）；CLI批次后的自动持久增量更新；更细致的省份/列车类型偏差因果解释。旧轮省份和类型覆盖报告仅为原版本参考，不能冒充本轮新增核验。

当前不能宣称全国可信铁路研究数据库建设完成。新增工具使证据门槛和错误决定可追溯，不等于已经取得所需证据。
