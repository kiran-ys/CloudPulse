import time

from fastapi.testclient import TestClient

from app.config import Settings
from app.correlation import ProcessHistory, analyze, pearson
from app.database import Database
from app.forecast import Forecaster, human_eta, linear_fit
from app.health import health_score
from app.incidents import IncidentTracker, build_report, report_markdown
from app.main import app


def m(ts, cpu=20, mem=40, disk=50, up=0.1, down=0.1):
    return {"timestamp": ts, "cpu": cpu, "memory": mem, "disk": disk, "net_up_mbps": up, "net_down_mbps": down}


# ---------- forecasting ----------
def test_linear_fit_exact():
    a, b, r2 = linear_fit([0, 1, 2, 3], [1, 3, 5, 7])
    assert round(a, 6) == 1 and round(b, 6) == 2 and r2 == 1


def test_forecast_memory_leak_eta():
    t0 = 1_000_000
    hist = [m(t0 + i * 10, mem=50 + i * 0.2) for i in range(60)]   # +0.2% every 10 s = +72%/h
    f = Forecaster(Settings()).forecast(hist, "memory")
    assert f.r2 > 0.99 and round(f.slope_per_hour) == 72
    # 61.8% now, critical 92%: ~30.2 / 72 h = ~25 min
    assert 1400 < f.eta_seconds < 1600 and f.at_risk


def test_forecast_stable_or_noisy_no_eta():
    t0 = 1_000_000
    noisy = [m(t0 + i * 10, cpu=30 + (15 if i % 2 else -15)) for i in range(60)]
    f = Forecaster(Settings()).forecast(noisy, "cpu")
    assert f.eta_seconds is None and not f.at_risk
    assert Forecaster(Settings()).forecast(noisy[:5], "cpu") is None   # not enough data


def test_disk_forecast_needs_30_minutes():
    t0 = 1_000_000
    short = [m(t0 + i * 5, disk=50 + i * 0.01) for i in range(60)]        # 5 minutes only
    assert Forecaster(Settings()).forecast(short, "disk") is None
    long = [m(t0 + i * 60, disk=50 + i * 0.01) for i in range(60)]        # 1 hour
    assert Forecaster(Settings()).forecast(long, "disk") is not None


def test_human_eta():
    assert human_eta(45) == "45 s" and human_eta(600) == "10 min" and human_eta(3 * 86400 + 7200) == "3 d 2 h"


# ---------- health score ----------
def test_health_perfect_and_degraded():
    s = Settings()
    good = health_score(m(0, cpu=10, mem=30, disk=40), s, [], {})
    assert good["score"] == 100 and good["grade"] == "Excellent"
    bad = health_score(m(0, cpu=95, mem=90, disk=40), s,
                       [{"severity": "critical", "acknowledged": False}], {})
    assert bad["score"] < 50 and any("CPU" in b["reason"] for b in bad["breakdown"])
    assert bad["breakdown"] == sorted(bad["breakdown"], key=lambda b: b["points"])


def test_acknowledged_alerts_do_not_lower_score():
    s = Settings()
    h = health_score(m(0, cpu=10), s, [{"severity": "critical", "acknowledged": True}], {})
    assert h["score"] == 100


# ---------- root cause ----------
def test_pearson():
    assert round(pearson([1, 2, 3, 4], [2, 4, 6, 8]), 6) == 1
    assert round(pearson([1, 2, 3, 4], [8, 6, 4, 2]), 6) == -1


def test_root_cause_correlation_and_new_process():
    now = 2_000_000
    series = [m(now - 100 + i * 5, cpu=20 + (i % 2), up=0.1 + (i % 2) * 0.01) for i in range(19)]
    series.append(m(now, cpu=95, up=8.0))                       # CPU and network jump together
    hist = ProcessHistory()
    hist.add([{"pid": 1, "name": "nginx", "cpu": 2, "memory": 1}], ts=now - 60)
    procs = [{"pid": 42, "name": "miner", "cpu": 88, "memory": 3, "create_time": now - 40},
             {"pid": 1, "name": "nginx", "cpu": 30, "memory": 1, "create_time": now - 9999}]
    rc = analyze("cpu", series, procs, hist, now)
    assert rc["suspects"][0]["name"] == "miner" and "started 40 s" in rc["suspects"][0]["reason"]
    assert any(s["name"] == "nginx" and "grew from 2%" in s["reason"] for s in rc["suspects"])
    assert rc["correlated"][0]["resource"] == "network" and rc["correlated"][0]["r"] > 0.7
    assert "miner" in rc["summary"]


def test_root_cause_isolated():
    now = 2_000_000
    series = [m(now - 100 + i * 5, cpu=20 + (i % 2)) for i in range(19)] + [m(now, cpu=95)]
    rc = analyze("cpu", series, [], ProcessHistory(), now)
    assert rc["correlated"] == [] and "on its own" in rc["summary"]


# ---------- incidents ----------
def _alert(ts, res="cpu", sev="warning"):
    return {"timestamp": ts, "resource": res, "severity": sev, "kind": "threshold", "value": 1, "title": f"{res} {sev}",
            "explanation": {"why_triggered": "because"}, "recommendations": [f"fix {res}"], "processes": [],
            "root_cause": {"summary": "x", "suspects": [], "correlated": []}}


def test_incident_grouping_and_resolution():
    db = Database(":memory:")
    tr = IncidentTracker(db, quiet_gap=300)
    for a in (_alert(1000), _alert(1100, "memory", "critical")):
        a["incident_id"] = tr.on_alert(a); db.insert_alert(a)
    later = _alert(2000)                     # > 5 min after the last alert -> new incident
    later["incident_id"] = tr.on_alert(later); db.insert_alert(later)
    incs = sorted(db.list_incidents(), key=lambda i: i["id"])
    assert len(incs) == 2
    first = incs[0]
    assert first["alert_count"] == 2 and first["severity"] == "critical" and first["resources"] == ["cpu", "memory"]
    assert first["status"] == "resolved" and first["title"] == "CPU + Memory incident"
    assert tr.maybe_resolve("warning", now=2500) is None          # still not normal
    assert tr.maybe_resolve("normal", now=2400) == incs[1]["id"]
    rep = build_report(db, first["id"])
    assert len(rep["timeline"]) == 2 and rep["recommendations"] == ["fix cpu", "fix memory"]
    md = report_markdown(rep)
    assert md.startswith("# Incident report #1") and "## Root cause analysis" in md


# ---------- API end to end ----------
def test_api_features_end_to_end():
    with TestClient(app) as c:
        now = time.time()
        for i in range(25):
            c.post("/api/metrics", json={"timestamp": now - 250 + i * 10, "cpu": 20 + i % 3, "memory": 40, "disk": 50})
        r = c.post("/api/metrics", json={"timestamp": now, "cpu": 97, "memory": 40, "disk": 50}).json()
        alert = r["alerts"][0]
        assert alert["root_cause"]["summary"] and alert["incident_id"]
        h = c.get("/api/health-score?host=agent").json()
        assert 0 <= h["score"] < 100 and h["grade"]
        assert c.get("/api/metrics/history?minutes=10&host=agent").json()[-1]["health"] == h["score"]
        fc = c.get("/api/forecast?host=agent").json()
        assert "cpu" in fc and "confidence" in fc["cpu"]
        incs = c.get("/api/incidents?host=agent").json()
        iid = incs[0]["id"]
        assert c.get(f"/api/incidents/{iid}").json()["incident"]["id"] == iid
        md = c.get(f"/api/incidents/{iid}/report.md")
        assert md.status_code == 200 and "attachment" in md.headers["content-disposition"]
        assert c.get(f"/incidents/{iid}/report").status_code == 200
        assert c.get("/api/incidents/99999").status_code == 404
        assert c.post("/api/demo/stress?seconds=1").status_code == 422   # min 5 s


def test_stress_module_runs_and_exits_cleanly():
    """Regression: the stress workers must start (they crashed under 'spawn' on macOS when run via -c)."""
    import subprocess, sys
    r = subprocess.run([sys.executable, "-m", "app.stress", "0.2"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "Error" not in r.stderr
