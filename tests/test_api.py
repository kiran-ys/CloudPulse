from fastapi.testclient import TestClient
from app.main import app


def test_end_to_end_cpu_scenario():
    """Real-world scenario: CPU ~30% then jumps to 95%."""
    with TestClient(app) as c:
        assert c.get("/").status_code == 200
        assert c.get("/api/health").json()["status"] == "ok"
        for i in range(20):
            r = c.post("/api/metrics", json={"cpu": 30 + i % 3, "memory": 40, "disk": 50})
            assert r.status_code == 201 and r.json()["alerts"] == []
        r = c.post("/api/metrics", json={"cpu": 95, "memory": 40, "disk": 50})
        alerts = r.json()["alerts"]
        assert alerts and alerts[0]["severity"] == "critical" and alerts[0]["resource"] == "cpu"
        assert "processes" in alerts[0] and alerts[0]["recommendations"]

        cur = c.get("/api/metrics/current?host=agent").json()
        assert cur["status"]["cpu"] == "critical" and cur["overall"] == "critical"

        listed = c.get("/api/alerts?severity=critical&resource=cpu&host=agent").json()
        assert listed and listed[0]["explanation"]["why_triggered"]
        assert c.post(f"/api/alerts/{listed[0]['id']}/ack").json()["acknowledged"]
        assert c.post("/api/alerts/999999/ack").status_code == 404
        assert c.get("/api/alerts/summary?host=agent").json()["critical"] >= 1
        assert len(c.get("/api/metrics/history?minutes=5&host=agent").json()) == 21


def test_validation_errors():
    with TestClient(app) as c:
        assert c.post("/api/metrics", json={"cpu": 150, "memory": 1, "disk": 1}).status_code == 422
        assert c.get("/api/alerts?severity=bogus").status_code == 422
