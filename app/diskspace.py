"""Accurate disk space, matching what the operating system itself shows.

- Sizes are in decimal GB (1 GB = 1,000,000,000 bytes), as macOS, Windows Explorer's
  drive labels and disk makers use.
- On macOS, "available" comes from Foundation's
  NSURLVolumeAvailableCapacityForImportantUsageKey: the same value as
  System Settings > General > Storage. It includes purgeable space (caches, local
  snapshots) that macOS frees automatically, which plain statvfs does not count.
- Elsewhere, available = blocks free to unprivileged users (statvfs f_bavail / psutil free).
- used% = (total - available) / total, i.e. how full the whole disk is.
"""
import ctypes
import ctypes.util
import sys
import time

import psutil

GB = 1_000_000_000
_mac = None
_cache: dict[str, tuple[float, int]] = {}


def _mac_available(path: str) -> int | None:
    """macOS 'available for important usage' bytes via the Objective-C runtime (no extra packages)."""
    global _mac
    try:
        if _mac is None:
            objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
            ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Foundation.framework/Foundation")
            objc.objc_getClass.restype = ctypes.c_void_p
            objc.objc_getClass.argtypes = [ctypes.c_char_p]
            objc.sel_registerName.restype = ctypes.c_void_p
            objc.sel_registerName.argtypes = [ctypes.c_char_p]
            _mac = (objc, ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value)
        objc, addr = _mac

        def send(res, *argtypes):
            return ctypes.CFUNCTYPE(res, ctypes.c_void_p, ctypes.c_void_p, *argtypes)(addr)

        cls, sel = objc.objc_getClass, objc.sel_registerName
        nsstr = send(ctypes.c_void_p, ctypes.c_char_p)
        s = nsstr(cls(b"NSString"), sel(b"stringWithUTF8String:"), path.encode())
        url = send(ctypes.c_void_p, ctypes.c_void_p)(cls(b"NSURL"), sel(b"fileURLWithPath:"), s)
        key = nsstr(cls(b"NSString"), sel(b"stringWithUTF8String:"), b"NSURLVolumeAvailableCapacityForImportantUsageKey")
        out = ctypes.c_void_p()
        ok = send(ctypes.c_bool, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_void_p)(
            url, sel(b"getResourceValue:forKey:error:"), ctypes.byref(out), key, None)
        if not ok or not out.value:
            return None
        val = send(ctypes.c_longlong)(out.value, sel(b"longLongValue"))
        return int(val) if val > 0 else None
    except Exception:
        return None


def disk_space(path: str = "/") -> dict:
    """{'total', 'available', 'used', 'percent', 'total_gb', 'free_gb', 'used_gb'} for the disk holding path."""
    u = psutil.disk_usage(path)
    total, avail = u.total, u.free
    if sys.platform == "darwin":
        hit = _cache.get(path)
        if hit and time.time() - hit[0] < 10:        # Foundation call is cheap, but no need every second
            avail = hit[1]
        else:
            mac = _mac_available(path)
            if mac is not None and mac <= total:
                avail = mac
                _cache[path] = (time.time(), mac)
    used = max(0, total - avail)
    return {
        "total": total, "available": avail, "used": used,
        "percent": round(100 * used / total, 1) if total else 0.0,
        "total_gb": round(total / GB, 2), "free_gb": round(avail / GB, 2), "used_gb": round(used / GB, 2),
    }
