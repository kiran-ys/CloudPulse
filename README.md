# CloudPulse
[![CI/CD](https://github.com/kiran-ys/CloudPulse/actions/workflows/ci-cd.yml/badge.svg)](https://github.com/kiran-ys/CloudPulse/actions/workflows/ci-cd.yml)

**An explainable, anomaly-aware cloud resource monitoring and troubleshooting system.**

CloudPulse collects real CPU, memory, disk and network metrics with `psutil`, stores them in SQLite,
detects anomalies (threshold breaches and sudden statistical spikes), and turns each anomaly into an
alert that says what happened, why it was triggered, how serious it is, and what to do next. It shows
everything on a live Chart.js dashboard.

## Special features
| Feature | What it does |
|---|---|
| **Predictive forecasting** | Fits a least-squares trend line (with R² confidence) to recent history and estimates *when* CPU, memory or disk will reach its critical level, e.g. "Memory reaches 92% in ~18 min". It raises an early-warning alert before anything fails and draws a dashed forecast line on the chart. |
| **Health score (0-100)** | One number for the whole system with an explained breakdown: resource pressure, unacknowledged alerts and forecast risk, e.g. "-14 memory pressure (76%)". Graded Excellent / Good / Fair / Poor / Critical and tracked over time. |
| **Root-cause correlation** | When an alert fires, it uses Pearson correlation to find resources that moved together, and compares process snapshots to find processes that started or grew just before it, e.g. "'node' (PID 812) started 40 s before the alert". |
| **Incident timeline and reports** | Groups related alerts into incidents that resolve after 5 quiet minutes. Each incident has a one-click report (impact, root cause, timeline, actions) that can be saved as PDF or downloaded as Markdown. |
| **Self-healing actions** | Each alert offers a "Fix it" action: *throttle* the runaway process (lower its priority), *stop* it, or *clean old temp files* for disk alerts. Every action shows a dry-run preview and needs confirmation. Protected system and CloudPulse processes are never touched, a PID-reuse check stops it acting on the wrong process, and every action is written to an audit log. Optional auto-heal (`CLOUDPULSE_AUTO_HEAL=1`) only ever throttles. |
| **Measurement reports (PDF)** | Choose a past window (15 min / 1 h / 6 h / 24 h / custom), or measure the next 1–30 minutes with a countdown. The report has graphs, min/avg/max/p95 statistics, time above warning, full device details (CPU model, cores, RAM, disks, network interfaces, battery), alerts with root causes, incidents and actions. It downloads as a PDF. |
| **Live demo button** | "Run stress test" loads every CPU core for 45 s, with a live countdown, so detection, root cause and incidents can be shown live. |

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
| `app/auth.py` | Login sessions (signed cookies) and agent API keys |
| `app/forecast.py` | Linear-regression forecasting, time-to-threshold and R² confidence |
| `app/health.py` | Health score with breakdown |
| `app/correlation.py` | Pearson correlation and process-change analysis for root cause |
| `app/incidents.py` | Incident grouping, resolution and report generation |
| `app/remediation.py` | Self-healing actions: preview, safety checks, execute |
| `app/device.py` | Complete device information |
| `app/report.py` | Measurement report statistics and chart series |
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
cp .env.example .env      # then set CLOUDPULSE_PASSWORD (leave empty to disable login locally)
uvicorn app.main:app --reload --port 8080
```
CloudPulse uses port **8080** by default (8000 is often taken by other projects). The `.env` file is loaded automatically.
Then open http://localhost:8080 for the dashboard and http://localhost:8080/docs for the API.

### Tests
```bash
pytest -v
```

### Trigger a demo alert (CPU stress for 30 seconds)
Click **Run stress test** on the dashboard, or run:
```bash
python -m app.stress 30
```

### Docker (local)
```bash
docker compose up --build
```
Then open http://localhost:8080.
> On macOS and Windows, Docker runs inside a VM, so the container reports the VM's resources. Run without Docker to monitor your laptop.

## Deploy free on Render (quickest)

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/kiran-ys/CloudPulse)

1. Sign in at [render.com](https://render.com) with GitHub (the free plan needs no card).
2. Click the button above, or go to **New → Blueprint** and pick this repository. Render reads `render.yaml`.
3. When asked, type a **CLOUDPULSE_PASSWORD**. The secret and agent key are generated for you.
4. Click **Apply**. The first build takes about 5 minutes. You then get a URL like `https://cloudpulse-xxxx.onrender.com`; sign in as `admin`.

Every push to `main` redeploys automatically. Local development is unchanged: run it on http://localhost:8080 as above.

**Free-plan limits ([Render docs](https://render.com/docs/free)):**
- The service sleeps after 15 minutes without visitors, and the next visit takes about a minute to wake it.
- The SQLite history is wiped when it sleeps or restarts.
- It monitors Render's container (0.1 CPU, 512 MB), not your laptop.

That's fine for a demo link. For always-on monitoring of a real server, use the VM deployment below.

## Deployment (production VM)

The production stack (`docker-compose.prod.yml`) runs two containers:
- **cloudpulse** uses the host's process and network namespaces and mounts the host disk read-only, so it monitors the **real server**. It listens only on 127.0.0.1.
- **caddy** is a reverse proxy on ports 80/443. It gets free HTTPS certificates from Let's Encrypt automatically and adds security headers.

### Step 1: Create a Linux VM (pick one cloud; all have free tiers)
Use Ubuntu 22.04 or 24.04, 1 vCPU / 1 GB RAM, and open ports **22, 80 and 443**.

**Google Cloud (e2-micro is Always Free in us-central1, us-west1 and us-east1):**
```bash
gcloud compute instances create cloudpulse --zone=us-central1-a --machine-type=e2-micro \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud --boot-disk-size=30GB --tags=http-server,https-server
gcloud compute firewall-rules create allow-web --allow=tcp:80,tcp:443 --target-tags=http-server,https-server
gcloud compute ssh cloudpulse --zone=us-central1-a
```
**AWS EC2:** Launch Instance → Ubuntu 24.04 → t2.micro or t3.micro (free tier) → create a key pair →
in the security group allow SSH (22), HTTP (80) and HTTPS (443) → `ssh -i key.pem ubuntu@<public-ip>`.

**Azure:**
```bash
az vm create -g cloudpulse-rg -n cloudpulse --image Ubuntu2404 --size Standard_B1s --generate-ssh-keys
az vm open-port -g cloudpulse-rg -n cloudpulse --port 80,443
```

### Step 2: Install CloudPulse on the VM (one command)
```bash
curl -fsSL https://raw.githubusercontent.com/kiran-ys/CloudPulse/main/deploy/setup-vm.sh | bash
```
The script installs Docker, clones this repository and creates `~/cloudpulse/.env` with a **randomly generated password**,
a cookie-signing secret and an agent key. It then starts the stack and prints the URL and login.

**HTTPS:** point a domain at the VM's IP, or use the free `sslip.io` hostname (for IP 34.12.5.6 that is `34-12-5-6.sslip.io`):
```bash
DOMAIN=34-12-5-6.sslip.io bash ~/cloudpulse/deploy/setup-vm.sh
```
If `.env` already exists, edit its `DOMAIN=` line and run `sudo docker compose -f docker-compose.prod.yml up -d`.

### Step 3: Continuous deployment with GitHub Actions
`.github/workflows/ci-cd.yml` runs on every push:
1. **test**: runs `pytest` on Python 3.12.
2. **docker**: builds the image, pushes it to `ghcr.io/kiran-ys/cloudpulse`, then smoke-tests it.
3. **deploy**: connects to the VM over SSH, runs `git pull` and restarts the stack, then checks `/api/health`.

To enable step 3, add these in GitHub → Settings → Secrets and variables → Actions:

| Secret | Value |
|---|---|
| `DEPLOY_HOST` | VM public IP |
| `DEPLOY_USER` | SSH user (`ubuntu`, or your GCP username) |
| `DEPLOY_SSH_KEY` | Private key whose public half is in the VM's `~/.ssh/authorized_keys` |

Without these secrets, the deploy job is skipped and steps 1 and 2 still run.

### Operations
```bash
cd ~/cloudpulse
sudo docker compose -f docker-compose.prod.yml ps        # status
sudo docker compose -f docker-compose.prod.yml logs -f   # logs
sudo docker compose -f docker-compose.prod.yml restart   # restart
grep PASSWORD .env                                       # show login password
```
Data lives in the `cloudpulse-data` Docker volume and survives restarts and redeploys.

### Security
- The dashboard and API require a login (signed HttpOnly session cookie, 12 h expiry, 1 s delay after a failed attempt).
- Agents authenticate with the `X-API-Key` header (`CLOUDPULSE_AGENT_KEY`).
- `/api/health` is public so load balancers and CI can check it.
- Leave `CLOUDPULSE_PASSWORD` empty only for local development; that disables the login.
- `.env` holds the secrets and is git-ignored.

### Monitoring more machines (machine selector)
Run the agent on any other computer, for example your laptop, pointing at the server:
```bash
CLOUDPULSE_AGENT_KEY=<server's agent key> python agent.py https://<your-server> 5
```
The machine then appears in the **Machine** selector at the top of the dashboard and on the
measurement report page. Every machine has its own history, alerts, incidents, health score,
forecasts and root-cause analysis; the agent also sends its top processes and device details.
`CLOUDPULSE_HOST_ID` / `CLOUDPULSE_HOST_NAME` override the id and label (default: hostname).
The stress test and fix-it actions only act on the machine the server itself runs on.
On Render, the agent key is the `CLOUDPULSE_AGENT_KEY` value under the service's **Environment** tab.

## API
Every read endpoint takes `?host=<id>` (default `server`, the machine CloudPulse runs on).

| Method | Path | Description |
|---|---|---|
| POST | `/api/login`, `/api/logout` | Start or end a dashboard session |
| GET | `/api/me` | Current user |
| GET | `/api/health` | Service health (public) |
| GET | `/api/system` | Host info |
| GET | `/api/hosts` | Monitored machines (this server + agents) and whether each is online |
| GET | `/api/metrics/current` | Latest sample and per-resource status (normal / warning / critical) |
| GET | `/api/metrics/history?minutes=15` | Time series |
| POST | `/api/metrics` | Push a sample (used by agents, with `host_id`); returns any alerts it raised |
| GET | `/api/alerts?severity=&resource=&hours=` | Alert history with filters |
| POST | `/api/alerts/{id}/ack` | Acknowledge an alert |
| GET | `/api/alerts/summary` | Counts per severity |
| GET | `/api/processes?sort=cpu\|memory` | Top processes |
| GET | `/api/config` | Active thresholds |
| GET | `/api/health-score` | Current score, grade and breakdown |
| GET | `/api/forecast` | Per-resource trend, ETA, confidence and projection |
| GET | `/api/incidents` | Incident list |
| GET | `/api/incidents/{id}` | Full incident report (JSON) |
| GET | `/api/incidents/{id}/report.md` | Incident report as Markdown |
| GET | `/incidents/{id}/report` | Printable report page (Save as PDF) |
| POST | `/api/demo/stress?seconds=45` | Start a CPU stress test for demos |
| GET | `/api/demo/stress/status` | Seconds left in a running stress test |
| GET | `/api/alerts/{id}/actions` | Self-healing actions that fit an alert |
| POST | `/api/actions/preview` | Dry run: what an action would do |
| POST | `/api/actions/execute` | Run an action (`confirm: true` required); written to the audit log |
| GET | `/api/actions/log` | Self-healing audit log |
| GET | `/api/device` | Complete device information |
| GET | `/api/report?minutes=60` or `?start=&end=` | Measurement report data |
| GET | `/report` | Measurement report page (PDF download) |

## Configuration (environment variables; see `.env.example`)
`CLOUDPULSE_USER`, `CLOUDPULSE_PASSWORD`, `CLOUDPULSE_SECRET`, `CLOUDPULSE_AGENT_KEY`, `CLOUDPULSE_SESSION_HOURS` (12), `DOMAIN`,
`CLOUDPULSE_INTERVAL` (5 s), `CLOUDPULSE_WINDOW` (60), `CLOUDPULSE_ZSCORE` (3), `CLOUDPULSE_MIN_DELTA` (20),
`CLOUDPULSE_COOLDOWN` (60 s), `CLOUDPULSE_ALLOW_STRESS` (1; set 0 to disable the stress-test button), `CLOUDPULSE_ALLOW_ACTIONS` (1), `CLOUDPULSE_AUTO_HEAL` (0), `CLOUDPULSE_CLEAN_DIRS` (system temp folder), `CLOUDPULSE_CLEAN_AGE_DAYS` (7), `PORT` (8080), `CLOUDPULSE_RETENTION_H` (24), `CLOUDPULSE_DB`, `CLOUDPULSE_DISK_PATH`,
`CPU_WARN`/`CPU_CRIT`, `MEM_WARN`/`MEM_CRIT`, `DISK_WARN`/`DISK_CRIT`, `NET_WARN`/`NET_CRIT` (MB/s).

## Development phases (how this project was built)
1. **Setup**: folder structure, virtualenv, `requirements.txt`.
2. **Collection**: `collector.py` (psutil, network rate from counter deltas, per-process CPU sampling).
3. **Backend**: `main.py` (FastAPI, lifespan background task, Pydantic validation).
4. **Database**: `database.py` (SQLite tables, indexes, retention purge).
5. **Anomaly detection**: `anomaly.py` (thresholds and z-score baseline).
6. **Explainable alerts**: `alerts.py` (what, why, severity, impact, actions, top processes).
7. **Dashboard**: `static/` (cards, 3 charts, process table, filterable and expandable alerts, acknowledge button).
8. **Integration testing**: `tests/` (34 tests: end-to-end CPU scenario, authentication, forecasting, health score, root cause, incidents, self-healing, reports).
9. **Docker**: `Dockerfile`, `docker-compose.yml`, `docker-compose.prod.yml` (Caddy HTTPS proxy).
10. **Deployment and docs**: `deploy/setup-vm.sh`, GitHub Actions CI/CD, this README.

## Future extensions
Cloud provider integrations (AWS CloudWatch, Azure Monitor) as additional collectors, email or Slack notifications,
multi-host support (a `host` column), ML-based detection (Isolation Forest), and user roles.
