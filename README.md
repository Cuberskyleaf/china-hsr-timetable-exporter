<div align="center">

# 🚄 China HSR Timetable & OD Matrix Exporter

**全国高铁计划时刻表清洗与城市间 OD 矩阵一键导出工具**

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Windows-0078D6?logo=windows&logoColor=white)](#installation)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Data: CC BY 4.0](https://img.shields.io/badge/Data-CC%20BY%204.0-lightgrey.svg)](https://creativecommons.org/licenses/by/4.0/)
[![Version](https://img.shields.io/badge/Version-4.1.0-1668DC.svg)](https://github.com/Cuberskyleaf/china-hsr-timetable-exporter/releases)

[Features](#-features) •
[Architecture](#-architecture) •
[Quick Start](#-quick-start) •
[CLI Reference](#-cli-reference) •
[Output Schema](#-output-schema) •
[Data Attribution](#-data-attribution--disclaimer)

</div>

---

## 📖 Overview

**China HSR Timetable & OD Matrix Exporter** is a desktop GUI and CLI toolkit built on top of open-source Chinese Railway GTFS feeds. It cleans raw schedule archives via DuckDB + Pydantic, resolves stations to China's 2025 administrative divisions (including provincial-directly-administered county-level units), and exports research-ready **Origin–Destination (OD) matrices** and **full stop timetables** into a single audited Excel workbook.

> Designed for transport geography, urban network analysis, spatial accessibility modeling, and regional economics research.

---

## ✨ Features

- **Zero-Scraping Open Data Pipeline**: Consumes verified daily GTFS releases (`wensimehrp/chinese-railway-gtfs`, CC BY 4.0) with SHA-256 integrity verification and offline archive support.
- **2026 Train Numbering Reform Ready**:
  - Before `2026-12-28`: EMU scope = `G / D / C`
  - From `2026-12-28` onward: EMU scope automatically adapts to `G / T / K / D / C`
- **340 City Nodes Coverage**:
  - Maps stations using 2025 China administrative codes and 12306 service cities (including Hong Kong SAR).
  - **Standalone Provincial-Direct County Units (`XX90XX`)**: Preserves all 32 directly administered county-level units (e.g., Hainan island counties, Xiantao / Qianjiang / Tianmen / Shennongjia in Hubei, Jiyuan in Henan, Shihezi / Tiemenguan in Xinjiang) as independent OD nodes, reducing unmatched stop rate to `< 0.1%`.
- **4 Export Modes**:
  - `city` — Bidirectional city-to-city / province / nationwide OD matrices
  - `station` — Station-to-station directional schedules (retains intra-city multi-station pairs)
  - `station-city` — Station-to-city / province / nationwide directional schedules
  - `board` — Full-day arrival & departure station timetable board
- **Modern Desktop GUI (v4.1.0)**:
  - High-DPI Windows theme, 12306 **15-day presale quick date picker**, multi-day range batch export (`YYYY-MM-DD..YYYY-MM-DD`), and local GTFS archive version switcher.
- **Built-in Consistency Auditor**: Verifies 100% numeric equality across frequency matrix, shortest duration matrix, average duration matrix, trip details, and full stop sequences (`tools/check_rail_export.py`).

---

## 🏗 Architecture

```mermaid
flowchart LR
    A["Public GTFS Release\n(CC BY 4.0)"] -->|SHA-256 & Zip Check| B["Local Archive\n(gtfs_archiver.py)"]
    B --> C["CRTDS Parser & Validator\n(src/crtds + Pydantic)"]
    C -->|Valid Services| D["DuckDB Cleaning Layer\n(2026 Numbering + 340-City Map)"]
    C -->|Time-Backward Trips| E["Quarantine Sheet\n(隔离记录)"]
    D --> F["Excel Workbook Exporter\n(rail_export.py / station_export.py)"]
    E --> F
    F --> G["8-Sheet Audited .xlsx\n(OD Matrices + Full Timetables)"]
```

---

## 🚀 Quick Start

### Option 1: Standalone Windows Executable (No Python Required)

Download `高铁班次导出软件.exe` from the [Releases](https://github.com/Cuberskyleaf/china-hsr-timetable-exporter/releases) page and double-click to launch.

> **First-time launch tips**:
> - If Windows SmartScreen displays *"Windows protected your PC"* (unsigned open-source binary), click **More info → Run anyway**.
> - On first run with no local archive, the app automatically enables online fetching so clicking **Start Export** downloads the latest GTFS package directly (requires access to GitHub Releases).

### Option 2: Run from Source

**Prerequisites**: Python `3.12+` (Windows PowerShell recommended)

```powershell
# 1. Clone the repository
git clone https://github.com/Cuberskyleaf/china-hsr-timetable-exporter.git
cd china-hsr-timetable-exporter

# 2. Create virtual environment & install dependencies
python -m venv .venv-crtds
.\.venv-crtds\Scripts\python -m pip install -e ".[test]"

# 3. Launch the Desktop GUI
.\.venv-crtds\Scripts\python -X utf8 tools/rail_gui.py
```

---

## 💻 CLI Reference

```powershell
# Export nationwide EMU OD matrix & timetables (fetches latest GTFS if needed)
.\.venv-crtds\Scripts\python -X utf8 tools/rail_export.py --date 2026-12-31 --origin 全国 --dest 全国 --kind EMU

# Offline export using local verified GTFS archives
.\.venv-crtds\Scripts\python -X utf8 tools/rail_export.py --offline --date 2026-12-31 --origin 广东省 --dest 广东省 --kind EMU

# Pin a specific historical GTFS release tag
.\.venv-crtds\Scripts\python -X utf8 tools/rail_export.py --date 2026-12-25 --tag gtfs-20261225-083118 --origin 北京 --dest 上海 --kind G

# Station timetable board (all train types)
.\.venv-crtds\Scripts\python -X utf8 tools/rail_export.py --offline --mode board --date 2026-12-31 --origin 广州南 --kind ALL

# Audit exported Excel workbook consistency
.\.venv-crtds\Scripts\python -X utf8 tools/check_rail_export.py "2026-12-31_全国_全国_EMU_gtfs-20261226-081537.xlsx"
```

| Argument | Values / Example | Description |
|---|---|---|
| `--date` | `2026-12-31` | Target service date (`YYYY-MM-DD`, origin date for `city` mode) |
| `--mode` | `city` \| `station` \| `station-city` \| `board` | Export mode (default: `city`) |
| `--origin` | `全国` \| `广东省` \| `广州、深圳` \| `广州南` | Origin scope (cities, provinces, stations, or telecodes separated by `、`) |
| `--dest` | `全国` \| `北京市` \| `深圳北` | Destination scope (ignored in `board` mode) |
| `--kind` | `EMU` \| `G` \| `ALL` | Train prefix filter (default: `ALL` for `board`, `EMU` otherwise) |
| `--offline` | *(flag)* | Disable network access and use local verified archives only |
| `--tag` | `gtfs-20261226-081537` | Pin an exact GTFS release tag |

<details>
<summary><b>Build Windows EXE & Run Unit Tests</b></summary>

```powershell
# Rebuild standalone Windows GUI executable -> dist\高铁班次导出软件.exe
cmd /c "scripts\build_gtfs_app.bat"

# Run integrity unit tests
python -X utf8 -m unittest discover -s tests -v
```

</details>

---

## 📊 Output Schema

Each export produces a self-contained Excel workbook under `导出/GTFS/` with **8 sheets**:

| Sheet | Description |
|---|---|
| `使用说明` | Metadata, date/version provenance, SHA-256 hash, scope counts, and quality boundaries |
| `班次矩阵` | Directed city-by-city frequency matrix (rows = origin, columns = destination) |
| `最短时间_分钟` | Directed minimum travel time matrix (minutes) |
| `平均时间_分钟` | Directed equal-weighted average travel time matrix (minutes) |
| `车次明细` | Deduplicated OD trip records with departure/arrival stations, timestamps, and adcodes |
| `全程停站` | Full stop-by-stop timetable for all matched trains (including overnight dates) |
| `车站映射` | Complete station-to-city mapping table with administrative codes and evidence tags |
| `隔离记录` | Source trips quarantined due to upstream timetable anomalies (e.g., backward timestamps) |

---

## 📂 Project Structure

```text
├── src/crtds/               # Core GTFS parser, Pydantic models, DuckDB cleaning & validation
├── tools/                   # Exporter CLI, Desktop GUI, GTFS archiver, mapping & auditor
│   └── bundled_assets/      # Embedded 2025 admin divisions, station index & CC BY 4.0 license
├── railspider/              # Legacy low-frequency 12306 module (kept isolated for verification)
├── configs/                 # CRTDS YAML/JSON configurations
├── scripts/                 # Windows launcher & PyInstaller build scripts
├── tests/                   # Unit & data integrity regression tests
└── docs/                    # Architecture, data schema, quality & round-by-round notes
```

---

## 📜 Data Attribution & Disclaimer

- **Software License**: Released under the [MIT License](LICENSE).
- **Upstream Data Attribution**: Railway schedule archives are sourced from [wensimehrp/chinese-railway-gtfs](https://github.com/wensimehrp/chinese-railway-gtfs/releases) (wensimehrp & contributors) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- **Data Semantics**: GTFS represents **scheduled calendar timetables**, not real-time operations or ticket availability. Quarantined anomalies and unmatched stations are preserved transparently rather than silently fabricated.
- **Academic Use**: This toolkit is intended strictly for transport geography, urban studies, and open-data methodology research.
