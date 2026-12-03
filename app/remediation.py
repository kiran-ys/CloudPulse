"""Self-healing actions: fix what an alert found, safely.

Every action has two steps:
  1. preview(...)  - a dry run that says exactly what would happen (nothing changes)
  2. execute(...)  - does it, only after the user confirms; the result goes to the audit log

Safety rules:
- Protected processes (OS core, SSH, Docker, CloudPulse itself and its parents) are never touched.
- A process is identified by PID *and* start time, so a reused PID can't redirect an action.
- File cleanup only removes regular files, older than N days, owned by this user, inside the
  configured folders; symlinks are never followed.
- Auto-heal (optional, off by default) only ever throttles; it never kills or deletes.
"""
import os
import tempfile
import time

import psutil

NICE_THROTTLE = 10
PROTECTED_NAMES = {
    "kernel_task", "launchd", "systemd", "init", "sshd", "dockerd", "containerd", "containerd-shim",
    "windowserver", "loginwindow", "finder", "caddy", "cloudflared", "kthreadd",
    "system", "csrss.exe", "winlogon.exe", "lsass.exe", "services.exe", "svchost.exe", "explorer.exe",
}
MAX_FILES = 10_000


class ActionError(Exception):
    """Refused or failed action, with a message safe to show the user."""


def _protected_pids() -> set[int]:
    me = psutil.Process()
    pids = {0, 1, me.pid}
    try:
        pids |= {p.pid for p in me.parents()}
    except psutil.Error:
        pass
    return pids


def _get_process(pid: int, create_time: float | None) -> psutil.Process:
    try:
        p = psutil.Process(pid)
        name = p.name()
    except psutil.NoSuchProcess:
        raise ActionError(f"Process {pid} is no longer running; nothing to do.")
    except psutil.AccessDenied:
        raise ActionError(f"Not allowed to inspect process {pid} (it belongs to another user or the system).")
    if create_time is not None and abs(p.create_time() - create_time) > 1:
        raise ActionError(f"PID {pid} now belongs to a different process ('{name}'); refusing to act on it.")
    if pid in _protected_pids() or name.lower() in PROTECTED_NAMES:
        raise ActionError(f"'{name}' (PID {pid}) is a protected system or CloudPulse process and cannot be changed.")
    try:
        if any("app.main:app" in part for part in p.cmdline()):
            raise ActionError("That is a CloudPulse server process; refusing to act on it.")
    except psutil.AccessDenied:
        pass
    return p


def _describe(p: psutil.Process) -> dict:
    with p.oneshot():
        return {"pid": p.pid, "name": p.name(), "user": _safe(p.username), "nice": _safe(p.nice),
                "cpu": round(p.cpu_percent(interval=0.3), 1), "memory": round(p.memory_percent(), 1),
                "create_time": p.create_time()}


def _safe(fn):
    try:
        return fn()
    except psutil.Error:
        return None


def clean_dirs() -> list[str]:
    raw = os.getenv("CLOUDPULSE_CLEAN_DIRS")
    return [d for d in (raw.split(os.pathsep) if raw else [tempfile.gettempdir()]) if d]


def clean_age_days() -> float:
    try:
        return float(os.getenv("CLOUDPULSE_CLEAN_AGE_DAYS", 7))
    except ValueError:
        return 7.0


def _old_files(dirs: list[str], age_days: float) -> list[tuple[str, int]]:
    cutoff = time.time() - age_days * 86400
    uid = os.getuid() if hasattr(os, "getuid") else None
    found = []
    for root_dir in dirs:
        for root, subdirs, files in os.walk(root_dir, followlinks=False):
            for f in files:
                path = os.path.join(root, f)
                try:
                    st = os.lstat(path)
                except OSError:
                    continue
                if not os.path.isfile(path) or os.path.islink(path):
                    continue
                if st.st_mtime > cutoff or (uid is not None and st.st_uid != uid):
                    continue
                found.append((path, st.st_size))
                if len(found) >= MAX_FILES:
                    return found
    return found


def _mb(n: int) -> str:
    return f"{n / 1_048_576:.1f} MB"


# ------------------------------------------------------------------ catalogue

ACTIONS = {
    "throttle_process": {
        "label": "Throttle process",
        "risk": "low",
        "summary": "Lower the process priority (nice +10) so other work gets the CPU first. The process keeps running.",
    },
    "terminate_process": {
        "label": "Stop process",
        "risk": "high",
        "summary": "Ask the process to exit (SIGTERM); force-stop it if it is still running after 5 seconds. Unsaved work in it is lost.",
    },
    "clean_temp_files": {
        "label": "Clean old temp files",
        "risk": "medium",
        "summary": "Delete regular files older than the age limit from the temp folders. Folders and recent files are kept.",
    },
}


def suggestions(alert: dict) -> list[dict]:
    """Which actions fit an alert, with their target."""
    res, procs = alert["resource"], alert.get("processes") or []
    out = []
    if res in ("cpu", "memory") and procs:
        key = res
        p = max(procs, key=lambda x: x.get(key, 0))
        target = {"pid": p["pid"], "create_time": p.get("create_time"), "name": p["name"]}
        if res == "cpu":
            out.append({"type": "throttle_process", "target": target, **ACTIONS["throttle_process"]})
        out.append({"type": "terminate_process", "target": target, **ACTIONS["terminate_process"]})
    if res == "disk":
        out.append({"type": "clean_temp_files", "target": {"dirs": clean_dirs(), "age_days": clean_age_days()},
                    **ACTIONS["clean_temp_files"]})
    return out


def preview(action: str, target: dict) -> dict:
    if action in ("throttle_process", "terminate_process"):
        p = _get_process(int(target["pid"]), target.get("create_time"))
        d = _describe(p)
        if action == "throttle_process":
            if d["nice"] is not None and d["nice"] >= NICE_THROTTLE:
                raise ActionError(f"'{d['name']}' is already throttled (nice {d['nice']}).")
            what = (f"Lower the priority of '{d['name']}' (PID {d['pid']}, {d['cpu']}% CPU) from nice {d['nice']} "
                    f"to {NICE_THROTTLE}. It keeps running but yields CPU to other programs.")
        else:
            what = (f"Stop '{d['name']}' (PID {d['pid']}, user {d['user']}, {d['cpu']}% CPU, {d['memory']}% memory). "
                    f"Any unsaved work in that program is lost.")
        return {"action": action, "target": {**target, "pid": d["pid"], "create_time": d["create_time"]},
                "process": d, "will_do": what, **ACTIONS[action]}
    if action == "clean_temp_files":
        dirs, age = clean_dirs(), clean_age_days()
        files = _old_files(dirs, age)
        total = sum(s for _, s in files)
        what = (f"Delete {len(files)} file(s) older than {age:g} days, freeing {_mb(total)}, "
                f"from: {', '.join(dirs)}.") if files else f"No files older than {age:g} days in {', '.join(dirs)}; nothing to delete."
        return {"action": action, "target": {"dirs": dirs, "age_days": age}, "files": len(files), "bytes": total,
                "sample": [f for f, _ in files[:5]], "will_do": what, **ACTIONS[action]}
    raise ActionError(f"Unknown action '{action}'.")


def execute(action: str, target: dict) -> dict:
    """Run an action (after preview + confirmation). Returns a result dict for the audit log."""
    if action == "throttle_process":
        p = _get_process(int(target["pid"]), target.get("create_time"))
        before = _safe(p.nice)
        try:
            p.nice(NICE_THROTTLE)
        except psutil.AccessDenied:
            raise ActionError(f"Not allowed to change the priority of '{p.name()}' (run CloudPulse with more privileges).")
        return {"ok": True, "message": f"Throttled '{p.name()}' (PID {p.pid}): nice {before} -> {p.nice()}.",
                "verified": p.nice() == NICE_THROTTLE}
    if action == "terminate_process":
        p = _get_process(int(target["pid"]), target.get("create_time"))
        name = p.name()
        try:
            p.terminate()
            gone, alive = psutil.wait_procs([p], timeout=5)
            forced = False
            if alive:
                p.kill()
                psutil.wait_procs([p], timeout=3)
                forced = True
        except psutil.AccessDenied:
            raise ActionError(f"Not allowed to stop '{name}' (it belongs to another user or the system).")
        except psutil.NoSuchProcess:
            pass
        still = psutil.pid_exists(p.pid) and _same(p)
        return {"ok": not still, "verified": not still,
                "message": f"Stopped '{name}' (PID {p.pid}){' (force-stopped after 5 s)' if forced else ''}."
                if not still else f"'{name}' (PID {p.pid}) is still running."}
    if action == "clean_temp_files":
        files = _old_files(clean_dirs(), clean_age_days())
        freed = removed = failed = 0
        for path, size in files:
            try:
                os.remove(path)
                freed += size; removed += 1
            except OSError:
                failed += 1
        return {"ok": True, "verified": True,
                "message": f"Deleted {removed} old file(s), freed {_mb(freed)}" + (f"; {failed} could not be removed." if failed else ".")}
    raise ActionError(f"Unknown action '{action}'.")


def _same(p: psutil.Process) -> bool:
    try:
        return p.is_running() and p.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False
