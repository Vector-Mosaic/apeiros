"""Memory observations shared by the installed numerical programs."""

from __future__ import annotations

import os
from pathlib import Path
import resource


def limits() -> dict[str, int]:
    """Guest available RAM, visible cgroup v2 ceilings and finite AS limit."""
    info = Path("/proc/meminfo").read_text().splitlines()
    observations = {"guest": 1024*next(int(v.split()[1]) for v in info if v.startswith("MemAvailable:"))}
    root = Path("/sys/fs/cgroup")
    cg = root
    for line in Path("/proc/self/cgroup").read_text().splitlines():
        if line.startswith("0::/"):
            key = Path(line[4:])
            if not key.is_absolute() and ".." not in key.parts and (root/key).is_dir():
                cg = root/key
            break
    while True:
        try:
            bound = (cg / "memory.max").read_text().strip()
            if bound != "max":
                used = int((cg / "memory.current").read_text())
                stat = dict(line.split() for line in (cg / "memory.stat").read_text().splitlines())
                reclaimable = int(stat.get("inactive_file", 0))
                left = int(bound) - max(0, used-reclaimable)
                observations["cgroup"] = min(max(0, left), observations.get("cgroup", int(bound)))
        except (FileNotFoundError, PermissionError):
            pass
        if cg == root:
            break
        cg = cg.parent
    addr, _ = resource.getrlimit(resource.RLIMIT_AS)
    if addr != resource.RLIM_INFINITY:
        pages = int(Path("/proc/self/statm").read_text().split()[0])
        observations["addressSpace"] = max(0, addr - pages*os.sysconf("SC_PAGE_SIZE"))
    return observations
