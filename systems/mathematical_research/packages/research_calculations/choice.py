"""Select *among supplied trusted implementations*. Measurements are never code.

The result of verify is a byte string representing the exact quantity checked.
For a semantic trial this can be a canonical statement proved by a certificate.
Retain distinct certificates independently. Re-execute the checker on every use.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from uuid import uuid4


ROOT = Path(__file__).resolve().parent


def native_env():
    return {"PATH": str(ROOT / "bin") + ":/usr/bin:/bin",
            "LANG": "C.UTF-8", "LD_LIBRARY_PATH": str(ROOT / "lib")}


def encode(value) -> bytes:
    return json.dumps(value, allow_nan=False, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def identity(path: Path) -> str:
    with path.open("rb") as f:
        return "sha256:" + hashlib.file_digest(f, "sha256").hexdigest()


def host_identity() -> str:
    # Include effective CPU placement, not the hypervisor's configured CPU count.
    info = Path("/proc/cpuinfo").read_text().split("\n\n", 1)[0].splitlines()
    fields = ("vendor_id", "cpu family", "model", "model name", "stepping", "flags", "microcode")
    cpu = [line for line in info if line.partition(":")[0].strip() in fields]
    return digest(encode([platform.machine(), platform.release(), cpu,
                          sorted(os.sched_getaffinity(0)),
                          Path("/proc/sys/kernel/random/boot_id").read_text().strip()]))


@dataclass(frozen=True)
class Trial:
    """The invoking program supplies fixed routines, provenance and an independent check."""

    comparator: Path
    # Include precision, layout, input hashes, end-to-end boundary, storage and
    # concurrency regime, device/driver for a GPU, and the checker implementation.
    inputs: bytes
    versions: dict
    shape: str
    meaning: str
    scope: str
    implementations: dict[str, Callable[[], bytes]]
    baseline: str
    oracle: bytes
    verify: Callable[[bytes], bytes]

    def _key(self):
        names = sorted(self.implementations)
        if self.baseline not in names or not self.versions or not self.inputs:
            raise ValueError("missing baseline, version or input binding")
        if not isinstance(self.oracle, bytes) or not self.oracle:
            raise ValueError("need an independently established checked target")
        return dict(host_sha256=host_identity(), input_sha256=digest(self.inputs),
                    tool_sha256=digest(encode([self.versions, names, identity(self.comparator)])),
                    shape=self.shape, meaning=self.meaning, scope=self.scope, calls_per_sample=1)

    def _checked(self, name: str) -> bytes:
        actual = self.implementations[name]()
        if not isinstance(actual, bytes) or self.verify(actual) != self.oracle:
            raise ValueError(f"{name} failed the independent check")
        return actual

    def _selection(self, request: dict) -> dict:
        if set(request) != {"action", "evidence"} or request["action"] != "compare":
            raise ValueError("only passive comparison is supported")
        # A standalone engineering trial starts outside the managed adapter.
        # Select the sealed comparator's private compiler runtime there too.
        installed = self.comparator.resolve() == ROOT / "bin/vm-performance"
        result = subprocess.run([str(self.comparator), "variants", "--format", "json"],
                                env=native_env() if installed else None,
                                input=encode(request), stdout=subprocess.PIPE, check=True)
        return json.loads(result.stdout)["selection"]

    def compare(self, rounds: int = 8, *, retain: Callable[[str, int, bytes], None] | None = None):
        """Measure complete calls plus checking. Persistence of evidence is outside timing."""
        if type(rounds) is not int or rounds < 8 or rounds % 2:
            raise ValueError("paired comparison needs at least eight rounds and balanced order")
        key = self._key()
        trial = uuid4().hex
        names = list(self.implementations)
        samples = {name: [] for name in names}
        raw_digests = {name: [] for name in names}
        for i in range(rounds):
            pivot = (i // 2) % len(names)
            order = names[pivot:] + names[:pivot]
            for name in (order if i % 2 == 0 else reversed(order)):
                start = time.monotonic_ns()
                result = self._checked(name)
                samples[name].append(time.monotonic_ns() - start)
                raw_digests[name].append(digest(result))
                if retain is not None:
                    retain(name, i, result)
                elif result != self.oracle:
                    raise ValueError("retain the actual certificates for a semantic trial")
        if self._key() != key:
            raise ValueError("environment changed within the trial")
        oracle = digest(self.oracle)
        request = dict(action="compare", evidence=dict(
            baseline=self.baseline, oracle_sha256=oracle,
            series=[dict(name=name, key=key, trial=trial, result_sha256=oracle,
                         samples_ns=samples[name]) for name in names]))
        return dict(measured=request, selection=self._selection(request), raw_sha256=raw_digests)

    def execute(self, measured: dict | None = None) -> tuple[str, bytes]:
        """Never trust a cached winner name, missing competitor, or changed context."""
        method = self.baseline
        if measured is not None:
            evidence = measured["evidence"]
            runs = evidence["series"]
            key = self._key()
            if (runs and evidence["baseline"] == method and evidence["oracle_sha256"] == digest(self.oracle)
                    and sorted(run["name"] for run in runs) == sorted(self.implementations)
                    and all(run["key"] == key for run in runs)):
                method = self._selection(measured)["winner"] or method
        return method, self._checked(method)
