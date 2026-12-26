# -*- coding: utf-8 -*-
"""12306 高铁班次数据采集（简化版）—— 交互式命令行入口（rich 界面）

按「城市对」采集 G/D/C 班次，断点续爬；城市对自动双向（北京-上海 与 上海-北京
都会采集并展示）；支持 城市对 / 省对 / 全国 三种选择方式。完成后输出单个 Excel：
  Sheet1  OD 班次矩阵（含合计，双向）
  Sheet2  车次明细（含采集日期、出发/到达城市）
  Sheet3  车次时刻表（含车站）
  Sheet4  票价表（可选）
文件命名：2026.8.10 北京-上海.xlsx / 2026.8.10 北京-全国.xlsx
"""
import os
import sys

# 支持直接以脚本方式运行（python railspider/cli.py）及 PyInstaller 打包
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import datetime
import json
import threading

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, TextColumn
from rich.prompt import Confirm, Prompt
from rich.table import Table

from railspider import matrix, provinces, stations, __version__
from railspider.config import DEFAULTS
from railspider.crawl import Crawler, build_city_tasks, union_cities
from railspider.db import TrainDB
from railspider.pipeline import collect, describe

console = Console()


def _fix_stdout():
    """Windows 下统一 UTF-8 输出，避免中文乱码（与 python -X utf8 一致）"""
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def load_config():
    path = os.path.abspath(os.path.join(DEFAULTS["db_path"], "..", "railspider_config.json"))
    cfg = dict(DEFAULTS)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fp:
            cfg.update(json.load(fp))
    return cfg


def choose_date():
    today = datetime.date.today()
    hi = today + datetime.timedelta(days=14)
    while True:
        s = Prompt.ask(f"请输入查询日期（预售期 {today} ~ {hi}，回车默认明天）").strip()
        if not s:
            return (today + datetime.timedelta(days=1)).isoformat()
        try:
            d = datetime.date.fromisoformat(s)
            if today <= d <= hi:
                return s
            console.print("[red]日期不在预售期内[/red]")
        except ValueError:
            console.print("[red]日期格式错误，应为 YYYY-MM-DD[/red]")


def choose_cities(index, label):
    """按城市名选择（逗号分隔多个；输入「全部」或直接回车 = 全部城市）"""
    names = sorted(index.city_names())
    console.print(f"[white]{label}城市（共 {len(names)} 个）："
                  f"输入城市名（逗号分隔多个），或输入「全部」[/white]")
    while True:
        s = Prompt.ask(f"{label}城市").strip().replace("，", ",")
        if not s or s in ("全部", "all", "ALL", "*"):
            return names
        picked, unknown = [], []
        for name in [x.strip() for x in s.split(",") if x.strip()]:
            (picked if name in names else unknown).append(name)
        if unknown:
            console.print(f"[yellow]未找到城市：{', '.join(unknown)}[/yellow]")
        if picked:
            return list(dict.fromkeys(picked))
        console.print("[red]没有有效城市名，请重试[/red]")


def choose_provinces(index, label):
    """按省份选择（逗号分隔多个；输入「全部」或直接回车 = 全部省份）"""
    names = provinces.province_names()
    console.print(f"[white]{label}省份（共 {len(names)} 个）："
                  f"输入省份名（逗号分隔多个），或输入「全部」[/white]")
    while True:
        s = Prompt.ask(f"{label}省份").strip().replace("，", ",")
        if not s or s in ("全部", "all", "ALL", "*"):
            return names
        picked, unknown = [], []
        for name in [x.strip() for x in s.split(",") if x.strip()]:
            (picked if name in names else unknown).append(name)
        if unknown:
            console.print(f"[yellow]未找到省份：{', '.join(unknown)}[/yellow]")
        if picked:
            return list(dict.fromkeys(picked))
        console.print("[red]没有有效省份名，请重试[/red]")


def cities_of_provinces(index, provs):
    """省份列表 -> 城市列表（省对模式展开；境外/特殊城市按省份映射归属）"""
    return sorted({c for c in index.city_names()
                   if provinces.province_of_city(c) in provs})


def _progress_bar(desc, total, color="green"):
    return Progress(
        TextColumn("[progress.description]{task.description}"),
        BarColumn(complete_style=color, finished_style="green"),
        TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
        TextColumn("{task.completed}/{task.total}"),
        console=console)


def _status(msg):
    console.print(f"[yellow]{msg}[/yellow]")


def run():
    _fix_stdout()
    if "--version" in sys.argv:
        console.print(f"高铁班次数据采集系统 {__version__}")
        return
    console.print(Panel(
        "12306 高铁班次数据采集（简化版）\n支持「城市对/省对/全国」选择；城市对自动双向采集"
        "（北京-上海 与 上海-北京）；采集 G/D/C 班次、车次时刻表与分席别票价；断点续爬；"
        "完成后输出单个 Excel",
        title="高铁班次采集", style="cyan", box=box.DOUBLE))

    cfg = load_config()

    console.print("[white]正在同步 12306 车站代码表...[/white]")
    try:
        index = stations.build_index(url=cfg["station_js_url"])
    except Exception as e:
        console.print(f"[red]车站代码表下载失败：{e}[/red]")
        return
    console.print(f"[green]车站 {len(index.stations)} 个，城市 {len(index.city_names())} 个[/green]")

    db = TrainDB(cfg["db_path"])
    db.save_stations(index.stations)

    crawler = Crawler(db, index, cfg)
    mode = Prompt.ask("选择采集方式", choices=["城市对", "省对", "全国"], default="城市对")
    date = choose_date()

    while True:
        if mode == "省对":
            from_provs = choose_provinces(index, "出发")
            to_provs = choose_provinces(index, "到达")
            from_cities = cities_of_provinces(index, from_provs)
            to_cities = cities_of_provinces(index, to_provs)
            from_label = "、".join(from_provs)
            to_label = "、".join(to_provs)
            console.print(f"[green]出发省份 {len(from_provs)} 个（城市 {len(from_cities)} 个），"
                          f"到达省份 {len(to_provs)} 个（城市 {len(to_cities)} 个）[/green]")
        elif mode == "全国":
            from_cities = choose_cities(index, "出发")
            to_cities = sorted(index.city_names())
            from_label = matrix.join_label(from_cities)
            to_label = "全国"
            console.print(f"[green]出发城市 {len(from_cities)} 个 → 到达：全国"
                          f"（{len(to_cities)} 个城市）[/green]")
        else:
            from_cities = choose_cities(index, "出发")
            to_cities = choose_cities(index, "到达")
            from_label = matrix.join_label(from_cities)
            to_label = matrix.join_label(to_cities)
            console.print(f"[green]出发城市 {len(from_cities)} 个，到达城市 {len(to_cities)} 个[/green]")

        # 城市对任务（自动双向，同城不计）
        tasks = build_city_tasks(from_cities, to_cities)
        if not tasks:
            console.print('同城不采集，请调整出发和到达范围。')
            continue
        if len(tasks) > 2000:
            console.print(f"[yellow]任务量较大（{len(tasks)} 个城市对，含双向），全国全量约需 1 天以上；"
                          "中途退出后重跑会自动续采[/yellow]")
        want_prices = Confirm.ask("是否采集分席别票价？（按车次×精确区段查询，量较大）", default=True)
        if not Confirm.ask(f"确认开始采集？共 {len(tasks)} 个城市对（双向，失败自动续采）", default=True):
            continue

        refresh = Confirm.ask("重新采集当前范围？（默认仅续采，上次成功快照会保留）", default=False)
        cancel_event = threading.Event()
        try:
            with _progress_bar("采集", len(tasks)) as prog:
                progress_id = prog.add_task("采集", total=len(tasks))

                def on_progress(phase, done, total, task=None, rows=None, err=None):
                    labels = {"corridor": "城市对", "stops": "时刻表", "prices": "票价"}
                    prog.update(progress_id, description=labels[phase], completed=done, total=total)
                    if err:
                        _status(f"{task}: {err}")

                result = collect(db, index, cfg, date, from_cities, to_cities,
                                 mode, want_prices, from_label, to_label, refresh,
                                 cancel_event, on_progress, _status)
            console.print(describe(result), markup=False)
        except Exception as exc:
            console.print(f"采集失败：{exc}", markup=False)
        if not Confirm.ask("是否开始新一轮采集？", default=False):
            break

    db.close()


if __name__ == "__main__":
    run()
