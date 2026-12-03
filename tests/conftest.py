import os
os.environ["CLOUDPULSE_DB"] = ":memory:"
os.environ["CLOUDPULSE_INTERVAL"] = "0"   # disable background loop; tests push metrics directly
os.environ["CLOUDPULSE_COOLDOWN"] = "0"
