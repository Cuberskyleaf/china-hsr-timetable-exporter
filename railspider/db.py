# -*- coding: utf-8 -*-
"""SQLite 数据层（WAL，断点续爬核心）"""
import json
import sqlite3
import threading
import time
from .integrity import IntegrityStore, backup_before_migration


class TrainDB(IntegrityStore):
    def __init__(self, db_path):
        self.db_path = db_path
        backup_before_migration(db_path)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._create_tables()
        self.migrate_integrity()

    # ---------- 建表 ----------
    def _create_tables(self):
        with self._lock:
            c = self.conn
            c.executescript("""
            CREATE TABLE IF NOT EXISTS stations (
                code TEXT PRIMARY KEY,
                name TEXT, city TEXT, pinyin TEXT,
                lng REAL, lat REAL
            );
            CREATE TABLE IF NOT EXISTS tasks (
                task_type TEXT NOT NULL,   -- city | station
                f TEXT NOT NULL,           -- 城市名 或 车站代码
                t TEXT NOT NULL,
                date TEXT NOT NULL,
                status TEXT DEFAULT 'pending',  -- pending/done/failed
                attempts INTEGER DEFAULT 0,
                last_error TEXT,
                updated_at TEXT,
                PRIMARY KEY (task_type, f, t, date)
            );
            CREATE TABLE IF NOT EXISTS corridor_rows (
                train_no TEXT, fs TEXT, ts TEXT, date TEXT,
                station_train_code TEXT,
                start_station TEXT, end_station TEXT,
                start_time TEXT, arrive_time TEXT, duration TEXT,
                fs_no TEXT, ts_no TEXT,
                seat_types TEXT, seats TEXT, raw TEXT,
                PRIMARY KEY (train_no, fs, ts, date)
            );
            CREATE TABLE IF NOT EXISTS trains (
                train_no TEXT, date TEXT,
                station_train_code TEXT,
                start_station TEXT, end_station TEXT,
                seat_types TEXT,
                status TEXT DEFAULT 'pending',
                attempts INTEGER DEFAULT 0,
                last_error TEXT,
                PRIMARY KEY (train_no, date)
            );
            CREATE TABLE IF NOT EXISTS train_stops (
                train_no TEXT, date TEXT, seq INTEGER,
                station_code TEXT, station_name TEXT,
                arrive_time TEXT, start_time TEXT,
                is_start INTEGER DEFAULT 0, is_end INTEGER DEFAULT 0,
                PRIMARY KEY (train_no, date, seq)
            );
            CREATE TABLE IF NOT EXISTS prices (
                train_no TEXT, date TEXT, fs TEXT, ts TEXT,
                seat_code TEXT, seat_name TEXT, price REAL,
                PRIMARY KEY (train_no, date, fs, ts, seat_code)
            );
            CREATE TABLE IF NOT EXISTS crawl_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT,
                finished_at TEXT,
                dates TEXT,
                scope TEXT,
                status TEXT DEFAULT 'running',
                stats TEXT,
                error TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_tasks_date ON tasks(date);
            CREATE INDEX IF NOT EXISTS idx_corridor_date ON corridor_rows(date);
            CREATE INDEX IF NOT EXISTS idx_trains_date ON trains(date);
            CREATE INDEX IF NOT EXISTS idx_stops_date ON train_stops(date);
            CREATE INDEX IF NOT EXISTS idx_prices_date ON prices(date);
            """)
            c.commit()
            # 迁移：老库 stations 表补经纬度列
            cols = {r[1] for r in c.execute("PRAGMA table_info(stations)")}
            if "lng" not in cols:
                c.execute("ALTER TABLE stations ADD COLUMN lng REAL")
            if "lat" not in cols:
                c.execute("ALTER TABLE stations ADD COLUMN lat REAL")
            c.commit()

    # ---------- 车站 ----------
    def save_stations(self, stations):
        with self._lock:
            self.conn.executemany(
                "INSERT OR REPLACE INTO stations (code, name, city, pinyin) VALUES (?,?,?,?)",
                [(s["code"], s["name"], s["city"], s["pinyin"]) for s in stations])
            self.conn.commit()

    def load_stations(self):
        """读取本地车站表（断网/车站代码表下载失败时用于构建城市索引）"""
        with self._lock:
            cur = self.conn.execute(
                "SELECT code, name, city, pinyin FROM stations")
            return [{"code": r[0], "name": r[1], "city": r[2], "pinyin": r[3]}
                    for r in cur.fetchall()]

    # ---------- 任务（城市对/车站对） ----------
    def add_task(self, task_type, f, t, date):
        with self._lock:
            self.conn.execute(
                "INSERT OR IGNORE INTO tasks (task_type, f, t, date, status, attempts, updated_at) "
                "VALUES (?,?,?,?,'pending',0,?)",
                (task_type, f, t, date, time.strftime("%Y-%m-%d %H:%M:%S")))
            self.conn.commit()

    def task_status(self, task_type, f, t, date):
        with self._lock:
            cur = self.conn.execute(
                "SELECT status, attempts FROM tasks WHERE task_type=? AND f=? AND t=? AND date=?",
                (task_type, f, t, date))
            row = cur.fetchone()
        return row if row else (None, 0)

    def pending_tasks(self, date):
        with self._lock:
            cur = self.conn.execute(
                "SELECT task_type, f, t FROM tasks WHERE date=? AND status IN ('pending','failed','review')",
                (date,))
            return [tuple(r) for r in cur.fetchall()]

    def task_stats(self, date):
        with self._lock:
            cur = self.conn.execute(
                "SELECT status, COUNT(*) FROM tasks WHERE date=? GROUP BY status", (date,))
            return dict(cur.fetchall())

    def mark_task(self, task_type, f, t, date, status, error=None):
        with self._lock:
            self.conn.execute(
                "UPDATE tasks SET status=?, attempts=attempts+1, last_error=?, updated_at=? "
                "WHERE task_type=? AND f=? AND t=? AND date=?",
                (status, error, time.strftime("%Y-%m-%d %H:%M:%S"), task_type, f, t, date))
            self.conn.commit()

    # ---------- 走廊区段 ----------
    def insert_corridor_row(self, row):
        with self._lock:
            self.conn.execute(
                """INSERT OR IGNORE INTO corridor_rows
                   (train_no, fs, ts, date, station_train_code, start_station, end_station,
                    start_time, arrive_time, duration, fs_no, ts_no, seat_types, seats, raw)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (row["train_no"], row["fs"], row["ts"], row["date"], row["station_train_code"],
                 row["start_station"], row["end_station"], row["start_time"], row["arrive_time"],
                 row["duration"], row["fs_no"], row["ts_no"], row["seat_types"],
                 json.dumps(row.get("seats", {}), ensure_ascii=False), row.get("raw", "")))
            self.conn.commit()

    def corridor_counts(self, date):
        """返回 (已入库行数, 唯一车次数)"""
        with self._lock:
            cur = self.conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT train_no) FROM corridor_rows WHERE date=?", (date,))
            return cur.fetchone()

    # ---------- 车次 ----------
    def add_train(self, train_no, date, code, start_station, end_station, seat_types):
        with self._lock:
            self.conn.execute(
                """INSERT OR IGNORE INTO trains
                   (train_no, date, station_train_code, start_station, end_station, seat_types, status, attempts)
                   VALUES (?,?,?,?,?,?,'pending',0)""",
                (train_no, date, code, start_station, end_station, seat_types))
            self.conn.commit()

    def pending_trains(self, date):
        with self._lock:
            cur = self.conn.execute(
                "SELECT train_no, station_train_code, start_station, end_station "
                "FROM trains WHERE date=? AND status IN ('pending','failed')", (date,))
            return [tuple(r) for r in cur.fetchall()]

    def train_stats(self, date):
        with self._lock:
            cur = self.conn.execute(
                "SELECT status, COUNT(*) FROM trains WHERE date=? GROUP BY status", (date,))
            return dict(cur.fetchall())

    def mark_train(self, train_no, date, status, error=None):
        with self._lock:
            self.conn.execute(
                "UPDATE trains SET status=?, attempts=attempts+1, last_error=? WHERE train_no=? AND date=?",
                (status, error, train_no, date))
            self.conn.commit()

    # ---------- 停靠站 ----------
    def insert_train_stop(self, train_no, date, seq, code, name, arrive, start, is_start, is_end):
        with self._lock:
            self.conn.execute(
                """INSERT OR REPLACE INTO train_stops
                   (train_no, date, seq, station_code, station_name, arrive_time, start_time, is_start, is_end)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (train_no, date, seq, code, name, arrive, start, 1 if is_start else 0, 1 if is_end else 0))
            self.conn.commit()

    # ---------- 票价 ----------
    def has_prices(self, train_no, date, fs, ts):
        with self._lock:
            cur = self.conn.execute(
                "SELECT COUNT(*) FROM prices WHERE train_no=? AND date=? AND fs=? AND ts=?",
                (train_no, date, fs, ts))
            return cur.fetchone()[0] > 0

    def insert_price(self, train_no, date, fs, ts, seat_code, seat_name, price):
        with self._lock:
            self.conn.execute(
                """INSERT OR REPLACE INTO prices
                   (train_no, date, fs, ts, seat_code, seat_name, price)
                   VALUES (?,?,?,?,?,?,?)""",
                (train_no, date, fs, ts, seat_code, seat_name, price))
            self.conn.commit()

    # ---------- 查询（矩阵/导出） ----------
    def query_od_counts(self, date, from_stations, to_stations, train_classes):
        """精确车站级 OD 班次数"""
        cls = "','".join(train_classes)
        ph = ",".join("?" * len(from_stations))
        ph2 = ",".join("?" * len(to_stations))
        sql = f"""
            SELECT fs, ts, COUNT(DISTINCT train_no) AS cnt
            FROM corridor_rows
            WHERE date=? AND substr(station_train_code,1,1) IN ('{cls}')
              AND fs IN ({ph}) AND ts IN ({ph2})
            GROUP BY fs, ts"""
        with self._lock:
            cur = self.conn.execute(sql, [date] + list(from_stations) + list(to_stations))
            return cur.fetchall()

    # ---------- ??? OD ?????????? ----------
    def query_city_od_counts(self, date, from_cities, to_cities, train_classes):
        """??? OD ??????????????????????"""
        cls = ",".join("?" * len(train_classes))
        fph = ",".join("?" * len(from_cities))
        tph = ",".join("?" * len(to_cities))
        sql = f"""
            SELECT s1.city, s2.city, COUNT(DISTINCT c.train_no) AS cnt
            FROM corridor_rows c
            JOIN stations s1 ON s1.code = c.fs
            JOIN stations s2 ON s2.code = c.ts
            WHERE c.date=? AND substr(c.station_train_code,1,1) IN ({cls})
              AND s1.city IN ({fph}) AND s2.city IN ({tph})
            GROUP BY s1.city, s2.city"""
        with self._lock:
            cur = self.conn.execute(
                sql, [date] + list(train_classes) + list(from_cities) + list(to_cities))
            return cur.fetchall()

    def query_city_od_trains(self, date, from_cities, to_cities, train_classes):
        """??? OD ?????????/????/??/???????"""
        cls = ",".join("?" * len(train_classes))
        fph = ",".join("?" * len(from_cities))
        tph = ",".join("?" * len(to_cities))
        sql = f"""
            SELECT s1.city, s2.city, c.station_train_code,
                   c.start_time, c.arrive_time, c.duration
            FROM corridor_rows c
            JOIN stations s1 ON s1.code = c.fs
            JOIN stations s2 ON s2.code = c.ts
            WHERE c.date=? AND substr(c.station_train_code,1,1) IN ({cls})
              AND s1.city IN ({fph}) AND s2.city IN ({tph})
            ORDER BY s1.city, s2.city, c.station_train_code, c.start_time"""
        with self._lock:
            cur = self.conn.execute(
                sql, [date] + list(train_classes) + list(from_cities) + list(to_cities))
            return cur.fetchall()

    def query_city_od_stats(self, date, from_cities, to_cities, train_classes):
        """????? (????, ?????) ??"""
        cls = ",".join("?" * len(train_classes))
        fph = ",".join("?" * len(from_cities))
        tph = ",".join("?" * len(to_cities))
        sql = f"""
            SELECT COUNT(*), COUNT(DISTINCT c.train_no)
            FROM corridor_rows c
            JOIN stations s1 ON s1.code = c.fs
            JOIN stations s2 ON s2.code = c.ts
            WHERE c.date=? AND substr(c.station_train_code,1,1) IN ({cls})
              AND s1.city IN ({fph}) AND s2.city IN ({tph})"""
        with self._lock:
            cur = self.conn.execute(
                sql, [date] + list(train_classes) + list(from_cities) + list(to_cities))
            return cur.fetchone()

    def query_city_od_pairs(self, date, from_cities, to_cities, train_classes):
        """范围内城市对的精确车站区段 (fs, ts) 列表，用于分席别票价采集"""
        cls = ",".join("?" * len(train_classes))
        fph = ",".join("?" * len(from_cities))
        tph = ",".join("?" * len(to_cities))
        sql = f"""
            SELECT DISTINCT c.fs, c.ts
            FROM corridor_rows c
            JOIN stations s1 ON s1.code = c.fs
            JOIN stations s2 ON s2.code = c.ts
            WHERE c.date=? AND substr(c.station_train_code,1,1) IN ({cls})
              AND s1.city IN ({fph}) AND s2.city IN ({tph})
            ORDER BY c.fs, c.ts"""
        with self._lock:
            cur = self.conn.execute(
                sql, [date] + list(train_classes) + list(from_cities) + list(to_cities))
            return [tuple(r) for r in cur.fetchall()]

    def query_city_prices(self, date, from_cities, to_cities, train_classes):
        """范围内车次票价明细：
        (车次, 出发城市, 到达城市, 出发站, 到达站, 席别, 票价元)"""
        cls = ",".join("?" * len(train_classes))
        fph = ",".join("?" * len(from_cities))
        tph = ",".join("?" * len(to_cities))
        sql = f"""
            SELECT c.station_train_code, s1.city, s2.city, s1.name, s2.name,
                   p.seat_name, p.price
            FROM prices p
            JOIN corridor_rows c ON c.train_no=p.train_no AND c.fs=p.fs
                 AND c.ts=p.ts AND c.date=p.date
            JOIN stations s1 ON s1.code = p.fs
            JOIN stations s2 ON s2.code = p.ts
            WHERE p.date=? AND substr(c.station_train_code,1,1) IN ({cls})
              AND s1.city IN ({fph}) AND s2.city IN ({tph})
            ORDER BY s1.city, s2.city, c.station_train_code, p.seat_code"""
        with self._lock:
            cur = self.conn.execute(
                sql, [date] + list(train_classes) + list(from_cities) + list(to_cities))
            return cur.fetchall()

    def query_od_trains(self, date, fs, ts):
        with self._lock:
            cur = self.conn.execute(
                """SELECT train_no, station_train_code, start_time, arrive_time, duration, seat_types
                   FROM corridor_rows WHERE date=? AND fs=? AND ts=?
                   ORDER BY start_time""", (date, fs, ts))
            return [dict(zip(["train_no", "code", "start_time", "arrive_time", "duration", "seat_types"], r))
                    for r in cur.fetchall()]

    def query_city_schedules(self, date, from_cities, to_cities, train_classes=None):
        """范围内城市对车次的时刻表（停靠站，含车站名与时刻）；可按车次类别过滤"""
        cls = ",".join("?" * len(train_classes)) if train_classes else None
        fph = ",".join("?" * len(from_cities))
        tph = ",".join("?" * len(to_cities))
        cls_sql = (" AND substr(t.station_train_code,1,1) IN ({0})".format(cls)
                   if cls else "")
        sql = f"""
            SELECT t.station_train_code, t.start_station, t.end_station, s.seq,
                   s.station_code, s.station_name, s.arrive_time, s.start_time
            FROM train_stops s
            JOIN trains t ON t.train_no = s.train_no AND t.date = s.date
            WHERE s.date = ?{cls_sql} AND EXISTS (
                SELECT 1 FROM corridor_rows c
                JOIN stations st1 ON st1.code = c.fs
                JOIN stations st2 ON st2.code = c.ts
                WHERE c.train_no = s.train_no AND c.date = s.date
                  AND st1.city IN ({fph}) AND st2.city IN ({tph})
            )
            ORDER BY t.station_train_code, s.seq"""
        params = [date]
        if train_classes:
            params += list(train_classes)
        params += list(from_cities) + list(to_cities)
        with self._lock:
            cur = self.conn.execute(sql, params)
            return cur.fetchall()

    def station_name_map(self):
        """车站代码 -> 站名"""
        with self._lock:
            cur = self.conn.execute("SELECT code, name FROM stations")
            return {r[0]: r[1] for r in cur.fetchall()}

    def query_schedules(self, date):
        """车次时刻表（停靠站）"""
        with self._lock:
            cur = self.conn.execute(
                """SELECT t.station_train_code, t.start_station, t.end_station, s.seq,
                          s.station_code, s.station_name, s.arrive_time, s.start_time
                   FROM train_stops s JOIN trains t ON t.train_no=s.train_no AND t.date=s.date
                   WHERE s.date=? ORDER BY t.station_train_code, s.seq""", (date,))
            return cur.fetchall()

    def query_prices(self, date):
        with self._lock:
            cur = self.conn.execute(
                """SELECT p.train_no, p.fs, p.ts, p.seat_code, p.seat_name, p.price, c.station_train_code
                   FROM prices p LEFT JOIN corridor_rows c
                     ON c.train_no=p.train_no AND c.fs=p.fs AND c.ts=p.ts AND c.date=p.date
                   WHERE p.date=? ORDER BY p.fs, p.ts, p.train_no, p.seat_code""", (date,))
            return cur.fetchall()

    # ---------- 经纬度 ----------
    def update_station_geo(self, geo):
        """geo: {code: (lng, lat)} 批量更新 stations.lng/lat"""
        with self._lock:
            self.conn.executemany(
                "UPDATE stations SET lng=?, lat=? WHERE code=?",
                [(v[0], v[1], k) for k, v in geo.items()])
            self.conn.commit()

    def station_coords(self, codes=None):
        """返回 {code: (lng, lat)}；codes 为空则返回全部有坐标车站"""
        if not codes:
            return {}
        with self._lock:
            ph = ",".join("?" * len(codes))
            cur = self.conn.execute(
                f"SELECT code, lng, lat FROM stations WHERE code IN ({ph}) AND lng IS NOT NULL",
                list(codes))
            return {r[0]: (r[1], r[2]) for r in cur.fetchall()}

    # ---------- 采集运行记录 ----------
    def start_run(self, dates, scope):
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO crawl_runs (started_at, dates, scope, status) VALUES (?,?,?,'running')",
                (time.strftime("%Y-%m-%d %H:%M:%S"), json.dumps(dates, ensure_ascii=False),
                 json.dumps(scope, ensure_ascii=False)))
            self.conn.commit()
            return cur.lastrowid

    def finish_run(self, run_id, status, stats, error=None):
        with self._lock:
            self.conn.execute(
                "UPDATE crawl_runs SET finished_at=?, status=?, stats=?, error=? WHERE id=?",
                (time.strftime("%Y-%m-%d %H:%M:%S"), status,
                 json.dumps(stats, ensure_ascii=False), error, run_id))
            self.conn.commit()

    def list_runs(self, limit=20):
        with self._lock:
            cur = self.conn.execute(
                "SELECT id, started_at, finished_at, dates, scope, status, stats, error "
                "FROM crawl_runs ORDER BY id DESC LIMIT ?", (limit,))
            out = []
            for r in cur.fetchall():
                out.append({
                    "id": r[0], "started_at": r[1], "finished_at": r[2],
                    "dates": json.loads(r[3]) if r[3] else [],
                    "scope": json.loads(r[4]) if r[4] else {},
                    "status": r[5],
                    "stats": json.loads(r[6]) if r[6] else {},
                    "error": r[7],
                })
            return out

    # ---------- 日期与趋势查询 ----------
    def dates_with_data(self):
        with self._lock:
            cur = self.conn.execute(
                "SELECT date, COUNT(*), COUNT(DISTINCT train_no) FROM corridor_rows "
                "GROUP BY date ORDER BY date DESC")
            return [{"date": r[0], "segments": r[1], "trains": r[2]} for r in cur.fetchall()]

    def date_summary(self, date):
        with self._lock:
            def n(sql):
                return self.conn.execute(sql, (date,)).fetchone()[0]
            return {
                "date": date,
                "corridor_rows": n("SELECT COUNT(*) FROM corridor_rows WHERE date=?"),
                "trains": n("SELECT COUNT(DISTINCT train_no) FROM corridor_rows WHERE date=?"),
                "stops": n("SELECT COUNT(*) FROM train_stops WHERE date=?"),
                "prices": n("SELECT COUNT(*) FROM prices WHERE date=?"),
            }

    def od_count_trend(self, fs, ts, train_classes):
        """同一 OD 各日期班次数（跨日期趋势）"""
        cls = ",".join("?" * len(train_classes))
        with self._lock:
            cur = self.conn.execute(
                f"""SELECT date, COUNT(*) FROM corridor_rows
                    WHERE fs=? AND ts=? AND
                    substr(station_train_code, 1, 1) IN ({cls})
                    GROUP BY date ORDER BY date""",
                (fs, ts) + tuple(train_classes))
            return [{"date": r[0], "count": r[1]} for r in cur.fetchall()]

    def price_trend(self, fs, ts, seat_name=None):
        """同一 OD 各日期分席别票价；seat_name 为空返回全部席别"""
        sql = """SELECT p.date, p.train_no, c.station_train_code, p.seat_name, p.price
                 FROM prices p JOIN corridor_rows c
                   ON c.train_no=p.train_no AND c.fs=p.fs AND c.ts=p.ts AND c.date=p.date
                 WHERE p.fs=? AND p.ts=?
                 ORDER BY p.date, p.seat_name, p.price"""
        params = [fs, ts]
        if seat_name:
            sql = sql.replace("WHERE p.fs=? AND p.ts=?", "WHERE p.fs=? AND p.ts=? AND p.seat_name=?")
            params.append(seat_name)
        with self._lock:
            cur = self.conn.execute(sql, params)
            return [{"date": r[0], "train_no": r[1], "code": r[2], "seat": r[3], "price": r[4]}
                    for r in cur.fetchall()]

    def train_schedule(self, train_no, date):
        with self._lock:
            cur = self.conn.execute(
                "SELECT seq, station_code, station_name, arrive_time, start_time "
                "FROM train_stops WHERE train_no=? AND date=? ORDER BY seq",
                (train_no, date))
            return [dict(zip(["seq", "station_code", "station_name", "arrive_time", "start_time"], r))
                    for r in cur.fetchall()]

    def close(self):
        self.conn.close()
