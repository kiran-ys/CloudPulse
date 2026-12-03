"""Predictive forecasting: fit a trend line to recent history and estimate
when each resource will hit its critical threshold.

Method: ordinary least-squares linear regression  value = a + b*t
- b (slope) = growth rate, reported per hour
- R^2 = how well a straight line explains the data (0..1); low R^2 = noisy, so we don't trust it
- ETA = (critical - current_fit) / b   when b > 0
"""
from dataclasses import dataclass

from .anomaly import value_of
from .config import Settings

# How far ahead an ETA must be to raise an early-warning alert, per resource (seconds)
HORIZON = {"cpu": 15 * 60, "memory": 30 * 60, "disk": 7 * 24 * 3600}
MIN_SAMPLES = 20
# Seconds of history needed before trusting a trend. Disk changes slowly, so a few
# minutes of noise must not be extrapolated over days.
MIN_SPAN = {"cpu": 120, "memory": 120, "disk": 1800}
MIN_R2 = 0.6


@dataclass
class Forecast:
    resource: str
    current: float
    slope_per_hour: float
    r2: float
    eta_seconds: float | None      # None = not heading to the threshold
    target: float
    horizon: float
    samples: int

    @property
    def at_risk(self) -> bool:
        return self.eta_seconds is not None and self.eta_seconds <= self.horizon

    def as_dict(self) -> dict:
        return {
            "resource": self.resource, "current": round(self.current, 2),
            "slope_per_hour": round(self.slope_per_hour, 3), "r2": round(self.r2, 3),
            "confidence": round(self.r2 * 100), "eta_seconds": None if self.eta_seconds is None else int(self.eta_seconds),
            "target": self.target, "horizon_seconds": self.horizon, "at_risk": self.at_risk,
            "samples": self.samples, "trend": trend_word(self.slope_per_hour, self.r2),
        }


def trend_word(slope_h: float, r2: float) -> str:
    if r2 < MIN_R2 or abs(slope_h) < 0.05:
        return "stable"
    return "rising" if slope_h > 0 else "falling"


def linear_fit(xs: list[float], ys: list[float]) -> tuple[float, float, float]:
    """Return (intercept, slope, r2) by least squares."""
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return my, 0.0, 0.0
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    b = sxy / sxx
    a = my - b * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (a + b * x)) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 if ss_tot == 0 else max(0.0, 1 - ss_res / ss_tot)
    return a, b, r2


class Forecaster:
    def __init__(self, settings: Settings):
        self.s = settings

    def forecast(self, history: list[dict], resource: str) -> Forecast | None:
        pts = [(h["timestamp"], value_of(h, resource)) for h in history if h.get("timestamp")]
        if len(pts) < MIN_SAMPLES or pts[-1][0] - pts[0][0] < MIN_SPAN[resource]:
            return None
        t0 = pts[0][0]
        xs = [t - t0 for t, _ in pts]
        ys = [v for _, v in pts]
        a, b, r2 = linear_fit(xs, ys)
        now_x = xs[-1]
        fitted_now = a + b * now_x
        target = self.s.thresholds[resource].critical
        eta = None
        if b > 0 and r2 >= MIN_R2 and ys[-1] < target:
            eta = max(0.0, (target - fitted_now) / b)
        return Forecast(resource, ys[-1], b * 3600, r2, eta, target, HORIZON[resource], len(pts))

    def forecast_all(self, history: list[dict]) -> dict[str, Forecast]:
        out = {}
        for r in HORIZON:
            f = self.forecast(history, r)
            if f:
                out[r] = f
        return out

    @staticmethod
    def projection(history: list[dict], resource: str, steps: int = 12, step_seconds: float = 30) -> list[dict]:
        """Future points of the trend line, for drawing a dashed forecast on charts."""
        pts = [(h["timestamp"], value_of(h, resource)) for h in history]
        if len(pts) < MIN_SAMPLES:
            return []
        t0 = pts[0][0]
        a, b, r2 = linear_fit([t - t0 for t, _ in pts], [v for _, v in pts])
        last = pts[-1][0]
        return [{"timestamp": last + i * step_seconds,
                 "value": round(min(100.0, max(0.0, a + b * (last + i * step_seconds - t0))), 2)}
                for i in range(1, steps + 1)]


def human_eta(seconds: float | None) -> str:
    if seconds is None:
        return "not heading to the limit"
    s = int(seconds)
    if s < 90:
        return f"{s} s"
    if s < 5400:
        return f"{s // 60} min"
    if s < 2 * 86400:
        return f"{s // 3600} h {(s % 3600) // 60} min"
    return f"{s // 86400} d {(s % 86400) // 3600} h"
