# CloudPulse
**An explainable, anomaly-aware cloud resource monitoring and troubleshooting system.**

CloudPulse collects real CPU, memory, disk and network metrics with `psutil`, stores them in SQLite,
detects anomalies (threshold breaches and sudden statistical spikes), and turns each anomaly into an
alert that says what happened, why it was triggered, how serious it is, and what to do next. It shows
everything on a live Chart.js dashboard.

## Architecture

```
 psutil collector ──► FastAPI backend ──► SQLite (metrics, alerts)
 (background loop or        │
  remote agent.py)          ▼
                     Anomaly detector (threshold + z-score)
                            ▼
                     Alert builder (explanation + recommendations + top processes)
                            ▼
                     REST API ──► Dashboard (HTML/CSS/JS + Chart.js)
```

| Module | Role |
|---|---|
| `app/config.py` | All thresholds and settings (overridable with environment variables) |
| `app/collector.py` | Real metrics with psutil: CPU, RAM, disk, network rate, uptime, top processes |
| `app/database.py` | SQLite schema plus thread-safe insert and query helpers |
| `app/anomaly.py` | Detection: fixed thresholds, and a z-score against a rolling baseline |
| `app/alerts.py` | Explainable alerts, troubleshooting recommendations, cooldown |
| `app/main.py` | FastAPI app, background collection loop, REST endpoints |
| `static/` | Dashboard |
| `agent.py` | Optional agent that pushes metrics from another machine |
| `tests/` | Unit and integration tests |

## Technologies and why they were chosen
- **Python**: a simple, popular language with a rich system-monitoring ecosystem.
- **psutil**: a cross-platform library that reads real CPU, memory, disk, network and process data from the OS.
- **FastAPI**: a modern async web framework with automatic validation (Pydantic) and interactive API docs at `/docs`.
- **SQLite**: a file-based SQL database that needs no server, which suits a single-node monitor.
- **HTML/CSS/JS and Chart.js**: a lightweight frontend with no build step. Chart.js draws the time-series charts.
- **Docker**: packages the app and its dependencies so it runs the same on any server or cloud VM.

## How anomaly detection works
1. **Threshold check.** Each resource has warning and critical limits (for example CPU 75% / 90%).
2. **Spike check.** The last 60 samples form a "normal" baseline (mean μ, std σ). If the new value is
   at least 20 points above μ **and** at least 3σ above it (z ≥ 3), CloudPulse raises a *spike* alert (critical if z ≥ 6).
   This catches sudden changes that stay below the fixed thresholds, such as 30% → 70%.
3. **Cooldown.** The same resource and severity alerts at most once every 60 s, so a sustained problem does not flood the history.

**Scenario from the brief:** CPU sits around 30% and then jumps to 95%. That value crosses the critical threshold,
so CloudPulse raises a critical alert, captures the top CPU processes at that moment, explains the cause
and recommends what to do. `tests/test_api.py::test_end_to_end_cpu_scenario` checks this exact flow.

## Running it

### Locally
```bash
cd CloudPulse
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```
Then open http://localhost:8000 for the dashboard and http://localhost:8000/docs for the API.

### Tests
```bash
pytest -v
```

### Trigger a demo alert (CPU stress for 30 seconds)
```bash
python -c "import multiprocessing as m,time
def b():
  t=time.time()
  while time.time()-t<30: pass
[m.Process(target=b).start() for _ in range(m.cpu_count())]"
```

### Docker
```bash
docker build -t cloudpulse .
docker run -d -p 8000:8000 --name cloudpulse cloudpulse
# or, on a Linux server, monitor the host itself (pid/network namespaces):
docker compose up -d --build
```
> On macOS and Windows, Docker runs inside a VM, so the container reports the VM's resources. Run locally to monitor your laptop.

### Deploying to a cloud VM (AWS EC2 / GCP / Azure, free tier)
```bash
sudo apt update && sudo apt install -y docker.io docker-compose-v2 git
git clone <your-repo-url> cloudpulse && cd cloudpulse
sudo docker compose up -d --build
```
Open port 8000 in the VM's security group or firewall, then visit `http://<public-ip>:8000`.

### Monitoring another machine
```bash
python agent.py http://<cloudpulse-server>:8000 5
```
Note: the server stores every sample in one time series, so use one data source per server
(the built-in loop or a single agent). Set `CLOUDPULSE_INTERVAL=0` on the server to disable its own loop.

## API
| Method | Path | Description |
|---|---|---|
| GET | `/api/health` | Service health |
| GET | `/api/system` | Host info |
| GET | `/api/metrics/current` | Latest sample and per-resource status (normal / warning / critical) |
| GET | `/api/metrics/history?minutes=15` | Time series |
| POST | `/api/metrics` | Push a sample (used by agents); returns any alerts it raised |
| GET | `/api/alerts?severity=&resource=&hours=` | Alert history with filters |
| POST | `/api/alerts/{id}/ack` | Acknowledge an alert |
| GET | `/api/alerts/summary` | Counts per severity |
| GET | `/api/processes?sort=cpu\|memory` | Top processes |
| GET | `/api/config` | Active thresholds |

## Configuration (environment variables)
`CLOUDPULSE_INTERVAL` (5 s), `CLOUDPULSE_WINDOW` (60), `CLOUDPULSE_ZSCORE` (3), `CLOUDPULSE_MIN_DELTA` (20),
`CLOUDPULSE_COOLDOWN` (60 s), `CLOUDPULSE_RETENTION_H` (24), `CLOUDPULSE_DB`, `CLOUDPULSE_DISK_PATH`,
`CPU_WARN`/`CPU_CRIT`, `MEM_WARN`/`MEM_CRIT`, `DISK_WARN`/`DISK_CRIT`, `NET_WARN`/`NET_CRIT` (MB/s).

## Development phases (how this project was built)
1. **Setup**: folder structure, virtualenv, `requirements.txt`.
2. **Collection**: `collector.py` (psutil, network rate from counter deltas, per-process CPU sampling).
3. **Backend**: `main.py` (FastAPI, lifespan background task, Pydantic validation).
4. **Database**: `database.py` (SQLite tables, indexes, retention purge).
5. **Anomaly detection**: `anomaly.py` (thresholds and z-score baseline).
6. **Explainable alerts**: `alerts.py` (what, why, severity, impact, actions, top processes).
7. **Dashboard**: `static/` (cards, 3 charts, process table, filterable and expandable alerts, acknowledge button).
8. **Integration testing**: `tests/` (10 tests, including the end-to-end CPU scenario).
9. **Docker**: `Dockerfile`, `docker-compose.yml`.
10. **Deployment and docs**: this README.

## Future extensions
Cloud provider integrations (AWS CloudWatch, Azure Monitor) as additional collectors, email or Slack notifications,
multi-host support (a `host` column), ML-based detection (Isolation Forest), and authentication.
