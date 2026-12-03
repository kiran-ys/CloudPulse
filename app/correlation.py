"""Root-cause correlation.

When an anomaly fires we answer "what else happened at the same time?":
1. Resource correlation - Pearson r between the alerting resource and every other resource
   over the recent window. |r| >= 0.7 with a visible move = they changed together.
2. Process suspects - compare the process list now vs ~1 minute earlier: processes that
   started just before the alert, or whose CPU/memory grew sharply.
"""
import time
from collections import deque
from statistics import mean, pstdev

from .anomaly import RESOURCES, value_of

LABELS = {"cpu": "CPU", "memory": "Memory", "disk": "Disk", "network": "Network"}
WINDOW = 30
MIN_R = 0.7


def pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 3:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return 0.0
    return sxy / (sxx * syy) ** 0.5


class ProcessHistory:
    """Keeps a few minutes of process snapshots so we can see what changed before an alert."""

    def __init__(self, maxlen: int = 20):
        self.snaps: deque = deque(maxlen=maxlen)

    def add(self, procs: list[dict], ts: float | None = None):
        self.snaps.append((ts or time.time(), {p["pid"]: p for p in procs}))

    def before(self, ts: float, min_age: float = 30, max_age: float = 180):
        """Snapshot taken between min_age and max_age seconds before ts (newest such)."""
        for t, snap in reversed(self.snaps):
            if min_age <= ts - t <= max_age:
                return t, snap
        return None, None


def correlated_resources(resource: str, series: list[dict]) -> list[dict]:
    window = series[-WINDOW:]
    if len(window) < 8:
        return []
    base = [value_of(m, resource) for m in window]
    out = []
    for other in RESOURCES:
        if other == resource:
            continue
        vals = [value_of(m, other) for m in window]
        r = pearson(base, vals)
        prev = vals[:-3] or vals
        sd = pstdev(prev)
        moved = abs(vals[-1] - mean(prev)) > max(1.5 * sd, 0.5 if other != "network" else 0.05)
        if abs(r) >= MIN_R and moved:
            out.append({"resource": other, "label": LABELS[other], "r": round(r, 2),
                        "direction": "rose together" if r > 0 else "moved in opposite directions"})
    return sorted(out, key=lambda c: -abs(c["r"]))


def process_suspects(resource: str, now_procs: list[dict], history: ProcessHistory, now: float) -> list[dict]:
    if resource not in ("cpu", "memory") or not now_procs:
        return []
    key = resource
    t_prev, prev = history.before(now)
    suspects = []
    for p in now_procs:
        val = p.get(key, 0)
        if val < 5:
            continue
        created = p.get("create_time")
        if created and now - created < 180:
            suspects.append({**p, "reason": f"started {int(now - created)} s before the alert and is using {val}% {key.upper()}"})
        elif prev is not None:
            old = prev.get(p["pid"])
            if old is None:
                suspects.append({**p, "reason": f"was not among the top consumers {int(now - t_prev)} s earlier; now {val}% {key.upper()}"})
            elif val - old.get(key, 0) >= 15:
                suspects.append({**p, "reason": f"{key.upper()} grew from {old.get(key, 0)}% to {val}% in {int(now - t_prev)} s"})
    return suspects[:3]


def analyze(resource: str, series: list[dict], now_procs: list[dict], history: ProcessHistory, now: float | None = None) -> dict:
    now = now or time.time()
    corr = correlated_resources(resource, series)
    suspects = process_suspects(resource, now_procs, history, now)
    parts = []
    if suspects:
        s = suspects[0]
        parts.append(f"Most likely cause: '{s['name']}' (PID {s['pid']}) {s['reason']}.")
    if corr:
        names = ", ".join(f"{c['label']} (r={c['r']})" for c in corr)
        parts.append(f"{LABELS[resource]} {corr[0]['direction']} with {names}, suggesting one shared cause.")
    if not parts:
        parts.append(f"{LABELS[resource]} changed on its own; no other resource or new process moved with it.")
    return {"summary": " ".join(parts), "correlated": corr, "suspects": suspects}
