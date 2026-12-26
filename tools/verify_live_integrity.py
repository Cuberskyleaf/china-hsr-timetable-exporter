# -*- coding: utf-8 -*-
"""最多12个请求的低频对照；不启动全国爬取，不写正式库。"""
import argparse
import datetime
import gzip
import hashlib
import json
import pathlib
import sys
import threading
import time
import urllib.parse
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import requests
from openpyxl import load_workbook
from railspider import api, matrix, session, stations
from railspider.config import DEFAULTS
from railspider.crawl import Crawler, build_city_tasks
from railspider.db import TrainDB


class Budget:
    def __init__(self, output):
        self.output = output
        self.records = []
        self.issued = 0
        self.last = 0
        self.event = threading.Event()
        self.lock = threading.Lock()

    def before(self):
        with self.lock:
            if self.event.is_set() or self.issued >= 12:
                self.event.set()
                raise session.Cancelled('研究请求预算用尽或遭遇风控')
            # 发送前预留配额，重定向的嵌套send同样计数。
            self.issued += 1
            time.sleep(max(0, self.last + 2 - time.monotonic()))
            self.last = time.monotonic()
            self.requested_at = datetime.datetime.now(datetime.timezone.utc).isoformat()

    def after(self, response):
        path = urllib.parse.urlsplit(response.request.url)
        item = {'source': urllib.parse.urlunsplit((path.scheme,path.netloc,path.path,'','')),
                'requested_at': self.requested_at,
                'params': urllib.parse.parse_qs(path.query), 'http_status': response.status_code,
                'captured_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                'bytes': len(response.content), 'sha256': hashlib.sha256(response.content).hexdigest()}
        try:
            payload = response.json()
            item['keys'] = list(payload)
            item['business_status'] = payload.get('status')
            data = payload.get('data')
            item['data_type'] = type(data).__name__
            if isinstance(data, list):
                item['records'] = len(data)
            elif isinstance(data, dict):
                item['data_keys'] = list(data)
                for key in ('data','result'):
                    if isinstance(data.get(key), list):
                        item['records'] = len(data[key])
            if payload.get('status') is not True:
                self.event.set()
        except ValueError:
            if not path.path.endswith(('/init', '.js')):
                self.event.set()
                item['error'] = '非JSON响应，停止验证'
        if response.status_code in (403,429):
            self.event.set()
        self.records.append(item)
        self.output.write_text(json.dumps(self.records,ensure_ascii=False,indent=2),encoding='utf-8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--date', default='2026-10-08')
    parser.add_argument('--mode', choices=['catalog','sample'], default='sample')
    args = parser.parse_args()
    folder = ROOT / '.research/2026-10-07/validation'
    folder.mkdir(parents=True,exist_ok=True)
    name = args.mode + '-' + args.date
    budget = Budget(folder / (name + '-requests.json'))
    real_send = requests.Session.send

    def limited_send(sess, request, **kwargs):
        budget.before()
        try:
            response = real_send(sess, request, **kwargs)
        except requests.RequestException as exc:
            budget.records.append({'url':request.url,'error':str(exc)})
            budget.event.set()
            raise
        budget.after(response)
        return response

    with patch.object(requests.Session, 'send', limited_send):
        if args.mode == 'catalog':
            catalog = []
            with requests.Session() as sess:
                for prefix in ('G','D','C'):
                    response = sess.get('https://mobile.12306.cn/weixin/wxcore/queryTrain',
                        params={'ticket_no':prefix,'depart_date':args.date.replace('-','')}, timeout=12)
                    response.raise_for_status()
                    result = response.json()
                    if result.get('status') is not True or not isinstance(result.get('data'),list):
                        raise ValueError('目录响应结构异常')
                    catalog.extend(result['data'])
            raw = json.dumps(catalog,ensure_ascii=False).encode('utf-8')
            (folder / (name+'.json.gz')).write_bytes(gzip.compress(raw))
            summary = {'date':args.date,'records':len(catalog),
                       'distinct_ids':len({r['train_code'] for r in catalog}),
                       'requests':len(budget.records),'complete_nationwide':'未证明'}
        else:
            # 官方站表先同步；来源与hash另存，不修改正式数据库。
            station_response = requests.get(DEFAULTS['station_js_url'],timeout=12)
            station_response.raise_for_status()
            index = stations.StationIndex(stations.parse_stations(station_response.content.decode('utf-8')),
                                          source=DEFAULTS['station_js_url'])
            if len(index.stations) < 100:
                raise ValueError('车站表缺失或异常')
            db = TrainDB(str(folder / (name+'.db')))
            db.save_stations(index.stations)
            cfg = dict(DEFAULTS,workers=1,max_retries=1,min_request_interval=2,request_delay=(0,0),
                       export_dir=str(folder / '导出'))
            crawler = Crawler(db,index,cfg)
            tasks = build_city_tasks(['北京'],['上海']) + build_city_tasks(['广州'],['深圳'])
            status = {}
            try:
                status['corridor'] = crawler.crawl_corridors(args.date,tasks,refresh=True,cancel_event=budget.event)
                # 只抽两条时刻表和两条精确区段票价，避免稠密走廊的大量请求。
                def sample(records):
                    picked = []
                    for city in ('北京','广州'):
                        row = next((r for r in records if r['from_city'] == city), None)
                        if row:
                            picked.append(row)
                    return picked
                original_schedule_jobs = db.schedule_jobs
                original_price_jobs = db.price_jobs
                with patch.object(db,'schedule_jobs',side_effect=lambda *a,**k: sample(original_schedule_jobs(*a,**k))):
                    status['stops'] = crawler.crawl_stops(args.date,tasks=tasks,refresh=True,cancel_event=budget.event)
                with patch.object(db,'price_jobs',side_effect=lambda *a,**k: sample(original_price_jobs(*a,**k))):
                    status['prices'] = crawler.crawl_prices(args.date,tasks=tasks,refresh=True,cancel_event=budget.event)
                exports = []
                for fc,tc in [('北京','上海'),('广州','深圳')]:
                    path = matrix.export_city_excel(db,args.date,[fc],[tc],cfg['train_classes'],cfg['export_dir'])
                    wb = load_workbook(path)
                    grand = wb['OD班次矩阵'].cell(5,4).value
                    detail_count = wb['车次明细'].max_row-1
                    if grand != detail_count or len(wb.sheetnames) != 4:
                        raise AssertionError('Excel口径校验失败')
                    exports.append({'path':path,'matrix_total':grand,'detail_rows':detail_count,'sheets':wb.sheetnames})
                    wb.close()
                catalog_file = folder / ('catalog-'+args.date+'.json.gz')
                comparison = None
                if catalog_file.exists():
                    catalog_ids = {r['train_code'] for r in json.loads(gzip.decompress(catalog_file.read_bytes()))}
                    import re
                    catalog_codes = {code for r in json.loads(gzip.decompress(catalog_file.read_bytes()))
                                     for code in re.findall(r'[GDC][0-9]+', r['ticket_no'])}
                    corridor_ids = {r['train_no'] for r in db.scoped_corridors(args.date,tasks,cfg['train_classes'],True)}
                    corridor_records = db.scoped_corridors(args.date,tasks,cfg['train_classes'],True)
                    comparison = {'corridor_distinct_ids':len(corridor_ids),
                                  'absent_in_catalog':sorted(corridor_ids-catalog_ids),
                                  'absent_display_codes':sorted({r['station_train_code'] for r in corridor_records
                                                               if r['station_train_code'] not in catalog_codes}),
                                  'note':'仅两组城市对；目录出现不等于该区段可售票'}
                summary = {'date':args.date,'requests':len(budget.records),'phases':status,
                           'quality':db.quality_summary(args.date,tasks,cfg['train_classes']),
                           'exports':exports,'catalog_comparison':comparison,
                           'scope':'两组城市对双向完整查询，时刻表与票价各抽样两条'}
            finally:
                crawler.close()
                db.close()
    (folder / (name+'-summary.json')).write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
