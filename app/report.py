"""Measurement report: statistics, chart series, alerts, incidents and actions for a time window."""
import time

from .anomaly import value_of
from .database import Database

SERIES = ("cpu", "memory", "disk", "net_up_mbps", "net_down_mbps", "health")
MAX_POINTS = 400


def _pct(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def stats(values: list[float]) -> dict | None:
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    return {"min": round(vals[0], 2), "avg": round(sum(vals) / len(vals), 2), "max": round(vals[-1], 2),
            "p95": round(_pct(vals, 0.95), 2)}


def downsample(rows: list[dict], n: int = MAX_POINTS) -> list[dict]:
    """Bucket-average rows down to at most n points (keeps peaks visible via per-bucket max for CPU)."""
    if len(rows) <= n:
        return rows
    size = len(rows) / n
    out = []
    for i in range(n):
        bucket = rows[int(i * size): int((i + 1) * size)] or rows[-1:]
        pt = {"timestamp": bucket[len(bucket) // 2]["timestamp"]}
        for k in SERIES:
            vals = [b.get(k) for b in bucket if b.get(k) is not None]
            pt[k] = round((max(vals) if k == "cpu" else sum(vals) / len(vals)), 2) if vals else None
        out.append(pt)
    return out


def build_measurement_report(db: Database, start: float, end: float, device: dict, thresholds: dict,
                             host: str = "server") -> dict:
    rows = db.metrics_between(start, end, limit=200_000, host=host)
    alerts = sorted(db.list_alerts(limit=1000, since=start, host=host), key=lambda a: a["timestamp"])
    alerts = [a for a in alerts if a["timestamp"] <= end]
    incidents = [i for i in db.list_incidents(limit=500, host=host) if i["start"] <= end and (i["end"] or time.time()) >= start]
    actions = db.list_actions(limit=500, since=start, until=end) if host == "server" else []
    net = [value_of(r, "network") for r in rows]
    summary = {
        "cpu": stats([r.get("cpu") for r in rows]),
        "memory": stats([r.get("memory") for r in rows]),
        "disk": stats([r.get("disk") for r in rows]),
        "network": stats(net),
        "health": stats([r.get("health") for r in rows]),
    }
    time_over = {}
    if len(rows) > 1:
        step = (rows[-1]["timestamp"] - rows[0]["timestamp"]) / (len(rows) - 1)
        for res in ("cpu", "memory", "disk"):
            warn = thresholds[res].warning
            time_over[res] = int(sum(1 for r in rows if (r.get(res) or 0) >= warn) * step)
    by_sev = {"critical": 0, "warning": 0}
    for a in alerts:
        by_sev[a["severity"]] = by_sev.get(a["severity"], 0) + 1
    return {
        "generated": time.time(), "start": start, "end": end, "host": host,
        "duration_seconds": int(end - start), "samples": len(rows),
        "device": device, "summary": summary, "seconds_above_warning": time_over,
        "thresholds": {k: vars(v) for k, v in thresholds.items()},
        "series": downsample(rows),
        "alerts": [{"id": a["id"], "timestamp": a["timestamp"], "severity": a["severity"], "kind": a["kind"],
                    "resource": a["resource"], "title": a["title"],
                    "why": (a.get("explanation") or {}).get("why_triggered"),
                    "root_cause": (a.get("root_cause") or {}).get("summary")} for a in alerts],
        "alert_counts": by_sev,
        "incidents": incidents,
        "actions": actions,
    }
