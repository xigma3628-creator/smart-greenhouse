"""断网缓存：MQTT 不可达时落 SQLite，恢复后补发"""
import json
import sqlite3
import time


class OutboxStore:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS outbox ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " ts REAL, topic TEXT, payload TEXT, retain INTEGER)"
        )
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS delivered ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " ts REAL, topic TEXT, payload TEXT)"
        )
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_outbox_ts ON outbox(ts)")
        self.conn.commit()

    def add(self, topic, payload, retain=False):
        self.conn.execute(
            "INSERT INTO outbox(ts, topic, payload, retain) VALUES (?,?,?,?)",
            (time.time(), topic, json.dumps(payload, ensure_ascii=False), 1 if retain else 0),
        )
        self.conn.commit()

    def pending(self):
        cur = self.conn.execute("SELECT COUNT(*) FROM outbox")
        return cur.fetchone()[0]

    def delivered(self):
        cur = self.conn.execute("SELECT COUNT(*) FROM delivered")
        return cur.fetchone()[0]

    def flush(self, publisher, limit=200):
        """publisher(topic, payload_dict, retain) -> bool；成功一条删一条"""
        rows = self.conn.execute(
            "SELECT id, topic, payload, retain FROM outbox ORDER BY id LIMIT ?", (limit,)
        ).fetchall()
        sent = 0
        for rid, topic, payload, retain in rows:
            ok = publisher(topic, json.loads(payload), bool(retain))
            if not ok:
                break
            self.conn.execute("DELETE FROM outbox WHERE id=?", (rid,))
            self.conn.execute(
                "INSERT INTO delivered(ts, topic, payload) VALUES (?,?,?)",
                (time.time(), topic, payload),
            )
            sent += 1
        self.conn.commit()
        return sent, self.pending()

    def close(self):
        self.conn.close()