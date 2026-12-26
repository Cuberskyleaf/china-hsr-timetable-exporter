# -*- coding: utf-8 -*-
"""全局配置（可在程序同目录 railspider_config.json 覆盖）"""
import os
import sys

# PyInstaller 打包后 __file__ 在临时解压目录，须以 exe 所在目录为基准
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULTS = {
    # 数据库与导出
    "db_path": os.path.join(BASE_DIR, "高铁数据_v2.db"),
    "export_dir": os.path.join(BASE_DIR, "导出"),

    # 采集控制
    "workers": 2,                # 并发线程数（越大越快，越容易被风控；全国级采集建议 1-2）
    "request_delay": (0.5, 1.2), # 每个请求前的随机延时区间（秒）
    "min_request_interval": 0.4, # 全局请求最小间隔（秒），多线程合计请求率上限约 2.5 次/秒
    "timeout": 12,               # 单请求超时（秒）
    "max_retries": 4,            # 单任务最大重试次数（含首次）
    "stop_on_non_200": False,    # 为 True 时遇到非 HTTP 200 立即暂停并报错，不重试

    # 风控应对：连续命中风控页达到阈值后，全局冷却一段时间再继续，避免硬刚被封锁的 IP
    "anti_bot_threshold": 3,     # 连续风控命中次数（全线程累计）
    "anti_bot_cooldown": 120,    # 触发后的初始全局冷却时长（秒）
    "anti_bot_cooldown_max": 1800,  # 连续冷却自动升级的上限（秒，30 分钟）

    # 车次类别过滤（高铁/动车/城际）
    "train_classes": ("G", "D", "C"),

    # 兼容旧配置键；新版仅使用init建立的真实cookie，不伪造设备指纹
    "device_fingerprint": True,

    # 车站代码表地址
    "station_js_url": "https://www.12306.cn/index/script/core/common/station_name_new_v10082.js",
}

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 Edg/120.0.0.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
]
