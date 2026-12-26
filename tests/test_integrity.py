# -*- coding: utf-8 -*-
"""研究数据口径、原子续采和响应验证的离线回归。"""
import json
import pathlib
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

import requests
from openpyxl import load_workbook

from railspider import api, matrix, session
from railspider.config import DEFAULTS
from railspider.crawl import Crawler, build_city_tasks
from railspider.db import TrainDB
from railspider.pipeline import collect
from railspider.stations import StationIndex

DATE = '2026-10-08'
STATIONS = [{'code': code, 'name': name, 'city': city, 'pinyin': code.lower()}
            for code, name, city in [('VNP', '北京南', '北京'), ('BJP', '北京', '北京'),
                ('AOH', '上海虹桥', '上海'), ('GGQ', '广州南', '广州'), ('IOQ', '深圳北', '深圳')]]


def corridor(train='ID1', code='G1', fs='VNP', ts='AOH', origin='20261008', depart='08:00'):
    fields = [''] * 56
    for idx, value in {2: train, 3: code, 4: 'VNP', 5: 'AOH', 6: fs, 7: ts,
                       8: depart, 9: '12:00', 10: '04:00', 13: origin,
                       16: '01', 17: '07', 35: 'MO'}.items():
        fields[idx] = value
    return '|'.join(fields)


def payload(rows):
    return {'status': True, 'httpstatus': 200, 'data': {'result': rows}}


def stops_payload():
    return {'status': True, 'data': {'data': [
        {'station_no': '01', 'station_name': '北京南', 'arrive_time': '----',
         'start_time': '23:00', 'station_train_code': 'G1'},
        {'station_no': '07', 'station_name': '上海虹桥', 'arrive_time': '03:00',
         'start_time': '----', 'station_train_code': 'G1', 'arrive_day_diff': '1'}]}}


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = TrainDB(str(pathlib.Path(self.temp.name) / 'test.db'))
        self.index = StationIndex(STATIONS)
        self.db.save_stations(STATIONS)
        self.cfg = dict(DEFAULTS, workers=1, request_delay=(0, 0), min_request_interval=0,
                        max_retries=1, export_dir=self.temp.name)
        self.crawler = Crawler(self.db, self.index, self.cfg)
        self.tasks = build_city_tasks(['北京'], ['上海'])

    def tearDown(self):
        self.crawler.close()
        self.db.close()
        self.temp.cleanup()

    def save_corridor(self, rows=None, task=None):
        task = task or ('city', '北京', '上海')
        response = payload(rows if rows is not None else [corridor()])
        parsed = api.parse_corridor(response, DATE)
        self.db.ensure_city_tasks(DATE, [task])
        self.db.commit_corridor(DATE, task, parsed, 'queryG', {'date': DATE}, response,
                                self.crawler._station_map_id)
        return parsed

    def mock_fetch(self, response):
        self.crawler._session = Mock(return_value=object())
        self.crawler._get_json = Mock(return_value=response)

    def test_business_error_is_not_empty_result(self):
        for response in [{}, {'status': False, 'data': {'result': []}},
                         {'status': True, 'data': {}}, {'status': True, 'data': {'result': 'bad'}}]:
            with self.assertRaises(api.ValidationError):
                api.parse_corridor(response, DATE)
        self.assertEqual(api.parse_corridor(payload([]), DATE), [])

    def test_truncated_and_foreign_rows_require_review(self):
        with self.assertRaises(api.ReviewRequired):
            api.parse_corridor(payload(['x|y']), DATE)
        with self.assertRaises(api.ReviewRequired):
            api.parse_corridor(payload([corridor()]), DATE, {'GGQ'}, {'AOH'})

    def test_invalid_date_and_station_order(self):
        for line in [corridor(origin='bad'), corridor().replace('|01|07|', '|07|01|')]:
            with self.assertRaises(api.ReviewRequired):
                api.parse_corridor(payload([line]), DATE)

    def test_empty_duplicate_and_wrong_endpoint_stops(self):
        with self.assertRaises(api.ReviewRequired):
            api.parse_stops({'status': True, 'data': {'data': []}})
        response = stops_payload()
        response['data']['data'][1]['station_no'] = '01'
        with self.assertRaises(api.ReviewRequired):
            api.parse_stops(response)
        with self.assertRaises(api.ReviewRequired):
            api.parse_stops(stops_payload(), '广州南', '上海虹桥')

    def test_explicit_day_and_original_station_order(self):
        stops = api.parse_stops(stops_payload(), '北京南', '上海虹桥')
        self.assertEqual(stops[0]['seq_text'], '01')
        self.assertIsNone(stops[0]['arrive_day_diff'])
        self.assertEqual(stops[1]['arrive_day_diff'], 1)
        self.assertIsNone(stops[1]['depart_day_diff'])

    def test_price_units_and_empty_result(self):
        result = api.parse_prices({'status': True, 'data': {'M': '¥1995.0', 'D': '14550', 'MIN': '1'}})
        self.assertEqual({r[0]: r[2] for r in result}, {'M': 1995.0, 'D': 1455.0})
        with self.assertRaises(api.ReviewRequired):
            api.parse_prices({'status': True, 'data': {}})
        for value in ['NaN', '-10', 123]:
            with self.assertRaises(api.ReviewRequired):
                api.parse_prices({'status': True, 'data': {'M': '¥100', 'O': value}})

    def test_aliases_share_matrix_identity_and_tie_is_deterministic(self):
        self.save_corridor([corridor(code='G7812', fs='BJP'), corridor(code='G7813', fs='VNP')])
        _, details, _, _ = self.db.research_data(DATE, self.tasks, ('G', 'D', 'C'))
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]['aliases'], {'G7812', 'G7813'})
        self.assertEqual(details[0]['fs'], 'BJP')
        path = matrix.export_city_excel(self.db, DATE, ['北京'], ['上海'], ('G','D','C'), self.temp.name)
        wb = load_workbook(path)
        self.assertEqual(len(wb.sheetnames), 4)
        self.assertEqual(wb['OD班次矩阵'].cell(5, 4).value, wb['车次明细'].max_row - 1)
        self.assertEqual(wb['OD班次矩阵'].cell(4, 2).value, '未采集')
        self.assertEqual(wb['车次明细'].cell(2, 9).value, 'G7812/G7813')
        wb.close()

    def test_scope_does_not_include_other_selected_city_combinations(self):
        self.save_corridor()
        self.save_corridor([corridor('ID2', 'G2', 'GGQ', 'IOQ')], ('city','广州','深圳'))
        data = self.db.research_data(DATE, self.tasks, ('G', 'D', 'C'))
        self.assertEqual({r['train_no'] for r in data[0]}, {'ID1'})
        jobs = self.db.schedule_jobs(DATE, self.tasks, ('G', 'D', 'C'))
        self.assertEqual({r['train_no'] for r in jobs}, {'ID1'})

    def test_zero_and_out_of_scope_are_distinct(self):
        self.save_corridor([], ('city','北京','上海'))
        tasks = build_city_tasks(['北京'], ['上海','广州'])
        path = matrix.export_city_excel(self.db, DATE, ['北京'], ['上海','广州'], ('G','D','C'), self.temp.name, tasks=tasks)
        wb = load_workbook(path)
        self.assertEqual(wb['OD班次矩阵'].cell(3, 3).value, 0)
        self.assertEqual(wb['OD班次矩阵'].cell(3, 4).value, '未采集')
        self.assertEqual(wb['OD班次矩阵'].cell(4, 4).value, '范围外')
        self.assertEqual(wb['OD班次矩阵'].cell(3, 2).value, 0)
        wb.close()

    def test_corridor_commit_rolls_back_records_snapshot_and_state(self):
        self.db.ensure_city_tasks(DATE, [self.tasks[0]])
        self.db.conn.execute("CREATE TRIGGER reject_bad BEFORE INSERT ON corridor_rows WHEN NEW.train_no='BAD' BEGIN SELECT RAISE(ABORT,'bad'); END")
        rows = api.parse_corridor(payload([corridor(), corridor('BAD','G2')]), DATE)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.commit_corridor(DATE, self.tasks[0], rows, 'q', {}, {}, self.crawler._station_map_id)
        self.assertEqual(self.db.conn.execute('SELECT count(*) FROM corridor_rows').fetchone()[0], 0)
        self.assertEqual(self.db.conn.execute('SELECT count(*) FROM response_snapshots').fetchone()[0], 0)
        self.assertEqual(self.db.task_status(*self.tasks[0], DATE)[0], 'pending')

    def test_invalid_response_preserves_evidence_and_is_resumable(self):
        self.mock_fetch(payload(['broken']))
        result = self.crawler.crawl_corridors(DATE, self.tasks)
        self.assertEqual(result['review'], 2)
        self.assertEqual(len(self.db.pending_tasks(DATE)), 2)
        self.assertEqual(self.db.snapshot_payload(1), payload(['broken']))

    def test_origin_date_used_for_schedule_and_legacy_stops_are_not_trusted(self):
        self.save_corridor([corridor(origin='20261007')])
        self.db.mark_train('ID1', DATE, 'done')
        self.mock_fetch(stops_payload())
        result = self.crawler.crawl_stops(DATE, tasks=self.tasks)
        self.assertEqual(result['done'], 1)
        self.assertEqual(self.crawler._get_json.call_args.args[2]['depart_date'], '2026-10-07')
        schedule = self.db.research_data(DATE, self.tasks, ('G','D','C'))[2]
        self.assertEqual(schedule[0]['origin_date'], '2026-10-07')

    def test_schedule_rolls_back_previous_snapshot(self):
        self.save_corridor()
        self.mock_fetch(stops_payload())
        self.crawler.crawl_stops(DATE, tasks=self.tasks)
        rec = self.db.schedule_jobs(DATE, self.tasks, ('G',), refresh=True)[0]
        parsed = api.parse_stops(stops_payload())
        for s in parsed:
            s['station_code'] = self.index.code_of(s['station_name'])
        parsed[1]['station_name'] = 'BAD'
        self.db.conn.execute("CREATE TRIGGER reject_stop BEFORE INSERT ON instance_stops WHEN NEW.station_name='BAD' BEGIN SELECT RAISE(ABORT,'bad'); END")
        previous = self.db.conn.execute('SELECT snapshot_id FROM schedule_instances').fetchone()[0]
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.commit_schedule(DATE, rec, parsed, 'q', {}, {}, self.crawler._station_map_id, [])
        self.assertEqual(self.db.conn.execute('SELECT snapshot_id FROM schedule_instances').fetchone()[0], previous)
        self.assertEqual(self.db.conn.execute('SELECT count(*) FROM instance_stops').fetchone()[0], 2)

    def test_partial_legacy_prices_are_requeried_and_all_seats_committed(self):
        self.save_corridor()
        self.db.insert_price('ID1', DATE, 'VNP','AOH','M','一等座',10)
        self.mock_fetch({'status': True, 'data': {'M':'¥100', 'O':'¥60', 'D':'14550'}})
        self.assertEqual(self.crawler.crawl_prices(DATE, tasks=self.tasks)['done'], 1)
        self.assertEqual(self.db.conn.execute('SELECT count(*) FROM prices').fetchone()[0], 3)
        self.assertEqual(self.db.price_jobs(DATE, self.tasks, ('G',)), [])
        self.assertEqual(self.crawler._get_json.call_args.args[2]['from_station_no'], '01')

    def test_price_commit_rolls_back_all_seats_and_preserves_previous_snapshot(self):
        self.save_corridor()
        self.mock_fetch({'status':True,'data':{'M':'¥100'}})
        self.crawler.crawl_prices(DATE,tasks=self.tasks)
        row = self.db.price_jobs(DATE,self.tasks,('G',),True)[0]
        previous=self.db.conn.execute('SELECT snapshot_id FROM price_tasks').fetchone()[0]
        self.db.conn.execute("CREATE TRIGGER reject_price BEFORE INSERT ON prices WHEN NEW.seat_code='FAIL' BEGIN SELECT RAISE(ABORT,'bad'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.commit_prices(DATE,row,[('M','一等座',200),('FAIL','bad',100)],'q',{}, {},self.crawler._station_map_id)
        self.assertEqual(self.db.conn.execute('SELECT snapshot_id FROM price_tasks').fetchone()[0],previous)
        self.assertEqual(self.db.conn.execute('SELECT price FROM prices').fetchone()[0],100)

    def test_frozen_station_mapping_does_not_change_with_current_dictionary(self):
        self.save_corridor()
        ident=self.db.conn.execute('SELECT snapshot_id FROM corridor_rows').fetchone()[0]
        changed=[dict(s,name='新站名') if s['code']=='VNP' else s for s in STATIONS]
        self.db.save_stations(changed)
        self.assertEqual(self.db.snapshot_station_names(ident)['VNP'],'北京南')

    def test_successful_refresh_empty_result_removes_stale_corridors(self):
        self.save_corridor()
        self.mock_fetch(payload([]))
        self.crawler.crawl_corridors(DATE,[('city','北京','上海')],refresh=True)
        self.assertEqual(self.db.scoped_corridors(DATE,self.tasks,('G',)),[])
        self.assertEqual(self.db.city_states(DATE,self.tasks)[('city','北京','上海')]['status'],'done')

    def test_pipeline_reports_partial_instead_of_done_on_missing_stops(self):
        class EmptyStopsCrawler(Crawler):
            def _session(self, event):
                return object()
            def _get_json(self, sess,url,params,kind,cancel_event=None):
                if kind=='queryG':
                    return payload([corridor()]) if params['leftTicketDTO.from_station']=='VNP' else payload([])
                return {'status':True,'data':{'data':[]}}
        with patch('railspider.pipeline.Crawler',EmptyStopsCrawler):
            result=collect(self.db,self.index,self.cfg,DATE,['北京'],['上海'],want_prices=False)
        self.assertEqual(result['status'],'partial')
        self.assertEqual(result['quality']['stages']['stops'],{'review':1})

    def test_gui_partial_status_and_price_choice_are_preserved(self):
        import queue
        from railspider.gui import App
        app=App.__new__(App)
        app._set_busy=Mock()
        app.progress_label=Mock()
        app.status_var=Mock()
        app._log=Mock()
        app._close_after_done=False
        with patch('railspider.gui.messagebox.askyesno',return_value=False):
            app._handle_event(('done',True,'partial','sample.xlsx','部分完成'))
        app.status_var.set.assert_called_with('部分完成')
        app.db=self.db
        app.cfg=self.cfg
        app._events=queue.Queue()
        with patch('railspider.gui.matrix.export_city_excel',return_value='sample.xlsx') as export:
            app._export_worker(DATE,['北京'],['上海'],want_prices=False)
        self.assertFalse(export.call_args.kwargs['want_prices'])

    def test_failed_refresh_keeps_last_success_data(self):
        self.save_corridor()
        snapshot = self.db.conn.execute('SELECT snapshot_id FROM tasks').fetchone()[0]
        self.crawler._session = Mock(return_value=object())
        self.crawler._get_json = Mock(side_effect=session.FetchError('offline'))
        self.crawler.crawl_corridors(DATE, [('city','北京','上海')], refresh=True)
        self.assertEqual(self.db.conn.execute('SELECT snapshot_id FROM tasks').fetchone()[0], snapshot)
        self.assertEqual(len(self.db.research_data(DATE, self.tasks, ('G',))[1]), 1)
        self.assertEqual(self.db.city_states(DATE, self.tasks)[('city','北京','上海')]['status'], 'failed')

    def test_cancel_leaves_tasks_pending_without_failure(self):
        event = threading.Event()
        event.set()
        result = self.crawler.crawl_corridors(DATE, self.tasks, cancel_event=event)
        self.assertEqual(result['pending'], 2)
        self.assertEqual(result['failed'], 0)
        self.assertEqual(len(self.db.pending_tasks(DATE)), 2)

    def test_bounded_queue_stops_submitting_after_cancel(self):
        event = threading.Event()
        started = []
        def work(job):
            started.append(job)
            time.sleep(0.02)
            event.set()
            return job,0,'cancelled',None,0
        self.crawler._run_jobs('corridor', list(range(100)), work, 2, None, event)
        self.assertLessEqual(len(started), 4)

    def test_missing_mapping_is_preserved_and_quality_is_partial(self):
        self.save_corridor()
        response = stops_payload()
        response['data']['data'].insert(1, {'station_no':'02','station_name':'未知站','start_time':'23:30','arrive_time':'23:20'})
        self.mock_fetch(response)
        result = self.crawler.crawl_stops(DATE, tasks=self.tasks)
        self.assertEqual(result['quality_issues'], 1)
        self.assertEqual(self.db.conn.execute("SELECT station_name FROM instance_stops WHERE seq=2").fetchone()[0], '未知站')

    def test_pipeline_used_by_both_entrypoints(self):
        import railspider.cli as cli
        import railspider.gui as gui
        self.assertIs(cli.collect, collect)
        self.assertIs(gui.collect, collect)


class TransportTests(unittest.TestCase):
    def test_http_and_business_errors_do_not_succeed(self):
        cfg = dict(DEFAULTS, max_retries=1, request_delay=(0,0))
        for code, body in [(500, b'{"status":true}'), (200,b'{"status":false}'), (200,b'[]')]:
            response = Mock(status_code=code, content=body)
            response.raise_for_status.side_effect = requests.HTTPError('500') if code == 500 else None
            sess = Mock()
            sess.get.return_value = response
            with self.assertRaises(session.FetchError):
                session.get_json(sess, 'q', cfg=cfg)

    def test_initialization_reinitialization_and_retry_are_gated(self):
        sess = Mock()
        gate = Mock(return_value=True)
        with patch('railspider.session.requests.Session', return_value=sess):
            session.build_session(DEFAULTS, gate)
        session.reinit_session(sess, DEFAULTS, gate)
        self.assertEqual(gate.call_count, 2)
        response = Mock(status_code=200, content=b'\xef\xbb\xbf{"status":true,"data":{}}')
        sess.get.return_value = response
        session.get_json(sess, 'q', cfg=dict(DEFAULTS,request_delay=(0,0)), wait_fn=gate)
        self.assertEqual(gate.call_count, 3)

    def test_cancel_interrupts_backoff_without_request(self):
        event = threading.Event()
        event.set()
        sess = Mock()
        with self.assertRaises(session.Cancelled):
            session.get_json(sess, 'q', cfg=DEFAULTS, cancel_event=event)
        sess.get.assert_not_called()

    def test_cancel_during_network_error_is_not_a_failure(self):
        event=threading.Event()
        sess=Mock()
        def timeout(*args,**kwargs):
            event.set()
            raise requests.Timeout('timeout')
        sess.get.side_effect=timeout
        with self.assertRaises(session.Cancelled):
            session.get_json(sess,'q',cfg=dict(DEFAULTS,max_retries=1,request_delay=(0,0)),cancel_event=event)

    def test_retry_attempts_all_use_request_gate(self):
        gate=Mock(return_value=True)
        failure=Mock(status_code=500,content=b'{"status":true}')
        failure.raise_for_status.side_effect=requests.HTTPError('500')
        success=Mock(status_code=200,content=b'{"status":true,"data":{}}')
        sess=Mock()
        sess.get.side_effect=[failure,success]
        with patch('railspider.session.sleep'):
            session.get_json(sess,'q',cfg=dict(DEFAULTS,max_retries=2,request_delay=(0,0)),wait_fn=gate)
        self.assertEqual(gate.call_count,2)


class LegacyMigrationTests(unittest.TestCase):
    def test_project_database_copy_preserves_all_original_columns(self):
        original = pathlib.Path(__file__).resolve().parents[1] / '.research/2026-10-07/backup/root_database.db'
        if not original.exists():
            self.skipTest('No archived legacy database')
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / 'legacy.db'
            with closing(sqlite3.connect(original)) as source, closing(sqlite3.connect(path)) as dest:
                source.backup(dest)
                columns = {table: [r[1] for r in source.execute('PRAGMA table_info('+table+')')]
                           for table in ('stations','tasks','corridor_rows','trains','train_stops','prices','crawl_runs')}
                before = {table: source.execute('SELECT '+','.join(names)+' FROM '+table+' ORDER BY rowid').fetchall()
                          for table,names in columns.items()}
            db = TrainDB(str(path))
            for table,names in columns.items():
                self.assertEqual(before[table], db.conn.execute('SELECT '+','.join(names)+' FROM '+table+' ORDER BY rowid').fetchall(), table)
            self.assertTrue(pathlib.Path(str(path)+'.pre_integrity_v4.bak').exists())
            self.assertIsNotNone(db.conn.execute('SELECT start_train_date FROM corridor_rows WHERE raw IS NOT NULL LIMIT 1').fetchone()[0])
            db.close()


class ResearchProbeTests(unittest.TestCase):
    def test_request_budget_reserves_before_redirect_or_response(self):
        from tools.verify_live_integrity import Budget
        with tempfile.TemporaryDirectory() as folder:
            budget=Budget(pathlib.Path(folder)/'requests.json')
            with patch('tools.verify_live_integrity.time.sleep'):
                for _ in range(12):
                    budget.before()
                with self.assertRaises(session.Cancelled):
                    budget.before()
            self.assertEqual(budget.issued,12)

    def test_station_javascript_is_not_mistaken_for_antibot_page(self):
        from tools.verify_live_integrity import Budget
        with tempfile.TemporaryDirectory() as folder:
            budget=Budget(pathlib.Path(folder)/'requests.json')
            budget.requested_at='2026-10-07T12:00:00+00:00'
            response=Mock(status_code=200,content=b'var stations="data";')
            response.request.url='https://www.12306.cn/index/stations.js'
            response.json.side_effect=ValueError('Not JSON')
            budget.after(response)
            self.assertFalse(budget.event.is_set())


if __name__ == '__main__':
    unittest.main()
