# -*- coding: utf-8 -*-
"""打包后可运行的离线自检，无网络、无正式库写入。"""
import io
import json
import pathlib
import tempfile
import traceback

from openpyxl import load_workbook
from rich.console import Console

from . import __version__, api, matrix
from .crawl import build_city_tasks
from .db import TrainDB
from .stations import StationIndex


def run(output):
    result = {'version': __version__, 'ok': False}
    try:
        with tempfile.TemporaryDirectory() as folder:
            data = [{'code':'VNP','name':'北京南','city':'北京','pinyin':'beijingnan'},
                    {'code':'AOH','name':'上海虹桥','city':'上海','pinyin':'shanghaihongqiao'}]
            index = StationIndex(data)
            db = TrainDB(str(pathlib.Path(folder)/'selfcheck.db'))
            try:
                db.save_stations(data)
                map_id = db.save_station_map(index.stations, 'offline-fixture')
                tasks = build_city_tasks(['北京'],['上海'])
                db.ensure_city_tasks('2026-10-08', tasks)
                fields = ['']*56
                for k,v in {2:'SELFTEST',3:'G1',4:'VNP',5:'AOH',6:'VNP',7:'AOH',8:'08:00',
                            9:'12:00',10:'04:00',13:'20261008',16:'01',17:'07',35:'MO'}.items():
                    fields[k]=v
                payload = {'status':True,'data':{'result':['|'.join(fields)]}}
                rows=api.parse_corridor(payload,'2026-10-08')
                db.commit_corridor('2026-10-08',('city','北京','上海'),rows,'fixture',{},payload,map_id)
                empty={'status':True,'data':{'result':[]}}
                db.commit_corridor('2026-10-08',('city','上海','北京'),[],'fixture',{},empty,map_id)
                path=matrix.export_city_excel(db,'2026-10-08',['北京'],['上海'],('G','D','C'),folder,want_prices=False)
                wb=load_workbook(path)
                assert len(wb.sheetnames)==4
                assert wb['OD班次矩阵'].cell(5,4).value==wb['车次明细'].max_row-1==1
                assert wb['OD班次矩阵'].cell(4,2).value==0
                wb.close()
                stream=io.StringIO()
                Console(file=stream).print('高铁班次采集',style='green')
                result.update(ok=True, sheets=4, matrix_total=1, rich_unicode=True)
            finally:
                db.close()
    except Exception:
        result['error']=traceback.format_exc()
    pathlib.Path(output).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return 0 if result['ok'] else 1
