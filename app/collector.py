"""Phase 2: collect real system metrics with psutil."""
import os
import time
import psutil

DISK_PATH = os.getenv("CLOUDPULSE_DISK_PATH", "/")


class MetricsCollector:
    """Takes snapshots. Network is reported as a rate, so we remember the previous counters."""

    def __init__(self):
        self._last_net = psutil.net_io_counters()
        self._last_time = time.time()
        psutil.cpu_percent(interval=None)  # prime the CPU counter so the first reading is valid

    def collect(self) -> dict:
        now = time.time()
        net = psutil.net_io_counters()
        elapsed = max(now - self._last_time, 1e-6)
        up = (net.bytes_sent - self._last_net.bytes_sent) / elapsed / 1_048_576
        down = (net.bytes_recv - self._last_net.bytes_recv) / elapsed / 1_048_576
        self._last_net, self._last_time = net, now

        mem = psutil.virtual_memory()
        try:
            disk = psutil.disk_usage(DISK_PATH)
            # Use (total - free) / total. On macOS "/" is a small read-only system volume that
            # shares its disk with the Data volume, so psutil's used/percent badly understate
            # how full the disk really is (e.g. 52% shown when the disk is 95% full).
            disk_pct = round(100 * (disk.total - disk.free) / disk.total, 1) if disk.total else 0.0
            disk_free = disk.free / 1_073_741_824
            disk_total = disk.total / 1_073_741_824
        except OSError:
            disk_pct = disk_free = disk_total = 0.0

        return {
            "timestamp": now,
            "cpu": psutil.cpu_percent(interval=None),
            "memory": mem.percent,
            "memory_used_gb": round(mem.used / 1_073_741_824, 2),
            "memory_total_gb": round(mem.total / 1_073_741_824, 2),
            "disk": disk_pct,
            "disk_free_gb": round(disk_free, 2),
            "disk_total_gb": round(disk_total, 2),
            "net_up_mbps": round(max(up, 0), 3),
            "net_down_mbps": round(max(down, 0), 3),
            "uptime_seconds": int(now - psutil.boot_time()),
        }


def top_processes(sort_by: str = "cpu", limit: int | None = 5) -> list[dict]:
    """Return the heaviest processes, used to explain CPU/memory alerts."""
    # psutil measures per-process CPU between two calls, so take a short sample window first.
    plist = []
    for p in psutil.process_iter():
        try:
            p.cpu_percent(None)
            plist.append(p)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    time.sleep(0.5)
    procs = []
    for p in plist:
        try:
            with p.oneshot():
                info = {"pid": p.pid, "name": p.name(), "cpu_percent": p.cpu_percent(None),
                        "memory_percent": p.memory_percent(), "create_time": p.create_time()}
                try:
                    info["username"] = p.username()
                except psutil.AccessDenied:
                    info["username"] = "?"
            procs.append({
                "pid": info["pid"],
                "name": info["name"] or "?",
                "user": info.get("username") or "?",
                "cpu": round(info["cpu_percent"] or 0, 1),
                "memory": round(info["memory_percent"] or 0, 1),
                "create_time": info.get("create_time"),
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    key = "memory" if sort_by == "memory" else "cpu"
    ranked = sorted(procs, key=lambda x: x[key], reverse=True)
    return ranked if limit is None else ranked[:limit]


def system_info() -> dict:
    import platform
    return {
        "hostname": platform.node(),
        "os": f"{platform.system()} {platform.release()}",
        "cpu_cores": psutil.cpu_count(logical=True),
        "boot_time": psutil.boot_time(),
    }
