# 全国高铁班次与城市 OD 矩阵导出系统 (China HSR Timetable & OD Exporter)

基于免费开源中国铁路 GTFS 数据（CC BY 4.0）构建的中国铁路计划时刻表清洗与城市间 OD 矩阵一键导出工具，支持 Windows 图形界面（GUI）与命令行（CLI），面向交通地理、城市网络与区域经济研究。

---

## 核心特性

- **零风控免费数据源**：接入开源中国铁路 GTFS 发布包（`wensimehrp/chinese-railway-gtfs`，CC BY 4.0），支持本地离线归档校验（SHA-256）与定时自动归档。
- **适配 2026《列车车次编排规定》改号**：
  - `2026-12-28` 前动车组（`EMU`）口径自动识别 `G/D/C`；
  - `2026-12-28` 起自动适配重编口径 `G/T/K/D/C`。
- **全国 340 个城市节点（含省直辖县级行政区单列与香港）**：
  - 按 2025 行政区划与 12306 服务城市自动映射；
  - 全国 32 个省直辖县级行政区（海南各省直辖县市、湖北仙桃/潜江/天门/神农架、河南济源、新疆兵团石河子/铁门关等）单列为独立城市节点，避免海南环岛高铁与汉宜/郑渝线出现空间空洞；
  - 停站未匹配率低于 `0.1%`，未匹配站与异常时序车次均透明单列，绝不强行猜测或混入主表。
- **4 种查询与导出模式**：
  1. **城市双向**：城市对 / 省内 / 省对省 / 全国双向 OD；
  2. **站到站**：单站或多站之间单向统计（保留同城不同站）；
  3. **站到城市**：指定车站出发至目标城市 / 省份 / 全国；
  4. **本站时刻表**：指定车站当日全部到达与出发车次。
- **一站式 Excel 工作簿输出**：单文件包含 `使用说明`、`班次矩阵`、`最短时间_分钟`、`平均时间_分钟`、`车次明细`、`全程停站`、`车站映射`、`隔离记录` 8 张表，并提供全量表间一致性复核脚本 `tools/check_rail_export.py`。
- **现代桌面 GUI（v4.1.0）**：内置 12306 最长 15 天预售期快捷选日、日期区间批量导出、GTFS 历史版本下拉切换与 Windows 高 DPI 清晰度适配。

---

## 快速开始

### 方式一：直接下载 Windows 桌面版（推荐）
前往本仓库 **Releases** 页面下载 `高铁班次导出软件.exe` 双击运行即可（无需配置 Python 环境）。

### 方式二：从源码运行（Python 3.12+）

```powershell
# 1. 创建虚拟环境并安装依赖
python -m venv .venv-crtds
.\.venv-crtds\Scripts\python -m pip install -e ".[test]"

# 2. 启动图形界面
.\.venv-crtds\Scripts\python -X utf8 tools/rail_gui.py

# 3. 命令行一键导出全国动车组 OD 与时刻表
.\.venv-crtds\Scripts\python -X utf8 tools/rail_export.py --date 2026-12-31 --origin 全国 --dest 全国 --kind EMU

# 4. 离线模式（使用本地已归档 GTFS）
.\.venv-crtds\Scripts\python -X utf8 tools/rail_export.py --offline --date 2026-12-31 --origin 全国 --dest 全国 --kind EMU

# 5. 复核导出 Excel 的表间一致性
.\.venv-crtds\Scripts\python -X utf8 tools/check_rail_export.py "2026-12-31_全国_全国_EMU_gtfs-20261226-081537.xlsx"
```

### 重新打包 Windows EXE
```powershell
cmd /c "scripts\build_gtfs_app.bat"
```

---

## 目录结构

| 目录 / 文件 | 说明 |
|---|---|
| `src/crtds/` | CRTDS 核心数据模型、GTFS 解析、校验与 DuckDB 清洗层 |
| `tools/` | GTFS 导出、归档、车站映射、GUI 与复核工具（`rail_gui.py`、`rail_export.py`、`gtfs_mapping.py`、`gtfs_archiver.py`、`check_rail_export.py`） |
| `tools/bundled_assets/` | 内嵌基础映射资产（2025 行政区划、12306 站表、CC BY 4.0 协议） |
| `railspider/` | 旧版低频 12306 定点查询模块（保留独立，仅限低频合规学术核查） |
| `configs/` | CRTDS 数据源与清洗规则配置 |
| `scripts/` | Windows 一键启动与 PyInstaller 打包脚本 |
| `tests/` | 单元测试与数据完整性回归测试 |
| `docs/` | 架构设计、各轮次开发与数据质量审计文档 |

---

## 数据边界与许可声明

- **代码许可**：本项目源码采用 [MIT License](LICENSE) 开源。
- **上游数据署名**：GTFS 时刻表数据源自 [wensimehrp/chinese-railway-gtfs](https://github.com/wensimehrp/chinese-railway-gtfs/releases)（wensimehrp 与贡献者），遵循 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 协议。
- **语义说明**：GTFS 数据为**日历计划时刻表**，不代表实时实际开行或可售余票；研究使用时请以导出工作簿内「使用说明」「车站映射」「隔离记录」页的质检信息为准。
- **合规声明**：项目仅用于交通地理、城市网络与公共数据方法学研究，严禁用于高频并发抓取或任何规避访问限制的用途。
