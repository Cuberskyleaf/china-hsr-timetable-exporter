# -*- coding: utf-8 -*-
from pathlib import Path
from openpyxl import load_workbook
from collections import defaultdict
import math, sys

for f in Path('导出/GTFS').glob(sys.argv[1] if len(sys.argv) > 1 else '*.xlsx'):
    if not f.name.startswith('2026-'):
        continue
    w = load_workbook(f, read_only=True, data_only=True)
    group = defaultdict(list)
    ids = set()
    seen = set()
    for row in w['车次明细'].iter_rows(min_row=2, values_only=True):
        key = row[:2] + (row[4],)
        assert key not in seen and row[0] != row[1]
        seen.add(key)
        ids.add(row[4])
        group[row[:2]].append(row[9])
    for title, fn in [('班次矩阵', len), ('最短时间_分钟', min), ('平均时间_分钟', lambda a: sum(a) / len(a))]:
        rows = w[title].values
        head = next(rows)
        n = 0
        for row in rows:
            for v, val in zip(head[1:], row[1:]):
                if title == '班次矩阵' and val == 0:
                    assert (row[0], v) not in group
                elif val is not None:
                    assert math.isclose(val, fn(group[row[0], v]))
                    n += 1
        assert n == len(group)
    stops = defaultdict(list)
    for row in w['全程停站'].iter_rows(min_row=2, values_only=True):
        stops[row[1]].append(row[2])
    assert ids == set(stops) and all(len(x) >= 2 and x == sorted(set(x)) for x in stops.values())
    print(f, len(seen), len(group), len(ids), sum(map(len, stops.values())), flush=True)
    w.close()
