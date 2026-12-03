"""Complete device information for reports (hardware, OS, storage, network)."""
import platform
import socket
import subprocess
import sys
import time

import psutil


def _cpu_model() -> str:
    try:
        if sys.platform == "darwin":
            return subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                                  text=True, timeout=2).stdout.strip() or platform.machine()
        if sys.platform.startswith("linux"):
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if line.lower().startswith(("model name", "hardware", "cpu model")):
                        return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or platform.machine()


def _gb(n: float) -> float:
    return round(n / 1_073_741_824, 2)


def device_info() -> dict:
    vm, sw = psutil.virtual_memory(), psutil.swap_memory()
    freq = None
    try:
        f = psutil.cpu_freq()
        freq = round(f.max or f.current) if f else None
        if freq is not None and freq < 200:   # Apple Silicon reports bogus values (e.g. 4); hide them
            freq = None
    except Exception:
        pass
    disks = []
    for part in psutil.disk_partitions(all=False):
        if part.fstype in ("", "squashfs", "tmpfs", "devtmpfs", "overlay") or "/System/Volumes/" in part.mountpoint and part.mountpoint != "/System/Volumes/Data":
            continue
        try:
            u = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        used = u.total - u.free   # whole-disk usage (see collector.py: APFS volumes share space)
        disks.append({"mount": part.mountpoint, "fstype": part.fstype, "total_gb": _gb(u.total),
                      "used_gb": _gb(used), "free_gb": _gb(u.free),
                      "percent": round(100 * used / u.total, 1) if u.total else 0.0})
    nets = []
    stats = psutil.net_if_stats()
    for name, addrs in psutil.net_if_addrs().items():
        st = stats.get(name)
        if not st or not st.isup or name.startswith(("lo", "utun", "awdl", "llw", "anpi", "gif", "stf", "bridge")):
            continue
        ipv4 = [a.address for a in addrs if a.family == socket.AF_INET]
        nets.append({"name": name, "ipv4": ipv4, "speed_mbps": st.speed or None, "mtu": st.mtu})
    battery = None
    try:
        b = psutil.sensors_battery()
        if b:
            battery = {"percent": round(b.percent), "plugged_in": b.power_plugged}
    except Exception:
        pass
    boot = psutil.boot_time()
    return {
        "hostname": platform.node(),
        "os": f"{platform.system()} {platform.release()}",
        "os_version": platform.version(),
        "architecture": platform.machine(),
        "cpu_model": _cpu_model(),
        "cpu_physical_cores": psutil.cpu_count(logical=False),
        "cpu_logical_cores": psutil.cpu_count(logical=True),
        "cpu_max_mhz": freq,
        "ram_total_gb": _gb(vm.total),
        "swap_total_gb": _gb(sw.total),
        "disks": disks,
        "network_interfaces": nets,
        "battery": battery,
        "boot_time": boot,
        "uptime_seconds": int(time.time() - boot),
        "python": platform.python_version(),
        "process_count": len(psutil.pids()),
    }
