"""CloudPulse agent: run on another machine (e.g. your laptop) to show it on a CloudPulse server.

Usage:
    CLOUDPULSE_AGENT_KEY=... python agent.py https://YOUR-SERVER [interval_seconds]

The machine then appears in the dashboard's machine selector. Optional:
    CLOUDPULSE_HOST_ID    short id (default: this computer's hostname)
    CLOUDPULSE_HOST_NAME  label shown in the selector
"""
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request

from app.collector import MetricsCollector, top_processes
from app.device import device_info

base = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080").rstrip("/")
url = base + "/api/metrics"
interval = max(2.0, float(sys.argv[2]) if len(sys.argv) > 2 else 5)
hostname = socket.gethostname().split(".")[0]
host_id = re.sub(r"[^A-Za-z0-9._-]", "-", os.getenv("CLOUDPULSE_HOST_ID", hostname)).strip("-")[:64] or "agent"
if host_id == "server":
    host_id = "server-agent"
host_name = os.getenv("CLOUDPULSE_HOST_NAME", hostname)[:100]
key = os.getenv("CLOUDPULSE_AGENT_KEY", "")

sys.stdout.reconfigure(line_buffering=True)
collector = MetricsCollector()
print(f"CloudPulse agent: sending '{host_name}' ({host_id}) to {base} every {interval:g}s. Ctrl+C to stop.")
if not key:
    print("note: CLOUDPULSE_AGENT_KEY is empty; servers with a password will reject the data (401)")

sent = 0
while True:
    time.sleep(interval)
    m = collector.collect()
    m.update(host_id=host_id, host_name=host_name)
    try:
        # processes every 3rd sample (~15 s) for root-cause analysis; device details every ~10 min
        if sent % 3 == 0:
            m["processes"] = top_processes("cpu", 30)
        if sent % 120 == 0:
            m["device"] = device_info()
        req = urllib.request.Request(url, json.dumps(m).encode(),
                                     {"Content-Type": "application/json", "X-API-Key": key})
        with urllib.request.urlopen(req, timeout=15) as r:
            alerts = json.load(r)["alerts"]
        sent += 1
        print(f"sent cpu={m['cpu']}% mem={m['memory']}% disk={m['disk']}%"
              + (f"  ALERT: {', '.join(a['title'] for a in alerts)}" if alerts else ""))
    except urllib.error.HTTPError as e:
        print(f"server said {e.code}: {e.read()[:200].decode(errors='replace')}")
        if e.code == 401:
            print("check CLOUDPULSE_AGENT_KEY matches the server's key")
    except Exception as e:  # server asleep (Render free tier wakes in ~1 min), network down...
        print("send failed, will retry:", e)
