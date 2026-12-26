# -*- coding: utf-8 -*-
"""从「高铁数据库」项目导出车站经纬度快照（WGS84）。

数据源：D:/Program/高铁数据库/data/hsr.db 的 t_station 表（OSM 坐标）。
输出：项目根目录 station_geo.json，结构：
{
  "code": {"VNP": [lng, lat], ...},         按电报码
  "name": {"北京南站": [lng, lat], ...},     按站名（含/不含「站」后缀）
  "city": {"北京": [lng, lat], ...}          城市中心（本站 stations 表城市分组求均值）
}

用法：python -X utf8 tools/export_geo.py [hsr.db路径]
"""
import json
import os
import sqlite3
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_HSR_DB = r"D:/Program/高铁数据库/data/hsr.db"
OUT_PATH = os.path.join(BASE_DIR, "station_geo.json")


def main():
    hsr_path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_HSR_DB
    if not os.path.exists(hsr_path):
        print(f"未找到数据源 {hsr_path}，跳过生成（沿用现有 station_geo.json）")
        return 1
    con = sqlite3.connect(hsr_path)
    rows = con.execute(
        "SELECT telegraph_code, station_name, longitude, latitude FROM t_station "
        "WHERE telegraph_code IS NOT NULL AND longitude IS NOT NULL AND latitude IS NOT NULL"
    ).fetchall()
    con.close()

    code = {}
    name = {}
    for tc, sn, lng, lat in rows:
        code[tc] = [lng, lat]
        name[sn] = [lng, lat]
        if sn.endswith("站"):
            name[sn[:-1]] = [lng, lat]

    # 城市中心：本站 stations 表 代码->城市 分组求平均
    city = {}
    db_path = os.path.join(BASE_DIR, "高铁数据_v2.db")
    if os.path.exists(db_path):
        con = sqlite3.connect(db_path)
        pairs = con.execute("SELECT code, city FROM stations").fetchall()
        con.close()
        tmp = {}
        for c, city_name in pairs:
            if c in code and city_name:
                tmp.setdefault(city_name, []).append(code[c])
        for city_name, pts in tmp.items():
            n = len(pts)
            city[city_name] = [sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n]

    with open(OUT_PATH, "w", encoding="utf-8") as fp:
        json.dump({"code": code, "name": name, "city": city}, fp,
                  ensure_ascii=False, separators=(",", ":"))
    print(f"已生成 {OUT_PATH}: 电报码 {len(code)} 个, 站名 {len(name)} 个, 城市 {len(city)} 个")
    return 0


if __name__ == "__main__":
    sys.exit(main())