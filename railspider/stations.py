# -*- coding: utf-8 -*-
"""车站代码表解析与城市分组"""
import re
import requests


class StationIndex:
    """车站索引：代码/名称/城市 的相互映射"""

    def __init__(self, stations, source=None):
        self.stations = stations
        self.source = source or '本地缓存或未记录来源'
        self.by_code = {s["code"]: s for s in stations}
        self.by_name = {}
        for s in stations:
            self.by_name.setdefault(s["name"], s)
        # 城市 -> [车站代码]
        self.cities = {}
        for s in stations:
            self.cities.setdefault(s["city"], []).append(s["code"])
        # 车站代码 -> 城市
        self.code_city = {s["code"]: s["city"] for s in stations}

    def code_of(self, name):
        s = self.by_name.get(name)
        return s["code"] if s else None

    def name_of(self, code):
        s = self.by_code.get(code)
        return s["name"] if s else None

    def city_of(self, code):
        return self.code_city.get(code)

    def city_codes(self, city):
        return self.cities.get(city, [])

    def names_of_city(self, city):
        return [self.name_of(c) for c in self.city_codes(city) if self.name_of(c)]

    def station_names(self):
        return list(self.by_name.keys())

    def city_names(self):
        return list(self.cities.keys())


def fetch_station_js(url, timeout=15):
    """下载 12306 官方车站代码表 JS"""
    r = requests.get(url, timeout=timeout)
    r.raise_for_status()
    return r.text


def parse_stations(text):
    """解析车站代码表 -> [{'code','name','pinyin','city'}]"""
    stations = []
    for rec in text.split("@")[1:]:
        f = rec.split("|")
        if len(f) < 8 or not f[2]:
            continue
        stations.append({
            "code": f[2],
            "name": f[1],
            "pinyin": f[3],
            "city": f[7],
        })
    return stations


def build_index(station_js_text=None, url=None, timeout=15):
    source = url if station_js_text is None else '调用方提供的车站文本'
    if station_js_text is None:
        station_js_text = fetch_station_js(url, timeout)
    return StationIndex(parse_stations(station_js_text), source=source)


def load_province_stations(json_path):
    """读取旧版省份车站 JSON（可选），返回 {省份: [站名]}"""
    import json
    import os
    if not os.path.exists(json_path):
        return {}
    with open(json_path, "r", encoding="utf-8") as fp:
        data = json.load(fp)
    out = {}
    for item in data.get("省份列表", []):
        out[item["名称"]] = [s.strip() for s in item.get("车站", []) if s.strip()]
    return out
