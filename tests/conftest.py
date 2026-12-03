import os
os.environ["CLOUDPULSE_DB"] = ":memory:"
os.environ["CLOUDPULSE_INTERVAL"] = "0"   # disable background loop; tests push metrics directly
os.environ["CLOUDPULSE_COOLDOWN"] = "0"
os.environ["CLOUDPULSE_PASSWORD"] = ""      # tests run without login unless a test enables it
os.environ["CLOUDPULSE_ALLOW_STRESS"] = "1"
