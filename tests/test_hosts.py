"""Multi-machine: an agent's data stays separate from the server's own machine."""
import time

from fastapi.testclient import TestClient

from app.main import app

PROCS = [{"pid": 11, "name": "Xcode", "user": "me", "cpu": 88.0, "memory": 12.0, "create_time": time.time() - 30},
         {"pid": 12, "name": "Safari", "user": "me", "cpu": 3.0, "memory": 9.0, "create_time": time.time() - 9000}]


def push(c, **kw):
    body = {"cpu": 30, "memory": 40, "disk": 50, "host_id": "macbook", "host_name": "Kiran's MacBook"}
    body.update(kw)
    return c.post("/api/metrics", json=body)


def test_agent_machine_is_separate_and_selectable():
    with TestClient(app) as c:
        for _ in range(20):
            assert push(c).status_code == 201
        r = push(c, cpu=96, processes=PROCS, device={"hostname": "MacBook", "os": "macOS", "cpu_logical_cores": 8})
        alert = r.json()["alerts"][0]
        assert r.json()["host"] == "macbook" and alert["host"] == "macbook"
        assert alert["processes"][0]["name"] == "Xcode"           # the agent's processes, not the server's

        hosts = {h["id"]: h for h in c.get("/api/hosts").json()}
        assert hosts["macbook"]["name"] == "Kiran's MacBook" and hosts["macbook"]["online"]
        assert hosts["macbook"]["os"] == "macOS" and hosts["server"]["local"]

        assert c.get("/api/metrics/current?host=macbook").json()["cpu"] == 96
        assert c.get("/api/metrics/current").status_code == 404     # server itself has no samples in tests
        assert c.get("/api/alerts?host=macbook").json() and not c.get("/api/alerts").json()
        assert c.get("/api/processes?host=macbook&limit=1").json()[0]["name"] == "Xcode"
        assert c.get("/api/device?host=macbook").json()["os"] == "macOS"
        assert c.get("/api/health-score?host=macbook").json()["score"] < 100
        assert c.get("/api/incidents?host=macbook").json()
        rep = c.get("/api/report?minutes=10&host=macbook").json()
        assert rep["samples"] == 21 and rep["host_name"] == "Kiran's MacBook"

        acts = c.get(f"/api/alerts/{alert['id']}/actions").json()
        assert acts["actions"] == [] and "only run" in acts["reason"]  # never act on a remote machine
        assert push(c, host_id="server").status_code == 422             # reserved id
        assert push(c, host_id="bad id!").status_code == 422
        assert c.get("/api/device?host=nope").status_code == 404
