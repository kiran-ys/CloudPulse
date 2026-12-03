import time
from app.collector import MetricsCollector, top_processes
from app.database import Database
from app.anomaly import AnomalyDetector
from app.alerts import build_alert, AlertManager
from app.config import Settings


def sample(cpu=30, mem=40, disk=50, up=0.1, down=0.2):
    return {"timestamp": time.time(), "cpu": cpu, "memory": mem, "disk": disk, "net_up_mbps": up, "net_down_mbps": down}


def test_collector_returns_real_metrics():
    m = MetricsCollector().collect()
    for k in ("cpu", "memory", "disk", "net_up_mbps", "uptime_seconds"):
        assert k in m
    assert 0 <= m["cpu"] <= 100 and 0 < m["memory"] <= 100 and m["memory_total_gb"] > 0


def test_top_processes():
    p = top_processes("memory", 3)
    assert len(p) <= 3 and all("pid" in x for x in p)


def test_database_roundtrip():
    db = Database(":memory:")
    db.insert_metric(sample(cpu=12))
    assert db.recent_metrics(1)[0]["cpu"] == 12


def test_normal_usage_no_anomaly():
    d = AnomalyDetector(Settings())
    hist = [sample(cpu=30 + i % 3) for i in range(30)]
    assert d.detect(sample(cpu=32), hist) == []


def test_threshold_critical():
    d = AnomalyDetector(Settings())
    found = d.detect(sample(cpu=95), [])
    assert found[0].resource == "cpu" and found[0].severity == "critical" and found[0].kind == "threshold"


def test_spike_below_threshold():
    d = AnomalyDetector(Settings())
    hist = [sample(mem=30 + i % 2) for i in range(30)]
    found = d.detect(sample(mem=70), hist)
    assert found and found[0].kind == "spike" and found[0].resource == "memory"


def test_explainable_alert_fields():
    d = AnomalyDetector(Settings())
    a = build_alert(d.detect(sample(disk=97), [])[0], {**sample(disk=97), "disk_free_gb": 3})
    for k in ("what_happened", "resource", "why_triggered", "severity", "impact"):
        assert a["explanation"][k]
    assert a["recommendations"]


def test_cooldown():
    d = AnomalyDetector(Settings())
    an = d.detect(sample(cpu=99), [])[0]
    m = AlertManager(60)
    assert m.should_emit(an, 1000) and not m.should_emit(an, 1030) and m.should_emit(an, 1061)


def test_disk_percent_counts_whole_disk():
    """Regression: APFS '/' shares its disk with the Data volume; percent must be (total - free) / total."""
    import psutil
    m = MetricsCollector().collect()
    u = psutil.disk_usage("/")
    assert abs(m["disk"] - 100 * (u.total - u.free) / u.total) < 1.0
