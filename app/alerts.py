"""Phase 6: turn raw anomalies into explainable alerts with troubleshooting advice."""
import time

from .anomaly import Anomaly
from .collector import top_processes

LABELS = {"cpu": "CPU", "memory": "Memory (RAM)", "disk": "Disk storage", "network": "Network traffic"}
UNITS = {"cpu": "%", "memory": "%", "disk": "%", "network": " MB/s"}

IMPACT = {
    "cpu": "Applications may respond slowly, requests can time out and other services get starved of CPU time.",
    "memory": "The OS may start swapping to disk, slowing everything down; processes may be killed when memory runs out.",
    "disk": "Applications, logs and databases may fail to write data once the disk is full.",
    "network": "Bandwidth saturation can slow user traffic; unexpected traffic may indicate a misbehaving job or a security issue.",
}

RECOMMENDATIONS = {
    "cpu": [
        "Review the top CPU processes listed below and confirm whether the load is expected.",
        "If a process is stuck in a loop or runaway, restart it or terminate it (kill <PID>).",
        "Profile and optimize the application code or queries causing the load.",
        "If load is legitimate and sustained, scale up (more vCPUs) or scale out behind a load balancer.",
    ],
    "memory": [
        "Review the top memory processes listed below; look for one that keeps growing (possible memory leak).",
        "Restart the leaking service as a short-term fix and investigate its code.",
        "Tune cache sizes / JVM heap / worker counts to fit the available RAM.",
        "Add swap as a safety net or upgrade the instance to one with more memory.",
    ],
    "disk": [
        "Find large files: du -sh /* 2>/dev/null | sort -h | tail",
        "Rotate or compress old logs (logrotate) and clear temporary files and package caches.",
        "Remove unused Docker images/volumes: docker system prune",
        "Move archives to object storage (e.g. S3) or extend the volume.",
    ],
    "network": [
        "Identify which processes hold connections: ss -tunap or lsof -i",
        "Check whether a backup, sync or deployment job is running right now.",
        "Look for unknown remote IPs; unexpected outbound traffic can indicate compromise.",
        "Apply rate limiting / firewall rules or add a CDN if traffic is legitimate.",
    ],
}


def _fmt(res: str, v: float) -> str:
    return f"{v:.1f}{UNITS[res]}"


def build_alert(a: Anomaly, metric: dict, processes: list[dict] | None = None) -> dict:
    """processes: the machine's process list when it is remote (agent); None = read this machine live."""
    label = LABELS[a.resource]
    value_s = _fmt(a.resource, a.value)

    if a.kind == "forecast":
        from .forecast import human_eta
        eta = human_eta(a.eta_seconds)
        title = f"Forecast: {label} will reach {_fmt(a.resource, a.threshold)} in ~{eta}"
        why = (f"{label} is {value_s} now but has been rising steadily at {a.slope_per_hour:+.2f}{UNITS[a.resource]} per hour "
               f"(trend fit R\u00b2 = {a.r2:.2f}, so {round(a.r2 * 100)}% of the change follows a straight line). "
               f"At this rate it crosses the critical threshold of {_fmt(a.resource, a.threshold)} in about {eta}. "
               f"This is an early warning: nothing has failed yet.")
    elif a.kind == "threshold":
        title = f"{a.severity.title()}: {label} at {value_s}"
        why = (f"{label} reached {value_s}, which is above the configured "
               f"{a.severity} threshold of {_fmt(a.resource, a.threshold)}.")
    else:
        title = f"Unusual {label} spike: {value_s}"
        z = f"{a.zscore} standard deviations" if a.zscore is not None else "far"
        why = (f"{label} jumped to {value_s} while its recent normal level was about "
               f"{_fmt(a.resource, a.baseline_mean)} (±{_fmt(a.resource, a.baseline_std)}). "
               f"That is {z} above normal, so it was flagged as a sudden anomaly.")

    what = {
        "cpu": f"CPU utilization is {value_s}.",
        "memory": f"Memory usage is {value_s} ({metric.get('memory_used_gb', '?')} of {metric.get('memory_total_gb', '?')} GB).",
        "disk": f"Disk usage is {value_s}; only {metric.get('disk_free_gb', '?')} GB free.",
        "network": f"Network traffic is {value_s} (up {metric.get('net_up_mbps', 0)} / down {metric.get('net_down_mbps', 0)} MB/s).",
    }[a.resource]

    severity_text = {
        "warning": "Early warning - predicted, not yet happening. Act now to prevent it.",
    } if a.kind == "forecast" else {
        "critical": "Critical - needs immediate attention; service degradation is likely or already happening.",
        "warning": "Warning - not failing yet, but should be investigated before it becomes critical.",
    }[a.severity]

    procs_in, processes = processes, []
    if a.resource in ("cpu", "memory"):
        if procs_in is not None:
            processes = sorted(procs_in, key=lambda p: p.get(a.resource, 0), reverse=True)[:5]
        else:
            try:
                processes = top_processes(a.resource, 5)
            except Exception:
                processes = []

    recs = list(RECOMMENDATIONS[a.resource])
    if a.kind == "forecast":
        recs.insert(0, "Act before the predicted time: find what is growing (trend chart, top processes) and stop or scale it.")
    if processes:
        p = processes[0]
        recs.insert(0, f"Top consumer: '{p['name']}' (PID {p['pid']}) using "
                       f"{p['cpu'] if a.resource == 'cpu' else p['memory']}% {a.resource.upper()} - start here.")

    return {
        "timestamp": time.time(),
        "resource": a.resource,
        "severity": a.severity,
        "kind": a.kind,
        "value": round(a.value, 2),
        "title": title,
        "explanation": {
            "what_happened": what,
            "resource": label,
            "why_triggered": why,
            "severity": severity_text,
            "impact": IMPACT[a.resource],
        },
        "recommendations": recs,
        "processes": processes,
    }


class AlertManager:
    """Applies cooldown so a sustained problem doesn't flood the alert history.
    Forecasts change slowly, so they use a longer cooldown."""

    def __init__(self, cooldown: float, forecast_cooldown: float = 1800):
        self.cooldown = cooldown
        self.forecast_cooldown = forecast_cooldown
        self._last: dict[tuple, float] = {}

    def should_emit(self, a: Anomaly, now: float | None = None) -> bool:
        now = now or time.time()
        key = (a.resource, a.severity, a.kind == "forecast")
        wait = self.forecast_cooldown if a.kind == "forecast" else self.cooldown
        if now - self._last.get(key, 0) < wait:
            return False
        self._last[key] = now
        return True
