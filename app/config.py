"""Central configuration. Every value can be overridden with an environment variable."""
import os
from dataclasses import dataclass, field


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


@dataclass
class Thresholds:
    warning: float
    critical: float


@dataclass
class Settings:
    db_path: str = os.getenv("CLOUDPULSE_DB", "data/cloudpulse.db")
    collect_interval: float = _f("CLOUDPULSE_INTERVAL", 5)          # seconds between samples
    history_window: int = int(_f("CLOUDPULSE_WINDOW", 60))          # samples used as the "normal" baseline
    zscore_limit: float = _f("CLOUDPULSE_ZSCORE", 3.0)              # how many std-devs counts as a spike
    min_spike_delta: float = _f("CLOUDPULSE_MIN_DELTA", 20)         # ignore tiny jumps on very flat baselines (percent points)
    alert_cooldown: float = _f("CLOUDPULSE_COOLDOWN", 60)           # seconds before the same alert repeats
    retention_hours: float = _f("CLOUDPULSE_RETENTION_H", 24)
    allow_actions: bool = os.getenv("CLOUDPULSE_ALLOW_ACTIONS", "1") != "0"   # self-healing buttons
    auto_heal: bool = os.getenv("CLOUDPULSE_AUTO_HEAL", "0") == "1"           # auto-throttle on critical CPU
    allow_stress: bool = os.getenv("CLOUDPULSE_ALLOW_STRESS", "1") != "0"
    server_name: str = os.getenv("CLOUDPULSE_SERVER_NAME", "")
    thresholds: dict = field(default_factory=lambda: {
        "cpu": Thresholds(_f("CPU_WARN", 75), _f("CPU_CRIT", 90)),
        "memory": Thresholds(_f("MEM_WARN", 80), _f("MEM_CRIT", 92)),
        "disk": Thresholds(_f("DISK_WARN", 80), _f("DISK_CRIT", 95)),
        # network in MB/s (upload + download combined)
        "network": Thresholds(_f("NET_WARN", 50), _f("NET_CRIT", 100)),
    })


settings = Settings()
