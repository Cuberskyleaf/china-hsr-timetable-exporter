# -*- coding: utf-8 -*-
"""Non-interactive low-frequency railspider runner (strict pacing + stop-on-non-200).

Usage:
  python -X utf8 tools/run_railspider_lowfreq.py --date 2026-12-27 --from 广州 --to 深圳
  python -X utf8 tools/run_railspider_lowfreq.py --date 2026-12-27 --from 广州 --to 深圳 --stops --prices
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from railspider import api, config, crawl, db, session, stations


def load_cfg() -> dict:
    cfg = dict(config.DEFAULTS)
    cfg_path = ROOT / "railspider_config.json"
    if cfg_path.exists():
        user_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        if "request_delay" in user_cfg and isinstance(user_cfg["request_delay"], list):
            user_cfg["request_delay"] = tuple(user_cfg["request_delay"])
        cfg.update(user_cfg)
    # Enforce strict low-frequency safety invariants
    cfg["workers"] = 1
    cfg["request_delay"] = (max(3.0, float(cfg["request_delay"][0])), max(5.0, float(cfg["request_delay"][1])))
    cfg["min_request_interval"] = max(3.0, float(cfg.get("min_request_interval", 3.0)))
    cfg["max_retries"] = 1
    cfg["stop_on_non_200"] = True
    return cfg


def ts() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run railspider in strict low-frequency mode.")
    parser.add_argument("--date", required=True, help="Target travel date YYYY-MM-DD")
    parser.add_argument("--from", dest="from_cities", required=True, help="Origin cities (comma-separated)")
    parser.add_argument("--to", dest="to_cities", required=True, help="Dest cities (comma-separated)")
    parser.add_argument("--stops", action="store_true", help="Also crawl train stops")
    parser.add_argument("--prices", action="store_true", help="Also crawl/extract ticket prices")
    parser.add_argument("--refresh", action="store_true", help="Force refresh even if already done in DB")
    args = parser.parse_args()

    cfg = load_cfg()
    from_list = [x.strip() for x in args.from_cities.split(",") if x.strip()]
    to_list = [x.strip() for x in args.to_cities.split(",") if x.strip()]
    tasks = crawl.build_city_tasks(from_list, to_list)

    print(f"[{ts()}] === railspider 低频采集启动 ===", flush=True)
    print(f"[{ts()}] 配置: workers={cfg['workers']}, request_delay={cfg['request_delay']}s, "
          f"min_interval={cfg['min_request_interval']}s, max_retries={cfg['max_retries']}, "
          f"stop_on_non_200={cfg['stop_on_non_200']}", flush=True)
    print(f"[{ts()}] 数据库: {cfg['db_path']}", flush=True)
    print(f"[{ts()}] 目标日期: {args.date} | 双向任务数: {len(tasks)} -> {tasks}", flush=True)

    # Prefer local archived v10121 station.js if present to save one extra request
    local_station_js = ROOT / "reports" / "gtfs_tracking" / "station.js"
    if local_station_js.exists():
        index = stations.build_index(station_js_text=local_station_js.read_text(encoding="utf-8"))
        index.source = f"local:{local_station_js.relative_to(ROOT)}"
    else:
        index = stations.build_index(url=cfg["station_js_url"], timeout=cfg["timeout"])
    print(f"[{ts()}] 车站索引已加载: {len(index.stations)} 站, {len(index.cities)} 城市分组 (source={index.source})", flush=True)

    database = db.TrainDB(cfg["db_path"])
    database.save_stations(index.stations)
    crawler = crawl.Crawler(database, index, cfg=cfg)
    cancel_event = threading.Event()
    train_classes = tuple(cfg["train_classes"])

    def on_progress(phase, done, total, task=None, rows=None, err=None):
        if task is None:
            print(f"[{ts()}] [{phase}] 待执行任务: {total} (已完成的自动跳过/断点续爬)", flush=True)
        elif err:
            print(f"[{ts()}] [{phase}] {done}/{total} task={task} ERROR={err}", flush=True)
        else:
            print(f"[{ts()}] [{phase}] {done}/{total} task={task} OK rows={rows}", flush=True)

    def on_status(msg):
        print(f"[{ts()}] [STATUS] {msg}", flush=True)

    try:
        corridor_res = crawler.crawl_corridors(
            args.date, tasks, workers=1, on_progress=on_progress,
            cancel_event=cancel_event, on_status=on_status, refresh=args.refresh
        )
        print(f"[{ts()}] [corridor] 汇总: {corridor_res}", flush=True)

        if args.stops:
            stops_res = crawler.crawl_stops(
                args.date, workers=1, on_progress=on_progress,
                cancel_event=cancel_event, on_status=on_status, refresh=args.refresh
            )
            print(f"[{ts()}] [stops] 汇总: {stops_res}", flush=True)

        if args.prices:
            prices_res = crawler.crawl_prices(
                args.date, workers=1, on_progress=on_progress,
                cancel_event=cancel_event, on_status=on_status, refresh=args.refresh
            )
            print(f"[{ts()}] [prices] 汇总: {prices_res}", flush=True)

        # Print quick DB summary for this date & scope
        all_cities = crawl.union_cities(from_list, to_list)
        counts = database.query_city_od_counts(args.date, all_cities, all_cities, train_classes)
        stats = database.query_city_od_stats(args.date, all_cities, all_cities, train_classes)
        print(f"[{ts()}] 数据库落库统计 ({args.date}, {all_cities}, {train_classes}): stats={stats}", flush=True)
        for fc, tc, cnt in sorted(counts):
            print(f"[{ts()}]   {fc} -> {tc}: {cnt} 趟唯一车次", flush=True)

        # Sample yp_info_new / seat_discount_info decoded from committed corridor rows
        cur = database.conn.execute(
            "SELECT c.station_train_code, c.fs, c.ts, c.start_time, c.arrive_time, c.duration, c.raw "
            "FROM corridor_rows c "
            "JOIN stations sf ON sf.code=c.fs JOIN stations st ON st.code=c.ts "
            "WHERE c.date=? AND sf.city IN (?,?) AND st.city IN (?,?) AND sf.city<>st.city "
            "ORDER BY c.start_time LIMIT 5",
            (args.date, all_cities[0], all_cities[-1], all_cities[0], all_cities[-1]),
        )
        sample_rows = cur.fetchall()
        if sample_rows:
            print(f"[{ts()}] 抽样走廊报价解码预览 (前 {len(sample_rows)} 条):", flush=True)
            for code, fs, ts_code, st_t, ar_t, dur, raw in sample_rows:
                fields = api.parse_queryg_row((raw or "").split("|"))
                try:
                    quotes = api.parse_queryg_quotes(
                        fields["yp_info_new"], fields["seat_discount_info"], fields["seat_types"]
                    )
                    q_str = ", ".join(
                        f"{v['seat_name']}:¥{v['price']}" + (f"({v['discount']}折)" if v.get("discount") else "")
                        for v in quotes.values()
                    )
                except Exception as exc:
                    q_str = f"(待复核: {exc})"
                print(f"[{ts()}]   {code} {fs}->{ts_code} "
                      f"{st_t}-{ar_t} ({dur}) | {q_str}", flush=True)
        print(f"[{ts()}] === 采集完成 ===", flush=True)
        return 0
    except session.Non200Error as exc:
        print(f"[{ts()}] [FATAL][NON-200 PAUSED] {exc}", file=sys.stderr, flush=True)
        return 2
    finally:
        crawler.close()
        database.close()


if __name__ == "__main__":
    sys.exit(main())
