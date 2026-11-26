"""SQLite persistence for P2.

All mutations are executed by one writer thread.  Callers wait for their own
Future, while reads use a separate WAL connection so MQTT ingestion does not
contend with API reads.
"""
import concurrent.futures
import json
import os
import queue
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path


PROJECT_ROOT = Path(os.environ.get("P2_PROJECT_ROOT") or Path(__file__).resolve().parent.parent)
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"
TELEMETRY_POINTS = ("temp", "hum", "lux", "co2", "moist", "solar", "hour")
HISTORY_STEPS = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS telemetry(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  temp REAL, hum REAL, lux REAL, co2 REAL, moist REAL,
  solar REAL, hour REAL, stale TEXT, safe_mode INTEGER);
CREATE INDEX IF NOT EXISTS idx_telemetry_ts ON telemetry(ts);

CREATE TABLE IF NOT EXISTS device_state(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  device TEXT NOT NULL, on_ INTEGER, source TEXT);
CREATE INDEX IF NOT EXISTS idx_device_ts ON device_state(device, ts);

CREATE TABLE IF NOT EXISTS alarms(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  level TEXT, msg TEXT, delivered INTEGER DEFAULT 0);

CREATE TABLE IF NOT EXISTS daily(
  date TEXT PRIMARY KEY, tmax REAL, tmin REAL, hum_avg REAL,
  light_min INTEGER, irrig INTEGER, alarms INTEGER);

CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, who TEXT,
  action TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit(ts);
"""


def iso_now():
    return datetime.now().strftime(TS_FORMAT)


def parse_local(value):
    return datetime.strptime(value, TS_FORMAT)


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _telemetry_dict(row):
    if row is None:
        return None
    try:
        stale = json.loads(row["stale"] or "[]")
    except (IndexError, KeyError, TypeError, ValueError):
        stale = []
    return {
        "ts": row["ts"],
        "temp": row["temp"],
        "hum": row["hum"],
        "lux": row["lux"],
        "co2": row["co2"],
        "moist": row["moist"],
        "solar": row["solar"],
        "hour": row["hour"],
        "stale": stale if isinstance(stale, list) else [],
        "safeMode": bool(row["safe_mode"]),
    }


def _state_dict(row):
    if row is None:
        return None
    item = dict(row)
    item["on"] = bool(item.pop("on_", 0))
    item.setdefault("runtimeMin", None)
    return item


def _alarm_dict(row):
    if row is None:
        return None
    return {key: row[key] for key in ("ts", "level", "msg")}


def _date_bounds(date_start, date_end):
    try:
        start = datetime.strptime(str(date_start), "%Y-%m-%d")
        end = datetime.strptime(str(date_end), "%Y-%m-%d")
    except (TypeError, ValueError) as exc:
        raise ValueError("date must use YYYY-MM-DD") from exc
    if end < start:
        raise ValueError("date_end must not be earlier than date_start")
    return start.strftime(TS_FORMAT), end.strftime("%Y-%m-%dT23:59:59")


class Database:
    """Synchronous SQLite facade with a serialized write queue."""

    def __init__(self, db_path, alarm_dedup_s=600):
        path = Path(db_path)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        self.path = str(path.resolve())
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.alarm_dedup_s = max(0, int(alarm_dedup_s))
        self._queue = queue.Queue()
        self._state_lock = threading.Lock()
        self._read_lock = threading.RLock()
        self._closed = False
        self._writer = None
        self._writer_conn = None

        # The reader is deliberately independent from the writer connection.
        self._reader = sqlite3.connect(
            self.path, timeout=10, check_same_thread=False
        )
        self._reader.row_factory = sqlite3.Row
        self._reader.execute("PRAGMA busy_timeout=10000")
        self._reader.execute("PRAGMA journal_mode=WAL")
        self._reader.execute("PRAGMA synchronous=NORMAL")
        self._reader.execute("PRAGMA query_only=ON")

        self._writer = threading.Thread(
            target=self._writer_loop, name="p2-sqlite-writer", daemon=True
        )
        self._writer.start()
        self._submit(self._initialize)

    def _connect_writer(self):
        conn = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _initialize(self):
        self._writer_conn.executescript(SCHEMA)
        return True

    def _writer_loop(self):
        try:
            self._writer_conn = self._connect_writer()
        except Exception as exc:
            self._writer_conn = None
            # _submit's initial Future may already be waiting.  Wake it and
            # any later callers with the same startup error.
            startup_error = exc
            while True:
                item = self._queue.get()
                try:
                    if item is None:
                        return
                    future = item[1]
                    if not future.cancelled():
                        future.set_exception(startup_error)
                finally:
                    self._queue.task_done()

        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                operation, future = item
                if future.cancelled():
                    continue
                try:
                    result = operation()
                    self._writer_conn.commit()
                    future.set_result(result)
                except Exception as exc:
                    try:
                        self._writer_conn.rollback()
                    except Exception:
                        pass
                    if not future.cancelled():
                        future.set_exception(exc)
            finally:
                self._queue.task_done()

    def _submit(self, operation):
        with self._state_lock:
            if self._closed:
                raise RuntimeError("database is closed")
            future = concurrent.futures.Future()
            self._queue.put((operation, future))
        return future.result()

    def _read(self, sql, params=(), one=False):
        with self._read_lock:
            cursor = self._reader.execute(sql, params)
            return cursor.fetchone() if one else cursor.fetchall()

    def ping(self):
        return self._read("SELECT 1 AS ok", one=True)["ok"] == 1

    def insert_telemetry(self, data):
        if not isinstance(data, dict):
            raise ValueError("telemetry must be an object")
        ts = str(data.get("ts") or iso_now())
        stale = data.get("stale", [])
        if not isinstance(stale, list):
            stale = []
        values = (
            ts,
            _number(data.get("temp")),
            _number(data.get("hum")),
            _number(data.get("lux")),
            _number(data.get("co2")),
            _number(data.get("moist")),
            _number(data.get("solar")),
            _number(data.get("hour")),
            json.dumps(stale, ensure_ascii=False),
            1 if data.get("safeMode") else 0,
        )

        def operation():
            cursor = self._writer_conn.execute(
                "INSERT INTO telemetry"
                "(ts,temp,hum,lux,co2,moist,solar,hour,stale,safe_mode) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                values,
            )
            return cursor.lastrowid

        return self._submit(operation)

    def insert_device_state(self, device, data):
        if not isinstance(device, str) or not device:
            raise ValueError("device must be a non-empty string")
        if not isinstance(data, dict):
            raise ValueError("device state must be an object")
        ts = str(data.get("ts") or iso_now())
        on = 1 if data.get("on") else 0
        source = data.get("source")
        source = None if source is None else str(source)

        def operation():
            cursor = self._writer_conn.execute(
                "INSERT INTO device_state(ts,device,on_,source) VALUES (?,?,?,?)",
                (ts, device, on, source),
            )
            return cursor.lastrowid

        return self._submit(operation)

    def insert_alarm(self, ts, level, msg):
        ts = str(ts or iso_now())
        level = str(level or "info")
        msg = str(msg or "")
        cutoff = (parse_local(ts) - timedelta(seconds=self.alarm_dedup_s)).strftime(
            TS_FORMAT
        )

        def operation():
            existing = self._writer_conn.execute(
                "SELECT id FROM alarms WHERE msg=? AND ts>=? "
                "ORDER BY id DESC LIMIT 1",
                (msg, cutoff),
            ).fetchone()
            if existing is not None:
                return None
            cursor = self._writer_conn.execute(
                "INSERT INTO alarms(ts,level,msg,delivered) VALUES (?,?,?,0)",
                (ts, level, msg),
            )
            return cursor.lastrowid

        return self._submit(operation)

    def mark_alarm_delivered(self, alarm_id):
        def operation():
            self._writer_conn.execute(
                "UPDATE alarms SET delivered=1 WHERE id=?", (int(alarm_id),)
            )
            return True

        return self._submit(operation)

    def insert_audit(self, who, action, detail):
        if isinstance(detail, (dict, list)):
            detail = json.dumps(detail, ensure_ascii=False, sort_keys=True)
        elif detail is not None:
            detail = str(detail)
        values = (iso_now(), str(who or "system"), str(action or ""), detail)

        def operation():
            cursor = self._writer_conn.execute(
                "INSERT INTO audit(ts,who,action,detail) VALUES (?,?,?,?)", values
            )
            return cursor.lastrowid

        return self._submit(operation)

    def audit_rows(self, limit=50, action=None):
        limit = int(limit)
        if limit < 1:
            raise ValueError("limit must be positive")
        sql = "SELECT id,ts,who,action,detail FROM audit"
        params = [limit]
        if action:
            sql += " WHERE action=?"
            params.insert(0, str(action))
        sql += " ORDER BY id DESC LIMIT ?"
        result = []
        for row in self._read(sql, tuple(params)):
            item = dict(row)
            try:
                item["detail"] = json.loads(item["detail"] or "null")
            except (TypeError, ValueError):
                pass
            result.append(item)
        return result

    def unhandled_alarms(self, limit=500):
        rows = self._read(
            "SELECT id,ts,level,msg,delivered FROM alarms "
            "WHERE level IN ('warn','err') AND delivered=0 "
            "ORDER BY id DESC LIMIT ?",
            (int(limit),),
        )
        return [dict(row) for row in rows]

    def latest_telemetry(self):
        row = self._read("SELECT * FROM telemetry ORDER BY id DESC LIMIT 1", one=True)
        return _telemetry_dict(row)

    def latest_devices(self):
        rows = self._read(
            "SELECT d.ts,d.device,d.on_,d.source FROM device_state d "
            "JOIN (SELECT device,MAX(id) AS max_id FROM device_state GROUP BY device) x "
            "ON d.id=x.max_id ORDER BY d.device"
        )
        return [_state_dict(row) for row in rows]

    def latest_alarms(self, limit=50):
        limit = int(limit)
        if limit < 1:
            raise ValueError("limit must be positive")
        rows = self._read(
            "SELECT ts,level,msg FROM alarms ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [_alarm_dict(row) for row in rows]

    def history(self, points, hours, step):
        if isinstance(points, str):
            points = [item.strip() for item in points.split(",") if item.strip()]
        if not isinstance(points, (list, tuple)) or not points:
            raise ValueError("points must not be empty")
        if any(point not in TELEMETRY_POINTS for point in points):
            raise ValueError("unsupported telemetry point")
        points = list(dict.fromkeys(points))
        hours = float(hours)
        if hours <= 0 or hours > 8760:
            raise ValueError("hours out of range")
        if step not in HISTORY_STEPS:
            raise ValueError("unsupported history step")

        if step == "1m":
            bucket = "strftime('%Y-%m-%dT%H:%M:00',ts)"
        elif step == "1h":
            bucket = "strftime('%Y-%m-%dT%H:00:00',ts)"
        else:
            minutes = HISTORY_STEPS[step] // 60
            bucket = (
                "strftime('%Y-%m-%dT%H:',ts) || ':' || "
                "printf('%02d',(CAST(strftime('%M',ts) AS INTEGER)/"
                + str(minutes)
                + ")*"
                + str(minutes)
                + ") || ':00'"
            )

        # Column names come only from the frozen whitelist above.
        aggregates = ",".join("AVG(%s) AS %s" % (point, point) for point in points)
        end = datetime.now()
        start = end - timedelta(hours=hours)
        rows = self._read(
            "SELECT %s AS bucket_ts,%s FROM telemetry "
            "WHERE ts>=? AND ts<=? GROUP BY bucket_ts ORDER BY bucket_ts"
            % (bucket, aggregates),
            (start.strftime(TS_FORMAT), end.strftime(TS_FORMAT)),
        )
        x = [row["bucket_ts"] for row in rows]
        series = {
            point: [None if row[point] is None else float(row[point]) for row in rows]
            for point in points
        }
        return {"x": x, "series": series}

    def all_telemetry_between(self, date_start, date_end):
        start, end = _date_bounds(date_start, date_end)
        rows = self._read(
            "SELECT ts,temp,hum,lux,co2,moist,solar,hour FROM telemetry "
            "WHERE ts>=? AND ts<=? ORDER BY ts,id",
            (start, end),
        )
        return [dict(row) for row in rows]

    def daily_telemetry_aggregates(self, date_start, date_end):
        start, end = _date_bounds(date_start, date_end)
        rows = self._read(
            "SELECT substr(ts,1,10) AS date,MAX(temp) AS tmax,MIN(temp) AS tmin,"
            "SUM(hum) AS hum_sum,COUNT(hum) AS hum_count FROM telemetry "
            "WHERE ts>=? AND ts<=? GROUP BY substr(ts,1,10) ORDER BY date",
            (start, end),
        )
        return [dict(row) for row in rows]

    def state_rows_between(self, date_start, date_end, devices=None):
        start, end = _date_bounds(date_start, date_end)
        params = [start, end]
        sql = (
            "SELECT ts,device,on_,source FROM device_state "
            "WHERE ts>=? AND ts<=?"
        )
        if devices is not None:
            devices = list(devices)
            if not devices:
                return []
            sql += " AND device IN (%s)" % ",".join("?" for _ in devices)
            params.extend(devices)
        sql += " ORDER BY ts,id"
        rows = self._read(sql, tuple(params))
        result = []
        for row in rows:
            item = dict(row)
            item["on"] = bool(item.pop("on_"))
            result.append(item)
        return result

    def device_state_before(self, ts, device):
        row = self._read(
            "SELECT ts,device,on_,source FROM device_state "
            "WHERE ts<? AND device=? ORDER BY ts DESC,id DESC LIMIT 1",
            (str(ts), str(device)),
            one=True,
        )
        return _state_dict(row)

    def alarm_counts_between(self, date_start, date_end):
        start, end = _date_bounds(date_start, date_end)
        rows = self._read(
            "SELECT substr(ts,1,10) AS date,COUNT(*) AS count FROM alarms "
            "WHERE ts>=? AND ts<=? GROUP BY substr(ts,1,10) ORDER BY date",
            (start, end),
        )
        return {row["date"]: int(row["count"]) for row in rows}

    def upsert_daily(self, rows):
        values = [
            (
                str(row["date"]),
                row.get("tmax", 0),
                row.get("tmin", 0),
                row.get("humAvg", 0),
                int(row.get("light_min", 0)),
                int(row.get("irrig", 0)),
                int(row.get("alarms", 0)),
            )
            for row in rows
        ]
        if not values:
            return 0

        def operation():
            self._writer_conn.executemany(
                "INSERT INTO daily(date,tmax,tmin,hum_avg,light_min,irrig,alarms) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(date) DO UPDATE SET "
                "tmax=excluded.tmax,tmin=excluded.tmin,hum_avg=excluded.hum_avg,"
                "light_min=excluded.light_min,irrig=excluded.irrig,alarms=excluded.alarms",
                values,
            )
            return len(values)

        return self._submit(operation)

    def daily_rows(self, date_start, date_end):
        rows = self._read(
            "SELECT date,tmax,tmin,hum_avg,light_min,irrig,alarms FROM daily "
            "WHERE date>=? AND date<=? ORDER BY date",
            (str(date_start), str(date_end)),
        )
        return [dict(row) for row in rows]

    def close(self):
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            self._queue.put(None)
        self._queue.join()
        if self._writer is not None and self._writer.is_alive():
            self._writer.join(timeout=10)
        if self._writer_conn is not None:
            try:
                self._writer_conn.close()
            except Exception:
                pass
            self._writer_conn = None
        with self._read_lock:
            try:
                self._reader.close()
            except Exception:
                pass
