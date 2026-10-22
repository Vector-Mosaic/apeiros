"""A separately bound reader over an unchanged sealed retained build.

The custodian admits a later Python evaluator and its filesystem proof, but
supplies the ORIGINAL native library for Store/provenance and semantics. A
versioned binding may admit a second graph-only immutable reader; it never
replaces that original bridge. No construction, sealing, activation,
comparison, request replacement or cleanup is reachable here. Independent
qualification and public-reader inspection are different actions/results.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any, Mapping

from .json_support import canonical_json_bytes, loads_strict_json_object
from .native_store import bridge_for, validate_descriptor
from .retained_rebuild import _qualify
from .retained_rebuild_contract import (
    EVALUATION_ACTIONS, EVALUATION_PROGRESS_SCHEMA, EVALUATION_RESULT_SCHEMA,
    MAX_EVALUATION_BYTES, RebuildContractError, evaluation_binding_digest,
    request_digest, safe_failure, validate_evaluation_binding,
    validate_evaluation_progress, validate_evaluation_result, validate_id,
)
from .retained_rebuild_job import RetainedJob, StopControl, StopRequested
from .retained_rebuild_native import configured_bridge_profile_digest
from .retained_rebuild_publish import verify_sealed
from .retained_rebuild_runtime import JobLayout, _plain, open_target, read_request
from .retained_rebuild_verify import admit_derivation_boundary
from .workspace_operation_lease import acquire_kernel_lease
from .workspace_store import WorkspaceStore


def _sha(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _file_identity(entry: os.stat_result) -> list[int]:
    return [entry.st_dev, entry.st_ino, entry.st_mode, entry.st_nlink,
            entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns]


def _read_control(path: Path, *, immutable: bool = True, maximum: int = MAX_EVALUATION_BYTES):
    """Read only a fixed root-owned control file; no caller JSON authority."""
    before = _plain(path)
    if (os.name != "posix" or before.st_uid != 0
            or before.st_mode & (0o222 if immutable else 0o022)
            or not 0 < before.st_size <= maximum):
        raise RebuildContractError("evaluation control custody differs")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        if _file_identity(os.fstat(descriptor)) != _file_identity(before):
            raise RebuildContractError("evaluation control changed at open")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            raw = stream.read(maximum + 1)
        if (len(raw) != before.st_size
                or _file_identity(os.fstat(descriptor)) != _file_identity(before)
                or _file_identity(_plain(path)) != _file_identity(before)):
            raise RebuildContractError("evaluation control changed during read")
    finally:
        os.close(descriptor)
    return loads_strict_json_object(raw), hashlib.sha256(raw).hexdigest()


def _admit_software(binding):
    # This entry is intentionally the retained custodian's prepared-tree lane.
    # A release string or a caller's proof file alone is not executable custody.
    tree = Path(__file__).resolve(strict=True).parents[5]
    if tree.name != "tree" or tree.parent.name != binding["evaluator_release_sha"]:
        raise RebuildContractError("evaluator is not its prepared release tree")
    for path in (tree.parent, tree):
        entry = _plain(path, directory=True)
        if os.name != "posix" or entry.st_uid != 0 or entry.st_mode & 0o022:
            raise RebuildContractError("evaluator software custody differs")
    software, _ = _read_control(tree.parent / "software.json", immutable=False, maximum=256 * 1024)
    if (software.get("schema") != "wc.rh_staging_retained_rebuild_software.v1"
            or software.get("status") != "prepared"
            or software.get("release_sha") != binding["evaluator_release_sha"]
            or software.get("contract_sha256") != binding["evaluator_contract_sha256"]
            or software.get("filesystem_capability_sha256") != binding["filesystem_capability_sha256"]
            or hashlib.sha256(Path(__file__).with_name("retained_rebuild_contract.py").read_bytes()).hexdigest()
                != binding["evaluator_contract_sha256"]):
        raise RebuildContractError("evaluator differs from its admitted software")
    return software


def _admit(action, request_path, job_root, evaluation_root):
    request = read_request(request_path)
    # Fixed sibling identity; no arbitrary writable workspace or proof selector.
    if (not evaluation_root.is_absolute() or not job_root.is_absolute()
            or job_root.name != "state" or job_root.parent.name != request["job_id"]
            or request_path != job_root.parent / "request.json"
            or evaluation_root.parent != job_root.parent / "evaluations"):
        raise RebuildContractError("evaluation escaped its fixed retained job")
    validate_id(evaluation_root.name, "evaluation identity")
    for path in (job_root.parent, evaluation_root.parent, evaluation_root):
        entry = _plain(path, directory=True)
        if os.name != "posix" or entry.st_uid != 0 or entry.st_mode & 0o022:
            raise RebuildContractError("evaluation control parent is not root-owned")
    frozen_request, _ = _read_control(request_path)
    if frozen_request != request:
        raise RebuildContractError("evaluation request changed during admission")
    binding, raw_digest = _read_control(evaluation_root / "binding.json")
    binding = validate_evaluation_binding(binding)
    if (binding["action"] != action or binding["evaluation_id"] != evaluation_root.name
            or binding["job_id"] != request["job_id"]
            or binding["request_sha256"] != request_digest(request)
            or raw_digest != evaluation_binding_digest(binding)
            or binding["native_sha256"] != request["software"]["native_sha256"]
            or binding["format_id"] != request["software"]["format_id"]):
        raise RebuildContractError("evaluation differs from exact request and original native donor")
    software = _admit_software(binding)
    capability, capability_sha = _read_control(evaluation_root / "filesystem-capability.json")
    from .retained_rebuild_cas_verify import validate_filesystem_capability
    validate_filesystem_capability(capability, binding["filesystem_capability_sha256"])
    if (capability_sha != binding["filesystem_capability_sha256"]
            or capability["source_sha256"] != software.get("cas_verify_sha256")
            or capability["source_sha256"] != hashlib.sha256(
                Path(__file__).with_name("retained_rebuild_cas_verify.py").read_bytes()).hexdigest()):
        raise RebuildContractError("evaluation filesystem proof belongs to another verifier")
    layout = JobLayout.open(job_root, request, create=False)
    verify_sealed(layout)
    _bind_files(layout, binding)
    # The controller creates these private writable children. Never change the
    # root-owned controls or request and never create a missing build directory.
    state = evaluation_root / "state"
    _plain(state, directory=True)
    _plain(state / "work", directory=True)
    return request, layout, state, binding, capability


def _bind_files(layout, binding):
    root = _plain(layout.workspace.root, directory=True)
    if ([root.st_dev, root.st_ino] != binding["target_root_identity"]
            or _file_identity(_plain(layout.workspace.database)) != binding["target_file_identity"]):
        raise RebuildContractError("sealed evaluation artifact changed")


def _retained_profile_for_format(bridge, format_id):
    """Configured identity only; retained admission never grants Store adoption."""
    return configured_bridge_profile_digest(bridge, format_id)


def _bind_target(job, binding):
    if not job.state["built"] or _sha(job.state["completion"]) != binding["completion_sha256"]:
        raise RebuildContractError("evaluation does not name the durable completed build")
    descriptor = job.state["components"]["closure"]["descriptor"]
    bridge = bridge_for(job.connection)
    # The completed artifact's original request selects its physical profile.
    # A later dual-profile runtime's default is not that durable provenance.
    try:
        selected_profile = _retained_profile_for_format(bridge, binding["format_id"])
        validate_descriptor(descriptor, selected_profile)
    except ValueError as exc:
        raise RebuildContractError("evaluation native format or physical profile differs") from exc
    completion = job.state["completion"]
    if (bridge.library_sha256 != binding["native_sha256"]
            or completion["native_sha256"] != binding["native_sha256"]
            or completion["format_id"] != binding["format_id"]
            or _sha(descriptor) != binding["index_descriptor_sha256"]
            or completion["index_descriptor_sha256"] != binding["index_descriptor_sha256"]):
        raise RebuildContractError("evaluation native artifact or physical descriptor differs")


class EvaluationJob(RetainedJob):
    """Reuse actual qualifier observations; wrap only their distinct identity."""
    def __init__(self, *args, evaluation, stop_before=None, **kwargs):
        self.evaluation = evaluation
        self.stop_before, self.stop_before_reached = stop_before, False
        self.evaluation_result = None
        self.inspection_stage = "admission"
        self.fixture_oracle_progress = None
        super().__init__(*args, **kwargs)

    def envelope(self, kind, status, *, core=None, stage=None, failure=None):
        binding = self.evaluation
        value = {"schema": EVALUATION_RESULT_SCHEMA if kind == "result" else EVALUATION_PROGRESS_SCHEMA,
            "job_id": binding["job_id"], "request_sha256": binding["request_sha256"],
            "evaluation_id": binding["evaluation_id"], "evaluation_binding_sha256": evaluation_binding_digest(binding),
            "evaluator_release_sha": binding["evaluator_release_sha"], "attempt_id": self.attempt_id,
            "action": binding["action"], "status": status, "completion_sha256": binding["completion_sha256"],
            "qualification_complete": bool(kind == "result" and core is not None and core["qualified"] and status == "complete"),
            "inspection_complete": bool(binding["action"] == "evaluation-inspect" and kind == "result" and status == "complete"),
            "stage": stage or (core.get("stage", self.stage) if core is not None else "admission"),
            "diagnostics_complete": self.diagnostics_complete,
            "failure": core["failure"] if core is not None else (safe_failure(failure) if failure is not None else None),
            "core": core}
        if binding["action"] == "evaluation-fixture-oracle":
            value.update(fixture_oracle_complete=bool(kind == "result" and status == "complete"),
                         fixture_oracle=self.fixture_oracle_progress)
        if self.stop_before is not None:
            value.update(stop_before=self.stop_before, stop_before_reached=self.stop_before_reached)
        return (validate_evaluation_result if kind == "result" else validate_evaluation_progress)(value)

    def _readback(self, kind, value):
        wrapped = self.envelope(kind, value["status"], core=value)
        super()._readback(kind, wrapped)
        if kind == "result":
            self.evaluation_result = wrapped

    def result(self, status, failure=None):
        super().result(status, failure)
        return self.evaluation_result

    def inspection(self, kind, status, *, stage, failure=None):
        self.inspection_stage = stage
        value = self.envelope(kind, status, stage=stage, failure=failure)
        super()._readback(kind, value)
        return value


def _inspect(job, layout, binding):
    """A public opening and metadata read, NOT a full integrity/tool audit."""
    job.inspection("progress", "active", stage="open_workspace")
    job.stop.check()
    store = WorkspaceStore.open_sealed_read_only(layout.workspace,
        expected_project_id=job.request["source"]["project_id"])
    job.stop.check()
    job.inspection("progress", "active", stage="read_metadata")
    metadata = store.read_metadata()
    if (metadata["project_id"] != job.request["source"]["project_id"]
            or int(metadata["current_project_commit"]) != job.state["completion"]["target_commit"]
            or metadata["canonical_authority_digest"] != job.request["source"]["canonical_authority_digest"]):
        raise RebuildContractError("public sealed reader returned another artifact")
    job.stop.check()
    verify_sealed(layout)
    _bind_files(layout, binding)
    job.stop.check()


def execute(action: str, request_path: Path, job_root: Path, evaluation_root: Path,
            attempt_id: str, *, stop: StopControl | None = None, fixture_oracle=None, stop_before=None):
    if action not in EVALUATION_ACTIONS:
        raise RebuildContractError("unsupported evaluation action")
    if stop_before is not None and (action != "evaluation-qualify" or stop_before != "derive_spans"):
        raise RebuildContractError("unsupported evaluation invocation boundary")
    # Only the fixed test-owned entry supplies this consumer. The production
    # CLI cannot select a script, import a test, or turn metadata inspection
    # into qualification. WC admits the literal fixture before that entry runs.
    if (action == "evaluation-fixture-oracle") != callable(fixture_oracle):
        raise RebuildContractError("fixture oracle requires its fixed consumer entry")
    validate_id(attempt_id, "attempt identity")
    request, layout, state, binding, capability = _admit(action, request_path, job_root, evaluation_root)
    stop = StopControl() if stop is None else stop
    # WC serializes ALL actions across this retained job. The worker's own lease
    # additionally excludes duplicate same-evaluation processes without writing
    # the original job's lock/readback files or granting a target write mount.
    connection = open_target(layout, request, create=False, read_only=True)
    try:
        job = EvaluationJob(connection, request, job_root=state, attempt_id=attempt_id,
            action="qualify", stop=stop, evaluation=binding, stop_before=stop_before)
        _bind_target(job, binding)
        _bind_files(layout, binding)
        # Any original qualification belongs to its original evaluator, never
        # this attempt. Its durable catalog is read-only and remains unchanged.
        job.state = {**job.state, "sealed": True, "qualified": False}
        with ExitStack() as readers, acquire_kernel_lease(state / "attempt.lock", format_name="rh-retained-evaluation-v1",
                scope={"evaluation_binding_sha256": evaluation_binding_digest(binding)}), stop.installed():
            for directory in ("attempt-progress", "attempt-results"):
                path = state / directory / (attempt_id + ".json")
                if path.exists() or path.is_symlink():
                    raise RebuildContractError("evaluation attempt is already retained")
            verification_path = state / "work" / "verification.sqlite3"
            if stop_before is not None and (verification_path.exists() or verification_path.is_symlink()):
                # Under the persistent evaluation lease, reject an already
                # crossed boundary before an attempt readback, writable open,
                # schema creation or qualification step. Normal read-only WAL
                # semantics retain the exact committed private checkpoint.
                _plain(verification_path)
                with closing(sqlite3.connect(verification_path.as_uri() + "?mode=ro", uri=True,
                        timeout=0, isolation_level=None)) as prior:
                    prior.execute("PRAGMA query_only=ON")
                    prior.execute("PRAGMA trusted_schema=OFF")
                    prior.execute("BEGIN")
                    admit_derivation_boundary(prior, stop_before)
            graph_options = {}
            if "graph_reader" in binding:
                from .retained_rebuild_graph_reader import GraphReader
                reader = GraphReader(layout, request, binding, job.state["components"]["closure"]["descriptor"])
                readers.callback(reader.close)
                graph_options["graph_reader"] = reader
            try:
                layout.require_disk_headroom(request)
                stop.check()
                if action == "evaluation-qualify":
                    job.emit("active", force=True)
                    _qualify(job, layout, evaluation=binding,
                        verification_path=verification_path, filesystem_capability=capability,
                        **({} if stop_before is None else {"stop_before": stop_before}),
                        **graph_options)
                    _bind_files(layout, binding)
                    stop.check()
                    return job.result("complete")
                if action == "evaluation-fixture-oracle":
                    job.inspection("progress", "active", stage="admission")
                    fixture_oracle(job, layout, binding)
                    verify_sealed(layout)
                    _bind_files(layout, binding)
                    stop.check()
                else:
                    _inspect(job, layout, binding)
                return job.inspection("result", "complete", stage="complete")
            except StopRequested:
                return (job.result("stopped") if action == "evaluation-qualify"
                        else job.inspection("result", "stopped", stage=job.inspection_stage))
            except BaseException as error:
                job.state = {**job.state, "qualified": False}
                job.qualification_sha256 = None
                return (job.result("failed", error) if action == "evaluation-qualify"
                        else job.inspection("result", "failed", stage=job.inspection_stage, failure=error))
    finally:
        try:
            connection.close()
        except Exception:
            pass  # Never replace the retained operation's primary result.


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=tuple(action for action in EVALUATION_ACTIONS if action != "evaluation-fixture-oracle"))
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--job-root", type=Path, required=True)
    parser.add_argument("--evaluation-root", type=Path, required=True)
    parser.add_argument("--attempt-id", required=True)
    parser.add_argument("--stop-before", choices=("derive_spans",),
        help="evaluation-qualify only: durably stop before temporal span expansion")
    arguments = parser.parse_args(argv)
    try:
        result = execute(arguments.action, arguments.request, arguments.job_root,
                         arguments.evaluation_root, arguments.attempt_id, stop_before=arguments.stop_before)
    except BaseException as error:
        print(canonical_json_bytes({"schema": "research_core.retained_rebuild_startup_failure.v1",
            "failure": safe_failure(error)}).decode(), file=sys.stderr)
        return 2
    print(canonical_json_bytes(result).decode(), flush=True)
    return 1 if result["status"] == "failed" else (0 if result["diagnostics_complete"] else 2)


if __name__ == "__main__":
    raise SystemExit(main())
