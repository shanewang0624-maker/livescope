"""Local capacity preferences and conservative hardware-based polling concurrency."""
from functools import lru_cache
import os
import subprocess
import sys

DEFAULT_MAX_ROOMS = 8
MAX_SAVED_ROOMS = 200

# Ceiling for concurrent page polls. Every worker drives a page inside one shared
# browser instance, and a poll that is queued behind the semaphore still spends its
# 32-second budget waiting. Eight workers keeps the queue short on a 20-thread /
# 64-GB machine; ten was measurably faster but the platform started answering with
# empty pages after ~2 hours of that pressure, so eight is the safer ceiling.
MAX_POLL_WORKERS = 8
MAX_ASR_WORKERS = 2


def physical_memory_bytes():
    try:
        if sys.platform == 'win32':
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong)] + [
                    (name, ctypes.c_ulonglong) for name in (
                        'total_physical', 'available_physical', 'total_pagefile',
                        'available_pagefile', 'total_virtual', 'available_virtual',
                        'available_extended_virtual')]

            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.total_physical)
        elif sys.platform == 'darwin':
            result = subprocess.run(['/usr/sbin/sysctl', '-n', 'hw.memsize'],
                                    capture_output=True, text=True, timeout=2, check=True)
            return int(result.stdout.strip())
        else:
            return int(os.sysconf('SC_PHYS_PAGES')) * int(os.sysconf('SC_PAGE_SIZE'))
    except (AttributeError, OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def estimate_parallelism(logical_cpus, memory_gb):
    """Scheduling heuristic, never a claim about real-time ASR capacity."""
    cpu_budget = max(1, logical_cpus // 2)
    memory_budget = max(1, int(memory_gb // 4)) if memory_gb else 1
    return min(cpu_budget, memory_budget, MAX_SAVED_ROOMS)


@lru_cache(maxsize=1)
def hardware_profile():
    cpus = max(1, os.cpu_count() or 1)
    memory = physical_memory_bytes()
    memory_gb = memory / 1024**3 if memory and memory > 0 else None
    return {'logical_cpus': cpus, 'memory_gb': round(memory_gb, 1) if memory_gb else None,
            'poll_workers': min(estimate_parallelism(cpus, memory_gb), MAX_POLL_WORKERS)}


def asr_worker_count(profile=None):
    # Reserve a second model process for machines with enough memory and cores.
    profile = profile or hardware_profile()
    memory_gb = profile.get('memory_gb') or 0
    return MAX_ASR_WORKERS if profile.get('logical_cpus', 0) >= 16 and memory_gb >= 32 else 1
