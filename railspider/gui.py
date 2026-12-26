# -*- coding: utf-8 -*-
"""12306 高铁班次数据采集（V3 简化版）—— 桌面图形界面入口（tkinter）

提供：日期下拉、城市对/省对/全国 三种选择方式、开始/停止采集、进度条与运行日志；
城市对自动双向采集（北京-上海 与 上海-北京），省对展示到地级市粒度；
采集完成后自动导出单个 Excel（如 2026.8.10 北京-上海.xlsx），也可对已有数据单独导出。
采集引擎、断点续爬与导出逻辑完全复用 railspider 包（命令行版仍可通过
高铁数据采集.bat 运行）。打包：PyInstaller --windowed（见 build_exe.bat）。
"""
import datetime
import json
import os
import queue
import sys
import threading

# 支持直接以脚本方式运行（python railspider/gui.py）及 PyInstaller 打包
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tkinter as tk
from tkinter import messagebox, ttk

from railspider import matrix, provinces, stations, __version__
from railspider.config import DEFAULTS
from railspider.crawl import Crawler, build_city_tasks, union_cities
from railspider.db import TrainDB
from railspider.pipeline import collect, describe, STATUS_TEXT


def _fix_stdout():
    """windowed 打包下 stdout/stderr 可能为 None，避免打印时报错；统一 UTF-8 输出"""
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if stream is None:
                continue
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _enable_dpi_awareness():
    """Windows 高分屏下让 tkinter 界面文字清晰"""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def load_config():
    path = os.path.abspath(os.path.join(DEFAULTS["db_path"], "..", "railspider_config.json"))
    cfg = dict(DEFAULTS)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fp:
            cfg.update(json.load(fp))
    return cfg


def presale_dates():
    today = datetime.date.today()
    return [(today + datetime.timedelta(days=i)).isoformat() for i in range(15)]


class CityPicker(ttk.LabelFrame):
    """出发/到达城市选择器：可搜索下拉 + 已选列表，支持添加/全部/清空/移除"""

    def __init__(self, master, title, on_change=None):
        super().__init__(master, text=title, padding=(8, 6))
        self.on_change = on_change
        self.selected = []    # 已选城市名（有序去重）
        self.available = []   # 全部可选城市名

        self.combo = ttk.Combobox(self, width=26)
        self.combo.bind("<Return>", lambda e: self.add_from_combo())
        self.combo.bind("<KP_Enter>", lambda e: self.add_from_combo())
        self.hint = ttk.Label(self, text="输入城市名（可逗号分隔多个）后回车或点添加",
                              foreground="#888888")
        self.listbox = tk.Listbox(self, height=8, selectmode=tk.EXTENDED,
                                  exportselection=False, activestyle="dotbox")
        sb = ttk.Scrollbar(self, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=sb.set)
        btn = ttk.Frame(self)
        self.add_btn = ttk.Button(btn, text="添加", width=6, command=self.add_from_combo)
        self.all_btn = ttk.Button(btn, text="全部", width=6, command=self.add_all)
        self.clear_btn = ttk.Button(btn, text="清空", width=6, command=self.clear)
        self.remove_btn = ttk.Button(btn, text="移除选中", command=self.remove_selected)

        self.combo.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 2))
        self.hint.grid(row=1, column=0, columnspan=4, sticky="w", pady=(0, 4))
        self.listbox.grid(row=2, column=0, columnspan=3, sticky="nsew", padx=(0, 4))
        sb.grid(row=2, column=3, sticky="ns")
        btn.grid(row=3, column=0, columnspan=4, sticky="w", pady=(6, 0))
        self.add_btn.pack(side="left", padx=(0, 4))
        self.all_btn.pack(side="left", padx=(0, 4))
        self.clear_btn.pack(side="left", padx=(0, 4))
        self.remove_btn.pack(side="left")
        self.columnconfigure(0, weight=1)

    # ---------- 外部接口 ----------
    def set_available(self, names):
        self.available = list(names)
        self.combo["values"] = sorted(names)
        # 车站表刷新后，保留仍然有效的已选城市
        self.selected = [c for c in self.selected if c in self.available]
        self._refresh()

    def add_names(self, names):
        for n in names:
            n = n.strip()
            if n and n in self.available and n not in self.selected:
                self.selected.append(n)
        self.combo.set("")
        self._refresh()

    # ---------- 按钮动作 ----------
    def add_from_combo(self):
        text = self.combo.get()
        if not text.strip():
            return
        names = [x.strip() for x in text.replace("，", ",").split(",") if x.strip()]
        unknown = [n for n in names if n not in self.available]
        if unknown:
            messagebox.showwarning("提示", "未找到城市：" + "、".join(unknown))
        self.add_names(names)

    def add_all(self):
        self.selected = list(self.available)
        self._refresh()

    def clear(self):
        self.selected = []
        self._refresh()

    def remove_selected(self):
        sel = self.listbox.curselection()
        if not sel:
            messagebox.showinfo("提示", "请先在列表中选中要移除的城市")
            return
        for i in reversed(sel):
            del self.selected[i]
        self._refresh()

    # ---------- 内部 ----------
    def _refresh(self):
        self.listbox.delete(0, tk.END)
        for c in self.selected:
            self.listbox.insert(tk.END, c)
        if self.on_change:
            self.on_change()


class App:
    def __init__(self, root, cfg):
        self.root = root
        self.cfg = cfg
        self.db = TrainDB(cfg["db_path"])
        self.index = None
        self._busy = False
        self.cancel_event = None
        self._close_after_done = False
        self._destroyed = False
        self._events = queue.Queue()

        root.title(f"高铁班次数据采集（12306） v{__version__}")
        root.minsize(880, 660)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        main = ttk.Frame(root, padding=12)
        main.pack(fill="both", expand=True)

        # ---------- 日期选择 ----------
        date_row = ttk.Frame(main)
        date_row.pack(fill="x", pady=(0, 8))
        ttk.Label(date_row, text="查询日期：").pack(side="left")
        self.date_var = tk.StringVar()
        self.date_combo = ttk.Combobox(date_row, textvariable=self.date_var,
                                       state="readonly", width=28)
        self.date_combo.pack(side="left", padx=(0, 8))
        self.date_combo.bind("<<ComboboxSelected>>", lambda e: self._on_date_change())
        self.date_info = ttk.Label(date_row, text="", foreground="#1F6E43")
        self.date_info.pack(side="left")

        dates = presale_dates()
        try:
            db_dates = [d["date"] for d in self.db.dates_with_data()]
        except Exception:
            db_dates = []
        self._dates = list(dict.fromkeys(db_dates + dates))  # 已有数据日期优先展示
        self.date_combo["values"] = self._dates
        default = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
        self.date_var.set(default if default in self._dates else (self._dates[0] if self._dates else ""))
        self._on_date_change()

        # ---------- 选择方式（城市对 / 省对）+ 价格选项 ----------
        mode_row = ttk.Frame(main)
        mode_row.pack(fill="x", pady=(0, 6))
        ttk.Label(mode_row, text="选择方式：").pack(side="left")
        self.mode_var = tk.StringVar(value="城市对")
        ttk.Radiobutton(mode_row, text="城市对", value="城市对", variable=self.mode_var,
                        command=self._on_mode_change).pack(side="left", padx=(0, 12))
        ttk.Radiobutton(mode_row, text="省对", value="省对", variable=self.mode_var,
                        command=self._on_mode_change).pack(side="left", padx=(0, 12))
        ttk.Radiobutton(mode_row, text="全国", value="全国", variable=self.mode_var,
                        command=self._on_mode_change).pack(side="left", padx=(0, 24))
        self.price_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(mode_row, text="采集分席别票价（阶段3）",
                        variable=self.price_var).pack(side="left")

        self.refresh_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(mode_row, text="重新采集当前范围", variable=self.refresh_var).pack(side="left", padx=(12, 0))

        # ---------- 城市 / 省份选择（按模式切换显示） ----------
        sel_box = ttk.Frame(main)
        sel_box.pack(fill="both", expand=True, pady=(0, 8))
        self.city_row = ttk.Frame(sel_box)
        self.from_picker = CityPicker(self.city_row, "出发城市", on_change=self._on_selection_change)
        self.to_picker = CityPicker(self.city_row, "到达城市", on_change=self._on_selection_change)
        self.from_picker.pack(side="left", fill="both", expand=True, padx=(0, 8))
        self.to_picker.pack(side="left", fill="both", expand=True)
        self.prov_row = ttk.Frame(sel_box)
        self.from_prov_picker = CityPicker(self.prov_row, "出发省份", on_change=self._on_selection_change)
        self.to_prov_picker = CityPicker(self.prov_row, "到达省份", on_change=self._on_selection_change)
        self.from_prov_picker.pack(side="left", fill="both", expand=True, padx=(0, 8))
        self.to_prov_picker.pack(side="left", fill="both", expand=True)
        self.to_nation_label = ttk.Label(self.city_row, text="到达：全国（全部城市，自动双向）",
                                         font=("", 12, "bold"), foreground="#1F4E79")
        self._on_mode_change()

        # ---------- 操作按钮 ----------
        btn_row = ttk.Frame(main)
        btn_row.pack(fill="x", pady=(0, 8))
        self.start_btn = ttk.Button(btn_row, text="开始采集", command=self.start_collect)
        self.stop_btn = ttk.Button(btn_row, text="停止", command=self.stop, state="disabled")
        self.export_btn = ttk.Button(btn_row, text="仅导出 Excel（不采集）", command=self.export_only)
        self.open_btn = ttk.Button(btn_row, text="打开导出目录", command=self.open_export_dir)
        self.start_btn.pack(side="left", padx=(0, 6))
        self.stop_btn.pack(side="left", padx=(0, 6))
        self.export_btn.pack(side="left", padx=(0, 6))
        self.open_btn.pack(side="left")

        # ---------- 进度 ----------
        prog_row = ttk.Frame(main)
        prog_row.pack(fill="x", pady=(0, 4))
        self.progress = ttk.Progressbar(prog_row, mode="determinate", maximum=1, value=0)
        self.progress.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.progress_label = ttk.Label(prog_row, text="", width=14, anchor="e")
        self.progress_label.pack(side="left")

        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(main, textvariable=self.status_var, anchor="w").pack(fill="x", pady=(0, 6))

        # ---------- 运行日志 ----------
        log_frame = ttk.LabelFrame(main, text="运行日志", padding=(6, 4))
        log_frame.pack(fill="both", expand=True)
        self.log_text = tk.Text(log_frame, height=10, wrap="word", state="disabled")
        log_sb = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_sb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_sb.pack(side="right", fill="y")

        self._load_stations()

    # ---------- 车站表加载（本地缓存 + 后台刷新） ----------
    def _load_stations(self):
        try:
            db_stations = self.db.load_stations()
        except Exception as e:
            self._log(f"读取本地车站表失败：{e}")
            db_stations = []
        if db_stations:
            self.index = stations.StationIndex(db_stations)
            self._populate_cities()
            self._log(f"已从本地数据库加载车站表（车站 {len(db_stations)} 个），正在后台刷新最新表…")
        else:
            self._log("正在下载 12306 车站代码表…")
        threading.Thread(target=self._fetch_stations, daemon=True).start()

    def _post(self, fn):
        """后台线程安全地回到主线程执行 UI 更新（窗口已关闭时静默忽略）"""
        if self._destroyed:
            return
        try:
            self.root.after(0, fn)
        except RuntimeError:
            pass

    def _fetch_stations(self):
        try:
            idx = stations.build_index(url=self.cfg["station_js_url"])
            self._post(lambda: self._on_stations_ready(idx, True))
        except Exception as e:
            self._post(lambda: self._on_stations_error(str(e)))

    def _on_stations_ready(self, idx, downloaded):
        if self._destroyed:
            return
        self.index = idx
        try:
            self.db.save_stations(idx.stations)
        except Exception:
            pass
        self._populate_cities()
        if downloaded:
            self._log(f"车站代码表已同步：车站 {len(idx.stations)} 个，城市 {len(idx.city_names())} 个")

    def _on_stations_error(self, err):
        if self.index is None:
            self._log(f"车站代码表下载失败：{err}（本地也没有可用车站表）")
            messagebox.showerror("错误", f"车站代码表下载失败，且本地无可用车站表：\n{err}")
        else:
            self._log(f"车站代码表刷新失败，继续使用本地缓存：{err}")

    def _populate_cities(self):
        names = sorted(self.index.city_names())
        self.from_picker.set_available(names)
        self.to_picker.set_available(names)
        self.from_prov_picker.set_available(provinces.province_names())
        self.to_prov_picker.set_available(provinces.province_names())
        if not self.from_picker.selected:
            self.from_picker.add_names(["北京"])
        if not self.to_picker.selected:
            self.to_picker.add_names(["上海"])
        self._on_selection_change()

    # ---------- 界面联动 ----------
    def _on_mode_change(self):
        """城市对 / 省对 / 全国 选择面板切换"""
        mode = self.mode_var.get()
        if mode == "省对":
            self.city_row.pack_forget()
            self.prov_row.pack(fill="both", expand=True)
        else:
            self.prov_row.pack_forget()
            self.city_row.pack(fill="both", expand=True)
            if mode == "全国":
                self.to_picker.pack_forget()
                self.to_nation_label.pack(side="left", fill="both", expand=True)
            else:
                self.to_nation_label.pack_forget()
                self.to_picker.pack(side="left", fill="both", expand=True)
        self._on_selection_change()

    def _cities_of_provinces(self, provs):
        """省对模式：省份列表展开为城市列表（境外/特殊城市按省份映射归属）"""
        return sorted({c for c in self.index.city_names()
                       if provinces.province_of_city(c) in provs})

    def _on_date_change(self):
        date = self.date_var.get()
        try:
            s = self.db.date_summary(date)
            self.date_info.config(
                text=f"该日期已有：区段 {s['corridor_rows']} · 车次 {s['trains']} · 停靠站 {s['stops']}")
        except Exception:
            self.date_info.config(text="")

    def _on_selection_change(self):
        if self._busy or self.index is None:
            return
        mode = self.mode_var.get()
        if mode == "省对":
            fp, tp = self.from_prov_picker, self.to_prov_picker
            n = len(build_city_tasks(self._cities_of_provinces(fp.selected),
                                     self._cities_of_provinces(tp.selected)))
            self.status_var.set(
                f"（省对）已选 出发省份 {len(fp.selected)} · 到达省份 {len(tp.selected)}"
                f" → 城市对任务 {n} 个（自动双向，同城不计，失败自动续采）")
        elif mode == "全国":
            fp = self.from_picker
            n = len(build_city_tasks(fp.selected, sorted(self.index.city_names())))
            self.status_var.set(
                f"（全国）已选 出发 {len(fp.selected)} 城 → 全国"
                f" 任务 {n} 个（自动双向，同城不计，失败自动续采）")
        else:
            fp, tp = self.from_picker, self.to_picker
            n = len(build_city_tasks(fp.selected, tp.selected))
            self.status_var.set(
                f"（城市对）已选 出发 {len(fp.selected)} 城 · 到达 {len(tp.selected)} 城"
                f" → 城市对任务 {n} 个（自动双向，同城不计，失败自动续采）")

    # ---------- 采集 ----------
    def start_collect(self):
        if self._busy:
            return
        date = self.date_var.get()
        if not date:
            messagebox.showwarning("提示", "请先选择查询日期")
            return
        if self.index is None:
            messagebox.showwarning("提示", "车站表尚未加载完成，请稍候再试")
            return
        mode = self.mode_var.get()
        want_prices = self.price_var.get()
        if mode == "省对":
            from_provs = self.from_prov_picker.selected[:]
            to_provs = self.to_prov_picker.selected[:]
            if not from_provs or not to_provs:
                messagebox.showwarning("提示", "请先选择出发省份和到达省份")
                return
            from_cities = self._cities_of_provinces(from_provs)
            to_cities = self._cities_of_provinces(to_provs)
            from_label = "、".join(from_provs)
            to_label = "、".join(to_provs)
            scope_text = (f"出发省份 {len(from_provs)} 个（城市 {len(from_cities)}）→ "
                          f"到达省份 {len(to_provs)} 个（城市 {len(to_cities)}）")
        elif mode == "全国":
            from_cities = self.from_picker.selected[:]
            if not from_cities:
                messagebox.showwarning("提示", "请先选择出发城市")
                return
            to_cities = sorted(self.index.city_names())
            from_label = matrix.join_label(from_cities)
            to_label = "全国"
            scope_text = f"出发 {len(from_cities)} 城 → 全国（{len(to_cities)} 城）"
        else:
            from_cities = self.from_picker.selected[:]
            to_cities = self.to_picker.selected[:]
            if not from_cities or not to_cities:
                messagebox.showwarning("提示", "请先选择出发城市和到达城市")
                return
            from_label = matrix.join_label(from_cities)
            to_label = matrix.join_label(to_cities)
            scope_text = f"出发 {len(from_cities)} 城 → 到达 {len(to_cities)} 城"
        tasks = build_city_tasks(from_cities, to_cities)
        if not tasks:
            messagebox.showwarning("提示", "出发与到达完全相同（同城不采集），请调整选择")
            return
        if len(tasks) > 2000:
            if not messagebox.askyesno(
                    "确认", f"共 {len(tasks)} 个城市对（自动双向），全国全量约需 1 天以上。\n"
                            "支持断点续爬，可随时停止；确认开始？"):
                return
        self.cancel_event = threading.Event()
        self._set_busy(True)
        self.progress.configure(maximum=1, value=0)
        self.progress_label.config(text="")
        self._log(f"开始采集（{mode}）：{date}，{scope_text}，共 {len(tasks)} 个城市对（自动双向）"
                  + ("，含分席别票价" if want_prices else ""))
        threading.Thread(target=self._collect_worker,
                         args=(date, from_cities, to_cities, tasks, mode, want_prices,
                               from_label, to_label, self.refresh_var.get()),
                         daemon=True).start()
        self._poll()

    def _collect_worker(self, date, from_cities, to_cities, tasks, mode="城市对", want_prices=True,
                        from_label=None, to_label=None, refresh=False):
        try:
            def on_progress(phase, done, total, task=None, rows=None, err=None):
                self._events.put(("progress", done, total))
                if err:
                    self._events.put(("log", f"{task}: {err}"))

            result = collect(self.db, self.index, self.cfg, date, from_cities, to_cities,
                             mode, want_prices, from_label, to_label, refresh,
                             self.cancel_event, on_progress,
                             lambda text: self._events.put(("phase", text)))
            self._events.put(("done", result["status"] != "failed", describe(result),
                              result["path"], STATUS_TEXT[result["status"]]))
        except Exception as exc:
            self._events.put(("done", False, f"采集失败：{exc}", None, "失败"))

    def stop(self):
        if self._busy and self.cancel_event is not None:
            self.cancel_event.set()
            self.stop_btn.configure(state="disabled")
            self._log("正在停止…（已完成任务已保存，重跑会自动续采）")

    # ---------- 仅导出 ----------
    def export_only(self):
        if self._busy:
            return
        date = self.date_var.get()
        if not date:
            messagebox.showwarning("提示", "请先选择日期")
            return
        if self.index is None:
            messagebox.showwarning("提示", "车站表尚未加载完成，请稍候再试")
            return
        mode = self.mode_var.get()
        if mode == "省对":
            from_provs = self.from_prov_picker.selected[:]
            to_provs = self.to_prov_picker.selected[:]
            if not from_provs or not to_provs:
                messagebox.showwarning("提示", "请先选择出发省份和到达省份")
                return
            from_cities = self._cities_of_provinces(from_provs)
            to_cities = self._cities_of_provinces(to_provs)
            from_label = "、".join(from_provs)
            to_label = "、".join(to_provs)
        elif mode == "全国":
            from_cities = self.from_picker.selected[:]
            if not from_cities:
                messagebox.showwarning("提示", "请先选择出发城市")
                return
            to_cities = sorted(self.index.city_names())
            from_label = matrix.join_label(from_cities)
            to_label = "全国"
        else:
            from_cities = self.from_picker.selected[:]
            to_cities = self.to_picker.selected[:]
            if not from_cities or not to_cities:
                messagebox.showwarning("提示", "请先选择出发城市和到达城市")
                return
            from_label = matrix.join_label(from_cities)
            to_label = matrix.join_label(to_cities)
        self._set_busy(True)
        self.progress.configure(maximum=1, value=1)
        self.progress_label.config(text="导出中")
        threading.Thread(target=self._export_worker,
                         args=(date, from_cities, to_cities, mode, from_label, to_label, self.price_var.get()),
                         daemon=True).start()
        self._poll()

    def _export_worker(self, date, from_cities, to_cities, mode="城市对",
                       from_label=None, to_label=None, want_prices=True):
        try:
            self._events.put(("phase", "正在导出 Excel…"))
            path = matrix.export_city_excel(
                self.db, date, from_cities, to_cities,
                self.cfg["train_classes"], self.cfg["export_dir"], mode=mode,
                from_label=from_label, to_label=to_label, want_prices=want_prices)
            self._events.put(("export_done", True, f"导出完成：{path}", path))
        except Exception as e:
            self._events.put(("export_done", False, f"导出失败：{e}", None))

    # ---------- 其他 ----------
    def open_export_dir(self):
        path = self.cfg["export_dir"]
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)
        except Exception as e:
            messagebox.showerror("错误", f"无法打开导出目录：{e}")

    def _set_busy(self, busy):
        self._busy = busy
        state = "disabled" if busy else "normal"
        self.start_btn.configure(state=state)
        self.export_btn.configure(state=state)
        self.stop_btn.configure(state="normal" if busy else "disabled")

    def _log(self, msg):
        self.log_text.configure(state="normal")
        self.log_text.insert(tk.END, f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}\n")
        self.log_text.see(tk.END)
        self.log_text.configure(state="disabled")

    # ---------- 事件循环 ----------
    def _poll(self):
        try:
            while True:
                self._handle_event(self._events.get_nowait())
        except queue.Empty:
            pass
        if self._busy:
            self.root.after(100, self._poll)

    def _handle_event(self, ev):
        kind = ev[0]
        if kind == "log":
            self._log(ev[1])
        elif kind == "phase":
            self.status_var.set(ev[1])
            self._log(ev[1])
        elif kind == "progress":
            done, total = ev[1], ev[2]
            self.progress.configure(maximum=max(total, 1), value=done)
            self.progress_label.config(text=f"{done}/{total}")
        elif kind in ("done", "export_done"):
            ok, msg, path = ev[1], ev[2], ev[3]
            self._set_busy(False)
            self.progress_label.config(text="")
            if ok:
                self._log(msg)
                completion = ev[4] if len(ev) > 4 else "导出完成"
                self.status_var.set(completion)
                if path and messagebox.askyesno(completion, f"{msg}\n\n是否打开所在文件夹？"):
                    try:
                        os.startfile(os.path.dirname(path))
                    except Exception:
                        pass
            else:
                self._log(msg)
                self.status_var.set("失败")
                messagebox.showerror("错误", msg)
            if self._close_after_done:
                self._shutdown()

    # ---------- 关闭 ----------
    def on_close(self):
        if self._busy:
            if messagebox.askyesno("确认", "采集正在进行，停止并退出？\n已完成的任务已保存，重跑会自动续采。"):
                self._close_after_done = True
                if self.cancel_event is not None:
                    self.cancel_event.set()
                self.stop_btn.configure(state="disabled")
            return
        self._shutdown()

    def _shutdown(self):
        self._destroyed = True
        try:
            self.db.close()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass


def run():
    _fix_stdout()
    if '--self-test' in sys.argv:
        from railspider.selfcheck import run as selfcheck
        position = sys.argv.index('--self-test')
        if position + 1 >= len(sys.argv):
            raise SystemExit('--self-test requires a JSON output path')
        raise SystemExit(selfcheck(sys.argv[position + 1]))
    if "--version" in sys.argv:
        text = f"高铁班次数据采集系统 {__version__}"
        try:
            print(text)
        except Exception:
            pass
        try:
            r = tk.Tk()
            r.withdraw()
            messagebox.showinfo("版本", text)
            r.destroy()
        except Exception:
            pass
        return
    cfg = load_config()
    _enable_dpi_awareness()
    root = tk.Tk()
    App(root, cfg)
    root.mainloop()


if __name__ == "__main__":
    run()
