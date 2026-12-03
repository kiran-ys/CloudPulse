"""Optional remote agent: run on another machine to push its metrics to a CloudPulse server.
Usage: CLOUDPULSE_AGENT_KEY=... python agent.py http://SERVER:8080 [interval_seconds]"""
import os
import json
import sys
import time
import urllib.request

from app.collector import MetricsCollector

url = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080").rstrip("/") + "/api/metrics"
interval = float(sys.argv[2]) if len(sys.argv) > 2 else 5
c = MetricsCollector()
while True:
    time.sleep(interval)
    m = c.collect()
    try:
        req = urllib.request.Request(url, json.dumps(m).encode(), {"Content-Type": "application/json", "X-API-Key": os.getenv("CLOUDPULSE_AGENT_KEY", "")})
        with urllib.request.urlopen(req, timeout=5) as r:
            n = len(json.load(r)["alerts"])
            print(f"sent cpu={m['cpu']}% mem={m['memory']}% alerts={n}")
    except Exception as e:
        print("send failed:", e)
