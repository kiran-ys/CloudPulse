"""Phase 5: anomaly detection.

Two complementary checks per resource:
1. Threshold check  - value crosses a fixed warning/critical limit.
2. Statistical spike - value is far from the recent baseline (z-score),
   e.g. CPU normally ~30% suddenly jumps to 95%.
"""
from dataclasses import dataclass
from statistics import mean, pstdev

from .config import Settings

RESOURCES = ("cpu", "memory", "disk", "network")


def value_of(metric: dict, resource: str) -> float:
    if resource == "network":
        return (metric.get("net_up_mbps") or 0) + (metric.get("net_down_mbps") or 0)
    return metric.get(resource) or 0.0


@dataclass
class Anomaly:
    resource: str
    kind: str            # "threshold", "spike" or "forecast"
    severity: str        # "warning" or "critical"
    value: float
    threshold: float | None = None
    baseline_mean: float | None = None
    baseline_std: float | None = None
    zscore: float | None = None
    eta_seconds: float | None = None     # forecast alerts only
    slope_per_hour: float | None = None
    r2: float | None = None


class AnomalyDetector:
    def __init__(self, settings: Settings):
        self.s = settings

    def status_of(self, resource: str, value: float) -> str:
        t = self.s.thresholds[resource]
        if value >= t.critical:
            return "critical"
        if value >= t.warning:
            return "warning"
        return "normal"

    def detect(self, current: dict, history: list[dict]) -> list[Anomaly]:
        """history = previous samples (oldest first), NOT including current."""
        found = []
        for res in RESOURCES:
            val = value_of(current, res)
            t = self.s.thresholds[res]
            status = self.status_of(res, val)
            if status != "normal":
                found.append(Anomaly(res, "threshold", status, val,
                                     threshold=t.critical if status == "critical" else t.warning))
                continue  # threshold alert already covers it

            values = [value_of(h, res) for h in history[-self.s.history_window:]]
            if len(values) < 10:
                continue  # not enough data for a baseline yet
            mu, sd = mean(values), pstdev(values)
            delta = val - mu
            min_delta = self.s.min_spike_delta if res != "network" else max(5.0, mu)  # MB/s for network
            if delta < min_delta:
                continue
            z = delta / sd if sd > 1e-9 else float("inf")
            if z >= self.s.zscore_limit:
                sev = "critical" if z >= self.s.zscore_limit * 2 else "warning"
                found.append(Anomaly(res, "spike", sev, val, baseline_mean=mu,
                                     baseline_std=sd, zscore=None if z == float("inf") else round(z, 2)))
        return found
