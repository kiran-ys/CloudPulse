import os
import subprocess
import sys
import time

import psutil
import pytest
from fastapi.testclient import TestClient

from app import remediation
from app.main import app
from app.report import downsample, stats

BUSY = "import time\nwhile True: time.sleep(0.05)"


@pytest.fixture
def child():
    p = subprocess.Popen([sys.executable, "-c", BUSY])
    time.sleep(0.3)
    yield p
    if p.poll() is None:
        p.kill()


def _target(p):
    return {"pid": p.pid, "create_time": psutil.Process(p.pid).create_time()}


# ---------- self-healing ----------
def test_throttle_and_terminate(child):
    t = _target(child)
    pv = remediation.preview("throttle_process", t)
    assert "nice" in pv["will_do"] and pv["risk"] == "low"
    r = remediation.execute("throttle_process", t)
    assert r["ok"] and psutil.Process(child.pid).nice() == 10
    with pytest.raises(remediation.ActionError, match="already throttled"):
        remediation.preview("throttle_process", t)
    r = remediation.execute("terminate_process", t)
    assert r["ok"] and r["verified"]
    child.wait(timeout=5)
    with pytest.raises(remediation.ActionError, match="no longer running"):
        remediation.preview("terminate_process", t)


def test_pid_reuse_and_protection(child):
    with pytest.raises(remediation.ActionError, match="different process"):
        remediation.preview("terminate_process", {"pid": child.pid, "create_time": 12345.0})
    with pytest.raises(remediation.ActionError, match="protected"):
        remediation.preview("terminate_process", {"pid": os.getpid()})
    with pytest.raises(remediation.ActionError):
        remediation.preview("terminate_process", {"pid": 1})


def test_clean_temp_files(tmp_path, monkeypatch):
    old, new, sub = tmp_path / "old.log", tmp_path / "new.log", tmp_path / "keepdir"
    old.write_bytes(b"x" * 2048); new.write_bytes(b"y"); sub.mkdir()
    link = tmp_path / "link"; link.symlink_to(old)
    past = time.time() - 30 * 86400
    os.utime(old, (past, past)); os.utime(link, (past, past), follow_symlinks=False)
    monkeypatch.setenv("CLOUDPULSE_CLEAN_DIRS", str(tmp_path))
    pv = remediation.preview("clean_temp_files", {})
    assert pv["files"] == 1 and pv["bytes"] == 2048 and pv["sample"] == [str(old)]
    r = remediation.execute("clean_temp_files", {})
    assert r["ok"] and not old.exists() and new.exists() and sub.exists()


def test_suggestions_by_resource():
    procs = [{"pid": 10, "name": "a", "cpu": 90, "memory": 1, "create_time": 1.0},
             {"pid": 11, "name": "b", "cpu": 1, "memory": 50, "create_time": 2.0}]
    cpu = remediation.suggestions({"resource": "cpu", "processes": procs})
    assert [s["type"] for s in cpu] == ["throttle_process", "terminate_process"] and cpu[0]["target"]["pid"] == 10
    mem = remediation.suggestions({"resource": "memory", "processes": procs})
    assert [s["type"] for s in mem] == ["terminate_process"] and mem[0]["target"]["pid"] == 11
    assert remediation.suggestions({"resource": "disk"})[0]["type"] == "clean_temp_files"
    assert remediation.suggestions({"resource": "network"}) == []


def test_action_api_and_audit_log(child):
    with TestClient(app) as c:
        mon = c.app.state.monitor            # actions only exist for this server's own machine
        for i in range(12):
            mon.ingest({"timestamp": time.time(), "cpu": 20, "memory": 40, "disk": 50, "net_up_mbps": 0, "net_down_mbps": 0})
        alert = mon.ingest({"timestamp": time.time(), "cpu": 97, "memory": 40, "disk": 50,
                            "net_up_mbps": 0, "net_down_mbps": 0})[0]
        acts = c.get(f"/api/alerts/{alert['id']}/actions").json()
        assert acts["enabled"] and {a["type"] for a in acts["actions"]} >= {"throttle_process"}
        body = {"action": "terminate_process", "target": _target(child), "alert_id": alert["id"]}
        assert c.post("/api/actions/preview", json=body).status_code == 200
        assert c.post("/api/actions/execute", json=body).status_code == 400          # no confirm
        r = c.post("/api/actions/execute", json={**body, "confirm": True}).json()
        assert r["ok"]
        bad = c.post("/api/actions/execute", json={**body, "confirm": True})           # already gone
        assert bad.status_code == 409
        log = c.get("/api/actions/log").json()
        assert log[0]["ok"] is False and log[1]["ok"] is True and log[1]["alert_id"] == alert["id"]
        assert c.post("/api/actions/preview", json={"action": "rm_rf", "target": {}}).status_code == 422
        assert c.get("/api/alerts/999999/actions").status_code == 404


# ---------- measurement report ----------
def test_stats_and_downsample():
    s = stats([1, 2, 3, 4, 100])
    assert s["min"] == 1 and s["max"] == 100 and s["avg"] == 22 and 4 < s["p95"] <= 100
    assert stats([]) is None
    rows = [{"timestamp": i, "cpu": 100 if i == 500 else 10, "memory": 50} for i in range(1000)]
    d = downsample(rows, 100)
    assert len(d) == 100 and max(p["cpu"] for p in d) == 100     # CPU peak survives downsampling


def test_report_api_and_device():
    with TestClient(app) as c:
        now = time.time()
        for i in range(20):
            c.post("/api/metrics", json={"timestamp": now - 200 + i * 10, "cpu": 30 + i, "memory": 50, "disk": 60})
        dev = c.get("/api/device").json()
        assert dev["cpu_logical_cores"] >= 1 and dev["ram_total_gb"] > 0 and "disks" in dev
        r = c.get("/api/report?minutes=10&host=agent").json()
        assert r["samples"] >= 20 and r["summary"]["cpu"]["max"] >= 49 and r["series"]
        assert r["device"]["hostname"] and "seconds_above_warning" in r
        assert c.get(f"/api/report?start={now - 100}&end={now - 200}").status_code == 422
        assert c.get("/report").status_code == 200
        st = c.get("/api/demo/stress/status").json()
        assert st["running"] in (True, False)
