# -*- coding: utf-8 -*-
"""高铁班次查询与导出桌面软件（基于免费开源 GTFS，CC BY 4.0）"""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import datetime as dt
import io
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

APP_TITLE = "全国高铁班次查询与导出软件"
APP_VERSION = "4.2.0 (GTFS + 340城 + DuckDB)"
PRESALE_DAYS = 15  # 12306 现行最长预售期：15天（含当天）

# Ensure tools/ and src/ are importable in both dev and frozen modes
if not getattr(sys, "frozen", False):
    _ROOT = Path(__file__).resolve().parents[1]
    for _p in (str(_ROOT / "tools"), str(_ROOT / "src")):
        if _p not in sys.path:
            sys.path.insert(0, _p)

import build_hsr_db
import gtfs_archiver
import rail_export

# 现代高铁蓝配色体系
PALETTE = {
    "bg": "#EEF2F7",            # 主画布浅灰蓝
    "card": "#FFFFFF",          # 卡片纯白
    "border": "#D5DFEC",        # 卡片细边框
    "banner": "#0F2942",        # 顶部深高铁蓝
    "banner_sub": "#A8C5E2",    # 顶部副标题浅蓝
    "badge_bg": "#1D4ED8",      # 版本徽章蓝
    "accent": "#1668DC",        # 主操作高铁蓝
    "accent_hover": "#0F52BA",  # 主操作悬停
    "teal": "#0F766E",          # 归档青绿
    "teal_hover": "#0D5E57",
    "chip_bg": "#EBF3FF",       # 快捷胶囊浅蓝底
    "chip_hover": "#D6E7FF",
    "chip_fg": "#1557B0",
    "sec_bg": "#F1F5F9",        # 次级按钮底
    "sec_hover": "#E2E8F0",
    "sec_fg": "#1E293B",
    "text": "#1E293B",          # 正文深石板灰
    "muted": "#5B6B7F",         # 辅助说明文字
    "title": "#143456",         # 卡片标题深蓝
    "log_bg": "#0F172A",        # 暗色日志背景
    "log_fg": "#E2E8F0",        # 暗色日志文字
    "status_bg": "#E4EBF3",     # 底部状态栏
}

WEEKDAYS_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _enable_high_dpi() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class QueueWriter(io.TextIOBase):
    def __init__(self, q: queue.Queue):
        self.q = q

    def write(self, s: str) -> int:
        if s:
            self.q.put(("log", s))
        return len(s)

    def flush(self) -> None:
        pass


class FlatButton(tk.Button):
    """扁平化现代按钮，支持悬停变色与禁用态。"""

    def __init__(
        self,
        master,
        text: str,
        command=None,
        bg: str = PALETTE["sec_bg"],
        hover_bg: str = PALETTE["sec_hover"],
        fg: str = PALETTE["sec_fg"],
        font=("Microsoft YaHei UI", 9),
        padx: int = 12,
        pady: int = 5,
        border: str | None = None,
        **kwargs,
    ) -> None:
        self._bg = bg
        self._hover_bg = hover_bg
        self._disabled_bg = "#CBD5E1"
        self._fg = fg
        super().__init__(
            master,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=hover_bg,
            activeforeground=fg,
            disabledforeground="#64748B",
            font=font,
            relief=tk.FLAT,
            bd=0,
            padx=padx,
            pady=pady,
            cursor="hand2",
            highlightthickness=1 if border else 0,
            highlightbackground=border or bg,
            highlightcolor=border or bg,
            **kwargs,
        )
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)

    def _on_enter(self, _e=None) -> None:
        if str(self["state"]) != tk.DISABLED:
            self.config(bg=self._hover_bg)

    def _on_leave(self, _e=None) -> None:
        if str(self["state"]) != tk.DISABLED:
            self.config(bg=self._bg)

    def set_enabled(self, enabled: bool) -> None:
        self.config(
            state=tk.NORMAL if enabled else tk.DISABLED,
            bg=self._bg if enabled else self._disabled_bg,
            cursor="hand2" if enabled else "arrow",
        )


class RailExportApp(tk.Tk):
    MODES = [
        ("city", "1 · 城市双向（城市对 / 省内 / 省对省 / 全国 340 城含省直辖县级行政区与香港）"),
        ("station", "2 · 站到站（单站或多站之间，保留同城不同站）"),
        ("station-city", "3 · 站到城市（指定车站出发至目标城市 / 省 / 全国）"),
        ("board", "4 · 本站时刻表（指定车站当日全部到达与出发车次）"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.title(f"{APP_TITLE}  v{APP_VERSION}")
        self.geometry("920x760")
        self.minsize(840, 680)
        self.configure(bg=PALETTE["bg"])

        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self.last_output: Path | None = None
        self._presale_map: dict[str, str] = {}

        self._configure_ttk_styles()
        self._build_ui()
        self._refresh_archive_status()
        self.after(120, self._poll_queue)

    def _configure_ttk_styles(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass

        style.configure("TCombobox", fieldbackground="#FFFFFF", background="#E2E8F0", padding=4)
        style.configure(
            "Rail.Horizontal.TProgressbar",
            troughcolor="#DCE4EE",
            background=PALETTE["accent"],
            bordercolor="#DCE4EE",
            lightcolor=PALETTE["accent"],
            darkcolor=PALETTE["accent"],
            thickness=6,
        )

    def _make_card(self, parent, title: str, right_widget_cb=None) -> tk.Frame:
        outer = tk.Frame(
            parent,
            bg=PALETTE["card"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
        )
        outer.pack(fill=tk.X, pady=(0, 10))

        hdr = tk.Frame(outer, bg=PALETTE["card"])
        hdr.pack(fill=tk.X, padx=14, pady=(10, 6))
        tk.Frame(hdr, bg=PALETTE["accent"], width=4, height=16).pack(side=tk.LEFT, padx=(0, 8))
        tk.Label(
            hdr,
            text=title,
            bg=PALETTE["card"],
            fg=PALETTE["title"],
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side=tk.LEFT)
        if right_widget_cb:
            right_widget_cb(hdr)

        body = tk.Frame(outer, bg=PALETTE["card"])
        body.pack(fill=tk.BOTH, expand=True, padx=14, pady=(0, 12))
        return body

    def _build_ui(self) -> None:
        # 顶部品牌深蓝 Banner
        banner = tk.Frame(self, bg=PALETTE["banner"], padx=18, pady=14)
        banner.pack(fill=tk.X)

        left_b = tk.Frame(banner, bg=PALETTE["banner"])
        left_b.pack(side=tk.LEFT, fill=tk.X, expand=True)
        tk.Label(
            left_b,
            text=f"🚄  {APP_TITLE}",
            bg=PALETTE["banner"],
            fg="#FFFFFF",
            font=("Microsoft YaHei UI", 15, "bold"),
        ).pack(anchor=tk.W)
        tk.Label(
            left_b,
            text="免费开源中国铁路 GTFS (CC BY 4.0) · 2026 改号适配 · 覆盖全国 340 个城市节点（含省直辖县级行政区）",
            bg=PALETTE["banner"],
            fg=PALETTE["banner_sub"],
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor=tk.W, pady=(3, 0))

        right_b = tk.Frame(banner, bg=PALETTE["banner"])
        right_b.pack(side=tk.RIGHT, anchor=tk.N)
        tk.Label(
            right_b,
            text=f"v{APP_VERSION.split()[0]}",
            bg=PALETTE["badge_bg"],
            fg="#FFFFFF",
            font=("Microsoft YaHei UI", 9, "bold"),
            padx=10,
            pady=3,
        ).pack(anchor=tk.E)

        # 主内容区
        main = tk.Frame(self, bg=PALETTE["bg"], padx=14, pady=12)
        main.pack(fill=tk.BOTH, expand=True)

        # 卡片 1：查询与导出模式
        mode_body = self._make_card(main, "查询与导出模式")
        self.mode_var = tk.StringVar(value="city")
        for idx, (val, label) in enumerate(self.MODES):
            rb = tk.Radiobutton(
                mode_body,
                text=label,
                value=val,
                variable=self.mode_var,
                command=self._on_mode_change,
                bg=PALETTE["card"],
                activebackground=PALETTE["card"],
                fg=PALETTE["text"],
                selectcolor="#FFFFFF",
                font=("Microsoft YaHei UI", 9),
                anchor=tk.W,
                cursor="hand2",
            )
            rb.grid(row=idx // 2, column=idx % 2, sticky=tk.W, padx=(0, 18), pady=2)
        mode_body.columnconfigure(0, weight=1)
        mode_body.columnconfigure(1, weight=1)

        # 卡片 2：查询参数设置
        param_body = self._make_card(main, "查询参数设置（支持 12306 最长 15 天预售期快捷选日）")
        param_body.columnconfigure(1, weight=1)
        param_body.columnconfigure(3, weight=1)

        today = dt.date.today()

        # Row 0: 目标日期 + 12306 15天预售期快捷按钮 + 15天速选下拉
        tk.Label(
            param_body, text="目标日期:", bg=PALETTE["card"], fg=PALETTE["text"], font=("Microsoft YaHei UI", 9, "bold")
        ).grid(row=0, column=0, sticky=tk.W, pady=5, padx=(0, 8))

        date_row = tk.Frame(param_body, bg=PALETTE["card"])
        date_row.grid(row=0, column=1, columnspan=3, sticky=tk.EW, pady=5)

        self.date_var = tk.StringVar(value=today.isoformat())
        date_entry = tk.Entry(
            date_row,
            textvariable=self.date_var,
            width=18,
            font=("Consolas", 10),
            relief=tk.SOLID,
            bd=1,
            highlightthickness=1,
            highlightbackground="#CBD5E1",
            highlightcolor=PALETTE["accent"],
        )
        date_entry.pack(side=tk.LEFT, ipady=3)

        # 快捷日期按钮（按 12306 预售期 15 天）
        quick_dates = [
            ("今天", 0),
            ("明天", 1),
            ("7天后", 6),
            ("15日预售末(+14天)", PRESALE_DAYS - 1),
        ]
        for label, offset in quick_dates:
            target_d = (today + dt.timedelta(days=offset)).isoformat()
            FlatButton(
                date_row,
                text=label,
                command=lambda v=target_d: self._set_date(v),
                bg=PALETTE["chip_bg"],
                hover_bg=PALETTE["chip_hover"],
                fg=PALETTE["chip_fg"],
                font=("Microsoft YaHei UI", 8),
                padx=8,
                pady=3,
            ).pack(side=tk.LEFT, padx=(6, 0))

        # 未来15天预售期下拉速选
        tk.Label(
            date_row, text="15天预售速选:", bg=PALETTE["card"], fg=PALETTE["muted"], font=("Microsoft YaHei UI", 8)
        ).pack(side=tk.LEFT, padx=(12, 4))

        presale_values = []
        for i in range(PRESALE_DAYS):
            d_obj = today + dt.timedelta(days=i)
            wd = WEEKDAYS_CN[d_obj.weekday()]
            suffix = "今天" if i == 0 else ("明天" if i == 1 else f"第{i + 1}天")
            disp = f"{d_obj.isoformat()} ({wd}·{suffix})"
            presale_values.append(disp)
            self._presale_map[disp] = d_obj.isoformat()

        self.presale_cb = ttk.Combobox(
            date_row,
            state="readonly",
            values=presale_values,
            width=22,
            font=("Microsoft YaHei UI", 8),
        )
        self.presale_cb.current(0)
        self.presale_cb.bind("<<ComboboxSelected>>", self._on_presale_select)
        self.presale_cb.pack(side=tk.LEFT)

        # Row 1: 车型口径 + GTFS 版本选择
        tk.Label(
            param_body, text="车型口径:", bg=PALETTE["card"], fg=PALETTE["text"], font=("Microsoft YaHei UI", 9, "bold")
        ).grid(row=1, column=0, sticky=tk.W, pady=5, padx=(0, 8))

        self.kind_cb = ttk.Combobox(
            param_body,
            state="readonly",
            values=[
                "EMU (动车组: 12-28前G/D/C, 12-28起G/T/K/D/C)",
                "ALL (全部列车)",
                "G (仅G字头)",
            ],
            font=("Microsoft YaHei UI", 9),
        )
        self.kind_cb.current(0)
        self.kind_cb.grid(row=1, column=1, sticky=tk.EW, pady=5, padx=(0, 14))

        tk.Label(
            param_body, text="GTFS版本:", bg=PALETTE["card"], fg=PALETTE["text"], font=("Microsoft YaHei UI", 9, "bold")
        ).grid(row=1, column=2, sticky=tk.W, pady=5, padx=(0, 8))

        self.tag_cb = ttk.Combobox(param_body, state="readonly", values=["自动匹配最近版本"], font=("Microsoft YaHei UI", 9))
        self.tag_cb.current(0)
        self.tag_cb.grid(row=1, column=3, sticky=tk.EW, pady=5)

        # Row 2: 出发范围 + 互换按钮 + 到达范围
        self.origin_label = tk.Label(
            param_body, text="出发城市:", bg=PALETTE["card"], fg=PALETTE["text"], font=("Microsoft YaHei UI", 9, "bold")
        )
        self.origin_label.grid(row=2, column=0, sticky=tk.W, pady=5, padx=(0, 8))

        od_row = tk.Frame(param_body, bg=PALETTE["card"])
        od_row.grid(row=2, column=1, columnspan=3, sticky=tk.EW, pady=5)
        od_row.columnconfigure(0, weight=1)
        od_row.columnconfigure(3, weight=1)

        self.origin_var = tk.StringVar(value="全国")
        tk.Entry(
            od_row,
            textvariable=self.origin_var,
            font=("Microsoft YaHei UI", 9),
            relief=tk.SOLID,
            bd=1,
            highlightthickness=1,
            highlightbackground="#CBD5E1",
            highlightcolor=PALETTE["accent"],
        ).grid(row=0, column=0, sticky=tk.EW, ipady=3)

        self.btn_swap = FlatButton(
            od_row,
            text="⇄ 互换",
            command=self._swap_od,
            bg=PALETTE["sec_bg"],
            hover_bg=PALETTE["sec_hover"],
            fg=PALETTE["sec_fg"],
            font=("Microsoft YaHei UI", 8),
            padx=8,
            pady=3,
            border="#CBD5E1",
        )
        self.btn_swap.grid(row=0, column=1, padx=10)

        self.dest_label = tk.Label(
            od_row, text="到达城市:", bg=PALETTE["card"], fg=PALETTE["text"], font=("Microsoft YaHei UI", 9, "bold")
        )
        self.dest_label.grid(row=0, column=2, sticky=tk.W, padx=(0, 8))

        self.dest_var = tk.StringVar(value="全国")
        self.dest_entry = tk.Entry(
            od_row,
            textvariable=self.dest_var,
            font=("Microsoft YaHei UI", 9),
            relief=tk.SOLID,
            bd=1,
            highlightthickness=1,
            highlightbackground="#CBD5E1",
            highlightcolor=PALETTE["accent"],
        )
        self.dest_entry.grid(row=0, column=3, sticky=tk.EW, ipady=3)

        # Row 3: 提示语
        self.hint_var = tk.StringVar(
            value="提示：支持 全国 / 省份(如 广东省) / 地级市与省直辖县市(如 广州、陵水、潜江、香港)；日期支持区间批量导出(如 2026-12-28..2026-12-31)。"
        )
        tk.Label(
            param_body,
            textvariable=self.hint_var,
            bg=PALETTE["card"],
            fg=PALETTE["muted"],
            font=("Microsoft YaHei UI", 8),
            anchor=tk.W,
        ).grid(row=3, column=0, columnspan=4, sticky=tk.EW, pady=(2, 4))

        # Row 4: 快捷场景预设
        quick = tk.Frame(param_body, bg=PALETTE["card"])
        quick.grid(row=4, column=0, columnspan=4, sticky=tk.W, pady=(2, 4))
        tk.Label(
            quick, text="常用预设:", bg=PALETTE["card"], fg=PALETTE["muted"], font=("Microsoft YaHei UI", 8, "bold")
        ).pack(side=tk.LEFT, padx=(0, 8))
        for text, m, o, d in [
            ("全国动车组", "city", "全国", "全国"),
            ("北京 ↔ 上海", "city", "北京", "上海"),
            ("广州 ↔ 深圳", "city", "广州", "深圳"),
            ("广东省内", "city", "广东省", "广东省"),
            ("海南省内", "city", "海南省", "海南省"),
            ("广州南 → 深圳北", "station", "广州南", "深圳北"),
            ("广州南站时刻表", "board", "广州南", ""),
        ]:
            FlatButton(
                quick,
                text=text,
                command=lambda m=m, o=o, d=d: self._apply_preset(m, o, d),
                bg=PALETTE["chip_bg"],
                hover_bg=PALETTE["chip_hover"],
                fg=PALETTE["chip_fg"],
                font=("Microsoft YaHei UI", 8),
                padx=8,
                pady=3,
            ).pack(side=tk.LEFT, padx=3)

        # Row 5: 联网与数据库同步选项
        opt_row = tk.Frame(param_body, bg=PALETTE["card"])
        opt_row.grid(row=5, column=0, columnspan=4, sticky=tk.W, pady=(4, 0))

        self.online_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            opt_row,
            text="允许联网检查并下载最新免费 GTFS（默认离线读取本地归档）",
            variable=self.online_var,
            bg=PALETTE["card"],
            activebackground=PALETTE["card"],
            fg=PALETTE["text"],
            font=("Microsoft YaHei UI", 9),
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(0, 16))

        self.sync_db_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            opt_row,
            text="导出同时同步写入本地 DuckDB 数据库（自动增量去重）",
            variable=self.sync_db_var,
            bg=PALETTE["card"],
            activebackground=PALETTE["card"],
            fg=PALETTE["title"],
            font=("Microsoft YaHei UI", 9, "bold"),
            cursor="hand2",
        ).pack(side=tk.LEFT)

        # 操作按钮条
        act = tk.Frame(main, bg=PALETTE["bg"])
        act.pack(fill=tk.X, pady=(2, 8))

        self.btn_export = FlatButton(
            act,
            text="▶  开始导出 Excel",
            command=self._start_export,
            bg=PALETTE["accent"],
            hover_bg=PALETTE["accent_hover"],
            fg="#FFFFFF",
            font=("Microsoft YaHei UI", 10, "bold"),
            padx=18,
            pady=7,
        )
        self.btn_export.pack(side=tk.LEFT, padx=(0, 10))

        self.btn_archive = FlatButton(
            act,
            text="↓  联网归档最新 GTFS",
            command=self._start_archive,
            bg=PALETTE["teal"],
            hover_bg=PALETTE["teal_hover"],
            fg="#FFFFFF",
            font=("Microsoft YaHei UI", 9, "bold"),
            padx=14,
            pady=7,
        )
        self.btn_archive.pack(side=tk.LEFT, padx=(0, 10))

        self.btn_sync_db = FlatButton(
            act,
            text="🗄 同步本地数据库",
            command=self._start_sync_db,
            bg="#334155",
            hover_bg="#1E293B",
            fg="#FFFFFF",
            font=("Microsoft YaHei UI", 9),
            padx=12,
            pady=7,
        )
        self.btn_sync_db.pack(side=tk.LEFT, padx=(0, 10))

        self.btn_open_last = FlatButton(
            act,
            text="📄 打开上次 Excel",
            command=self._open_last_file,
            bg=PALETTE["sec_bg"],
            hover_bg=PALETTE["sec_hover"],
            fg=PALETTE["sec_fg"],
            font=("Microsoft YaHei UI", 9),
            padx=12,
            pady=7,
            border="#CBD5E1",
        )
        self.btn_open_last.set_enabled(False)
        self.btn_open_last.pack(side=tk.LEFT, padx=(0, 8))

        FlatButton(
            act,
            text="📂 打开导出目录",
            command=self._open_export_dir,
            bg=PALETTE["sec_bg"],
            hover_bg=PALETTE["sec_hover"],
            fg=PALETTE["sec_fg"],
            font=("Microsoft YaHei UI", 9),
            padx=12,
            pady=7,
            border="#CBD5E1",
        ).pack(side=tk.LEFT, padx=(0, 8))

        FlatButton(
            act,
            text="ℹ 关于与数据许可",
            command=self._show_about,
            bg=PALETTE["sec_bg"],
            hover_bg=PALETTE["sec_hover"],
            fg=PALETTE["sec_fg"],
            font=("Microsoft YaHei UI", 9),
            padx=12,
            pady=7,
            border="#CBD5E1",
        ).pack(side=tk.RIGHT)

        # 进度条
        self.progress = ttk.Progressbar(main, mode="indeterminate", style="Rail.Horizontal.TProgressbar")
        self.progress.pack(fill=tk.X, pady=(0, 8))

        # 卡片 3：暗色终端风格运行日志
        log_outer = tk.Frame(
            main,
            bg=PALETTE["card"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
        )
        log_outer.pack(fill=tk.BOTH, expand=True)

        log_hdr = tk.Frame(log_outer, bg=PALETTE["card"])
        log_hdr.pack(fill=tk.X, padx=14, pady=(8, 6))
        tk.Frame(log_hdr, bg=PALETTE["accent"], width=4, height=16).pack(side=tk.LEFT, padx=(0, 8))
        tk.Label(
            log_hdr,
            text="运行日志",
            bg=PALETTE["card"],
            fg=PALETTE["title"],
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side=tk.LEFT)
        FlatButton(
            log_hdr,
            text="清空日志",
            command=self._clear_log,
            bg=PALETTE["sec_bg"],
            hover_bg=PALETTE["sec_hover"],
            fg=PALETTE["muted"],
            font=("Microsoft YaHei UI", 8),
            padx=8,
            pady=2,
            border="#CBD5E1",
        ).pack(side=tk.RIGHT)

        log_wrap = tk.Frame(log_outer, bg=PALETTE["log_bg"], padx=6, pady=6)
        log_wrap.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 12))

        self.log_text = tk.Text(
            log_wrap,
            height=10,
            bg=PALETTE["log_bg"],
            fg=PALETTE["log_fg"],
            insertbackground="#FFFFFF",
            font=("Consolas", 9),
            relief=tk.FLAT,
            wrap=tk.WORD,
            state=tk.DISABLED,
        )
        sb = ttk.Scrollbar(log_wrap, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.log_text.tag_configure("success", foreground="#34D399")
        self.log_text.tag_configure("error", foreground="#F87171")
        self.log_text.tag_configure("header", foreground="#38BDF8")

        # 底部状态栏
        self.status_var = tk.StringVar(value="就绪")
        status_bar = tk.Label(
            self,
            textvariable=self.status_var,
            bg=PALETTE["status_bg"],
            fg=PALETTE["title"],
            font=("Microsoft YaHei UI", 8),
            anchor=tk.W,
            padx=14,
            pady=5,
        )
        status_bar.pack(fill=tk.X, side=tk.BOTTOM)

    def _set_date(self, date_str: str) -> None:
        self.date_var.set(date_str)
        for disp, val in self._presale_map.items():
            if val == date_str:
                self.presale_cb.set(disp)
                break

    def _on_presale_select(self, _event=None) -> None:
        val = self._presale_map.get(self.presale_cb.get())
        if val:
            self.date_var.set(val)

    def _swap_od(self) -> None:
        if self.mode_var.get() == "board":
            return
        o, d = self.origin_var.get(), self.dest_var.get()
        self.origin_var.set(d)
        self.dest_var.set(o)

    def _apply_preset(self, mode: str, origin: str, dest: str) -> None:
        self.mode_var.set(mode)
        self.origin_var.set(origin)
        self.dest_var.set(dest)
        self._on_mode_change()
        if mode == "board":
            self.kind_cb.current(1)  # ALL
        else:
            self.kind_cb.current(0)  # EMU

    def _on_mode_change(self) -> None:
        m = self.mode_var.get()
        if m == "board":
            self.origin_label.config(text="目标车站:")
            self.dest_entry.config(state=tk.DISABLED)
            self.btn_swap.set_enabled(False)
            self.hint_var.set("提示：本站时刻表请输入单个或多个站名/电报码（如 广州南），车型建议选 ALL。")
        elif m == "station":
            self.origin_label.config(text="出发车站:")
            self.dest_label.config(text="到达车站:")
            self.dest_entry.config(state=tk.NORMAL)
            self.btn_swap.set_enabled(True)
            self.hint_var.set("提示：站到站按本站出发自然日单向统计，保留同城不同站（如 广州南 → 深圳北）。")
        elif m == "station-city":
            self.origin_label.config(text="出发车站:")
            self.dest_label.config(text="到达城市:")
            self.dest_entry.config(state=tk.NORMAL)
            self.btn_swap.set_enabled(True)
            self.hint_var.set("提示：站到城市排除同城和未映射站（如 广州南 → 全国，或 广东省 → 北京市）。")
        else:
            self.origin_label.config(text="出发城市:")
            self.dest_label.config(text="到达城市:")
            self.dest_entry.config(state=tk.NORMAL)
            self.btn_swap.set_enabled(True)
            self.hint_var.set(
                "提示：城市双向自动输出双方向矩阵与明细（全国 340 城含省直辖县级行政区与香港）；日期支持区间批量导出。"
            )

    def _clear_log(self) -> None:
        self.log_text.config(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.config(state=tk.DISABLED)

    def _append_log(self, msg: str) -> None:
        tag = None
        if "[成功]" in msg or "已导出" in msg:
            tag = "success"
        elif "[错误]" in msg or "失败" in msg:
            tag = "error"
        elif msg.lstrip().startswith("==="):
            tag = "header"
        self.log_text.config(state=tk.NORMAL)
        if tag:
            self.log_text.insert(tk.END, msg, tag)
        else:
            self.log_text.insert(tk.END, msg)
        self.log_text.see(tk.END)
        self.log_text.config(state=tk.DISABLED)

    def _refresh_archive_status(self) -> None:
        archives = gtfs_archiver.collect_local_archives()
        tags = sorted((t for t, _ in archives), reverse=True)
        cur = self.tag_cb.get()
        values = ["自动匹配最近版本"] + tags
        self.tag_cb.config(values=values)
        if cur in values:
            self.tag_cb.set(cur)
        else:
            self.tag_cb.current(0)

        export_dir = rail_export.ROOT / "导出" / "GTFS"
        if not archives:
            self.online_var.set(True)
            self.status_var.set(
                f"本地暂无 GTFS 归档（已自动开启联网下载，点“开始导出”即可自动获取）  |  导出目录: {export_dir}"
            )
        else:
            latest = tags[0]
            self.status_var.set(
                f"本地已校验 GTFS 归档: {len(archives)} 个（最新: {latest}）  |  导出目录: {export_dir}"
            )

    def _set_busy(self, busy: bool, status_msg: str = "") -> None:
        self.busy = busy
        self.btn_export.set_enabled(not busy)
        self.btn_archive.set_enabled(not busy)
        self.btn_sync_db.set_enabled(not busy)
        if busy:
            self.progress.start(12)
            if status_msg:
                self.status_var.set(status_msg)
        else:
            self.progress.stop()
            self._refresh_archive_status()

    @staticmethod
    def _parse_dates(raw: str) -> list[str]:
        raw = raw.strip()
        if ".." in raw:
            a, b = [x.strip() for x in raw.split("..", 1)]
            d1, d2 = dt.date.fromisoformat(a), dt.date.fromisoformat(b)
            if d2 < d1:
                raise ValueError("结束日期不能早于开始日期")
            if (d2 - d1).days > 30:
                raise ValueError("单次批量导出最多支持连续 31 天")
            return [(d1 + dt.timedelta(days=i)).isoformat() for i in range((d2 - d1).days + 1)]
        parts = [x.strip() for x in raw.replace("，", ",").replace("、", ",").split(",") if x.strip()]
        if not parts:
            raise ValueError("请输入目标日期（YYYY-MM-DD）")
        for p in parts:
            dt.date.fromisoformat(p)
        return parts

    def _start_export(self) -> None:
        if self.busy:
            return
        mode = self.mode_var.get()
        origin = self.origin_var.get().strip()
        dest = self.dest_var.get().strip() if mode != "board" else "全国"
        kind = self.kind_cb.get().split()[0]
        offline = not self.online_var.get()
        if offline and not gtfs_archiver.collect_local_archives():
            offline = False
            self.online_var.set(True)
            self._append_log("[提示] 本地暂无 GTFS 归档，已自动切换为联网获取最新数据。\n")
        chosen_tag = self.tag_cb.get()
        tag = None if chosen_tag == "自动匹配最近版本" else chosen_tag

        try:
            dates = self._parse_dates(self.date_var.get())
        except Exception as exc:
            messagebox.showwarning("日期格式有误", f"请按 YYYY-MM-DD 格式填写（批量可用 2026-12-28..2026-12-31）：\n{exc}")
            return

        if not origin or (mode != "board" and not dest):
            messagebox.showwarning("参数不完整", "请填写完整的出发与到达范围/车站。")
            return

        sync_db = self.sync_db_var.get()
        self._set_busy(True, f"正在导出 ({mode} | {', '.join(dates)} | {origin} → {dest}) …")
        self._append_log(
            f"\n=== 开始导出: mode={mode}, dates={dates}, origin={origin}, dest={dest}, kind={kind}, offline={offline}, tag={tag or 'auto'}, sync_db={sync_db} ===\n"
        )

        def worker():
            w = QueueWriter(self.q)
            outputs: list[str] = []
            try:
                with contextlib.redirect_stdout(w), contextlib.redirect_stderr(w):
                    for d_str in dates:
                        if len(dates) > 1:
                            print(f"--- [{d_str}] ---", flush=True)
                        args = argparse.Namespace(
                            date=d_str,
                            mode=mode,
                            origin=origin,
                            dest=dest,
                            kind=kind,
                            offline=offline,
                            tag=tag,
                        )
                        out_path = rail_export.export(args)
                        if out_path:
                            outputs.append(str(out_path))
                    if sync_db:
                        print("--- 正在同步写入本地 DuckDB 数据库 ---", flush=True)
                        db_file, _ = build_hsr_db.ingest_dates(dates, tag=tag, offline=True)
                        print(f"[数据库] 已同步至: {db_file}", flush=True)
                self.q.put(("export_ok", outputs))
            except Exception as exc:
                self.q.put(("error", f"导出失败: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _start_sync_db(self) -> None:
        if self.busy:
            return
        self._set_busy(True, "正在将本地全部已校验 GTFS 归档增量同步至 DuckDB 数据库 …")
        self._append_log("\n=== 开始增量同步本地 DuckDB 数据库 ===\n")

        def worker():
            w = QueueWriter(self.q)
            try:
                with contextlib.redirect_stdout(w), contextlib.redirect_stderr(w):
                    db_file, added, skipped = build_hsr_db.sync_all_archives(fill_gaps=False)
                self.q.put(("db_sync_ok", (str(db_file), added, skipped)))
            except Exception as exc:
                self.q.put(("error", f"数据库同步失败: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _start_archive(self) -> None:
        if self.busy:
            return
        self._set_busy(True, "正在联网检查并归档最新免费 GTFS (CC BY 4.0) …")
        self._append_log("\n=== 开始联网归档最新免费 GTFS ===\n")

        def worker():
            w = QueueWriter(self.q)
            try:
                with contextlib.redirect_stdout(w), contextlib.redirect_stderr(w):
                    tags = gtfs_archiver.discover_latest_tags(limit=1)
                    if not tags:
                        raise RuntimeError("未从发布页发现可用 GTFS 标签")
                    zpath, downloaded = gtfs_archiver.archive_tag(tags[0])
                    print(f"[{'已下载' if downloaded else '本地已存在且校验通过'}] {tags[0]} -> {zpath}", flush=True)
                    rows = gtfs_archiver.rebuild_index()
                    print(f"质检索引已刷新，共 {len(rows)} 个归档包。", flush=True)
                self.q.put(("archive_ok", tags[0]))
            except Exception as exc:
                self.q.put(("error", f"归档失败: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "export_ok":
                    self._set_busy(False)
                    outputs: list[str] = payload
                    if outputs:
                        self.last_output = Path(outputs[-1])
                        self.btn_open_last.set_enabled(True)
                    summary = "\n".join(outputs) if outputs else str(rail_export.ROOT / "导出" / "GTFS")
                    self._append_log(f"[成功] 已生成 {len(outputs)} 个工作簿:\n{summary}\n")
                    if len(outputs) == 1 and self.last_output and self.last_output.exists():
                        if messagebox.askyesno("导出成功", f"已成功生成 Excel 文件：\n{self.last_output}\n\n是否立即打开该 Excel 文件？"):
                            self._open_last_file()
                    else:
                        if messagebox.askyesno("批量导出成功", f"已成功生成 {len(outputs)} 个 Excel 文件。\n\n是否立即打开导出目录？"):
                            self._open_export_dir()
                elif kind == "archive_ok":
                    self._set_busy(False)
                    self._append_log(f"[成功] 最新归档 {payload} 已校验入库。\n")
                    messagebox.showinfo("归档完成", f"已完成最新免费 GTFS 归档与校验：\n{payload}")
                elif kind == "db_sync_ok":
                    self._set_busy(False)
                    db_file, added, skipped = payload
                    self._append_log(f"[成功] 本地 DuckDB 已更新: {db_file} (新增 {added} 天, 跳过 {skipped} 天)\n")
                    messagebox.showinfo(
                        "数据库同步完成",
                        f"本地 DuckDB 数据库已完成增量同步：\n{db_file}\n\n新增/更新：{added} 天\n已存在跳过：{skipped} 天",
                    )
                elif kind == "error":
                    self._set_busy(False)
                    self._append_log(f"[错误] {payload}\n")
                    messagebox.showerror("执行失败", payload)
        except queue.Empty:
            pass
        self.after(120, self._poll_queue)

    def _open_last_file(self) -> None:
        if self.last_output and self.last_output.exists():
            os.startfile(str(self.last_output))
        else:
            messagebox.showinfo("提示", "尚未找到上次生成的 Excel 文件。")

    def _open_export_dir(self) -> None:
        folder = rail_export.ROOT / "导出" / "GTFS"
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(str(folder))

    def _show_about(self) -> None:
        messagebox.showinfo(
            "关于与数据许可",
            f"{APP_TITLE}\n版本：{APP_VERSION}\n\n"
            "• 数据来源：wensimehrp / Jeremy Gao 与贡献者，Chinese Railway GTFS\n"
            "• 许可协议：CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)\n"
            "• 行政映射：覆盖全国 340 个活跃城市节点（含 32 个省直辖县级行政区单列与香港）\n"
            "• 预售期快捷：内置 12306 最长 15 天预售期快捷日期与区间批量导出\n"
            "• 改号适配：自动适配 2026-11-25 普速改号（T→N, K/数字→V）及\n"
            "  2026-12-28 动车组重编（G/T/K/D/C 统一计入 EMU 动车组口径）\n"
            "• 说明：本软件仅访问免费开源 GTFS 渠道，零风控、不触发 12306 限流。",
        )


def main() -> int:
    _enable_high_dpi()
    if "--version" in sys.argv:
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo("版本信息", f"{APP_TITLE}\n版本：{APP_VERSION}")
        root.destroy()
        return 0
    if "--smoke" in sys.argv:
        archives = gtfs_archiver.collect_local_archives()
        print(f"SMOKE_OK version={APP_VERSION} root={rail_export.ROOT} archives={len(archives)}")
        return 0
    app = RailExportApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
