# 高铁班次 DuckDB 数据库使用指南 (`data/hsr_database.duckdb`)

本项目内置基于 DuckDB 的高铁班次与城市 OD 持久化数据库构建脚本 [build_hsr_db.py](../tools/build_hsr_db.py)，可将本地校验通过的 GTFS 历史包与每日增量包一键清洗入库，适用于长期时间序列分析、面板回归与空间网络研究。

---

## 一、建库与每日增量更新命令

```powershell
# 1. 增量入库本地全部未入库的 GTFS 归档（幂等去重，已入库日期自动跳过）
.\.venv-crtds\Scripts\python -X utf8 tools/build_hsr_db.py

# 2. 顺带入库指定预售日/未来日（如 2026-12-28、2026-12-31）
.\.venv-crtds\Scripts\python -X utf8 tools/build_hsr_db.py --extra-dates 2026-12-28,2026-12-31

# 3. 强制全量重算覆盖
.\.venv-crtds\Scripts\python -X utf8 tools/build_hsr_db.py --force
```

> **每日自动化**：可在 Windows 任务计划程序中将 `tools/gtfs_archiver.py --limit 1` 与 `tools/build_hsr_db.py` 串联，实现每天自动拉取最新免费 GTFS 并增量入库。

---

## 二、数据库表结构（7 张表）

| 表名 | 类型 | 主键 | 说明 |
|---|---|---|---|
| `dim_releases` | 维度表 | `service_date` | 每个日期对应的 GTFS 发布版本、SHA-256、车次与隔离数 |
| `dim_cities` | 维度表 | `city_adcode` | 2025 行政区划城市表（含 `is_prov_direct` 标注 32 个省直辖县级行政区） |
| `dim_stations` | 维度表 | `station_code` | 车站映射表（含行政代码、映射状态、WGS84 经纬度与所属铁路局） |
| `fact_train_services` | 事实表 | `(service_date, service_id)` | 车次主表（含 `kind` 字头与跨改号可比大类 `macro_class`: `EMU`/`CONV`/`SUBURBAN`） |
| `fact_train_stops` | 事实表 | `(service_date, service_id, stop_seq)` | 完整经停时刻表（含跨日精确时间戳） |
| `fact_city_od_daily` | 事实表 | `(service_date, orig_adcode, dest_adcode, macro_class)` | 每日城市间有向 OD 汇总表（`freq` 班次、`min_mins` 最短历时、`avg_mins` 平均历时） |
| `fact_quarantine` | 质检表 | — | 原始 GTFS 中因时序倒退等原因被隔离的异常车次 |

---

## 三、常用科研 SQL 查询模板

可在 Python 中直接通过 `duckdb.connect("data/hsr_database.duckdb", read_only=True)` 执行，或使用 DBeaver 连接该 `.duckdb` 文件：

### 1. 查询某城市对（如北京 → 上海）的每日动车组班次与最短历时变化
```sql
SELECT
    o.service_date,
    c1.city_name AS origin,
    c2.city_name AS dest,
    o.freq,
    o.min_mins,
    ROUND(o.avg_mins, 1) AS avg_mins
FROM fact_city_od_daily o
JOIN dim_cities c1 ON o.orig_adcode = c1.city_adcode
JOIN dim_cities c2 ON o.dest_adcode = c2.city_adcode
WHERE o.macro_class = 'EMU'
  AND c1.city_name = '北京市'
  AND c2.city_name = '上海市'
ORDER BY o.service_date;
```

### 2. 导出多日全国 340 城动车组 OD 面板数据为 CSV（供 Stata / R / Python 回归）
```sql
COPY (
    SELECT
        o.service_date,
        o.orig_adcode,
        c1.city_name AS orig_city,
        o.dest_adcode,
        c2.city_name AS dest_city,
        o.freq,
        o.min_mins,
        o.avg_mins
    FROM fact_city_od_daily o
    JOIN dim_cities c1 ON o.orig_adcode = c1.city_adcode
    JOIN dim_cities c2 ON o.dest_adcode = c2.city_adcode
    WHERE o.macro_class = 'EMU'
    ORDER BY o.service_date, o.orig_adcode, o.dest_adcode
) TO '导出/emu_od_panel.csv' (HEADER, DELIMITER ',');
```

### 3. 导出带 WGS84 坐标的高铁站点与日均停靠频次（直接拖入 QGIS / ArcGIS）
```sql
COPY (
    SELECT
        s.station_code,
        s.station_name,
        s.city_adcode,
        s.city_name,
        s.wgs84_lon,
        s.wgs84_lat,
        COUNT(*) AS emu_stop_count
    FROM fact_train_stops st
    JOIN fact_train_services sv
      ON st.service_date = sv.service_date AND st.service_id = sv.service_id
    JOIN dim_stations s ON st.station_code = s.station_code
    WHERE st.service_date = '2026-12-31'
      AND sv.macro_class = 'EMU'
      AND s.wgs84_lon IS NOT NULL
    GROUP BY ALL
) TO '导出/emu_stations_20261231.csv' (HEADER, DELIMITER ',');
```
