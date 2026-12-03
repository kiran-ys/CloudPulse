"""Phase 3: FastAPI backend.

Pipeline per sample: collect -> store -> detect anomalies -> explain -> store alert.
The built-in background loop monitors the host this server runs on. Remote agents
(agent.py) can push metrics for the same pipeline via POST /api/metrics.
"""
import asyncio
import logging
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .alerts import AlertManager, build_alert
from . import auth, remediation
from .anomaly import RESOURCES, Anomaly, AnomalyDetector, value_of
from .device import device_info
from .report import build_measurement_report
from .correlation import ProcessHistory, analyze
from .forecast import Forecaster
from .health import health_score
from .incidents import IncidentTracker, build_report, report_markdown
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
        self.forecaster = Forecaster(settings)
        self.alerts = AlertManager(settings.alert_cooldown)
        self.incidents = IncidentTracker(db)
        self.proc_history = ProcessHistory()
        self.started = time.time()
        self.samples = 0
        self.errors = 0
        self.latest_health: dict | None = None
        self.latest_forecasts: dict = {}

    def overall_status(self, metric: dict) -> tuple[dict, str]:
        status = {r: self.detector.status_of(r, value_of(metric, r)) for r in RESOURCES}
        return status, max(status.values(), key=["normal", "warning", "critical"].index)

    def run_forecasts(self, metric: dict, now: float) -> dict:
        long_hist = self.db.recent_metrics(limit=2200, since=now - 3 * 3600) + [metric]
        short = [m for m in long_hist if m["timestamp"] >= now - 1800]
        out = {}
        for res in ("cpu", "memory"):
            f = self.forecaster.forecast(short, res)
            if f:
                out[res] = f
        f = self.forecaster.forecast(long_hist, "disk")
        if f:
            out["disk"] = f
        return out

    def auto_heal(self, alert: dict) -> None:
        """Opt-in automatic remediation: only throttles (reversible, non-destructive) on critical CPU."""
        if alert["resource"] != "cpu" or alert["severity"] != "critical" or alert["kind"] == "forecast":
            return
        for s in remediation.suggestions(alert):
            if s["type"] != "throttle_process":
                continue
            try:
                res = remediation.execute(s["type"], s["target"])
                self.db.log_action("auto-heal", s["type"], s["target"], res["ok"], res["message"], alert["id"])
            except remediation.ActionError as e:
                self.db.log_action("auto-heal", s["type"], s["target"], False, str(e), alert["id"])

    def ingest(self, metric: dict) -> list[dict]:
        now = metric["timestamp"]
        history = self.db.recent_metrics(limit=settings.history_window)
        anomalies = self.detector.detect(metric, history)
        forecasts = self.run_forecasts(metric, now)
        self.latest_forecasts = forecasts
        flagged = {a.resource for a in anomalies}
        for f in forecasts.values():
            if f.at_risk and f.resource not in flagged:
                anomalies.append(Anomaly(f.resource, "forecast", "warning", f.current, threshold=f.target,
                                         eta_seconds=f.eta_seconds, slope_per_hour=f.slope_per_hour, r2=f.r2))

        new_alerts = []
        for anomaly in anomalies:
            if not self.alerts.should_emit(anomaly, now):
                continue
            alert = build_alert(anomaly, metric)
            alert["timestamp"] = now
            try:
                alert["root_cause"] = analyze(anomaly.resource, history + [metric], alert.get("processes", []),
                                              self.proc_history, now)
            except Exception:
                log.exception("root-cause analysis failed")
                alert["root_cause"] = None
            # Forecasts are early warnings, not incidents; only real anomalies open/extend incidents.
            alert["incident_id"] = None if anomaly.kind == "forecast" else self.incidents.on_alert(alert)
            alert["id"] = self.db.insert_alert(alert)
            new_alerts.append(alert)
            if settings.auto_heal:
                self.auto_heal(alert)
            log.warning("ALERT %s", alert["title"])

        recent = self.db.list_alerts(since=now - 900, limit=200)
        self.latest_health = health_score(metric, settings, recent, forecasts)
        metric["health"] = self.latest_health["score"]
        self.db.insert_metric(metric)
        self.samples += 1
        _, overall = self.overall_status(metric)
        self.incidents.maybe_resolve(overall, now)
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
            if ticks % 3 == 0:  # process snapshot every ~15 s, used for root-cause analysis
                procs = await asyncio.to_thread(top_processes, "cpu", None)
                monitor.proc_history.add(procs)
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
    m["status"], m["overall"] = app.state.monitor.overall_status(m)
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


# ---------------- Health score, forecasting, incidents ----------------

@app.get("/api/health-score")
def get_health_score():
    h = app.state.monitor.latest_health
    if h is None:
        raise HTTPException(404, "No health score yet, wait a few seconds")
    return h


@app.get("/api/forecast")
def get_forecast():
    mon: Monitor = app.state.monitor
    hist = app.state.db.recent_metrics(limit=360, since=time.time() - 1800)
    out = {}
    for res, f in mon.latest_forecasts.items():
        d = f.as_dict()
        if res != "disk":
            d["projection"] = Forecaster.projection(hist, res)
        out[res] = d
    return out


@app.get("/api/incidents")
def incidents(hours: float = Query(24, gt=0), limit: int = Query(50, gt=0, le=500)):
    return app.state.db.list_incidents(limit, time.time() - hours * 3600)


@app.get("/api/incidents/{inc_id}")
def incident_detail(inc_id: int):
    rep = build_report(app.state.db, inc_id)
    if not rep:
        raise HTTPException(404, "Incident not found")
    return rep


@app.get("/api/incidents/{inc_id}/report.md")
def incident_markdown(inc_id: int):
    rep = build_report(app.state.db, inc_id)
    if not rep:
        raise HTTPException(404, "Incident not found")
    return PlainTextResponse(report_markdown(rep), media_type="text/markdown",
                             headers={"Content-Disposition": f'attachment; filename="cloudpulse-incident-{inc_id}.md"'})


@app.get("/incidents/{inc_id}/report", include_in_schema=False)
def incident_report_page(inc_id: int):
    return FileResponse(STATIC / "report.html")


# ---------------- Demo: generate a real CPU load to show detection live ----------------

_STRESS = {"proc": None, "until": 0.0}
ROOT = Path(__file__).resolve().parent.parent


@app.get("/api/demo/stress/status")
def demo_stress_status():
    p = _STRESS["proc"]
    running = p is not None and p.poll() is None
    return {"running": running, "seconds_left": max(0, int(_STRESS["until"] - time.time())) if running else 0}


@app.post("/api/demo/stress")
def demo_stress(seconds: int = Query(45, ge=5, le=120)):
    if not settings.allow_stress:
        raise HTTPException(403, "Stress test is disabled on this server (CLOUDPULSE_ALLOW_STRESS=0)")
    p = _STRESS["proc"]
    if p is not None and p.poll() is None:
        raise HTTPException(409, f"A stress test is already running for {int(_STRESS['until'] - time.time())} more seconds")
    _STRESS["proc"] = subprocess.Popen([sys.executable, "-m", "app.stress", str(seconds)], cwd=ROOT)
    _STRESS["until"] = time.time() + seconds
    return {"started": True, "seconds": seconds, "pid": _STRESS["proc"].pid}


# ---------------- Self-healing actions ----------------

class ActionIn(BaseModel):
    action: str = Field(pattern="^(throttle_process|terminate_process|clean_temp_files)$")
    target: dict = Field(default_factory=dict)
    alert_id: int | None = None
    confirm: bool = False


def _actor(request: Request) -> str:
    return auth.verify_token(request.cookies.get(auth.COOKIE)) or ("local" if not auth.auth_enabled() else "agent")


def _require_actions():
    if not settings.allow_actions:
        raise HTTPException(403, "Self-healing actions are disabled on this server (CLOUDPULSE_ALLOW_ACTIONS=0)")


@app.get("/api/alerts/{alert_id}/actions")
def alert_actions(alert_id: int):
    alert = app.state.db.get_alert(alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    return {"enabled": settings.allow_actions, "auto_heal": settings.auto_heal,
            "actions": remediation.suggestions(alert) if settings.allow_actions else []}


@app.post("/api/actions/preview")
def action_preview(body: ActionIn):
    _require_actions()
    try:
        return remediation.preview(body.action, body.target)
    except remediation.ActionError as e:
        raise HTTPException(409, str(e))


@app.post("/api/actions/execute")
def action_execute(body: ActionIn, request: Request):
    _require_actions()
    if not body.confirm:
        raise HTTPException(400, "Set confirm=true after reviewing the preview")
    actor = _actor(request)
    try:
        res = remediation.execute(body.action, body.target)
    except remediation.ActionError as e:
        app.state.db.log_action(actor, body.action, body.target, False, str(e), body.alert_id)
        raise HTTPException(409, str(e))
    log_id = app.state.db.log_action(actor, body.action, body.target, res["ok"], res["message"], body.alert_id)
    return {**res, "log_id": log_id}


@app.get("/api/actions/log")
def action_log(limit: int = Query(50, gt=0, le=500)):
    return app.state.db.list_actions(limit)


# ---------------- Measurement reports ----------------

@app.get("/api/device")
def device():
    return device_info()


@app.get("/api/report")
def measurement_report(minutes: float | None = Query(None, gt=0, le=7 * 24 * 60),
                       start: float | None = None, end: float | None = None):
    now = time.time()
    if start is None:
        start = now - (minutes or 60) * 60
    end = min(end or now, now)
    if end <= start:
        raise HTTPException(422, "end must be after start")
    return build_measurement_report(app.state.db, start, end, device_info(), settings.thresholds)


@app.get("/report", include_in_schema=False)
def measurement_report_page():
    return FileResponse(STATIC / "measurement.html")
