"""Health score: one 0-100 number for the whole system, with an explained breakdown.

score = 100 - (utilisation penalties + active alert penalties + forecast risk penalties)
"""
from .anomaly import value_of
from .config import Settings

WEIGHTS = {"cpu": 25, "memory": 25, "disk": 20, "network": 10}
LABELS = {"cpu": "CPU", "memory": "Memory", "disk": "Disk", "network": "Network"}
GRADES = [(90, "Excellent"), (75, "Good"), (50, "Fair"), (25, "Poor"), (0, "Critical")]


def grade(score: int) -> str:
    return next(g for limit, g in GRADES if score >= limit)


def health_score(metric: dict, settings: Settings, recent_alerts: list[dict], forecasts: dict) -> dict:
    breakdown = []

    # 1. Utilisation pressure: no penalty below 60% of the critical level, full weight at critical.
    for res, w in WEIGHTS.items():
        crit = settings.thresholds[res].critical
        v = value_of(metric, res)
        start = 0.6 * crit
        frac = min(1.0, max(0.0, (v - start) / (crit - start)))
        pts = round(w * frac, 1)
        if pts >= 0.5:
            unit = " MB/s" if res == "network" else "%"
            breakdown.append({"reason": f"{LABELS[res]} pressure ({v:.1f}{unit})", "points": -pts, "type": "usage"})

    # 2. Active (unacknowledged) alerts from the last 15 minutes
    alert_pts = 0
    for a in recent_alerts:
        if a.get("acknowledged"):
            continue
        alert_pts += 10 if a["severity"] == "critical" else 4
    alert_pts = min(alert_pts, 30)
    if alert_pts:
        n = sum(1 for a in recent_alerts if not a.get("acknowledged"))
        breakdown.append({"reason": f"{n} unacknowledged alert(s) in the last 15 min", "points": -alert_pts, "type": "alerts"})

    # 3. Forecast risk: a resource predicted to hit its limit soon
    risk = [f for f in forecasts.values() if f.at_risk]
    for f in risk[:2]:
        breakdown.append({"reason": f"{LABELS[f.resource]} forecast to reach {f.target:.0f}% soon", "points": -8, "type": "forecast"})

    score = max(0, round(100 + sum(b["points"] for b in breakdown)))
    breakdown.sort(key=lambda b: b["points"])
    return {"score": score, "grade": grade(score), "breakdown": breakdown}
