# -*- coding: utf-8 -*-
"""城市级 OD 采集结果导出：单个 Excel（OD 班次矩阵 + 车次明细 + 车次时刻表）

城市对自动双向：矩阵同时展示 A→B 与 B→A（行/列取 出发∪到达 城市全集）。
文件命名：<日期点分> <出发标签>-<到达标签>.xlsx，例如 2026.8.10 北京-上海。
"""
import os

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

HEADER_FILL = "1F4E79"
THIN = Side(style="thin", color="D9D9D9")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
CENTER = Alignment(horizontal="center", vertical="center")
HEADER_FONT = Font(color="FFFFFF", bold=True)
TITLE_FONT = Font(size=14, bold=True, color="1F4E79")


def _style_header(ws, row, ncols):
    for c in range(1, ncols + 1):
        cell = ws.cell(row=row, column=c)
        cell.fill = PatternFill("solid", fgColor=HEADER_FILL)
        cell.font = HEADER_FONT
        cell.alignment = CENTER
        cell.border = BORDER


def _border(ws, r1, c1, r2, c2):
    for r in range(r1, r2 + 1):
        for c in range(c1, c2 + 1):
            ws.cell(row=r, column=c).border = BORDER


def _widths(ws, widths):
    for col, w in widths.items():
        ws.column_dimensions[get_column_letter(col)].width = w


def _dot_date(iso):
    """'2026-08-10' -> '2026.8.10'"""
    y, m, d = str(iso).split("-")
    return "%d.%d.%d" % (int(y), int(m), int(d))


def join_label(names, limit=4):
    """多个城市/省份名 -> 展示标签；数量过多时省略为「前几个等N个」"""
    names = [n for n in names if n]
    if not names:
        return ""
    if len(names) <= limit:
        return "、".join(names)
    return "、".join(names[:limit]) + "等%d个" % len(names)


def export_city_excel(db, date, from_cities, to_cities, train_classes, export_dir,
                       mode="城市对", from_label=None, to_label=None, tasks=None, want_prices=True):
    """输出四张表；缺失与已确认零班次分开，快照可追溯。"""
    from collections import Counter
    from openpyxl.comments import Comment
    from .crawl import build_city_tasks, union_cities

    tasks = build_city_tasks(from_cities, to_cities) if tasks is None else tasks
    cities = union_cities(from_cities, to_cities)
    states = db.city_states(date, tasks)
    rows, details, schedules, prices = db.research_data(date, tasks, train_classes)
    summary = db.quality_summary(date, tasks, train_classes, want_prices)
    counts = Counter((r['from_city'], r['to_city']) for r in details)
    f_label = from_label if from_label is not None else join_label(from_cities)
    t_label = to_label if to_label is not None else join_label(to_cities)
    pair_label = f'{f_label}-{t_label}' if t_label else f_label
    os.makedirs(export_dir, exist_ok=True)
    path = os.path.join(export_dir, f'{_dot_date(date)} {pair_label}.xlsx')
    name_map = db.station_name_map()
    frozen_maps = {}

    def station_name(row, code):
        ident = row.get('snapshot_id')
        if ident not in frozen_maps:
            frozen_maps[ident] = db.snapshot_station_names(ident) or name_map
        return frozen_maps[ident].get(code, code)
    stage_names = {'corridor': '城市对', 'stops': '时刻表', 'prices': '票价'}
    notes = ['数据口径：queryG城市对，按内部车次标识去重。',
             f'查询日期：{date}；票价采集：{"开启" if want_prices else "未开启"}。',
             f'历史来源未知城市对：{summary["legacy_unknown"]}；质量问题：{summary["quality_issues"]}。',
             '跨日字段缺失时为未知，不推测。数据是采集时快照。']
    for phase, stats in summary['stages'].items():
        notes.append(stage_names[phase] + '：' + '，'.join(f'{s}={n}' for s, n in stats.items()))
    stale = [(key[1], key[2]) for key, state in states.items()
             if state['has_success'] and state['status'] != 'done']
    if stale:
        notes.append('未更新，保留上次成功数据：' + '；'.join(f'{f}→{t}' for f, t in stale))
    notes_text = '\n'.join(notes)
    wb = Workbook()
    ws = wb.active
    ws.title = 'OD班次矩阵'
    last_col = len(cities) + 2
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_col)
    total_label = '合计' if summary['status'] == 'done' else '已确认班次合计'
    ws.cell(1, 1, f'高铁班次 OD 班次矩阵（{mode}·{pair_label}，查询日期：{date}，{total_label}）')
    ws.cell(1, 1).font = TITLE_FONT
    ws.cell(1, 1).comment = Comment(notes_text, 'railspider')
    ws.row_dimensions[1].height = 28
    ws.cell(2, 1, '出发城市＼到达城市')
    for col, city in enumerate(cities, 2):
        ws.cell(2, col, city)
    ws.cell(2, last_col, total_label)
    _style_header(ws, 2, last_col)
    scope = set(tasks)
    status_labels = {'failed': '失败', 'pending': '未采集', 'review': '待核查'}
    grand = 0
    for ridx, fc in enumerate(cities, 3):
        ws.cell(ridx, 1, fc)
        subtotal = 0
        for cidx, tc in enumerate(cities, 2):
            key = ('city', fc, tc)
            state = states.get(key, {})
            if fc == tc:
                value = 0
            elif key not in scope:
                value = '范围外'
            elif state.get('has_success'):
                value = counts.get((fc, tc), 0)
                if value == 0 and state.get('snapshot_id') is None:
                    value = '历史待核查'
            else:
                value = status_labels.get(state.get('status'), '未采集')
            cell = ws.cell(ridx, cidx, value)
            if isinstance(value, int):
                subtotal += value
            if state.get('status') != 'done' and state.get('has_success'):
                cell.comment = Comment('未更新；保留上次成功快照。\n' + str(state.get('last_error') or ''), 'railspider')
                cell.fill = PatternFill('solid', fgColor='FFF2CC')
            elif not isinstance(value, int):
                cell.comment = Comment(str(state.get('last_error') or value), 'railspider')
        ws.cell(ridx, last_col, subtotal)
        grand += subtotal
    total_row = len(cities) + 3
    ws.cell(total_row, 1, total_label)
    for cidx, tc in enumerate(cities, 2):
        ws.cell(total_row, cidx, sum(counts.get((fc, tc), 0) for fc in cities if fc != tc))
    ws.cell(total_row, last_col, grand)
    if grand != len(details):
        raise ValueError('导出校验失败：矩阵合计与明细行数不一致')
    _style_header(ws, total_row, last_col)
    _border(ws, 2, 1, total_row, last_col)
    ws.freeze_panes = 'B3'
    _widths(ws, {1: 20, **{c: 14 for c in range(2, last_col + 1)}})

    def sheet(title, headers, values):
        target = wb.create_sheet(title)
        target.append(headers)
        for value in values:
            target.append(value)
        _style_header(target, 1, len(headers))
        _border(target, 1, 1, target.max_row, len(headers))
        target.cell(1, 1).comment = Comment(notes_text, 'railspider')
        target.freeze_panes = 'A2'
        target.auto_filter.ref = target.dimensions
        _widths(target, {c: 18 for c in range(1, len(headers)+1)})
        return target

    unknown = lambda value: value if value is not None and value != '' else '未知'
    provenance = lambda row: [unknown(row.get('source')), unknown(row.get('fetched_at')),
                              unknown(row.get('snapshot_id')), unknown(row.get('parser_version'))]
    sheet('车次明细', ['采集日期', '出发城市', '到达城市', '车次', '出发时间', '到达时间', '历时',
                       '内部车次标识', '复车次号', '始发日期', '来源接口', '采集时间', '快照ID', '解析版本', '车站映射快照ID'],
          [[date, r['from_city'], r['to_city'], r['station_train_code'], r['start_time'],
            r['arrive_time'], r['duration'], r['train_no'], '/'.join(sorted(r['aliases'])),
            unknown(r['start_train_date']), *provenance(r), unknown(r.get('station_map_id'))]
           for r in sorted(details, key=lambda r: (r['from_city'], r['to_city'], r['train_no']))])
    sheet('车次时刻表', ['车次', '始发站', '终到站', '站序', '车站', '到达', '出发', '内部车次标识',
                        '查询日期', '始发日期', '原始站序', '到达跨日', '出发跨日',
                        '来源接口', '采集时间', '快照ID', '解析版本', '校验状态'],
          [[r['code'], station_name(r, r['start_station']),
            station_name(r, r['end_station']), r['seq'], r['station_name'],
            r['arrive_time'], r['start_time'], r['train_no'], date, unknown(r.get('origin_date')),
            unknown(r.get('seq_text')), unknown(r.get('arrive_day_diff')), unknown(r.get('depart_day_diff')),
            *provenance(r), '映射待核查' if r.get('warnings') not in (None, '[]') else unknown(r.get('status'))]
           for r in schedules])
    sheet('票价表', ['采集日期', '车次', '出发城市', '到达城市', '出发站', '到达站', '席别', '票价(元)',
                    '内部车次标识', '始发日期', '出发站序', '到达站序', '来源接口', '采集时间',
                    '快照ID', '解析版本', '校验状态', '折扣比例', '折扣原码', '报价原码', '价格性质'],
          [[date, r['station_train_code'], r['from_city'], r['to_city'],
            station_name(r, r['fs']), station_name(r, r['ts']), r['seat_name'], r['price'],
            r['train_no'], unknown(r['start_train_date']), r['fs_no'], r['ts_no'], *provenance(r),
            unknown(r.get('status')), r.get('discount_ratio'), r.get('discount_block'),
            r.get('raw_block'), r.get('price_type')] for r in prices])
    # 临时文件写完再替换，避免导出中断破坏已有工作簿。
    import tempfile
    fd, temporary = tempfile.mkstemp(suffix='.xlsx', dir=export_dir)
    os.close(fd)
    try:
        wb.save(temporary)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return path
