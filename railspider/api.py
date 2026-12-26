# -*- coding: utf-8 -*-
"""12306 三个接口的返回解析（新版 `|` 分隔格式）"""
import math

PARSER_VERSION = '4.1.0'


class ValidationError(ValueError):
    """响应不是可确认的业务结果。"""


class ReviewRequired(ValidationError):
    """非空响应包含异常记录，保留快照后待核查。"""


def validate_response(payload, kind):
    if not isinstance(payload, dict) or payload.get('status') is not True:
        raise ValidationError(f'{kind}: 业务状态失败或缺失')
    if payload.get('httpstatus', 200) != 200:
        raise ValidationError(f'{kind}: 业务HTTP状态异常')
    data = payload.get('data')
    if not isinstance(data, dict):
        raise ValidationError(f'{kind}: data结构异常')
    key = {'queryG': 'result', 'queryByTrainNo': 'data'}.get(kind)
    if key and (key not in data or not isinstance(data[key], list)):
        raise ValidationError(f'{kind}: {key}结构异常')
    return data


def normalize_date(value):
    import datetime
    text = str(value or '')
    if len(text) == 8 and text.isdigit():
        text = f'{text[:4]}-{text[4:6]}-{text[6:]}'
    try:
        return datetime.date.fromisoformat(text).isoformat()
    except ValueError:
        return None


# queryG 结果行字段索引（2023 后新格式，依据前端 queryLeftTicket_end_js.js 解析逻辑）
FIELD_NAMES = {
    2: "train_no", 3: "station_train_code",
    4: "start_station", 5: "end_station",
    6: "from_station", 7: "to_station",
    8: "start_time", 9: "arrive_time", 10: "duration",
    11: "can_web_buy", 12: "yp_info", 13: "start_train_date",
    14: "train_seat_feature", 15: "location_code",
    16: "from_station_no", 17: "to_station_no",
    18: "is_support_card", 19: "controlled_train_flag",
    20: "gg_num", 21: "gr_num", 22: "qt_num", 23: "rw_num",
    24: "rz_num", 25: "tz_num", 26: "wz_num", 27: "yb_num",
    28: "yw_num", 29: "yz_num", 30: "ze_num", 31: "zy_num",
    32: "swz_num", 33: "srrb_num", 34: "yp_ex", 35: "seat_types",
    36: "exchange_train_flag", 37: "houbu_train_flag",
    38: "houbu_seat_limit", 39: "yp_info_new",
    46: "dw_flag", 48: "stopcheck_time", 49: "country_flag",
    50: "local_arrive_time", 51: "local_start_time",
    53: "bed_level_info", 54: "seat_discount_info", 55: "sale_time",
}

# 余票/价格字段
SEAT_FIELDS = {
    "gg_num": "高级软卧", "gr_num": "软卧", "qt_num": "其他", "rw_num": "软卧",
    "rz_num": "软座", "tz_num": "特等座", "wz_num": "无座", "yb_num": "硬卧",
    "yw_num": "硬卧", "yz_num": "硬座", "ze_num": "二等座", "zy_num": "一等座",
    "swz_num": "商务座", "srrb_num": "商务座",
}

# 票价接口返回的席别代码 -> 名称
SEAT_PRICE_NAMES = {
    "A9": "商务座", "P": "特等座", "M": "一等座", "O": "二等座",
    "D": "优选一等座", "WZ": "无座", "A6": "高级软卧", "A4": "软卧", "F": "动卧",
    "I": "一等卧", "J": "二等卧", "AI": "一等卧", "AJ": "二等卧",
    "A3": "硬卧", "A1": "硬座", "A2": "软座", "A": "高级动卧", "OT": "其他",
}

_CODES = {'9':'A9', '6':'A6', '4':'A4', '3':'A3', '2':'A2', '1':'A1',
          'I':'AI', 'J':'AJ', 'W':'WZ'}
QUOTE_TYPE = 'QUOTED_FARE_UNKNOWN_TYPE'


def supplement_plan(quotes, required):
    """显式目标席别。A与A6没有可互换证据。"""
    target = {_CODES.get(k, k) for k in required}
    if not target <= (set(SEAT_PRICE_NAMES) - {'OT'}):
        raise ReviewRequired('目标席别未知')
    missing = target - quotes.keys()
    review = {'A6'} if 'A' in quotes and 'A6' in missing else set()
    return missing - review, review


def reconcile_quotes(quotes, payload, train_no, required):
    missing, review = supplement_plan(quotes, required)
    if validate_response(payload, 'queryTicketPrice').get('train_no') != train_no:
        raise ReviewRequired('补查内部车次不符')
    additions, conflicts = [], {}
    for code, name, amount in parse_prices(payload):
        if code in missing:
            additions.append((code, name, amount))
            missing.remove(code)
        elif code in quotes and quotes[code]['price'] != amount:
            conflicts[code] = (quotes[code]['price'], amount)
    return additions, conflicts, missing | review


def parse_queryg_quotes(yp_info_new, seat_discount_info='', seat_types=None):
    """按归档前端 bI/aJ 解码。只有位置0的折扣可直接附到席别。"""
    if not isinstance(yp_info_new, str) or not yp_info_new or len(yp_info_new) % 10:
        raise ReviewRequired('queryG: 报价缺失或截断')
    if seat_types is not None and yp_info_new[::10] != seat_types:
        raise ReviewRequired('queryG: 席别序列不一致')
    if not isinstance(seat_discount_info, str) or len(seat_discount_info) % 5:
        raise ReviewRequired('queryG: 折扣编码截断')
    discounts = {}
    for i in range(0, len(seat_discount_info), 5):
        part = seat_discount_info[i:i+5]
        if (not part.isascii() or not part[1:].isdigit() or
                not 0 < int(part[2:]) <= 100 or part[:2] in discounts):
            raise ReviewRequired('queryG: 折扣值异常或位置重复')
        discounts[part[:2]] = part
    result = {}
    for i in range(0, len(yp_info_new), 10):
        block = yp_info_new[i:i+10]
        if not block.isascii() or not block[1:].isdigit() or not int(block[1:6]):
            raise ReviewRequired('queryG: 金额缺失或编码异常')
        raw = 'W' if block[6] == '3' else block[0]
        code = _CODES.get(raw, raw)
        if code not in SEAT_PRICE_NAMES or code in result:
            raise ReviewRequired('queryG: 未知席别或多个报价块')
        rate = discounts.get(raw+'0')
        result[code] = dict(seat_code=code, seat_name=SEAT_PRICE_NAMES[code],
                            price=int(block[1:6])/10, raw_block=block,
                            discount_block=rate, discount_ratio=int(rate[2:])/100 if rate else None,
                            price_type=QUOTE_TYPE)
    return result


def parse_queryg_row(fields):
    """解析 queryG 一行 -> dict（字段缺失时给默认空值，保证键齐全）"""
    out = {name: "" for name in FIELD_NAMES.values()}
    for idx, name in FIELD_NAMES.items():
        if idx < len(fields) and fields[idx] is not None:
            out[name] = fields[idx]
    # 余票快照
    seats = {}
    for k, label in SEAT_FIELDS.items():
        v = out.get(k)
        if v:
            seats[label] = v
    out["seats"] = seats
    return out


def parse_corridor(payload, date, valid_fs=None, valid_ts=None):
    """解析 queryG 响应 -> 走廊区段行列表

    valid_fs/valid_ts: 允许的出发/到达车站代码集合（防御性校验，剔除异常行）
    """
    data = validate_response(payload, 'queryG')
    rows = []
    for line in data.get("result", []) or []:
        if not isinstance(line, str) or len(line.split('|')) < 36:
            raise ReviewRequired('queryG: 区段记录截断或类型异常')
        fields = line.split("|")
        row = parse_queryg_row(fields)
        if not row.get("train_no") or not row.get("from_station") or not row.get("to_station"):
            raise ReviewRequired('queryG: 区段缺少车次或电报码')
        if valid_fs is not None and row["from_station"] not in valid_fs:
            raise ReviewRequired('queryG: 出发站超出所查城市')
        if valid_ts is not None and row["to_station"] not in valid_ts:
            raise ReviewRequired('queryG: 到达站超出所查城市')
        row["fs"] = row["from_station"]
        row["ts"] = row["to_station"]
        row["fs_no"] = row.get("from_station_no") or ""
        row["ts_no"] = row.get("to_station_no") or ""
        row["date"] = date
        row['start_train_date'] = normalize_date(row.get('start_train_date'))
        if not row['start_train_date']:
            raise ReviewRequired('queryG: 缺少有效始发日期')
        if not row['fs_no'].isdigit() or not row['ts_no'].isdigit() or int(row['fs_no']) >= int(row['ts_no']):
            raise ReviewRequired('queryG: 上下车站序异常')
        if not row['station_train_code'] or not row['start_station'] or not row['end_station']:
            raise ReviewRequired('queryG: 缺少显示车次或始终站')
        row["raw"] = line
        rows.append(row)
    return rows


def parse_stops(payload, start_name=None, end_name=None):
    """解析 queryByTrainNo 响应 -> 停靠站列表 [{seq, station_name, arrive_time, start_time}]"""
    data = validate_response(payload, 'queryByTrainNo')
    stops = []
    for st in data.get("data", []) or []:
        if not isinstance(st, dict):
            raise ReviewRequired('queryByTrainNo: 停靠站结构异常')
        seq_text = str(st.get('station_no') or '')
        if not seq_text.isdigit() or int(seq_text) < 1 or not st.get('station_name'):
            raise ReviewRequired('queryByTrainNo: 站名或站序异常')
        def day_diff(key):
            value = st.get(key)
            if value in (None, ''):
                return None
            try:
                result = int(value)
                if result < 0:
                    raise ValueError
                return result
            except (TypeError, ValueError):
                raise ReviewRequired(f'queryByTrainNo: {key}异常')
        stops.append({
            "seq": int(st.get("station_no") or 0),
            "station_name": st.get("station_name") or "",
            "arrive_time": st.get("arrive_time") or "",
            "start_time": st.get("start_time") or "",
            'seq_text': seq_text,
            'station_code': st.get('station_telecode'),
            'station_train_code': st.get('station_train_code') or '',
            'arrive_day_diff': day_diff('arrive_day_diff'),
            'depart_day_diff': day_diff('start_day_diff'),
        })
    stops.sort(key=lambda x: x["seq"])
    if len(stops) < 2 or len({s['seq'] for s in stops}) != len(stops):
        raise ReviewRequired('queryByTrainNo: 空时刻表、缺少始终站或重复站序')
    if start_name and stops[0]['station_name'] != start_name:
        raise ReviewRequired('queryByTrainNo: 始发站不一致')
    if end_name and stops[-1]['station_name'] != end_name:
        raise ReviewRequired('queryByTrainNo: 终到站不一致')
    return stops


def parse_prices(payload):
    """解析 queryTicketPrice 响应 -> [(seat_code, seat_name, price)]

    实测：多数席别返回 ¥ 前缀的元值；部分席别（如 D=优选一等座）返回
    「角」单位裸数值（"14550"=1455 元），统一转为元；MIN含义未确认、
    OT=说明文本 属于元数据，不入库。
    """
    data = validate_response(payload, 'queryTicketPrice')
    out = {}
    for key, val in data.items():
        if key in SEAT_PRICE_NAMES and key != 'OT' and not isinstance(val, str):
            raise ReviewRequired(f'queryTicketPrice: {key}价格类型异常')
        if key in ("train_no", "OT", "MIN") or not isinstance(val, str):
            continue
        if key.isdigit():
            continue  # 纯数字键是「角」单位价格，非席别
        price = _to_price(val)
        if price is None or not math.isfinite(price) or price < 0:
            raise ReviewRequired(f'queryTicketPrice: {key}价格异常')
        code = _CODES.get(key, key)
        if code in out and out[code][2] != price:
            raise ReviewRequired('queryTicketPrice: 别名金额冲突')
        out[code] = (code, SEAT_PRICE_NAMES.get(code, code), price)
    if not out:
        raise ReviewRequired('queryTicketPrice: 未返回有效席别价格')
    return list(out.values())


def _to_price(text):
    """价格文本转元：'¥1995.0' -> 1995.0；裸数值（角）-> 数值/10；无效返回 None"""
    text = text.replace(",", "").strip()
    if not text:
        return None
    if text.startswith("¥"):
        text = text[1:]
    else:
        try:
            return float(text) / 10.0
        except ValueError:
            return None
    try:
        return float(text)
    except ValueError:
        return None
