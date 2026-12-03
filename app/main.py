"""Phase 3: FastAPI backend.

Pipeline per sample: collect -> store -> detect anomalies -> explain -> store alert.
The built-in background loop monitors the host this server runs on. Remote agents
(agent.py) can push metrics for the same pipeline via POST /api/metrics.
"""
import asyncio
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .alerts import AlertManager, build_alert
from . import auth
from .anomaly import RESOURCES, AnomalyDetector, value_of
from .collector import MetricsCollector, system_info, top_processes
from .config import settings
from .database import Database

log = logging.getLogger("cloudpulse")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

STATIC = Path(__file__).resolve().parent.parent / "static"


class MetricIn(BaseModel):
    timestamp: float | None = None
    cpu: float = Field(ge=0, le=100)
    memory: float = Field(ge=0, le=100)
    disk: float = Field(ge=0, le=100)
    net_up_mbps: float = Field(0, ge=0)
    net_down_mbps: float = Field(0, ge=0)
    memory_used_gb: float | None = None
    memory_total_gb: float | None = None
    disk_free_gb: float | None = None
    uptime_seconds: int | None = None


class Monitor:
    def __init__(self, db: Database):
        self.db = db
        self.detector = AnomalyDetector(settings)
        self.alerts = AlertManager(settings.alert_cooldown)
        self.started = time.time()
        self.samples = 0
        self.errors = 0

    def ingest(self, metric: dict) -> list[dict]:
        history = self.db.recent_metrics(limit=settings.history_window)
        self.db.insert_metric(metric)
        self.samples += 1
        new_alerts = []
        for anomaly in self.detector.detect(metric, history):
            if self.alerts.should_emit(anomaly):
                alert = build_alert(anomaly, metric)
                alert["id"] = self.db.insert_alert(alert)
                new_alerts.append(alert)
                log.warning("ALERT %s", alert["title"])
        return new_alerts


@asynccontextmanager
async def lifespan(app: FastAPI):
    db = Database(settings.db_path)
    monitor = Monitor(db)
    app.state.db, app.state.monitor = db, monitor
    task = None
    if settings.collect_interval > 0:
        task = asyncio.create_task(collection_loop(monitor))
    yield
    if task:
        task.cancel()


async def collection_loop(monitor: Monitor):
    collector = MetricsCollector()
    ticks = 0
    while True:
        await asyncio.sleep(settings.collect_interval)
        try:
            metric = await asyncio.to_thread(collector.collect)
            await asyncio.to_thread(monitor.ingest, metric)
            ticks += 1
            if ticks % 720 == 0:
                monitor.db.purge_older_than(settings.retention_hours)
        except asyncio.CancelledError:
            raise
        except Exception:  # keep monitoring even if one sample fails
            monitor.errors += 1
            log.exception("collection failed")


app = FastAPI(title="CloudPulse", version="1.0.0", lifespan=lifespan,
              description="Explainable, anomaly-aware resource monitoring")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.middleware("http")(auth.auth_middleware)


class LoginIn(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


@app.get("/login", include_in_schema=False)
def login_page():
    return FileResponse(STATIC / "login.html")


@app.post("/api/login")
async def login(body: LoginIn, request: Request):
    if not auth.auth_enabled():
        return {"ok": True, "auth": False}
    if not auth.check_credentials(body.username, body.password):
        await asyncio.sleep(1)  # slow down password guessing
        raise HTTPException(401, "Invalid username or password")
    resp = JSONResponse({"ok": True})
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    resp.set_cookie(auth.COOKIE, auth.make_token(body.username), httponly=True, samesite="lax",
                    secure=https, max_age=int(auth.SESSION_HOURS * 3600))
    return resp


@app.post("/api/logout")
def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE)
    return resp


@app.get("/api/me")
def me(request: Request):
    return {"auth": auth.auth_enabled(), "user": auth.verify_token(request.cookies.get(auth.COOKIE))}


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health():
    m: Monitor = app.state.monitor
    return {"status": "ok", "samples": m.samples, "errors": m.errors,
            "monitor_uptime_seconds": int(time.time() - m.started)}


@app.get("/api/system")
def system():
    return system_info()


@app.get("/api/metrics/current")
def current():
    rows = app.state.db.recent_metrics(limit=1)
    if not rows:
        raise HTTPException(404, "No metrics collected yet, wait a few seconds")
    m = rows[0]
    det = app.state.monitor.detector
    m["status"] = {r: det.status_of(r, value_of(m, r)) for r in RESOURCES}
    order = ["normal", "warning", "critical"]
    m["overall"] = max(m["status"].values(), key=order.index)
    return m


@app.get("/api/metrics/history")
def history(minutes: float = Query(15, gt=0, le=24 * 60), limit: int = Query(500, gt=0, le=5000)):
    return app.state.db.recent_metrics(limit=limit, since=time.time() - minutes * 60)


@app.post("/api/metrics", status_code=201)
def push_metric(body: MetricIn):
    metric = body.model_dump()
    metric["timestamp"] = metric["timestamp"] or time.time()
    alerts = app.state.monitor.ingest(metric)
    return {"stored": True, "alerts": alerts}


@app.get("/api/alerts")
def alerts(severity: str | None = Query(None, pattern="^(warning|critical)$"),
           resource: str | None = Query(None, pattern="^(cpu|memory|disk|network)$"),
           hours: float = Query(24, gt=0), limit: int = Query(100, gt=0, le=1000)):
    return app.state.db.list_alerts(severity, resource, limit, time.time() - hours * 3600)


@app.post("/api/alerts/{alert_id}/ack")
def ack(alert_id: int):
    if not app.state.db.acknowledge(alert_id):
        raise HTTPException(404, "Alert not found")
    return {"acknowledged": True}


@app.get("/api/alerts/summary")
def summary(hours: float = Query(24, gt=0)):
    c = app.state.db.alert_counts(time.time() - hours * 3600)
    return {"critical": c.get("critical", 0), "warning": c.get("warning", 0)}


@app.get("/api/processes")
def processes(sort: str = Query("cpu", pattern="^(cpu|memory)$"), limit: int = Query(10, gt=0, le=50)):
    return top_processes(sort, limit)


@app.get("/api/config")
def config():
    return {"interval": settings.collect_interval, "window": settings.history_window,
            "zscore": settings.zscore_limit,
            "thresholds": {k: vars(v) for k, v in settings.thresholds.items()}}
