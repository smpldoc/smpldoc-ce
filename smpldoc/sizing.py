"""How much one container does at once (docs/OPERATIONS.md, "Several emails at once"), from what it was given: the processors
and the memory of its control group, or the machine's when it has no limit. Asked again before every collection, so a
container that is given more, or whose memory fills up, changes by itself. SMPLDOC_PARALLEL names a number instead."""
import os

from smpldoc.domain.ahead import Size

MOST = 8  # readers; more would only wait for the engine, which writes one job at a time
READER_BYTES = 150 << 20  # what reading one scanned page takes, with room to spare
SPARE_BYTES = 100 << 20  # left alone: the portal, and an email larger than usual
CGROUP, MEMINFO = "/sys/fs/cgroup", "/proc/meminfo"


def _text(path):
    try:
        with open(path, encoding="ascii") as f:
            return f.read()
    except (OSError, ValueError):
        return ""


def processors(cgroup=CGROUP, seen=None) -> float:
    """The processors this container may use: 0.5 is half of one."""
    seen = seen or os.process_cpu_count() or 1
    quota = _text(f"{cgroup}/cpu.max").split()
    if len(quota) == 2 and quota[0].isdigit() and quota[1].isdigit() and int(quota[1]):
        return min(seen, int(quota[0]) / int(quota[1]))
    return seen


def free_memory(cgroup=CGROUP, meminfo=MEMINFO):
    """Bytes this container could still use, or None when nothing says. Files the system keeps in memory count as free."""
    machine = next((int(line.split()[1]) * 1024 for line in _text(meminfo).splitlines() if line.startswith("MemAvailable:")), None)
    limit = _text(f"{cgroup}/memory.max").strip()
    if not limit.isdigit():
        return machine
    stat = dict(line.split() for line in _text(f"{cgroup}/memory.stat").splitlines() if len(line.split()) == 2)
    used = int(_text(f"{cgroup}/memory.current").strip() or 0) - int(stat.get("inactive_file", 0)) - int(stat.get("active_file", 0))
    free = max(0, int(limit) - max(0, used))
    return free if machine is None else min(free, machine)


def auto(cgroup=CGROUP, meminfo=MEMINFO, seen=None) -> Size:
    cpus, free = processors(cgroup, seen), free_memory(cgroup, meminfo)
    # One more reader than processors: a reader also waits for the disk and for its programs to start.
    readers = min(MOST, max(1, int(cpus) + (1 if cpus >= 1 else 0)))
    if free is not None:
        readers = min(readers, max(1, (free - SPARE_BYTES) // READER_BYTES))
    return Size(readers, readers + 3)


def sizer(parallel):
    """parallel: "auto", or how many documents to read at once. 1 does one email after the other, with nothing beside it."""
    if parallel == "auto":
        return auto
    n = int(parallel)
    return lambda: Size(n, n + 3) if n > 1 else Size()
