# -*- coding: utf-8 -*-
"""增量数据模型、原子任务提交与范围内研究数据查询。"""
import datetime
import hashlib
import json
import os
import sqlite3
import zlib
from contextlib import closing

from . import api


def now_iso():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec='seconds')


def backup_before_migration(path):
    if path == ':memory:' or not os.path.isfile(path):
        return
    with closing(sqlite3.connect(path)) as source:
        if source.execute("SELECT 1 FROM sqlite_master WHERE name='integrity_meta'").fetchone():
            return
        backup = path + '.pre_integrity_v4.bak'
        if not os.path.exists(backup):
            with closing(sqlite3.connect(backup)) as dest:
                source.backup(dest)


class IntegrityStore:
    def migrate_integrity(self):
        with self._lock, self.conn:
            self.conn.executescript('''
                CREATE TABLE IF NOT EXISTS integrity_meta (version INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS station_maps (
                    id TEXT PRIMARY KEY, source TEXT, captured_at TEXT, payload BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS response_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT, params TEXT,
                    fetched_at TEXT, parser_version TEXT, station_map_id TEXT,
                    sha256 TEXT, payload BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS quality_issues (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, phase TEXT, task_key TEXT,
                    query_date TEXT, message TEXT, snapshot_id INTEGER, created_at TEXT);
                CREATE TABLE IF NOT EXISTS schedule_instances (
                    train_no TEXT, origin_date TEXT, code TEXT, start_station TEXT, end_station TEXT,
                    status TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0, last_error TEXT,
                    snapshot_id INTEGER, updated_at TEXT, warnings TEXT DEFAULT '[]',
                    PRIMARY KEY(train_no, origin_date));
                CREATE TABLE IF NOT EXISTS instance_stops (
                    train_no TEXT, origin_date TEXT, seq INTEGER, seq_text TEXT,
                    station_code TEXT, station_name TEXT, station_train_code TEXT,
                    arrive_time TEXT, start_time TEXT, arrive_day_diff INTEGER, depart_day_diff INTEGER,
                    PRIMARY KEY(train_no, origin_date, seq));
                CREATE TABLE IF NOT EXISTS price_tasks (
                    train_no TEXT, date TEXT, fs TEXT, ts TEXT, origin_date TEXT,
                    status TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0, last_error TEXT,
                    snapshot_id INTEGER, updated_at TEXT,
                    PRIMARY KEY(train_no, date, fs, ts));
                CREATE INDEX IF NOT EXISTS idx_quality_date ON quality_issues(query_date);
                CREATE INDEX IF NOT EXISTS idx_price_tasks_date ON price_tasks(date);
            ''')
            for table, additions in {
                'corridor_rows': {'start_train_date': 'TEXT', 'snapshot_id': 'INTEGER',
                                 'from_city': 'TEXT', 'to_city': 'TEXT'},
                'tasks': {'snapshot_id': 'INTEGER', 'has_success': 'INTEGER DEFAULT 0'},
                'prices': {'snapshot_id': 'INTEGER'},
            }.items():
                existing = {r[1] for r in self.conn.execute('PRAGMA table_info(' + table + ')')}
                for name, definition in additions.items():
                    if name not in existing:
                        self.conn.execute(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')
            if not self.conn.execute('SELECT 1 FROM integrity_meta').fetchone():
                self.conn.execute("UPDATE tasks SET has_success=1 WHERE status='done'")
                self.conn.execute('''UPDATE corridor_rows SET
                    from_city=(SELECT city FROM stations WHERE code=fs),
                    to_city=(SELECT city FROM stations WHERE code=ts)''')
                for train_no, fs, ts, date, raw in self.conn.execute(
                        'SELECT train_no,fs,ts,date,raw FROM corridor_rows').fetchall():
                    fields = (raw or '').split('|')
                    origin = api.normalize_date(fields[13]) if len(fields) > 13 else None
                    if origin:
                        self.conn.execute('''UPDATE corridor_rows SET start_train_date=?
                            WHERE train_no=? AND fs=? AND ts=? AND date=?''',
                            (origin, train_no, fs, ts, date))
                self.conn.execute('INSERT INTO integrity_meta VALUES (4)')

    def save_station_map(self, stations, source):
        raw = json.dumps(sorted(stations, key=lambda s: s['code']), ensure_ascii=False,
                         sort_keys=True).encode('utf-8')
        ident = hashlib.sha256(raw).hexdigest()
        with self._lock, self.conn:
            self.conn.execute('INSERT OR IGNORE INTO station_maps VALUES (?,?,?,?)',
                              (ident, source, now_iso(), zlib.compress(raw)))
        return ident

    def _snapshot(self, source, params, payload, station_map_id):
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode('utf-8')
        return self.conn.execute('''INSERT INTO response_snapshots
            (source,params,fetched_at,parser_version,station_map_id,sha256,payload)
            VALUES (?,?,?,?,?,?,?)''', (source, json.dumps(params, ensure_ascii=False), now_iso(),
            api.PARSER_VERSION, station_map_id, hashlib.sha256(raw).hexdigest(), zlib.compress(raw))).lastrowid

    def snapshot_payload(self, ident):
        with self._lock:
            row = self.conn.execute('SELECT payload FROM response_snapshots WHERE id=?', (ident,)).fetchone()
        return json.loads(zlib.decompress(row[0]).decode('utf-8')) if row else None

    def snapshot_station_names(self, ident):
        with self._lock:
            row = self.conn.execute('''SELECT m.payload FROM station_maps m
                JOIN response_snapshots s ON s.station_map_id=m.id WHERE s.id=?''', (ident,)).fetchone()
        if not row:
            return None
        return {r['code']: r['name'] for r in json.loads(zlib.decompress(row[0]).decode('utf-8'))}

    def ensure_city_tasks(self, date, tasks):
        with self._lock, self.conn:
            self.conn.executemany('''INSERT OR IGNORE INTO tasks
                (task_type,f,t,date,status,attempts,updated_at) VALUES (?,?,?,?,'pending',0,?)''',
                [(kind, f, t, date, now_iso()) for kind, f, t in tasks])

    def city_states(self, date, tasks):
        with self._lock:
            rows = self.conn.execute('''SELECT task_type,f,t,status,snapshot_id,has_success,last_error
                FROM tasks WHERE date=?''', (date,)).fetchall()
        wanted = set(tasks)
        return {(r[0], r[1], r[2]): {'status': r[3], 'snapshot_id': r[4],
                'has_success': bool(r[5]), 'last_error': r[6]} for r in rows if tuple(r[:3]) in wanted}

    def commit_corridor(self, date, task, rows, source, params, payload, station_map_id):
        kind, fc, tc = task
        with self._lock, self.conn:
            snapshot = self._snapshot(source, params, payload, station_map_id)
            # 成功刷新完全替换该城市对；失败不会删除此前成功结果。
            self.conn.execute('DELETE FROM corridor_rows WHERE date=? AND from_city=? AND to_city=?',
                              (date, fc, tc))
            for row in rows:
                self.conn.execute('''INSERT OR REPLACE INTO corridor_rows
                    (train_no,fs,ts,date,station_train_code,start_station,end_station,start_time,
                     arrive_time,duration,fs_no,ts_no,seat_types,seats,raw,start_train_date,
                     snapshot_id,from_city,to_city) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (row['train_no'], row['fs'], row['ts'], date, row['station_train_code'],
                     row['start_station'], row['end_station'], row['start_time'], row['arrive_time'],
                     row['duration'], row['fs_no'], row['ts_no'], row['seat_types'],
                     json.dumps(row['seats'], ensure_ascii=False), row['raw'], row['start_train_date'],
                     snapshot, fc, tc))
                self.conn.execute('''INSERT OR IGNORE INTO trains
                    (train_no,date,station_train_code,start_station,end_station,seat_types,status,attempts)
                    VALUES (?,?,?,?,?,?,'pending',0)''', (row['train_no'], date,
                    row['station_train_code'], row['start_station'], row['end_station'], row['seat_types']))
            self.conn.execute('''UPDATE tasks SET status='done',attempts=attempts+1,
                last_error=NULL,updated_at=?,snapshot_id=?,has_success=1
                WHERE task_type=? AND f=? AND t=? AND date=?''', (now_iso(), snapshot, kind, fc, tc, date))

    def record_problem(self, phase, key, date, status, message, source=None, params=None,
                       payload=None, station_map_id=None):
        with self._lock, self.conn:
            snapshot = self._snapshot(source, params, payload, station_map_id) if payload is not None else None
            self.conn.execute('''INSERT INTO quality_issues
                (phase,task_key,query_date,message,snapshot_id,created_at) VALUES (?,?,?,?,?,?)''',
                (phase, json.dumps(key, ensure_ascii=False), date, message, snapshot, now_iso()))
            if phase == 'corridor':
                self.conn.execute('''UPDATE tasks SET status=?,attempts=attempts+1,last_error=?,updated_at=?
                    WHERE task_type=? AND f=? AND t=? AND date=?''',
                    (status, message, now_iso(), *key, date))
            elif phase == 'stops':
                self.conn.execute('''UPDATE schedule_instances SET status=?,attempts=attempts+1,
                    last_error=?,updated_at=? WHERE train_no=? AND origin_date=?''',
                    (status, message, now_iso(), *key))
                self.conn.execute('UPDATE trains SET status=?,last_error=? WHERE train_no=? AND date=?',
                                  (status, message, key[0], date))
            else:
                self.conn.execute('''UPDATE price_tasks SET status=?,attempts=attempts+1,last_error=?,updated_at=?
                    WHERE train_no=? AND date=? AND fs=? AND ts=?''',
                    (status, message, now_iso(), *key))

    def scoped_corridors(self, date, tasks, classes=('G', 'D', 'C'), confirmed_only=False):
        scope = json.dumps(tasks, ensure_ascii=False)
        cls = ','.join('?' for _ in classes)
        if not tasks or not classes:
            return []
        confirmed = "AND COALESCE(t.has_success,0)=1" if confirmed_only else ''
        sql = f'''WITH scope AS (SELECT json_extract(value,'$[1]') fc,
                   json_extract(value,'$[2]') tc FROM json_each(?))
            SELECT c.*, t.status task_status, COALESCE(t.has_success,0) confirmed,
                   ss.source,ss.fetched_at,ss.parser_version,ss.station_map_id
            FROM corridor_rows c JOIN scope p ON p.fc=c.from_city AND p.tc=c.to_city
            LEFT JOIN tasks t ON t.task_type='city' AND t.f=c.from_city AND t.t=c.to_city AND t.date=c.date
            LEFT JOIN response_snapshots ss ON ss.id=c.snapshot_id
            WHERE c.date=? AND c.from_city<>c.to_city AND substr(c.station_train_code,1,1) IN ({cls}) {confirmed}'''
        with self._lock:
            cur = self.conn.execute(sql, [scope, date, *classes])
            names = [d[0] for d in cur.description]
            return [dict(zip(names, row)) for row in cur.fetchall()]

    def schedule_jobs(self, date, tasks, classes, refresh=False):
        records = self.scoped_corridors(date, tasks, classes, confirmed_only=True)
        unique = {}
        for row in records:
            key = (row['train_no'], row['start_train_date'] or '')
            unique.setdefault(key, row)
        out = []
        with self._lock, self.conn:
            for (train_no, origin), row in unique.items():
                self.conn.execute('''INSERT OR IGNORE INTO schedule_instances
                    (train_no,origin_date,code,start_station,end_station) VALUES (?,?,?,?,?)''',
                    (train_no, origin, row['station_train_code'], row['start_station'], row['end_station']))
                state = self.conn.execute('SELECT status FROM schedule_instances WHERE train_no=? AND origin_date=?',
                                          (train_no, origin)).fetchone()[0]
                if refresh or state != 'done':
                    out.append(row)
        return out

    def commit_schedule(self, date, rec, stops, source, params, payload, station_map_id, warnings):
        train_no, origin = rec['train_no'], rec['start_train_date']
        with self._lock, self.conn:
            snapshot = self._snapshot(source, params, payload, station_map_id)
            self.conn.execute('DELETE FROM instance_stops WHERE train_no=? AND origin_date=?', (train_no, origin))
            self.conn.execute('DELETE FROM train_stops WHERE train_no=? AND date=?', (train_no, date))
            for i, st in enumerate(stops):
                self.conn.execute('INSERT INTO instance_stops VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                    (train_no, origin, st['seq'], st['seq_text'], st['station_code'], st['station_name'],
                     st['station_train_code'], st['arrive_time'], st['start_time'],
                     st['arrive_day_diff'], st['depart_day_diff']))
                self.conn.execute('''INSERT INTO train_stops
                    (train_no,date,seq,station_code,station_name,arrive_time,start_time,is_start,is_end)
                    VALUES (?,?,?,?,?,?,?,?,?)''', (train_no, date, st['seq'], st['station_code'],
                    st['station_name'], st['arrive_time'], st['start_time'], int(i == 0), int(i == len(stops)-1)))
            self.conn.execute('''UPDATE schedule_instances SET status='done',attempts=attempts+1,
                last_error=NULL,snapshot_id=?,updated_at=?,warnings=? WHERE train_no=? AND origin_date=?''',
                (snapshot, now_iso(), json.dumps(warnings, ensure_ascii=False), train_no, origin))
            self.conn.execute("UPDATE trains SET status='done',attempts=attempts+1,last_error=NULL WHERE train_no=? AND date=?",
                              (train_no, date))

    def price_jobs(self, date, tasks, classes, refresh=False, od_pairs=None):
        out = []
        records = self.scoped_corridors(date, tasks, classes, confirmed_only=True)
        allowed = set(od_pairs) if od_pairs is not None else None
        with self._lock, self.conn:
            for row in records:
                if allowed is not None and (row['fs'], row['ts']) not in allowed:
                    continue
                key = (row['train_no'], date, row['fs'], row['ts'])
                self.conn.execute('''INSERT OR IGNORE INTO price_tasks
                    (train_no,date,fs,ts,origin_date) VALUES (?,?,?,?,?)''', (*key, row['start_train_date']))
                state, previous = self.conn.execute('SELECT status,snapshot_id FROM price_tasks WHERE train_no=? AND date=? AND fs=? AND ts=?',
                                          key).fetchone()
                if refresh or state != 'done' or (previous is not None and
                        row['snapshot_id'] and previous < row['snapshot_id']):
                    out.append(row)
        return out

    def commit_prices(self, date, rec, prices, source, params, payload, station_map_id, *, corridor_id=None):
        key = (rec['train_no'], date, rec['fs'], rec['ts'])
        with self._lock, self.conn:
            if corridor_id is None:
                snapshot = self._snapshot(source, params, payload, station_map_id)
            else:
                current = self.conn.execute('''SELECT snapshot_id FROM corridor_rows
                    WHERE train_no=? AND date=? AND fs=? AND ts=?''', key).fetchone()
                if not current or current[0] != corridor_id:
                    raise api.ReviewRequired('走廊快照已变更，须重新核对报价')
                snapshot = corridor_id
            self.conn.execute('DELETE FROM prices WHERE train_no=? AND date=? AND fs=? AND ts=?', key)
            self.conn.executemany('''INSERT INTO prices
                (train_no,date,fs,ts,seat_code,seat_name,price,snapshot_id) VALUES (?,?,?,?,?,?,?,?)''',
                [(*key, code, name, price, snapshot) for code, name, price in prices])
            self.conn.execute('''UPDATE price_tasks SET status='done',attempts=attempts+1,last_error=NULL,
                snapshot_id=?,updated_at=? WHERE train_no=? AND date=? AND fs=? AND ts=?''',
                (snapshot, now_iso(), *key))

    def supplement(self, rec, required, response=None):
        key = tuple(rec[k] for k in ('train_no','date','fs','ts'))
        with self._lock, self.conn:
            row = self.conn.execute('''SELECT raw,snapshot_id,fs_no,ts_no,seat_types
                FROM corridor_rows WHERE train_no=? AND date=? AND fs=? AND ts=?''', key).fetchone()
            if not row or not row[1] or row[1] != rec['snapshot_id']:
                raise api.ReviewRequired('补查走廊快照不匹配')
            fields = api.parse_queryg_row(row[0].split('|'))
            quotes = api.parse_queryg_quotes(fields['yp_info_new'], fields['seat_discount_info'], row[4])
            stored = dict(self.conn.execute('''SELECT seat_code,price FROM prices
                WHERE train_no=? AND date=? AND fs=? AND ts=?''', key))
            if not all(stored.get(k) == v['price'] for k,v in quotes.items()):
                raise api.ReviewRequired('走廊报价尚未提交或已变更')
            quotes.update({k: {'price': v} for k,v in stored.items()})
            missing, review = api.supplement_plan(quotes, required)
            params = dict(train_no=key[0], train_date=key[1], from_station_no=row[2],
                          to_station_no=row[3], seat_types=row[4])
            if response is None or not missing:
                return dict(params=params, missing=sorted(missing), unresolved=sorted(review), added=0)
            source, sent, payload = response
            if params != sent:
                raise api.ReviewRequired('补查请求区间或日期不符')
            additions, conflicts, unresolved = api.reconcile_quotes(quotes, payload, key[0], required)
            ident = self._snapshot(source, params, payload, rec['station_map_id'])
            self.conn.executemany('''INSERT INTO prices
                (train_no,date,fs,ts,seat_code,seat_name,price,snapshot_id) VALUES (?,?,?,?,?,?,?,?)''',
                [(*key, code, name, price, ident) for code,name,price in additions])
            return dict(snapshot_id=ident, added=len(additions), conflicts=conflicts,
                        unresolved=sorted(unresolved))

    def research_data(self, date, tasks, classes):
        """范围内已确认走廊、去重明细和带来源的时刻表/价格。"""
        rows = self.scoped_corridors(date, tasks, classes, confirmed_only=True)
        details = {}
        for row in sorted(rows, key=lambda r: (r['start_time'] or '99:99', int(r['fs_no'] or 999),
                                               int(r['ts_no'] or 999), r['fs'], r['ts'])):
            key = (row['from_city'], row['to_city'], row['train_no'])
            if key not in details:
                details[key] = dict(row, aliases=set())
            details[key]['aliases'].add(row['station_train_code'])
        schedules, prices = [], []
        seen = set()
        with self._lock:
            for row in rows:
                instance = (row['train_no'], row['start_train_date'] or '')
                if instance not in seen:
                    seen.add(instance)
                    cur = self.conn.execute('''SELECT s.*,i.code,i.start_station,i.end_station,
                        i.status, i.warnings,i.snapshot_id,ss.source,ss.fetched_at,ss.parser_version
                        FROM instance_stops s JOIN schedule_instances i USING(train_no,origin_date)
                        LEFT JOIN response_snapshots ss ON ss.id=i.snapshot_id
                        WHERE s.train_no=? AND s.origin_date=? ORDER BY s.seq''', instance)
                    names = [d[0] for d in cur.description]
                    found = [dict(zip(names, r)) for r in cur.fetchall()]
                    if not found:
                        cur = self.conn.execute('SELECT * FROM train_stops WHERE train_no=? AND date=? ORDER BY seq',
                                                (row['train_no'], date))
                        names = [d[0] for d in cur.description]
                        found = [dict(zip(names, r), code=row['station_train_code'],
                            start_station=row['start_station'], end_station=row['end_station'],
                            origin_date=row['start_train_date'], status='历史待校验') for r in cur.fetchall()]
                    schedules.extend(found)
                cur = self.conn.execute('''SELECT p.*,ss.source,ss.fetched_at,ss.parser_version,
                    pt.status FROM prices p LEFT JOIN response_snapshots ss ON ss.id=p.snapshot_id
                    LEFT JOIN price_tasks pt ON pt.train_no=p.train_no AND pt.date=p.date AND pt.fs=p.fs AND pt.ts=p.ts
                    WHERE p.train_no=? AND p.date=? AND p.fs=? AND p.ts=? ORDER BY seat_code''',
                    (row['train_no'], date, row['fs'], row['ts']))
                names = [d[0] for d in cur.description]
                decoded = {}
                historical = {}
                for r in cur.fetchall():
                    item = dict(row, **dict(zip(names, r)))
                    item['price_type'] = api.QUOTE_TYPE
                    if (item['snapshot_id'] and (item['source'] or '').endswith('queryTicketPrice')
                            and item['seat_code'] in ('AI','AJ','I','J')):
                        ident = item['snapshot_id']
                        if ident not in historical:
                            blob = self.conn.execute('SELECT payload FROM response_snapshots WHERE id=?',
                                                     (ident,)).fetchone()[0]
                            payload = json.loads(zlib.decompress(blob))
                            try:
                                historical[ident] = ({k:v for k,_,v in api.parse_prices(payload)}, payload['data'])
                            except api.ValidationError:
                                historical[ident] = ({}, {})
                        parsed, original = historical[ident]
                        code = 'A' + item['seat_code'][-1]
                        if parsed.get(code) == item['price']:
                            if item['seat_code'] != code and code in original:
                                continue
                            item.update(seat_code=code, seat_name=api.SEAT_PRICE_NAMES[code])
                        else:
                            item.update(seat_name='卧铺别名待核查', status='review')
                    elif not item['snapshot_id'] and item['seat_code'] in ('AI','AJ','I','J'):
                        item.update(seat_name='卧铺别名待核查', status='review')
                    if (item['snapshot_id'] and item['snapshot_id'] == row['snapshot_id']
                            and row.get('raw')):
                        if not decoded:
                            fields = api.parse_queryg_row(row['raw'].split('|'))
                            decoded = api.parse_queryg_quotes(fields['yp_info_new'],
                                fields['seat_discount_info'], row['seat_types'])
                        item.update(decoded[item['seat_code']])
                    prices.append(item)
        return rows, list(details.values()), schedules, prices

    def quality_summary(self, date, tasks, classes, want_prices=True):
        states = self.city_states(date, tasks)
        rows = self.scoped_corridors(date, tasks, classes, confirmed_only=True)
        stages = {'corridor': {}, 'stops': {}, 'prices': {}}
        legacy = sum(1 for state in states.values() if state['has_success'] and state['snapshot_id'] is None)
        warnings = 0
        for task in tasks:
            state = states.get(task, {}).get('status', 'pending')
            stages['corridor'][state] = stages['corridor'].get(state, 0) + 1
        with self._lock:
            for train_no, origin in {(r['train_no'], r['start_train_date'] or '') for r in rows}:
                rec = self.conn.execute('SELECT status,snapshot_id,warnings FROM schedule_instances WHERE train_no=? AND origin_date=?',
                                        (train_no, origin)).fetchone()
                status = rec[0] if rec else 'pending'
                stages['stops'][status] = stages['stops'].get(status, 0) + 1
                if rec and rec[2]:
                    warnings += len(json.loads(rec[2]))
            if want_prices:
                for r in rows:
                    rec = self.conn.execute('SELECT status FROM price_tasks WHERE train_no=? AND date=? AND fs=? AND ts=?',
                        (r['train_no'], date, r['fs'], r['ts'])).fetchone()
                    status = rec[0] if rec else 'pending'
                    stages['prices'][status] = stages['prices'].get(status, 0) + 1
        incomplete = sum(n for stage in stages.values() for state, n in stage.items() if state != 'done')
        return {'stages': stages, 'legacy_unknown': legacy, 'quality_issues': warnings,
                'incomplete': incomplete, 'prices_requested': want_prices,
                'status': 'done' if not incomplete and not legacy and not warnings else 'partial'}
