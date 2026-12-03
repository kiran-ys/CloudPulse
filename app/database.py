"""Phase 4: SQLite storage for metrics and alerts."""
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL NOT NULL,
    cpu REAL, memory REAL, disk REAL,
    net_up_mbps REAL, net_down_mbps REAL,
    extra TEXT
);
CREATE INDEX IF NOT EXISTS idx_metrics_ts ON metrics(timestamp);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL NOT NULL,
    resource TEXT NOT NULL,
    severity TEXT NOT NULL,
    kind TEXT NOT NULL,
    value REAL,
    title TEXT,
    explanation TEXT,
    recommendations TEXT,
    processes TEXT,
    acknowledged INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(timestamp);
"""


class Database:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)

    @contextmanager
    def _cursor(self):
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
                self._conn.commit()
            except sqlite3.Error:
                self._conn.rollback()
                raise

    # ---- metrics ----
    def insert_metric(self, m: dict) -> None:
        core = ("timestamp", "cpu", "memory", "disk", "net_up_mbps", "net_down_mbps")
        extra = {k: v for k, v in m.items() if k not in core}
        with self._cursor() as c:
            c.execute(
                "INSERT INTO metrics (timestamp,cpu,memory,disk,net_up_mbps,net_down_mbps,extra) VALUES (?,?,?,?,?,?,?)",
                (*[m.get(k) for k in core], json.dumps(extra)),
            )

    def recent_metrics(self, limit: int = 120, since: float | None = None) -> list[dict]:
        with self._cursor() as c:
            if since:
                c.execute("SELECT * FROM metrics WHERE timestamp>=? ORDER BY timestamp DESC LIMIT ?", (since, limit))
            else:
                c.execute("SELECT * FROM metrics ORDER BY timestamp DESC LIMIT ?", (limit,))
            rows = c.fetchall()
        out = []
        for r in reversed(rows):
            d = dict(r)
            d.update(json.loads(d.pop("extra") or "{}"))
            out.append(d)
        return out

    # ---- alerts ----
    def insert_alert(self, a: dict) -> int:
        with self._cursor() as c:
            c.execute(
                "INSERT INTO alerts (timestamp,resource,severity,kind,value,title,explanation,recommendations,processes)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (a["timestamp"], a["resource"], a["severity"], a["kind"], a["value"], a["title"],
                 json.dumps(a["explanation"]), json.dumps(a["recommendations"]), json.dumps(a.get("processes", []))),
            )
            return c.lastrowid

    def list_alerts(self, severity=None, resource=None, limit=100, since=None) -> list[dict]:
        q, args = "SELECT * FROM alerts WHERE 1=1", []
        if severity:
            q += " AND severity=?"; args.append(severity)
        if resource:
            q += " AND resource=?"; args.append(resource)
        if since:
            q += " AND timestamp>=?"; args.append(since)
        q += " ORDER BY timestamp DESC LIMIT ?"; args.append(limit)
        with self._cursor() as c:
            c.execute(q, args)
            rows = c.fetchall()
        out = []
        for r in rows:
            d = dict(r)
            for k in ("explanation", "recommendations", "processes"):
                d[k] = json.loads(d[k] or "null")
            d["acknowledged"] = bool(d["acknowledged"])
            out.append(d)
        return out

    def acknowledge(self, alert_id: int) -> bool:
        with self._cursor() as c:
            c.execute("UPDATE alerts SET acknowledged=1 WHERE id=?", (alert_id,))
            return c.rowcount > 0

    def alert_counts(self, since: float) -> dict:
        with self._cursor() as c:
            c.execute("SELECT severity, COUNT(*) n FROM alerts WHERE timestamp>=? GROUP BY severity", (since,))
            return {r["severity"]: r["n"] for r in c.fetchall()}

    def purge_older_than(self, hours: float) -> None:
        cutoff = time.time() - hours * 3600
        with self._cursor() as c:
            c.execute("DELETE FROM metrics WHERE timestamp<?", (cutoff,))
            c.execute("DELETE FROM alerts WHERE timestamp<?", (cutoff,))
