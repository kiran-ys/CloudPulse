import pytest
from fastapi.testclient import TestClient
from app import auth
from app.main import app


@pytest.fixture
def secured(monkeypatch):
    monkeypatch.setattr(auth, "USERNAME", "admin")
    monkeypatch.setattr(auth, "PASSWORD", "s3cret")
    monkeypatch.setattr(auth, "AGENT_KEY", "agent-key")
    with TestClient(app) as c:
        yield c


def test_requires_login(secured):
    assert secured.get("/api/metrics/history").status_code == 401
    r = secured.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/login"
    assert secured.get("/api/health").status_code == 200
    assert secured.get("/login").status_code == 200
    assert secured.get("/static/style.css").status_code == 200


def test_login_flow(secured):
    assert secured.post("/api/login", json={"username": "admin", "password": "wrong"}).status_code == 401
    assert secured.post("/api/login", json={"username": "admin", "password": "s3cret"}).status_code == 200
    assert secured.get("/api/metrics/history").status_code == 200
    assert secured.get("/api/me").json()["user"] == "admin"
    secured.post("/api/logout")
    secured.cookies.clear()
    assert secured.get("/api/metrics/history").status_code == 401


def test_agent_key(secured):
    body = {"cpu": 10, "memory": 10, "disk": 10}
    assert secured.post("/api/metrics", json=body).status_code == 401
    assert secured.post("/api/metrics", json=body, headers={"X-API-Key": "bad"}).status_code == 401
    assert secured.post("/api/metrics", json=body, headers={"X-API-Key": "agent-key"}).status_code == 201


def test_tampered_token_rejected():
    tok = auth.make_token("admin")
    assert auth.verify_token(tok) == "admin"
    assert auth.verify_token(tok[:-4] + "AAAA") is None
    assert auth.verify_token("garbage") is None
