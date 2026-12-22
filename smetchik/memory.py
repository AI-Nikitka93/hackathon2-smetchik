"""Zero-dependency host RAM detection & adaptive low-memory profile for 8 GB Windows PCs."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class MemoryInfo:
    total_mib: float
    available_mib: float

    @property
    def total_gib(self) -> float:
        return self.total_mib / 1024.0

    @property
    def available_gib(self) -> float:
        return self.available_mib / 1024.0


@dataclass(frozen=True)
class MemoryProfile:
    low_mem: bool
    det_limit_side_len: int
    table_upscale_max: float
    rec_batch_num: int
    max_page_pixels: int
    gc_per_page: bool
    max_kept_jobs: int
    reason: str


DEFAULT_PROFILE = MemoryProfile(
    low_mem=False,
    det_limit_side_len=3600,
    table_upscale_max=1.8,
    rec_batch_num=6,
    max_page_pixels=120_000_000,
    gc_per_page=True,
    max_kept_jobs=12,
    reason="default",
)

LOW_MEM_PROFILE = MemoryProfile(
    low_mem=True,
    det_limit_side_len=2000,
    table_upscale_max=1.5,
    rec_batch_num=6,
    max_page_pixels=20_000_000,
    gc_per_page=True,
    max_kept_jobs=3,
    reason="low_mem",
)

# Thresholds for auto-enabling low-memory mode (targets 8 GB / heavily loaded laptops).
LOW_MEM_TOTAL_GIB_THRESHOLD = 10.5
LOW_MEM_AVAIL_GIB_THRESHOLD = 3.5


def detect_memory_info() -> MemoryInfo | None:
    """Return host physical & available RAM using OS stdlib APIs (no psutil required)."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", wintypes.DWORD),
                    ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_uint64),
                    ("ullAvailPhys", ctypes.c_uint64),
                    ("ullTotalPageFile", ctypes.c_uint64),
                    ("ullAvailPageFile", ctypes.c_uint64),
                    ("ullTotalVirtual", ctypes.c_uint64),
                    ("ullAvailVirtual", ctypes.c_uint64),
                    ("ullAvailExtendedVirtual", ctypes.c_uint64),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return MemoryInfo(
                    total_mib=stat.ullTotalPhys / 1048576.0,
                    available_mib=stat.ullAvailPhys / 1048576.0,
                )
        except Exception:
            return None
        return None

    # Linux / POSIX fallback
    try:
        total_kb = 0
        avail_kb = 0
        with open("/proc/meminfo", encoding="ascii", errors="ignore") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    total_kb = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    avail_kb = int(line.split()[1])
        if total_kb > 0:
            return MemoryInfo(total_mib=total_kb / 1024.0, available_mib=(avail_kb or total_kb) / 1024.0)
    except OSError:
        return None
    return None


def resolve_memory_profile(mode: str | bool = "auto") -> MemoryProfile:
    """Resolve effective OCR/Studio memory profile (`auto` | `on`/True | `off`/False)."""
    if mode is True or (isinstance(mode, str) and mode.lower() in ("on", "true", "1", "yes", "low")):
        return MemoryProfile(**{**LOW_MEM_PROFILE.__dict__, "reason": "forced_on"})
    if mode is False or (isinstance(mode, str) and mode.lower() in ("off", "false", "0", "no", "full")):
        return MemoryProfile(**{**DEFAULT_PROFILE.__dict__, "reason": "forced_off"})

    info = detect_memory_info()
    if info is None:
        return DEFAULT_PROFILE
    if info.total_gib <= LOW_MEM_TOTAL_GIB_THRESHOLD:
        return MemoryProfile(
            **{
                **LOW_MEM_PROFILE.__dict__,
                "reason": f"auto(total={info.total_gib:.1f}GiB)",
            }
        )
    if info.available_gib <= LOW_MEM_AVAIL_GIB_THRESHOLD:
        return MemoryProfile(
            **{
                **LOW_MEM_PROFILE.__dict__,
                "reason": f"auto(avail={info.available_gib:.1f}GiB)",
            }
        )
    return MemoryProfile(
        **{
            **DEFAULT_PROFILE.__dict__,
            "reason": f"auto(total={info.total_gib:.1f}GiB,avail={info.available_gib:.1f}GiB)",
        }
    )
