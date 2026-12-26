# -*- coding: utf-8 -*-
"""采集数据完整性检查（只读，不会修改数据库）

用法：
  python -X utf8 tools/check_data.py                    # 检查所有有数据的日期
  python -X utf8 tools/check_data.py --date 2026-08-10  # 只查指定日期（可重复）
  python -X utf8 tools/check_data.py --date 2026-08-10 --failed   # 列出失败任务明细
"""
import argparse
import json
import os
import sqlite3
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(BASE_DIR, "高铁数据_v2.db")

OK, WARN, FAIL = "[OK] ", "[--] ", "[!!] "


def one(cur, sql, args=()):
    return cur.execute(sql, args).fetchone()[0]


def status_count(cur, date, table):
    """返回 {status: n}，table 为 tasks 或 trains"""
    out = {}
    for status, n in cur.execute(
            f"SELECT status, COUNT(*) FROM {table} WHERE date=? GROUP BY status", (date,)):
        out[status] = n
    return out


def check_date(con, date, show_failed=False):
    cur = con.cursor()
    print(f"\n{'=' * 66}\n日期 {date}\n{'=' * 66}")

    # ---------- 1. 走廊任务完成度 ----------
    t = status_count(cur, date, "tasks")
    total = sum(t.values())
    done = t.get("done", 0)
    failed = t.get("failed", 0)
    pending = t.get("pending", 0)
    rate = done / total * 100 if total else 0.0
    print(f"走廊任务: 总计 {total} | 完成 {done} | 失败 {failed} | 待办 {pending} | 完成率 {rate:.1f}%")
    print(WARN + "任务表按日期汇总，可能混有多个采集范围（如之前取消的全国→全国）；")
    print(WARN + "判断是否采完请结合下方「最近运行记录」中本次任务范围的 成/败/待 计数。")
    if failed:
        print(FAIL + f"有 {failed} 个任务失败，需重跑（断点续爬会自动重试 failed）")
    if pending:
        print(FAIL + f"有 {pending} 个任务待办；若属于其他采集范围（如之前取消的全国→全国），"
                     "需按该范围重跑才会完成")

    # ---------- 2. 车次（停靠站）任务完成度 ----------
    tr = status_count(cur, date, "trains")
    tr_total = sum(tr.values())
    tr_done = tr.get("done", 0)
    tr_failed = tr.get("failed", 0)
    tr_pending = tr.get("pending", 0)
    if tr_total:
        print(f"车次任务: 总计 {tr_total} | 已采停靠站 {tr_done} | 失败 {tr_failed} | 待办 {tr_pending}")
        if tr_pending or tr_failed:
            print(WARN + "仍有车次未采集停靠站；勾选「车次停靠站时刻」后重跑即续采")
    else:
        print("车次任务: 无（尚未入库车次）")

    # ---------- 3. 数据量汇总 ----------
    seg = one(cur, "SELECT COUNT(*) FROM corridor_rows WHERE date=?", (date,))
    trains = one(cur, "SELECT COUNT(DISTINCT train_no) FROM corridor_rows WHERE date=?", (date,))
    stops = one(cur, "SELECT COUNT(*) FROM train_stops WHERE date=?", (date,))
    stops_trains = one(cur, "SELECT COUNT(DISTINCT train_no) FROM train_stops WHERE date=?", (date,))
    prices = one(cur, "SELECT COUNT(*) FROM prices WHERE date=?", (date,))
    od_all = one(cur, "SELECT COUNT(DISTINCT fs||'|'||ts) FROM corridor_rows WHERE date=?", (date,))
    od_price = one(cur, "SELECT COUNT(DISTINCT fs||'|'||ts) FROM prices WHERE date=?", (date,))
    print(f"数据量: 区段行 {seg} | 车次 {trains} | 停靠站 {stops}（{stops_trains} 车）| 票价 {prices} 条")
    print(f"        OD 区段 {od_all} 对 | 已有票价 OD {od_price} 对")

    # ---------- 4. 质量检查 ----------
    issues = 0
    n_bad = one(cur, "SELECT COUNT(*) FROM corridor_rows WHERE date=? AND (fs_no='' OR ts_no='' OR seat_types='')", (date,))
    if n_bad:
        issues += 1
        print(FAIL + f"{n_bad} 条区段缺站序/席别字段，无法继续查票价")
    else:
        print(OK + "区段行站序(fs_no/ts_no)与席别字段完整")

    n_done_nostop = one(cur, """SELECT COUNT(*) FROM trains t WHERE t.date=? AND t.status='done'
                                AND NOT EXISTS (SELECT 1 FROM train_stops s
                                                WHERE s.train_no=t.train_no AND s.date=t.date)""", (date,))
    if n_done_nostop:
        issues += 1
        print(FAIL + f"{n_done_nostop} 个车次标记完成但无停靠站记录")
    else:
        print(OK + "已完成车次均有停靠站")

    n_short = one(cur, """SELECT COUNT(*) FROM (SELECT train_no FROM train_stops WHERE date=?
                          GROUP BY train_no HAVING COUNT(*) < 2)""", (date,))
    if n_short:
        issues += 1
        print(FAIL + f"{n_short} 个车次停靠站不足 2 站")
    else:
        print(OK + "停靠站数量均 >= 2")

    n_mark = one(cur, """SELECT COUNT(*) FROM (SELECT train_no FROM train_stops WHERE date=?
                          GROUP BY train_no HAVING SUM(is_start)=0 OR SUM(is_end)=0)""", (date,))
    if n_mark:
        issues += 1
        print(FAIL + f"{n_mark} 个车次缺少起点/终点标记")
    else:
        print(OK + "起点/终点标记完整")

    if prices:
        if od_price < od_all:
            issues += 1
            print(FAIL + f"票价只覆盖 {od_price}/{od_all} 个 OD（剩余需按 OD 范围补采票价）")
        else:
            print(OK + "票价覆盖全部区段 OD")
    else:
        print(WARN + "未采集票价（属正常，需在采集时勾选「分席别票价」）")

    # ---------- 5. 失败明细 ----------
    if show_failed:
        rows = cur.execute("""SELECT task_type, f, t, attempts, last_error
                              FROM tasks WHERE date=? AND status='failed'
                              ORDER BY updated_at DESC LIMIT 50""", (date,)).fetchall()
        if rows:
            print(f"\n失败任务明细（前 {len(rows)} 条）:")
            for task_type, f, t, att, err in rows:
                err_short = (err or "")[:80].replace("\n", " ")
                print(f"  {task_type:7s} {f} -> {t}  attempts={att}  {err_short}")
            n_all = one(cur, "SELECT COUNT(*) FROM tasks WHERE date=? AND status='failed'", (date,))
            if n_all > len(rows):
                print(f"  ... 共 {n_all} 条失败")

    # ---------- 6. 最近运行记录 ----------
    runs = con.execute("""SELECT id, started_at, status, stats FROM crawl_runs
                          WHERE dates LIKE ? ORDER BY id DESC LIMIT 5""", (f"%{date}%",)).fetchall()
    if runs:
        print("\n最近运行记录:")
        for rid, started, status, stats in runs:
            parts = []
            try:
                d = json.loads(stats or "{}")
                for x in d.get("summary", []):
                    if x.get("date") == date:
                        t = x.get("tasks", {})
                        parts.append(f"走廊 {t.get('done',0)}成/{t.get('failed',0)}败/{t.get('pending',0)}待")
                        parts.append(f"区段 {x.get('segments',0)}")
            except Exception:
                pass
            print(f"  #{rid} {started} [{status}]  " + "  ".join(parts))

    if issues:
        print(f"\n结论: 存在 {issues} 类问题，数据尚未完整，建议先重跑失败/待办任务再导出。")
    else:
        print("\n结论: 未发现问题，采集范围内数据完整，可导出。")


def main():
    ap = argparse.ArgumentParser(description="12306 采集数据完整性检查（只读）")
    ap.add_argument("--db", default=DEFAULT_DB, help="数据库路径（默认项目库）")
    ap.add_argument("--date", action="append", help="要检查的日期 YYYY-MM-DD，可重复；缺省检查全部")
    ap.add_argument("--failed", action="store_true", help="同时列出失败任务明细")
    args = ap.parse_args()

    if not os.path.exists(args.db):
        print(f"数据库不存在: {args.db}", file=sys.stderr)
        sys.exit(1)
    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    try:
        dates = args.date or [r[0] for r in con.execute(
            "SELECT DISTINCT date FROM corridor_rows ORDER BY date")]
        if not dates:
            print("数据库中没有走廊数据。")
            return
        for date in dates:
            check_date(con, date, show_failed=args.failed)
    finally:
        con.close()


if __name__ == "__main__":
    main()