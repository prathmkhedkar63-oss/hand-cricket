"""Lightweight process RAM, CPU, and bot-cache telemetry helpers."""

from __future__ import annotations

import gc
import os
import sys
import time
from typing import Any, Dict, Optional, Tuple

_BYTES_PER_MB = 1024.0 * 1024.0
_CORES = max(1, os.cpu_count() or 1)
_LIBC = None
if sys.platform.startswith("linux"):
    try:
        import ctypes as _linux_ctypes

        _LIBC = _linux_ctypes.CDLL("libc.so.6")
    except Exception:
        _LIBC = None

if sys.platform == "win32":
    import ctypes
    import ctypes.wintypes as _wintypes

    class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", _wintypes.DWORD),
            ("PageFaultCount", _wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.windll.kernel32
    _kernel32.GetCurrentProcess.restype = _wintypes.HANDLE
    _psapi = ctypes.windll.psapi
    _get_pmi = getattr(_kernel32, "K32GetProcessMemoryInfo", None) or _psapi.GetProcessMemoryInfo
    _get_pmi.argtypes = [
        _wintypes.HANDLE,
        ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
        _wintypes.DWORD,
    ]
    _get_pmi.restype = _wintypes.BOOL
    _pmc = _PROCESS_MEMORY_COUNTERS()
    _pmc.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
    _pmc_size = _pmc.cb
else:
    _kernel32 = None
    _get_pmi = None
    _pmc = None
    _pmc_size = 0


def get_process_memory_mb() -> Tuple[Optional[float], Optional[float]]:
    """Return `(rss_mb, peak_rss_mb)` for the current process without spawning subprocesses."""
    if sys.platform == "win32" and _kernel32 is not None and _get_pmi is not None and _pmc is not None:
        try:
            proc_handle = _kernel32.GetCurrentProcess()
            if _get_pmi(proc_handle, ctypes.byref(_pmc), _pmc_size):
                rss = round(_pmc.WorkingSetSize / _BYTES_PER_MB, 2)
                peak = round(_pmc.PeakWorkingSetSize / _BYTES_PER_MB, 2)
                return rss, peak
        except Exception:
            return None, None
        return None, None

    try:
        with open("/proc/self/status", "r", encoding="ascii", errors="ignore") as fh:
            rss_kb: Optional[int] = None
            hwm_kb: Optional[int] = None
            for line in fh:
                if line.startswith("VmRSS:"):
                    rss_kb = int(line.split()[1])
                elif line.startswith("VmHWM:"):
                    hwm_kb = int(line.split()[1])
                if rss_kb is not None and hwm_kb is not None:
                    break
            if rss_kb is not None or hwm_kb is not None:
                rss = round(rss_kb / 1024.0, 2) if rss_kb is not None else None
                peak = round(hwm_kb / 1024.0, 2) if hwm_kb is not None else rss
                return rss, peak
    except OSError:
        pass

    try:
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF)
        div = _BYTES_PER_MB if sys.platform == "darwin" else 1024.0
        peak = round(usage.ru_maxrss / div, 2)
        return peak, peak
    except Exception:
        return None, None


def compute_cpu_percent(
    prev_cpu: Optional[float],
    prev_wall: Optional[float],
    cur_cpu: float,
    cur_wall: float,
) -> Tuple[float, float]:
    """Compute `(single_core_cpu_pct, normalized_cpu_pct)` from process CPU & monotonic timestamps."""
    if prev_cpu is None or prev_wall is None:
        return 0.0, 0.0
    dt = cur_wall - prev_wall
    if dt <= 0.0:
        return 0.0, 0.0
    dcpu = max(0.0, cur_cpu - prev_cpu)
    cpu_pct = round((dcpu / dt) * 100.0, 1)
    cpu_norm_pct = round(min(100.0, cpu_pct / _CORES), 1)
    return cpu_pct, cpu_norm_pct


def collect_runtime_metrics(
    prev_cpu: Optional[float] = None,
    prev_wall: Optional[float] = None,
) -> Dict[str, Any]:
    """Collect a compact, zero-I/O snapshot of process RAM, CPU, and in-memory bot state."""
    cur_cpu = time.process_time()
    cur_wall = time.monotonic()
    ram_mb, peak_ram_mb = get_process_memory_mb()
    cpu_pct, cpu_norm_pct = compute_cpu_percent(prev_cpu, prev_wall, cur_cpu, cur_wall)

    db_mod = sys.modules.get("database.json_manager")
    if db_mod is None:
        from database import json_manager as db_mod
    db_obj = getattr(db_mod, "db", None)
    db_cached_tables = len(getattr(db_obj, "_cache", ())) if db_obj is not None else 0

    gs_mod = sys.modules.get("bot.services.game_service")
    if gs_mod is None:
        from bot.services import game_service as gs_mod
    gs_cls = getattr(gs_mod, "GameService", None)
    active_matches = len(getattr(gs_cls, "active_matches", ())) if gs_cls is not None else 0
    pending_balls = len(getattr(gs_cls, "_pending_balls", ())) if gs_cls is not None else 0
    turn_timers = len(getattr(gs_cls, "_turn_timers", ())) if gs_cls is not None else 0

    ms_mod = sys.modules.get("bot.services.media_service")
    if ms_mod is None:
        from bot.services import media_service as ms_mod
    ms_cls = getattr(ms_mod, "MediaService", None)
    avatar_cache = len(getattr(ms_cls, "_avatar_cache", ())) if ms_cls is not None else 0

    return {
        "ram_mb": ram_mb,
        "peak_ram_mb": peak_ram_mb,
        "cpu_pct": cpu_pct,
        "cpu_norm_pct": cpu_norm_pct,
        "cores": _CORES,
        "cpu_time": cur_cpu,
        "wall_time": cur_wall,
        "db_cached_tables": db_cached_tables,
        "active_matches": active_matches,
        "pending_balls": pending_balls,
        "turn_timers": turn_timers,
        "avatar_cache": avatar_cache,
        "gc_counts": gc.get_count(),
    }


def build_health_payload(
    storage: str,
    webhook_enabled: bool,
    prev_cpu: Optional[float] = None,
    prev_wall: Optional[float] = None,
) -> Tuple[Dict[str, Any], float, float]:
    """Build unified `/health` JSON response dict for both lite aiohttp and optional FastAPI."""
    snap = collect_runtime_metrics(prev_cpu, prev_wall)
    payload = {
        "status": "healthy",
        "storage": storage,
        "bot_mode": "webhook" if webhook_enabled else "polling",
        "timestamp": time.time(),
        "ram_mb": snap["ram_mb"],
        "peak_ram_mb": snap["peak_ram_mb"],
        "cpu_pct": snap["cpu_pct"],
        "cpu_norm_pct": snap["cpu_norm_pct"],
        "db_cached_tables": snap["db_cached_tables"],
        "active_matches": snap["active_matches"],
        "pending_balls": snap["pending_balls"],
        "avatar_cache": snap["avatar_cache"],
    }
    return payload, snap["cpu_time"], snap["wall_time"]


def trim_os_memory() -> None:
    """Collect Python garbage and return freed heap pages to Linux OS cleanly."""
    gc.collect()
    if _LIBC is not None:
        try:
            _LIBC.malloc_trim(0)
        except Exception:
            pass


def perform_ram_cleanup(
    aggressive: bool = False,
    soft_watermark_mb: float = 250.0,
    render_idle_seconds: float = 45.0,
) -> Dict[str, Any]:
    """Unified fast RAM sweep shared by background worker and post-match cleanup."""
    from database.json_manager import db
    from bot.services.game_service import GameService
    from bot.services.media_service import MediaService
    from bot.services.solo_tournament_service import SoloTournamentService
    from bot.middlewares.auth_middleware import AuthMiddleware
    from bot.middlewares.rate_limit_middleware import RateLimitMiddleware
    from bot.handlers.player_handlers import _active_tosses
    from game_engine.scoreboard_image import clear_idle_render_caches

    now = time.time()
    is_idle = not GameService.active_matches and not SoloTournamentService._running_countdowns
    ram_mb, _ = get_process_memory_mb()
    over_watermark = bool(ram_mb is not None and ram_mb >= soft_watermark_mb)
    force = bool(aggressive or is_idle or over_watermark)
    eff_render_idle = min(render_idle_seconds, 20.0) if over_watermark else render_idle_seconds

    pruned = MediaService.prune_caches(force_gc=force, render_idle_seconds=eff_render_idle)
    cleared_pil = force or clear_idle_render_caches(eff_render_idle)

    evicted = db.evict_cold_caches()
    if force:
        evicted += db._evict_tables(["matches"])
    idle_ttl = 30.0 if over_watermark else (60.0 if (is_idle or aggressive) else 120.0)
    evicted += db.evict_idle_caches(idle_ttl)

    RateLimitMiddleware.prune_all(now)
    SoloTournamentService.prune_stale(1800.0)
    AuthMiddleware.prune_expired(now)
    stale_toss = [k for k, v in _active_tosses.items() if now - v.get("created_at", 0) > 300]
    for k in stale_toss:
        _active_tosses.pop(k, None)

    if force or evicted > 0 or pruned > 0 or cleared_pil or stale_toss:
        trim_os_memory()

    return {
        "is_idle": is_idle,
        "over_watermark": over_watermark,
        "ram_mb": ram_mb,
        "evicted": evicted,
        "pruned": pruned,
        "cleared_pil": cleared_pil,
    }
