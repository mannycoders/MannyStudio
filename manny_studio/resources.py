"""Lightweight cross-platform RAM, GPU thermal, and local model memory guardrails."""

import ctypes
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .providers import ProviderError, request_json


def _windows_memory() -> dict:
    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_uint32),
            ("dwMemoryLoad", ctypes.c_uint32),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    status = MemoryStatus(dwLength=ctypes.sizeof(MemoryStatus))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return {}
    mb = 1024 * 1024
    return {
        "ram_total_mb": round(status.ullTotalPhys / mb),
        "ram_free_mb": round(status.ullAvailPhys / mb),
        "ram_load_pct": int(status.dwMemoryLoad),
        "commit_free_mb": round(status.ullAvailPageFile / mb),
    }


def _posix_memory() -> dict:
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        values = {}
        for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                values[parts[0].rstrip(":")] = int(parts[1])
        total_kb = values.get("MemTotal")
        avail_kb = values.get("MemAvailable", values.get("MemFree"))
        if total_kb and avail_kb is not None:
            total_mb = round(total_kb / 1024)
            free_mb = round(avail_kb / 1024)
            return {
                "ram_total_mb": total_mb,
                "ram_free_mb": free_mb,
                "ram_load_pct": round((total_mb - free_mb) * 100 / total_mb) if total_mb else 0,
            }
    if sys.platform == "darwin":
        try:
            total_bytes = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=2).strip())
            vm = subprocess.check_output(["vm_stat"], text=True, timeout=2)
            page_size = 4096
            pages = {}
            for line in vm.splitlines():
                if "page size of" in line:
                    for token in line.split():
                        if token.isdigit():
                            page_size = int(token)
                elif ":" in line:
                    key, val = line.split(":", 1)
                    val = val.strip().rstrip(".")
                    if val.isdigit():
                        pages[key.strip()] = int(val)
            free_pages = pages.get("Pages free", 0) + pages.get("Pages inactive", 0)
            total_mb = round(total_bytes / (1024 * 1024))
            free_mb = round(free_pages * page_size / (1024 * 1024))
            return {
                "ram_total_mb": total_mb,
                "ram_free_mb": free_mb,
                "ram_load_pct": round((total_mb - free_mb) * 100 / total_mb) if total_mb else 0,
            }
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return {}


def read_memory() -> dict:
    if sys.platform == "win32":
        return _windows_memory()
    return _posix_memory()


def read_gpu() -> dict:
    binary = shutil.which("nvidia-smi")
    if not binary:
        return {}
    try:
        output = subprocess.check_output(
            [binary, "--query-gpu=temperature.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        )
        first = output.strip().splitlines()[0]
        parts = [item.strip() for item in first.split(",")]
        if len(parts) >= 3:
            return {
                "gpu_temp_c": int(float(parts[0])),
                "gpu_vram_used_mb": int(float(parts[1])),
                "gpu_vram_total_mb": int(float(parts[2])),
            }
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        pass
    return {}


def unload_ollama(model: str = "qwen2.5:1.5b", base: str = "http://127.0.0.1:11434/api") -> bool:
    try:
        request_json(f"{base}/generate", {"model": model, "keep_alive": 0, "stream": False}, timeout=2)
        return True
    except ProviderError:
        return False


class ResourceGuard:
    def __init__(self, cache_seconds: float = 5.0, on_lock_change=None):
        self.cache_seconds = cache_seconds
        self._last_read = 0.0
        self._cached = {}
        self.thermal_lock = False
        self.thermal_reason = ""
        self.on_lock_change = on_lock_change

    def restore_lock(self, locked: bool, reason: str = "") -> None:
        self.thermal_lock = bool(locked)
        self.thermal_reason = reason if self.thermal_lock else ""

    def _notify_lock(self) -> None:
        if self.on_lock_change:
            self.on_lock_change(self.thermal_lock, self.thermal_reason)

    def snapshot(self, *, fresh: bool = False) -> dict:
        now = time.time()
        if fresh or not self._cached or (now - self._last_read) >= self.cache_seconds:
            data = {**read_memory(), **read_gpu()}
            self._cached = data
            self._last_read = now
        return {
            **self._cached,
            "thermal_lock": self.thermal_lock,
            "thermal_reason": self.thermal_reason,
        }

    def check_local(self, settings: dict, *, gpu_required=False) -> tuple[bool, str, str, int]:
        if self.thermal_lock:
            return False, "thermal", self.thermal_reason, 0
        snap = self.snapshot()
        max_temp = min(settings.get("max_gpu_temp_c", 75), 75)
        gpu_temp = snap.get("gpu_temp_c")
        if gpu_temp is not None and gpu_temp >= max_temp:
            self.thermal_lock = True
            self.thermal_reason = (
                f"GPU temperature {gpu_temp}°C reached thermal limit ({max_temp}°C). "
                "Allow laptop to cool, verify fan operation, and acknowledge in Admin."
            )
            self._notify_lock()
            return False, "thermal", self.thermal_reason, 0
        min_ram = settings.get("min_free_ram_mb", 768)
        free_ram = snap.get("ram_free_mb")
        commit = snap.get("commit_free_mb")
        cooldown = settings.get("resource_cooldown_seconds", 60)
        if free_ram is None or (sys.platform == "win32" and commit is None):
            return False, "sensor", "Resource readings unavailable: Windows memory status.", cooldown
        if gpu_required and gpu_temp is None:
            return False, "sensor", "Resource readings unavailable: NVIDIA GPU temperature.", cooldown
        if free_ram < min_ram or (commit is not None and commit < min_ram):
            return False, "ram", f"Available RAM or commit below {min_ram} MB; waiting {cooldown}s.", cooldown
        if gpu_required and snap.get("gpu_vram_total_mb", 0) - snap.get("gpu_vram_used_mb", 0) < 512:
            return False, "ram", "Available GPU memory below 512 MB; waiting for VRAM.", cooldown
        return True, "ok", "", 0

    def acknowledge_thermal(self, max_temp_c: int) -> dict:
        max_temp_c = min(max_temp_c, 75)
        snap = self.snapshot(fresh=True)
        gpu_temp = snap.get("gpu_temp_c")
        if self.thermal_lock and gpu_temp is None:
            raise ValueError("GPU temperature is unavailable. Restore sensor readings before clearing the lock.")
        if gpu_temp is not None and gpu_temp >= max_temp_c:
            raise ValueError(
                f"GPU temperature is still {gpu_temp}°C (limit {max_temp_c}°C). Wait for cooling first."
            )
        self.thermal_lock = False
        self.thermal_reason = ""
        self._notify_lock()
        return self.snapshot()
