"""Fixed fixture-only consumer check after the real independent qualifier.

The staging custodian selects this file only for its literal retained fixture.
Core's result is never overwritten or promoted by this wrapper. A separate
receipt reports a fresh, sealed read-only Store and its public consumer oracle.
No constructor, seal, comparison, target write or cleanup is invoked here.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import stat
import sys
import time
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for _path in (PACKAGE_ROOT, TEST_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from research_core.json_support import canonical_json_bytes, loads_strict_json_object
from research_core.retained_rebuild import execute
from research_core.retained_rebuild_contract import request_digest, safe_failure, validate_completion, validate_id, validate_result
from research_core.retained_rebuild_job import StopControl, StopRequested, atomic_snapshot
from research_core.retained_rebuild_publish import verify_sealed
from research_core.retained_rebuild_runtime import JobLayout, held_attempt, read_request
from research_core.workspace_paths import _assert_no_reparse_chain
from research_core.workspace_store import WorkspaceStore
import retained_rebuild_fixture as fixture

SCHEMA = "research_core.retained_rebuild_fixture_tool_result.v1"
MAX_RECORD_BYTES = 64 * 1024


def _identity(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_nlink,
            value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _read_record(path: Path, *, frozen: bool) -> tuple[dict[str, Any], str]:
    """Bounded exact record, never follow links or export its body in diagnostics."""
    _assert_no_reparse_chain(path)
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or not 0 < before.st_size <= MAX_RECORD_BYTES
            or frozen and (os.name != "posix" or before.st_uid != 0 or before.st_mode & 0o222)):
        raise ValueError("fixture qualification record custody differs")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    try:
        if _identity(os.fstat(descriptor)) != _identity(before):
            raise ValueError("fixture qualification record changed at open")
        raw = os.read(descriptor, MAX_RECORD_BYTES + 1)
        if (len(raw) != before.st_size or _identity(os.fstat(descriptor)) != _identity(before)
                or _identity(path.lstat()) != _identity(before)):
            raise ValueError("fixture qualification record changed during read")
    finally:
        os.close(descriptor)
    return loads_strict_json_object(raw), hashlib.sha256(raw).hexdigest()


def _admit_job(request_path: Path, job_root: Path, attempt_id: str):
    validate_id(attempt_id)
    request = read_request(request_path)
    job_root = Path(os.path.abspath(job_root))
    job = job_root.parent
    if (job_root.name != "state" or job.name != request["job_id"]
            or request_path != job / "request.json"
            or Path(request["source"]["backup_root"]) != job / "fixture" / "source"):
        raise ValueError("fixture qualification escaped its fixed retained job")
    frozen_request, _ = _read_record(request_path, frozen=True)
    if frozen_request != request:
        raise ValueError("fixture request changed during admission")
    return request, JobLayout.open(job_root, request, create=False)


def _admit_fixture(request, layout):
    job = layout.root.parent
    software = fixture._prepared_source(request["software"]["release_sha"], request["software"]["native_sha256"])
    fixture._admitted_filesystem(job / "fixture", job / "filesystem-capability.json",
        request["software"]["filesystem_capability_sha256"], software)
    return _admit_frozen_oracle(request, layout)


def _admit_frozen_oracle(request, layout):
    """Shared literal-source check; evaluator software admission is separate."""
    job = layout.root.parent
    if Path(request["source"]["backup_root"]) != job / "fixture" / "source":
        raise ValueError("fixture oracle is not attached to the original literal source")
    marker, _ = _read_record(job / "fixture" / "fixture-creation.json", frozen=True)
    expected = {"schema": "research_core.retained_rebuild_fixture_creation.v1", "job_id": request["job_id"],
            "release_sha": request["software"]["release_sha"], "native_sha256": request["software"]["native_sha256"],
            "purpose": "fixed lifecycle rehearsal only", "automatic_cleanup": False}
    binding = {}
    if "fixture_profile_id" in marker or "fixture_profile_sha256" in marker:
        profile_id = marker.get("fixture_profile_id")
        profile = fixture.fixture_profile(profile_id)
        binding = {"fixture_profile_id": profile_id, "fixture_profile_sha256": fixture.fixture_profile_digest(profile_id)}
        expected.update(binding)
        if request["resources"] != profile["resources"]:
            raise ValueError("fixture resources differ from its selected literal profile")
    if marker != expected:
        raise ValueError("fixture qualification lacks its literal creator binding")
    oracle, oracle_sha256 = _read_record(job / "fixture" / "oracle.json", frozen=True)
    if (oracle.get("schema") != fixture.ORACLE_SCHEMA or oracle.get("job_id") != request["job_id"]
            or oracle.get("source_cut") != request["source"]["project_commit"]
            or oracle.get("mission_id") != fixture.MISSION or oracle.get("context_id") != fixture.CONTEXT
            or {key: oracle[key] for key in ("fixture_profile_id", "fixture_profile_sha256") if key in oracle} != binding):
        raise ValueError("fixture oracle differs from the retained request")
    return oracle, oracle_sha256


def _qualified(result, request, attempt_id):
    result = validate_result(result)
    if (result["job_id"] != request["job_id"] or result["request_sha256"] != request_digest(request)
            or result["attempt_id"] != attempt_id or result["action"] != "qualify"):
        raise ValueError("independent qualification returned another identity")
    return result


def _clock():
    try:
        return time.monotonic()
    except Exception:
        return None


def qualify_fixture(request_path: Path, job_root: Path, attempt_id: str):
    request, layout = _admit_job(request_path, job_root, attempt_id)
    stop, started = StopControl(), _clock()
    value = {"schema": SCHEMA, "job_id": request["job_id"], "request_sha256": request_digest(request),
        "attempt_id": attempt_id, "status": "active", "phase": "independent_qualification",
        "qualification_sha256": None, "completion_sha256": None, "oracle_sha256": None,
        "elapsed_seconds": None, "failure": None}
    attempts = layout.root / "fixture-tool-attempts"
    _assert_no_reparse_chain(attempts)
    attempts.mkdir(mode=0o700, exist_ok=True)
    if not stat.S_ISDIR(attempts.lstat().st_mode):
        raise ValueError("fixture tool receipt parent is not a directory")
    retained = attempts / (attempt_id + ".json")
    if retained.exists() or retained.is_symlink():
        raise ValueError("fixture tool attempt is already retained")

    def emit(status, *, phase=None, failure=None):
        value.update(status=status, failure=safe_failure(failure) if failure is not None else None)
        if phase is not None:
            value["phase"] = phase
        now = _clock()
        value["elapsed_seconds"] = round(max(0.0, now - started), 6) if now is not None and started is not None else None
        delivered = True
        for path in (retained, layout.root / "fixture-tool-result.json"):
            try:
                atomic_snapshot(path, value)
            except Exception:
                # Missing delivery is not successful completion. Preserve the
                # scientific error/stop and leave Core's result.json untouched.
                delivered = False
                if status == "complete":
                    # Never expose latest success without its retained exact
                    # attempt receipt. A partial publication is not completion.
                    break
        return delivered

    result = None
    with stop.installed():
        emit("active")
        try:
            stop.check()
            oracle, oracle_sha256 = _admit_fixture(request, layout)
            value["oracle_sha256"] = oracle_sha256
            result = _qualified(execute("qualify", request_path, layout.root, attempt_id, stop=stop), request, attempt_id)
            value.update(qualification_sha256=result["qualification_sha256"], completion_sha256=result["completion_sha256"])
            if result["status"] != "complete":
                delivered = emit("not_run")
                return result, value, delivered
            # No success is inferred from a return value whose canonical result
            # or completion was not retained under this exact attempt.
            recorded, _ = _read_record(layout.root / "result.json", frozen=False)
            completion, completion_sha256 = _read_record(layout.root / "completion.json", frozen=False)
            if (_qualified(recorded, request, attempt_id) != result
                    or completion_sha256 != result["completion_sha256"]
                    or validate_completion(completion)["request_sha256"] != request_digest(request)):
                raise ValueError("qualified target lacks matching retained closure")
            with held_attempt(layout, request, stop):
                stop.check()
                emit("active", phase="open_workspace")
                verify_sealed(layout)
                before = _identity(layout.workspace.database.lstat())
                store = WorkspaceStore.open_sealed_read_only(layout.workspace,
                    expected_project_id=request["source"]["project_id"])
                stop.check()
                emit("active", phase="tool_oracle")
                fixture.verify_rebuilt_fixture(store, oracle, check=stop.check)
                stop.check()
                verify_sealed(layout)
                if _identity(layout.workspace.database.lstat()) != before:
                    raise ValueError("sealed target changed during consumer qualification")
                stop.check()
            delivered = emit("complete", phase="complete")
        except StopRequested:
            delivered = emit("stopped")
        except BaseException as error:
            delivered = emit("failed", failure=error)
    return result, value, delivered


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--job-root", type=Path, required=True)
    parser.add_argument("--attempt-id", required=True)
    arguments = parser.parse_args(argv)
    try:
        result, tool, delivered = qualify_fixture(arguments.request, arguments.job_root, arguments.attempt_id)
    except BaseException as error:
        print(canonical_json_bytes({"schema": "research_core.retained_rebuild_startup_failure.v1",
            "failure": safe_failure(error)}).decode(), file=sys.stderr)
        return 2
    if result is not None:
        print(canonical_json_bytes(result).decode(), flush=True)
    if result is None:
        return 2
    if result["status"] == "failed" or tool["status"] == "failed":
        return 1
    return 0 if delivered else 2


if __name__ == "__main__":
    raise SystemExit(main())
