# CRTDS 0.3 第三轮交付与复现

本轮完成真实许可文件的离线适配、来源及站点历史字典、分层核验、批量计算与GIS导出。独立权威100服务核验、完整全国行政映射、全国覆盖率和在线批量授权仍未完成。不要将以下真实发布计划数据称作全国实际开行数据。

## 离线操作

在项目根目录激活 `.venv-crtds`，或以 `.venv-crtds/Scripts/python` 替换python。GIS额外依赖可用 `python -m pip install -e '.[test,gis]'` 安装；依赖安装完成后的测试及工作流不访问网络。

```powershell
python -m crtds --config configs/round3_real.yaml ingest-gtfs --path .research/2026-10-13-gtfs/latest_core --source gtfs --service-date 2026-10-12
python -m crtds --config configs/round3_real.yaml stations import --path reports/round3/real/station_registry_input.json --source gtfs
python -m crtds --config configs/round3_real.yaml stations verify --path reports/round3/real/mapping_reviews.json
python -m crtds --config configs/round3_real.yaml stations publish --service-date 2026-10-12 --mapping-version official-doc-subset-2026
python -m crtds --config configs/round3_real.yaml build-od --level station --summary-only
python -m crtds --config configs/round3_real.yaml build-od --level city
python -m crtds --config configs/round3_real.yaml export --metric frequency --format csv
python -m crtds --config configs/round3_real.yaml export --metric min-duration --format parquet
python -m crtds --config configs/round3_real.yaml stations export --output reports/round3/registry --format parquet --service-date 2026-10-12
python -m crtds --config configs/round3_real.yaml reviews report
python -m crtds --config configs/round3_real.yaml export-gis --output reports/round3/gis --mapping-version official-doc-subset-2026 --service-date 2026-10-12
python -m crtds --config configs/round3_real.yaml validate --report
```

首次GTFS命令有159趟隔离，因此明确返回PARSE_ERROR及退出码1；成功部分事务提交并保留，不能当作完整导入，也不能把错误当成无班次。重复执行有效记录插入数为0，隔离原因仍保留。`jobs resume`默认恢复中断/可恢复失败；解析错误需显式`--retry-parse`，重试不会修复源时刻。

`tools/validate_real_gtfs.py`完整生成真实源验收文件、字典输入、150服务分层检查、CSV/Parquet及GIS；`tools/verify_crtds_round3.py`运行全套测试、旧程序回归、真实CLI流程、迁移副本验证和输出值断言。前者会重新使用同一许可归档，不联网。`tools/benchmark_crtds.py --output <新的空运行目录>`执行三级独立进程压力测试；使用新目录保存每次记录。

## 实际数据结果

固定第三方发布版gtfs-20261012-065400，始发日2026-10-12。原始3177站、11740个trip；当日计划服务11149，接纳10990，隔离159，接纳比例98.5739%；有效停站103875，站点OD670043，VERIFIED售票OD为0。全国覆盖率没有权威分母，保持未知。

真实G1（内部24000000G10L）为7站，生成21条潜在OD；北京南06:30至上海虹桥11:24为294分钟。真实D1源记录郑州47:59到达、24:05发车倒序，完整服务隔离，原始值没有被改写。

城市字典仅北京南、南京南、上海虹桥3站通过政府位置资料与行政代码文件核验，记录核验者为agent文档审查，不冒充人工专家鉴定。其余3174站UNMATCHED，覆盖3/3177=0.09443%。原GTFS经纬度仅PROVISIONAL；不能当城市代表点。

因此下面是**仅使用这3个已映射站的计划供给子网**，不是这三个城市全部车站的真实总班次：

|城市方向|潜在班次|最短分钟|平均分钟|类型分解|
|---|---:|---:|---:|---|
|北京→上海|40|258|336.225|G40|
|北京→南京|67|194|246.61194|G67|
|上海→北京|39|264|335.20513|G39|
|上海→南京|168|59|97.5|G154/D12/C2|
|南京→北京|67|199|247.20896|G67|
|南京→上海|167|60|98.56287|G154/D12/C1|

150个真实服务的590项原文一致性、880项解析、300项日历/端点运行时长业务检查全部一致；每层通过率100%只表示这些检查项吻合。独立权威层0条、准确率NULL，100服务目标未达成。没有权威证据的150服务在该层均不能声称已验证；无票价独立验证。详细记录在工作库field_reviews及`reports/real_sample_reviews.json`，汇总在 `reports/round3/real/validation_report.json`。

## 指标计算定义

1. 站点潜在OD：同一始发服务实体按站序i<j的组合；运行时长=(目的到达时间−出发站发车时间)/60。缺时间为NULL；非正值或超过7天工程阈值拒绝构建，须核查，不自动改天数。GTFS明确禁止上车/下车的区段记NOT_SALEABLE；无约束只能POTENTIAL。
2. 城市频次：以始发日、来源、来源版本、证据等级、城市起终点、service_id去重后计数。同城多站的多个区间只能使该服务计1次；不同内部服务或日期不能合并。不同来源结果不直接相加。默认不含同城。
3. 分类频次：对上述唯一服务按G/D/C分类；其余类型为frequency_conventional（包括普速及OTHER，使用者应查看具体train_type）。
4. 时长：每个服务在城市对内取已知站点区间最短值，再求全体服务最短/算术均值；未知不进均值，duration_service_count给分母。并非对全部站点区间求平均，也不是客流加权时间。
5. 最早/最晚发车：在同一城市对服务覆盖的全部有效站点出发时刻中取最小/最大，保存完整含跨日偏移的日期时间，不只比较HH:MM。
6. 已核验联系：独立od_evidence标注VERIFIED才进入该层；POTENTIAL层verified_connection=NULL。ALL结果保持证据分组；一个服务可存在不同证据区间，不能把各证据层频次再相加当唯一总班次。
7. 矩阵缺失：没有该层有效记录则NULL/CSV空字段，包括默认排除的对角线，不推定零班次。筛选日期是始发日，跨午夜上车日期另见departure_datetime。

**网络边界**：停站推导的是列车计划运行供给网络；经独立区间证据确认才属于售票可达网络；实际客流网络需要乘车人数/OD客流资料，本系统未取得，班次数绝不等于客流。

## 新表、字段与生命周期

- station_registry保留来源版本、原站名代码、有效期、province、city_adcode、坐标来源/状态、mapping_source/version/status、lifecycle、supersedes；未知不填。四级映射状态VERIFIED/PROVISIONAL/UNMATCHED/CONFLICT，VERIFIED必须经过review表记录。
- import/update都是追加不可变记录；更名通过同一station_id的新record_id及supersedes保留旧名；不同城市同名站使用独立来源station_id，绝不字符串匹配。撤销/未开通不会发布城市映射。
- registry_reviews保存证据地址、核验者、时间；field_reviews按RAW_CONSISTENCY/PARSER/BUSINESS_LOGIC/INDEPENDENT_AUTHORITY分层，synthetic=true被真实准确率报告排除。新证据需新review_id。
- city_coordinates接受城市代码/映射版本、坐标、来源、有效期和状态；`import-city-coordinates --path`导入。只有日期/版本匹配的VERIFIED点能生成几何；来源必须明确城市代表点的含义，不能用站点位置替代。
- 多来源冲突保留各自站点/服务版本，版本内同主键异值拒绝覆盖。自动跨源实体等价、复杂行政边界裁决与多城市空间匹配仍未实现。

## GIS与互操作

GeoPackage包含city_nodes（EPSG:4326点）和city_connections（有向联系直线），并提供city_nodes.csv和directed_edges.csv，可用NetworkX按origin_city/destination_city建DiGraph；多日期/多证据请使用MultiDiGraph或明确分层。

字段：origin_city/destination_city为6位行政代码；frequency为唯一服务计数；duration单位分钟；service_date为始发日；source_id/version、mapping_version、evidence_status定义统计范围；origin/destination_longitude/latitude是经核验的城市代表点；geometry_meaning固定说明是城市联系直线。**直线不是铁路线路轨迹、距离也不能充当铁路运营里程。**

本次真实输出有3城市节点、6有向边，但可靠城市代表点尚未取得，因此GeoPackage几何层为空，属性CSV完整，manifest明确3项缺坐标异常。带坐标点/线的读回正确性由标明合成的固定测试验证，不能冒充真实地理成果。ArcGIS/QGIS可读取标准GeoPackage；未启动这两个桌面软件作人工交互验收。

## 剩余工作

独立权威至少100服务核验；全国站点行政字典及历史边界版本；完整全国服务分母；可靠城市代表点；授权网络适配器；跨来源实体等价与冲突裁决；频率型GTFS服务展开；超过100万停站/更长列车组合的资源界限；分块事务导入。现有整文件原子导入在实测100万停站范围内通过，但不承诺任意超大文件恒定内存。
