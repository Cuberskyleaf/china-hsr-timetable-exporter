# CRTDS 0.2 第二轮操作、模型和指标

## 完整离线演示

在项目根目录使用 `.venv-crtds/Scripts/python`。下列代码省略虚拟环境路径时，须先激活该环境。

```powershell
python -m crtds --config configs/round2_demo.yaml ingest --path tests/fixtures/five_stops.csv --mapping configs/timetable_mapping.yaml
python -m crtds --config configs/round2_demo.yaml import-mappings --path tests/fixtures/city_mappings.json
python -m crtds --config configs/round2_demo.yaml build-od --level station
python -m crtds --config configs/round2_demo.yaml build-od --level city
python -m crtds --config configs/round2_demo.yaml export --metric frequency --format csv
python -m crtds --config configs/round2_demo.yaml export --metric min-duration --format parquet
python -m crtds --config configs/round2_demo.yaml jobs status
python -m crtds --config configs/round2_demo.yaml jobs resume
python -m crtds --config configs/round2_demo.yaml validate --report
```

`python -X utf8 tools/verify_crtds_round2.py`会运行全部CRTDS测试和旧程序回归，通过CLI演示三种表格格式导入，输出`reports/round2/csv`及`parquet`完整数据包和验收日志。JSON保留第一轮样本和回归。本演示明确为合成数据；真实站名不意味着构造时刻和车次真实。

## 字段映射与隔离

JSON仍接受第一轮标准Bundle；CSV/XLSX/Parquet采用一行一停站的长表，通过`--mapping`YAML或配置根键`mapping`显式指定`内部字段: 输入列名`。示例见configs/timetable_mapping.yaml。XLSX默认第一工作表，可设置sheet；CSV默认utf-8-sig，可设置encoding与delimiter。不推测列名，不合并所有工作表。

必需字段：train_no（来源内部运行标识，不能仅用展示编号替代）、display_code、train_type、service_date（始发日）、collected_at、station_id、station_name、stop_sequence。可选：station_code、arrival_time、departure_time、对应day_offset，以及明确来源的坐标/行政映射字段。defaults用于提供来源已知的常量，不可填补真实未知时间。collected_at必须为真实来源采集时间或明确的合成样本时间，不能默认为现在。

时分HH:MM需同时提供非负整数day_offset；ISO绝对时间需+08:00，可从绝对日期确定偏移，若另给偏移则必须一致。NULL时刻保留；绝不按时钟回绕猜跨日。原始站序文本保留前导零；Excel已丢失的前导零不能凭空恢复。表格声明为完整停站序列，要求站序1开始连续；单站导入隔离，纯OD函数对0/1站返回0联系。相同站序同内容去重、异值隔离；同车次实例的任一错误行使整趟退出OD，以防残缺序列伪装完整。源文件本身漏掉尾站且未提供完整性证据时无法自动识别，不能据导入成功宣称来源完整。

标准服务ID由source_id/source_version/train_no/service_date组合生成；同展示编号但不同内部运行标识不合并。映射配置、格式、解析版本进入任务身份；同业务记录跨文件重复不增加行数。JSON整包校验策略不变。quarantined_rows保存job_id、原行号、原行JSON和原因；数据结构损坏无法逐行解析时保留整文件与任务错误。整个事务回滚时不保留半条服务。

## 任务与迁移

Schema v1→v2只新增job_inputs、quarantined_rows、city_mappings、od_evidence、reference_imports、od_builds，版本更新与DDL同事务。第一轮原表不删不改；已测试迁移失败回滚。当前工作区迁移前备份为backups/pre_round2，真实库九张原表逐表比对证据在reports/round2/actual_migration.json。

jobs resume默认只重试PENDING/RUNNING/FAILED/RETRYABLE_ERROR/CANCELLED；每条每次命令最多尝试一次，无后台无限循环。解析错误需--retry-parse；RATE_LIMITED/AUTH_REQUIRED/ACCESS_BLOCKED不自动重试。它只恢复本地导入，不实现网络调度。恢复使用raw_archives原字节、sources原声明、job_inputs冻结映射，不依赖原文件仍存在或当前配置未变化；先校验内容哈希。单写者DuckDB锁防止并发写者误恢复活跃任务。缺文件或哈希不符保留失败原因。既有合法记录不随重试删除。

## 站点与行政版本

全国站点基础资料可作为`{"stations":[...]}`标准JSON导入；原站名/电报码与城市映射分离。import-mappings接受CityMapping列表，包含station_id、city_adcode、city_name、mapping_version、mapping_source、mapping_confidence、valid_from、valid_to，province可空。明确ID匹配，不做字符串包含匹配，不生成坐标。需先导入站点；同站同版本不同内容拒绝覆盖，应使用新版本。

城市计算必须明确mapping_version，并按service_date检查有效期。兼容第一轮内嵌映射时必须选中其版本；该旧模型没有有效期，是否适合历史日期需使用者判断，建议补独立映射。缺映射保留站点OD，在station_city_mapping标PENDING_REVIEW，城市聚合排除该边并报告覆盖率。同城站点联系在导出station_od.intracity标True；城市默认排除，可用--include-intracity单列。

## OD证据与数学定义

同一运行实例按站序i<j展开N(N-1)/2潜在有向联系，不自动生成反向列车。站点OD以service_id+两端站序为键，支持同站重复经停。时长=目的站到达绝对时间−起点站出发绝对时间，缺任一时间则NULL。时长≤0或>10080分钟拒绝本次构建并回滚；7天是工程人工复核阈值，不是全国列车事实结论。

默认POTENTIAL；import-evidence导入独立的运行实例/站序区间证据，可标VERIFIED或NOT_SALEABLE，必须提供reference、reviewed_by和reviewed_at。证据文件归档并记录哈希。软件验证结构和引用，不独立认证人工声明真伪；绝不从票价或经停关系自动升级。三状态互斥；--evidence ALL分别输出，不能把各层频次相加作为去重总供给。证据导入后build-od/ export重建反映最新声明；相同键证据冲突拒绝，尚无多次人工裁决历史界面。

城市统计分组固定为始发日+source_id+source_version+证据状态+mapping_version+有向城市对。每组按唯一service_id计数。一个服务存在多个可用站点区间时，先取该服务的最短有效时长，再在服务间取min/mean；duration_service_count记录均值分母，缺失服务不进入时长均值，但保留班次数。最早/最晚发车取这些区间已知出发绝对时间的极值，跨日时间保留日期。G/D/C分别计数，其他纳入类型统一为conventional（分析分组，不等于线路技术标准）。VERIFIED组verified_connection=True，其余NULL；潜在组无验证不能据此判False。

所有分析命令支持--service-date、--source（source_id，不是配置别名）、--source-version、--train-types G,D,C、--evidence及--mapping-version，或配置analysis键。未指定过滤的build-od按日期/来源版本分组，不混算；导出要求恰好一个始发日/来源版本，不明时明确报错。乘车日统计尚未独立实现，不能把service_date解释为中途站上车日。

## 导出与复现

export默认--metric all同时输出两种矩阵，也可选frequency/min-duration。每次导出附train_stops、station_od、city_od、station_city_mapping、quality_report，支持CSV/Parquet。CSV采用标准库写ISO时间，避免Windows Arrow本机时区库依赖；Parquet保留类型。不存在的边、未映射或未采集边及默认排除的对角线均NULL，不填0；已知类型子组的计数0是明确分类计数。

manifest.json记录始发日、来源版本、服务ID、纳入类型、证据、映射版本、同城选项、生成时间、算法和软件版本、原始/参考文件哈希及输出SHA256；矩阵的共同元数据通过同目录manifest关联，不在每格重复。全库质量报告和当前筛选范围分开标注。重复相同输入和参数的业务CSV/Parquet字节哈希一致；manifest生成时间及运行日志允许变化。输出目录应按研究版本保存；同路径重跑会更新该目录产物。city_od.json是最近一次build-od city结果，不是跨运行版本仓库。

## 尚未完成及后续来源

没有全国在线采集、100条真实人工核验、全国覆盖率保证、GIS、网络退避调度或大型文件分块性能验收。多源服务等价识别尚未实现，导出禁止混合来源直接累加。可对接具有明确许可的完整停站长表、历史时刻表、全国站点行政字典及经人工核验的售票区间证据。授权API或GTFS需再写适配器，明确服务日历、版本、售票证据与速率契约；实时接口不等于历史资料。
