"""Fixed separately versioned literal-fixture oracle, never a Core audit.

WC selects this exact test-owned entry after authenticating a frozen fixture.
The existing evaluator owns original-native admission, the read-only target,
process exclusion and separate attempt results. No legacy qualifier runs here.
The finite oracle restarts from its beginning after stopping; its counters are
diagnostics, not a resume cursor or a full-scale reader timing qualification.
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path
import sys
import time

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for _path in (PACKAGE_ROOT, TEST_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from research_core import retained_rebuild_evaluation as evaluation
from research_core.json_support import canonical_json_bytes
from research_core.retained_rebuild_contract import RebuildContractError, safe_failure
from research_core.workspace_store import WorkspaceStore
import retained_rebuild_fixture as fixture
from retained_rebuild_fixture_qualify import _admit_frozen_oracle

ACTION = "evaluation-fixture-oracle"


def _bounds(oracle):
    profile = fixture.fixture_profile(oracle.get("fixture_profile_id", "tiny-v1"))
    if profile["workload"] == "wave_history":
        revisions, captures = (profile["case_bounds"][key] for key in ("context_revisions", "capture_records"))
        return 96 * (revisions + 16) + (captures + 1) * (captures + 4), 96 + captures + 1, revisions
    # A rebuilt legacy oracle reads its authored searches once, followed by
    # two Capture streams, one inventory stream and three retained revisions.
    return 33 * 32 + 2 * 16, 35, 3


class _Progress:
    def __init__(self, job, oracle, digest):
        self.job, self.last_write = job, None
        pages, streams, reads = _bounds(oracle)
        self.value = {"oracle_sha256": digest,
            "pages": {"completed": 0, "limit": pages},
            "streams": {"completed": 0, "total": streams},
            "retained_reads": {"completed": 0, "total": reads},
            "elapsed_seconds": None, "observed_unix_ns": None, "meaningful_unix_ns": None}
        self.started = self._clock(time.monotonic)
        job.fixture_oracle_progress = self.value

    def _clock(self, clock, *, integer=False):
        try:
            value = clock()
            if ((type(value) is not int if integer else type(value) not in (int, float))
                    or not math.isfinite(value) or not 0 <= value < 2**63):
                raise ValueError("diagnostic clock")
            return value
        except Exception:
            self.job.diagnostics_complete = False
            return None

    def emit(self, *, force=False, stage="tool_oracle"):
        now = self._clock(time.monotonic)
        if not force and (now is None or self.last_write is not None and now - self.last_write < 1.0):
            return
        self.value["elapsed_seconds"] = (round(now - self.started, 6)
            if now is not None and self.started is not None and now >= self.started else None)
        if self.value["elapsed_seconds"] is None:
            self.job.diagnostics_complete = False
        self.value["observed_unix_ns"] = self._clock(time.time_ns, integer=True)
        try:
            self.job.inspection("progress", "active", stage=stage)
        except Exception:
            self.job.diagnostics_complete = False
        self.last_write = now

    def advance(self, name):
        key = {"oracle_pages": "pages", "oracle_streams": "streams",
               "oracle_retained_reads": "retained_reads"}.get(name)
        if key is None:
            raise RebuildContractError("unknown fixture oracle counter")
        counter = self.value[key]
        if counter["completed"] >= counter.get("total", counter.get("limit")):
            raise RebuildContractError("fixture oracle exceeded its authored work bound")
        counter["completed"] += 1
        self.value["meaningful_unix_ns"] = self._clock(time.time_ns, integer=True)
        self.emit()


def fixture_oracle(job, layout, binding):
    """Run the existing public oracle, without any independent-audit shortcut."""
    oracle, digest = _admit_frozen_oracle(job.request, layout)
    if digest != binding["fixture_oracle_sha256"]:
        raise RebuildContractError("fixture oracle differs from evaluator binding")
    progress = _Progress(job, oracle, digest)
    job.stop.check()
    progress.emit(force=True, stage="open_workspace")
    store = WorkspaceStore.open_sealed_read_only(layout.workspace,
        expected_project_id=job.request["source"]["project_id"])
    job.stop.check()
    progress.emit(force=True)
    try:
        fixture.verify_rebuilt_fixture(store, oracle, check=job.stop.check, progress=progress.advance)
    finally:
        # Retain the actual last counters on stop/failure too. Diagnostic
        # delivery uses the existing nonthrowing evaluator result owner.
        progress.emit(force=True)
    for key in ("streams", "retained_reads"):
        if progress.value[key]["completed"] != progress.value[key]["total"]:
            raise RebuildContractError("fixture oracle did not complete its authored work")
    _, after = _admit_frozen_oracle(job.request, layout)
    if after != digest:
        raise RebuildContractError("fixture oracle changed during evaluation")
    job.stop.check()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--job-root", type=Path, required=True)
    parser.add_argument("--evaluation-root", type=Path, required=True)
    parser.add_argument("--attempt-id", required=True)
    arguments = parser.parse_args(argv)
    try:
        result = evaluation.execute(ACTION, arguments.request, arguments.job_root,
            arguments.evaluation_root, arguments.attempt_id, fixture_oracle=fixture_oracle)
    except BaseException as error:
        print(canonical_json_bytes({"schema": "research_core.retained_rebuild_startup_failure.v1",
            "failure": safe_failure(error)}).decode(), file=sys.stderr)
        return 2
    print(canonical_json_bytes(result).decode(), flush=True)
    return 1 if result["status"] == "failed" else (0 if result["diagnostics_complete"] else 2)


if __name__ == "__main__":
    raise SystemExit(main())
