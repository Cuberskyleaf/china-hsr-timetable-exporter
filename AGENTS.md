# AGENTS.md

本文件为接入本仓库的 AI Agent（ChatGPT / Codex / Antigravity 等）提供**项目全貌、最新进展、目录结构、核心设计约定与常用命令**，便于快速接手工作。

> **当前状态（2026-12-26）**：项目已整理为标准应用目录结构，当前包含**两套独立工具链**：
> 1. **新版 GTFS 计划班次一键导出系统**（主推，可每日快速导出全国高铁时刻表与 OD 矩阵）：`tools/rail_export.py`、`tools/rail_gui.py`、`dist/高铁班次导出软件.exe`、`src/crtds/`。
> 2. **旧版 12306 低频采集系统（`railspider` 3.2.0）**（辅助/定点核查，保留独立）：`railspider/`、`dist/高铁班次采集.exe`、`高铁数据_v2.db`。

---

## 一、项目最新进展（截至 2026-12-26）

1. **GTFS 免费数据源与 2026 改号适配（已完成）**
   - 数据来源：免费开源中国铁路 GTFS 发布包（`https://github.com/wensimehrp/chinese-railway-gtfs/releases`，CC BY 4.0）。
   - 已适配 **2026 版《列车车次编排规定》**：2026-12-28 前动车组（`EMU`）口径为 `G/D/C`，2026-12-28 及之后自动适配为 `G/T/K/D/C`。
   - 支持 4 种导出模式：**城市双向**（按始发日）、**站到站**、**站到城市**、**本站全天时刻表**，支持全国 / 省份 / 城市 / 多站一键导出单个 Excel 工作簿（含使用说明、班次矩阵、最短时间、平均时间、车次明细、全程停站、车站映射、隔离记录）。
2. **省直辖县级行政区单列保留（2026-12-26 已落地）**
   - `tools/gtfs_mapping.py` 已更新：全国 **32 个省直辖县级行政区**（`XX90XX`，如海南省直辖县市、湖北仙桃/潜江/天门/神农架、河南济源、新疆兵团石河子/铁门关等）不再丢弃为 `UNMATCHED`，而是**单列为独立城市节点**纳入 OD 矩阵。
   - 2026-12-31 全国 `EMU` 导出验证结果（`gtfs-20261226-081537`）：
     - 矩阵节点：**340 个城市**（较 324 城新增 16 个有高铁停靠的省直辖县级行政区，覆盖 26 个车站）；
     - 有向城市对：**25,895 对**；班次明细 / 矩阵合计：**218,550 条**；唯一车次：**9,277 趟**；全程停站：**82,646 条**；
     - 停站未匹配率降至 **0.07%**（仅剩 57 次停靠，涉及 5 个中老铁路老挝境外站及 6 个 2026 年底新开站）。
   - 映射基础资产（`admin2025.txt`、`station_map_archive.json`、`station.js`、`prior_candidates.json`、`LICENSE`）已统一集中至 `tools/bundled_assets/`，不再强依赖临时 `reports/` 目录。
3. **项目目录清理与规范化（2026-12-26 已完成）**
   - 已清理 `.research/`、`backups/`、`crtds_workspace/`、`开发历程_按步骤整理/`、`build/`、`.pytest_cache/` 及临时 `.spec` 文件；
   - 过程与设计文档已归档至 `docs/`；启动与打包 `.bat` 脚本已归类至 `scripts/`（均已设置 `cd /d "%~dp0.."` 以根目录执行）。
4. **旧版 `railspider` 低频限速策略（2026-12-26 已配置）**
   - `railspider_config.json` 已调整为严格低频只读配置：`workers=1`、`request_delay=[3.0, 5.0]`、`max_retries=1`、`stop_on_non_200=true`。

---

## 二、目录结构

| 路径 | 职责 |
|---|---|
| `src/crtds/` | CRTDS 核心数据模型、GTFS 解析、校验、DuckDB 清洗层（Python 3.12+，虚拟环境 `.venv-crtds`） |
| `tools/` | GTFS 导出、归档、车站映射与校验工具（核心入口：`rail_export.py`、`rail_gui.py`、`gtfs_mapping.py`、`gtfs_archiver.py`、`station_export.py`、`check_rail_export.py`） |
| `tools/bundled_assets/` | 打包内嵌的映射基础资产（`admin2025.txt`、`station_map_archive.json`、`station.js`、`prior_candidates.json`、`LICENSE`） |
| `railspider/` | 旧版 12306 高铁班次采集引擎（V3.2.0：`config.py`、`stations.py`、`db.py`、`session.py`、`api.py`、`crawl.py`、`matrix.py`、`cli.py`、`gui.py`、`provinces.py`） |
| `configs/` | CRTDS YAML / JSON 配置文件（`round3_real.yaml` 等） |
| `scripts/` | 启动与打包批处理脚本（`build_gtfs_app.bat`、`一键导出高铁班次.bat`、`build_exe.bat`、`高铁数据采集.bat`） |
| `tests/` | 单元测试与完整性回归测试（`test_integrity.py` 等） |
| `docs/` | 架构、各轮次设计说明、完整性改进说明与使用文档（`PLAN.md`、`TASKS.md`、`高铁班次导出说明.md`、`完整性改进说明.md`、`重新设计方案.md` 等） |
| `dist/` | 打包产物：`高铁班次导出软件.exe`（GTFS 图形界面版）、`高铁班次采集.exe`（12306 采集图形界面版） |
| `导出/` | Excel 导出输出目录（GTFS 导出位于 `导出/GTFS/`） |
| `高铁数据_v2.db` | 旧版 `railspider` SQLite 断点续爬数据库（WAL 模式） |
| `railspider_config.json` | `railspider` 运行时配置覆盖（当前为低频单线程限速参数） |

---

## 三、常用命令与验证方式

### 1. 新版 GTFS 导出（推荐主流程）
```powershell
# 离线导出指定日期全国动车组 OD 矩阵与时刻表（需本地已有 GTFS 归档）
.\.venv-crtds\Scripts\python -X utf8 tools/rail_export.py --offline --date 2026-12-31 --origin 全国 --dest 全国 --kind EMU

# 联网检查最新免费 GTFS 发布包并导出（去掉 --offline）
.\.venv-crtds\Scripts\python -X utf8 tools/rail_export.py --date 2026-12-31 --origin 全国 --dest 全国 --kind EMU

# 复核导出 Excel 的表间一致性（班次矩阵/最短时长/平均时长/车次明细/全程停站）
.\.venv-crtds\Scripts\python -X utf8 tools/check_rail_export.py "2026-12-31_全国_全国_EMU_gtfs-20261226-081537.xlsx"

# 重新打包图形界面版 exe（产物：dist\高铁班次导出软件.exe）
cmd /c "scripts\build_gtfs_app.bat"
```
- 图形界面直接运行：`dist\高铁班次导出软件.exe` 或双击 `scripts\一键导出高铁班次.bat`。

### 2. 旧版 12306 采集与回归测试（`railspider`）
```powershell
# 完整性单元测试（32 项）
python -X utf8 -m unittest discover -s tests -v

# 命令行交互式采集
python -X utf8 railspider/cli.py
```

---

## 四、关键设计约束（修改代码时必须遵守）

1. **GTFS 数据语义边界**：GTFS 是**日历计划时刻表**，不代表实时实际开行或可售余票；原始包中存在时序倒退的异常车次必须隔离至「隔离记录」表，不得强行修复或混入主表。
2. **车站→城市映射口径**：以 2025 行政区划与 12306 服务城市为候选映射，**省直辖县级行政区（`XX90XX`）单列保留**为独立节点；未匹配站保留在「全程停站」与「车站映射」中，不强行猜测归属、不计入城市 OD 矩阵。
3. **12306 采集规范（`railspider`）**：
   - `queryG` 为城市走廊级查询，统计班次必须按 `COUNT(DISTINCT train_no)`，绝不能用返回行数当班次数；
   - 保持单线程严格限速与断点续爬，严禁高频并发、代理轮换或绕过反爬/验证码；
   - `fs_no`/`ts_no` 必须保留前导零字符串；票价解析保留「角」单位换算逻辑。
4. **编码与 Windows Shell 约定**：
   - 所有 `.py` 文件使用 UTF-8 编码并保留 `# -*- coding: utf-8 -*-`；
   - 在 Windows PowerShell 中运行 Python 始终带 `-X utf8`，避免中文路径/输出乱码。
