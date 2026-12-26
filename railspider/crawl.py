# -*- coding: utf-8 -*-
"""城市对走廊、运行实例时刻表与区段票价的原子续采。"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from . import api, session
from .config import DEFAULTS


def build_city_tasks(from_cities, to_cities):
    pairs = {(f, t) for f in from_cities for t in to_cities if f != t}
    pairs |= {(t, f) for f, t in pairs}
    return [('city', f, t) for f, t in sorted(pairs)]


def union_cities(from_cities, to_cities):
    return list(dict.fromkeys(list(from_cities) + list(to_cities)))


QUERYG_URL = 'https://kyfw.12306.cn/otn/leftTicket/queryG'
STOPS_URL = 'https://kyfw.12306.cn/otn/czxx/queryByTrainNo'
PRICE_URL = 'https://kyfw.12306.cn/otn/leftTicket/queryTicketPrice'


class Crawler:
    def __init__(self, db, index, cfg=None):
        self.db, self.index = db, index
        self.cfg = dict(DEFAULTS, **(cfg or {}))
        self._local = threading.local()
        self._gate = threading.Lock()
        self._cooldown_until = 0.0
        self._last_req_at = 0.0
        self._block_count = 0
        self._cooldown_streak = 0
        self._on_status = None
        self._sessions = []
        self._session_lock = threading.Lock()
        self._station_map_id = db.save_station_map(index.stations, index.source)
        self._scope = None

    def close(self):
        for sess in self._sessions:
            sess.close()
        self._sessions.clear()

    def _ready(self, cancel_event):
        while True:
            if cancel_event and cancel_event.is_set():
                raise session.Cancelled('已停止')
            with self._gate:
                now = time.monotonic()
                remaining = max(self._cooldown_until - now,
                                self._last_req_at + float(self.cfg['min_request_interval']) - now)
                if remaining <= 0:
                    self._last_req_at = now
                    return True
            session.sleep(min(remaining, 0.25), cancel_event)

    def _session(self, cancel_event):
        sess = getattr(self._local, 'sess', None)
        if sess is None:
            sess = session.build_session(self.cfg, lambda: self._ready(cancel_event), cancel_event)
            self._local.sess = sess
            with self._session_lock:
                self._sessions.append(sess)
        return sess

    def _on_anti_bot(self, hint=''):
        message = None
        with self._gate:
            self._block_count += 1
            if self._block_count >= self.cfg['anti_bot_threshold']:
                self._block_count = 0
                self._cooldown_streak += 1
                cooldown = min(self.cfg['anti_bot_cooldown_max'],
                               self.cfg['anti_bot_cooldown'] * 2 ** min(self._cooldown_streak-1, 20))
                self._cooldown_until = time.monotonic() + cooldown
                message = f'命中风控（{hint}），全局冷却 {cooldown} 秒'
        if message and self._on_status:
            self._on_status(message)

    def _get_json(self, sess, url, params, kind, cancel_event=None):
        payload = session.get_json(sess, url, params, self.cfg, kind,
                                   self._on_anti_bot, lambda: self._ready(cancel_event), cancel_event)
        with self._gate:
            self._block_count = self._cooldown_streak = 0
        return payload

    def _run_jobs(self, phase, jobs, work, workers, on_progress, cancel_event):
        total = len(jobs)
        summary = {'total': total, 'done': 0, 'failed': 0, 'review': 0,
                   'cancelled': 0, 'pending': 0, 'quality_issues': 0}
        if on_progress:
            on_progress(phase, 0, total)
        iterator = iter(jobs)
        pool = ThreadPoolExecutor(max_workers=workers)
        futures = {}
        completed = 0

        def fill():
            while len(futures) < workers * 2 and not (cancel_event and cancel_event.is_set()):
                try:
                    job = next(iterator)
                except StopIteration:
                    break
                futures[pool.submit(work, job)] = job

        try:
            fill()
            while futures:
                if cancel_event and cancel_event.is_set():
                    break
                ready, _ = wait(futures, timeout=0.2, return_when=FIRST_COMPLETED)
                for future in ready:
                    futures.pop(future)
                    key, count, status, error, quality = future.result()
                    summary[status] += 1
                    summary['quality_issues'] += quality
                    completed += 1
                    if on_progress:
                        on_progress(phase, completed, total, task=key, rows=count, err=error)
                fill()
        except KeyboardInterrupt:
            if cancel_event:
                cancel_event.set()
            raise
        finally:
            for future in futures:
                future.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
            # 已开始的任务可能在停止时完成；报告它们的真实状态。
            for future in futures:
                if not future.cancelled():
                    key, count, status, error, quality = future.result()
                    summary[status] += 1
                    summary['quality_issues'] += quality
                    completed += 1
            summary['pending'] = total - completed
        return summary

    def _check_cancel(self, cancel_event):
        if cancel_event and cancel_event.is_set():
            raise session.Cancelled('已停止')

    def crawl_corridors(self, date, tasks, workers=None, on_progress=None,
                        cancel_event=None, on_status=None, refresh=False):
        self._scope = list(tasks)
        self._on_status = on_status
        self.db.ensure_city_tasks(date, tasks)
        states = self.db.city_states(date, tasks)
        jobs = [task for task in tasks if refresh or states[task]['status'] != 'done']

        def work(task):
            payload, params = None, {}
            try:
                self._check_cancel(cancel_event)
                kind, fc, tc = task
                if kind != 'city':
                    raise api.ValidationError('正式采集只接受城市对任务')
                fs, ts = self.index.city_codes(fc), self.index.city_codes(tc)
                if not fs or not ts:
                    raise api.ValidationError('城市缺少车站代码')
                params = {'leftTicketDTO.train_date': date,
                          'leftTicketDTO.from_station': fs[0],
                          'leftTicketDTO.to_station': ts[0], 'purpose_codes': 'ADULT'}
                payload = self._get_json(self._session(cancel_event), QUERYG_URL, params, 'queryG', cancel_event)
                rows = api.parse_corridor(payload, date, set(fs), set(ts))
                self._check_cancel(cancel_event)
                self.db.commit_corridor(date, task, rows, QUERYG_URL, params, payload, self._station_map_id)
                return task, len(rows), 'done', None, 0
            except session.Cancelled:
                return task, 0, 'cancelled', None, 0
            except session.Non200Error as exc:
                self.db.record_problem('corridor', task, date, 'failed', str(exc), QUERYG_URL,
                                       params, payload, self._station_map_id)
                if cancel_event:
                    cancel_event.set()
                raise
            except Exception as exc:
                state = 'review' if isinstance(exc, api.ValidationError) else 'failed'
                self.db.record_problem('corridor', task, date, state, str(exc), QUERYG_URL,
                                       params, payload, self._station_map_id)
                return task, 0, state, str(exc), int(state == 'review')
        return self._run_jobs('corridor', jobs, work, max(1, workers or self.cfg['workers']),
                              on_progress, cancel_event)

    def _tasks(self, tasks):
        if tasks is None:
            tasks = self._scope
        if tasks is None:
            raise ValueError('必须传入本次城市对任务集合')
        return tasks

    def crawl_stops(self, date, workers=None, on_progress=None, cancel_event=None,
                    on_status=None, train_classes=None, tasks=None, refresh=False):
        self._on_status = on_status
        jobs = self.db.schedule_jobs(date, self._tasks(tasks),
                                     train_classes or self.cfg['train_classes'], refresh)
        def work(rec):
            key = (rec['train_no'], rec['start_train_date'] or '')
            payload, params = None, {}
            try:
                self._check_cancel(cancel_event)
                if not rec['start_train_date']:
                    raise api.ReviewRequired('历史记录始发日期未知，须刷新城市对')
                params = {'train_no': rec['train_no'],
                          'from_station_telecode': rec['start_station'],
                          'to_station_telecode': rec['end_station'],
                          'depart_date': rec['start_train_date']}
                payload = self._get_json(self._session(cancel_event), STOPS_URL, params, 'queryByTrainNo', cancel_event)
                start_name = self.index.name_of(rec['start_station'])
                end_name = self.index.name_of(rec['end_station'])
                stops = api.parse_stops(payload, start_name, end_name)
                warnings = []
                if not start_name or not end_name:
                    warnings.append('始终站映射缺失，无法完全校验')
                for st in stops:
                    st['station_code'] = st['station_code'] or self.index.code_of(st['station_name'])
                    if not st['station_code'] or not self.index.city_of(st['station_code']):
                        warnings.append(f'未知车站映射: {st["station_name"]}')
                self._check_cancel(cancel_event)
                self.db.commit_schedule(date, rec, stops, STOPS_URL, params, payload, self._station_map_id, warnings)
                return key, len(stops), 'done', None, len(warnings)
            except session.Cancelled:
                return key, 0, 'cancelled', None, 0
            except session.Non200Error as exc:
                self.db.record_problem('stops', key, date, 'failed', str(exc), STOPS_URL,
                                       params, payload, self._station_map_id)
                if cancel_event:
                    cancel_event.set()
                raise
            except Exception as exc:
                state = 'review' if isinstance(exc, api.ValidationError) else 'failed'
                self.db.record_problem('stops', key, date, state, str(exc), STOPS_URL,
                                       params, payload, self._station_map_id)
                return key, 0, state, str(exc), int(state == 'review')
        return self._run_jobs('stops', jobs, work, max(1, workers or self.cfg['workers']),
                              on_progress, cancel_event)

    def supplement_prices(self, rec, required, cancel_event=None):
        """显式选择单区间及目标席别。接口按区间返回，落库只补缺。"""
        required = tuple(required)
        plan = self.db.supplement(rec, required)
        if not plan['missing']:
            return plan
        self._check_cancel(cancel_event)
        params = plan['params']
        payload = self._get_json(self._session(cancel_event), PRICE_URL, params,
                                 'queryTicketPrice', cancel_event)
        self._check_cancel(cancel_event)
        return self.db.supplement(rec, required, (PRICE_URL, params, payload))

    def crawl_prices(self, date, od_pairs=None, workers=None, on_progress=None,
                     cancel_event=None, on_status=None, train_classes=None, tasks=None, refresh=False):
        self._on_status = on_status
        jobs = self.db.price_jobs(date, self._tasks(tasks),
                                  train_classes or self.cfg['train_classes'], refresh, od_pairs)
        def work(rec):
            key = (rec['train_no'], date, rec['fs'], rec['ts'])
            payload, params = None, {}
            try:
                self._check_cancel(cancel_event)
                if not rec['fs_no'] or not rec['ts_no'] or not rec['seat_types']:
                    raise api.ReviewRequired('缺少站序或席别')
                if rec.get('snapshot_id') and rec.get('raw') and rec['task_status'] == 'done':
                    fields = api.parse_queryg_row(rec['raw'].split('|'))
                    try:
                        quotes = api.parse_queryg_quotes(fields['yp_info_new'],
                            fields['seat_discount_info'], rec['seat_types'])
                    except api.ReviewRequired:
                        pass  # 缺失或不能唯一解释的报价，沿用原单区间查询
                    else:
                        prices = [(x['seat_code'], x['seat_name'], x['price'])
                                  for x in quotes.values()]
                        self._check_cancel(cancel_event)
                        self.db.commit_prices(date, rec, prices, QUERYG_URL, None, None,
                                               self._station_map_id, corridor_id=rec['snapshot_id'])
                        return key, len(prices), 'done', None, 0
                params = {'train_no': rec['train_no'], 'from_station_no': rec['fs_no'],
                          'to_station_no': rec['ts_no'], 'seat_types': rec['seat_types'], 'train_date': date}
                payload = self._get_json(self._session(cancel_event), PRICE_URL, params, 'queryTicketPrice', cancel_event)
                prices = api.parse_prices(payload)
                self._check_cancel(cancel_event)
                self.db.commit_prices(date, rec, prices, PRICE_URL, params, payload, self._station_map_id)
                return key, len(prices), 'done', None, 0
            except session.Cancelled:
                return key, 0, 'cancelled', None, 0
            except session.Non200Error as exc:
                self.db.record_problem('prices', key, date, 'failed', str(exc), PRICE_URL,
                                       params, payload, self._station_map_id)
                if cancel_event:
                    cancel_event.set()
                raise
            except Exception as exc:
                state = 'review' if isinstance(exc, api.ValidationError) else 'failed'
                self.db.record_problem('prices', key, date, state, str(exc), PRICE_URL,
                                       params, payload, self._station_map_id)
                return key, 0, state, str(exc), int(state == 'review')
        return self._run_jobs('prices', jobs, work, max(1, workers or self.cfg['workers']),
                              on_progress, cancel_event)
