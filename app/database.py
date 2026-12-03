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
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    start REAL NOT NULL,
    end REAL,
    last_alert REAL NOT NULL,
    severity TEXT NOT NULL,
    resources TEXT NOT NULL,
    alert_count INTEGER NOT NULL DEFAULT 0,
    title TEXT,
    status TEXT NOT NULL DEFAULT 'open'
);
CREATE INDEX IF NOT EXISTS idx_incidents_start ON incidents(start);
CREATE TABLE IF NOT EXISTS hosts (
    id TEXT PRIMARY KEY,
    name TEXT,
    kind TEXT NOT NULL,
    last_seen REAL,
    device TEXT,
    processes TEXT
);
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL NOT NULL,
    actor TEXT NOT NULL,
    alert_id INTEGER,
    action TEXT NOT NULL,
    target TEXT,
    ok INTEGER NOT NULL,
    message TEXT
);
"""

# Columns added after v1; added to existing databases on startup.
MIGRATIONS = {
    "alerts": {"root_cause": "TEXT", "incident_id": "INTEGER", "host": "TEXT NOT NULL DEFAULT 'server'"},
    "metrics": {"host": "TEXT NOT NULL DEFAULT 'server'"},
    "incidents": {"host": "TEXT NOT NULL DEFAULT 'server'"},
}
LOCAL = "server"   # id of the machine CloudPulse itself runs on


class Database:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        for table, cols in MIGRATIONS.items():
            have = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            for col, typ in cols.items():
                if col not in have:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        self._conn.executescript("CREATE INDEX IF NOT EXISTS idx_metrics_host_ts ON metrics(host, timestamp);"
                                 "CREATE INDEX IF NOT EXISTS idx_alerts_host_ts ON alerts(host, timestamp);")
        self._conn.commit()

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
        extra = {k: v for k, v in m.items() if k not in core and k != "host"}
        with self._cursor() as c:
            c.execute(
                "INSERT INTO metrics (timestamp,cpu,memory,disk,net_up_mbps,net_down_mbps,extra,host) VALUES (?,?,?,?,?,?,?,?)",
                (*[m.get(k) for k in core], json.dumps(extra), m.get("host") or LOCAL),
            )

    def recent_metrics(self, limit: int = 120, since: float | None = None, host: str = LOCAL) -> list[dict]:
        with self._cursor() as c:
            c.execute("SELECT * FROM metrics WHERE host=? AND timestamp>=? ORDER BY timestamp DESC LIMIT ?",
                      (host, since or 0, limit))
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
                "INSERT INTO alerts (timestamp,resource,severity,kind,value,title,explanation,recommendations,processes,"
                "root_cause,incident_id,host) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (a["timestamp"], a["resource"], a["severity"], a["kind"], a["value"], a["title"],
                 json.dumps(a["explanation"]), json.dumps(a["recommendations"]), json.dumps(a.get("processes", [])),
                 json.dumps(a.get("root_cause")), a.get("incident_id"), a.get("host") or LOCAL),
            )
            return c.lastrowid

    def list_alerts(self, severity=None, resource=None, limit=100, since=None, incident_id=None, host=None) -> list[dict]:
        q, args = "SELECT * FROM alerts WHERE 1=1", []
        if host is not None:
            q += " AND host=?"; args.append(host)
        if incident_id is not None:
            q += " AND incident_id=?"; args.append(incident_id)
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
            for k in ("explanation", "recommendations", "processes", "root_cause"):
                d[k] = json.loads(d[k] or "null")
            d["acknowledged"] = bool(d["acknowledged"])
            out.append(d)
        return out

    def get_alert(self, alert_id: int) -> dict | None:
        with self._cursor() as c:
            c.execute("SELECT * FROM alerts WHERE id=?", (alert_id,))
            r = c.fetchone()
        if not r:
            return None
        d = dict(r)
        for k in ("explanation", "recommendations", "processes", "root_cause"):
            d[k] = json.loads(d[k] or "null")
        d["acknowledged"] = bool(d["acknowledged"])
        return d

    # ---- self-healing audit log ----
    def log_action(self, actor: str, action: str, target: dict, ok: bool, message: str, alert_id: int | None = None) -> int:
        with self._cursor() as c:
            c.execute("INSERT INTO actions (timestamp,actor,alert_id,action,target,ok,message) VALUES (?,?,?,?,?,?,?)",
                      (time.time(), actor, alert_id, action, json.dumps(target), int(ok), message))
            return c.lastrowid

    def list_actions(self, limit: int = 50, since: float = 0, until: float | None = None) -> list[dict]:
        with self._cursor() as c:
            c.execute("SELECT * FROM actions WHERE timestamp>=? AND timestamp<=? ORDER BY timestamp DESC LIMIT ?",
                      (since, until or 9e12, limit))
            rows = c.fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["target"] = json.loads(d["target"] or "null")
            d["ok"] = bool(d["ok"])
            out.append(d)
        return out

    def acknowledge(self, alert_id: int) -> bool:
        with self._cursor() as c:
            c.execute("UPDATE alerts SET acknowledged=1 WHERE id=?", (alert_id,))
            return c.rowcount > 0

    def alert_counts(self, since: float, host: str = LOCAL) -> dict:
        with self._cursor() as c:
            c.execute("SELECT severity, COUNT(*) n FROM alerts WHERE host=? AND timestamp>=? GROUP BY severity",
                      (host, since))
            return {r["severity"]: r["n"] for r in c.fetchall()}

    def metrics_between(self, start: float, end: float, limit: int = 2000, host: str = LOCAL) -> list[dict]:
        rows = self.recent_metrics(limit=limit, since=start, host=host)
        return [r for r in rows if r["timestamp"] <= end]

    # ---- incidents ----
    def _incident_row(self, r) -> dict:
        d = dict(r)
        d["resources"] = json.loads(d["resources"])
        return d

    def open_incident(self, host: str = LOCAL) -> dict | None:
        with self._cursor() as c:
            c.execute("SELECT * FROM incidents WHERE status='open' AND host=? ORDER BY start DESC LIMIT 1", (host,))
            r = c.fetchone()
        return self._incident_row(r) if r else None

    def create_incident(self, ts: float, severity: str, resources: list[str], title: str, host: str = LOCAL) -> int:
        with self._cursor() as c:
            c.execute("INSERT INTO incidents (start,last_alert,severity,resources,alert_count,title,host) "
                      "VALUES (?,?,?,?,1,?,?)", (ts, ts, severity, json.dumps(resources), title, host))
            return c.lastrowid

    def update_incident(self, inc_id: int, **fields) -> None:
        if "resources" in fields:
            fields["resources"] = json.dumps(fields["resources"])
        sets = ",".join(f"{k}=?" for k in fields)
        with self._cursor() as c:
            c.execute(f"UPDATE incidents SET {sets} WHERE id=?", (*fields.values(), inc_id))

    def get_incident(self, inc_id: int) -> dict | None:
        with self._cursor() as c:
            c.execute("SELECT * FROM incidents WHERE id=?", (inc_id,))
            r = c.fetchone()
        return self._incident_row(r) if r else None

    def list_incidents(self, limit: int = 50, since: float | None = None, host: str | None = None) -> list[dict]:
        with self._cursor() as c:
            if host is None:
                c.execute("SELECT * FROM incidents WHERE start>=? ORDER BY start DESC LIMIT ?", (since or 0, limit))
            else:
                c.execute("SELECT * FROM incidents WHERE host=? AND start>=? ORDER BY start DESC LIMIT ?",
                          (host, since or 0, limit))
            return [self._incident_row(r) for r in c.fetchall()]

    # ---- hosts (machines being monitored) ----
    def upsert_host(self, host_id: str, name: str, kind: str, device: dict | None = None,
                    processes: list | None = None, seen: float | None = None) -> None:
        with self._cursor() as c:
            c.execute("INSERT INTO hosts (id,name,kind,last_seen) VALUES (?,?,?,?) "
                      "ON CONFLICT(id) DO UPDATE SET name=excluded.name, kind=excluded.kind, last_seen=excluded.last_seen",
                      (host_id, name, kind, seen or time.time()))
            if device is not None:
                c.execute("UPDATE hosts SET device=? WHERE id=?", (json.dumps(device), host_id))
            if processes is not None:
                c.execute("UPDATE hosts SET processes=? WHERE id=?", (json.dumps(processes), host_id))

    def get_host(self, host_id: str) -> dict | None:
        with self._cursor() as c:
            c.execute("SELECT * FROM hosts WHERE id=?", (host_id,))
            r = c.fetchone()
        if not r:
            return None
        d = dict(r)
        d["device"] = json.loads(d["device"] or "null")
        d["processes"] = json.loads(d["processes"] or "null")
        return d

    def list_hosts(self) -> list[dict]:
        with self._cursor() as c:
            c.execute("SELECT id,name,kind,last_seen,device FROM hosts ORDER BY kind='local' DESC, name")
            rows = [dict(r) for r in c.fetchall()]
        for d in rows:
            dev = json.loads(d.pop("device") or "null") or {}
            d["os"] = dev.get("os")
            d["cores"] = dev.get("cpu_logical_cores")
        return rows

    def purge_older_than(self, hours: float) -> None:
        cutoff = time.time() - hours * 3600
        with self._cursor() as c:
            c.execute("DELETE FROM metrics WHERE timestamp<?", (cutoff,))
            c.execute("DELETE FROM alerts WHERE timestamp<?", (cutoff,))
            c.execute("DELETE FROM incidents WHERE status='resolved' AND end<?", (cutoff,))
