"""Retained source-bound native rebuild command; never capture or activation.

Each long component resumes its own committed SQLite work. The serving target
is sealed before independent qualification, whose cursor lives in another DB.
No exit path removes a database, run, or input. Runtime and scale readiness are
external staging evidence, not a capability flag emitted by this command.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack, closing, contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any, Mapping

from .json_support import canonical_json_bytes, loads_strict_json_object
from .native_store import FORMAT_ID, LEGACY_FORMAT_ID, NativeIndex, attach, bridge_for
from .retained_rebuild_contract import ACTIONS, CAPABILITY_SCHEMA, CONTRACT_VERSION, RECOVERY_VERSION, RebuildContractError, safe_failure, is_sqlite_interrupt
from .retained_rebuild_job import RetainedJob, RebuildUnitExceeded, StopControl, StopRequested
from .retained_rebuild_native import NativeBulk, NativeConstruction, sha256_step
from .retained_rebuild_publish import PublicationStage, seal_target, verify_sealed
from .retained_rebuild_runs import RunFiles
from .retained_rebuild_runtime import (
    ALGORITHM_ID, JobLayout, MaterializationStage, held_attempt, native_configuration, resource_plan, assembly_configuration,
    connect_working, open_target, read_bound_manifest, read_filesystem_capability, read_request,
)
from . import workspace_schema as schema
from .owner_content_projection import projection_profile_digest


def capabilities() -> dict[str, Any]:
    return {"schema": CAPABILITY_SCHEMA, "contract_version": CONTRACT_VERSION, "recovery_version": RECOVERY_VERSION,
        "format_id": FORMAT_ID, "algorithm_id": ALGORITHM_ID, "projection_digest": projection_profile_digest(), "actions": list(ACTIONS),
        "readable_format_ids": [LEGACY_FORMAT_ID, FORMAT_ID],
        # Python can retain an original request with its original library;
        # open_target still requires requested format == actual runtime format.
        "construction_format_ids": [LEGACY_FORMAT_ID, FORMAT_ID],
        "stop_signals": ["SIGTERM", "SIGINT"], "checkpoint_owners": ["target", "extraction", "verification"],
        "progress_file": "progress.json", "result_file": "result.json", "completion_file": "completion.json",
        "runtime_qualified": False, "qualification_evidence": None,
        "required_evidence": ["same_filesystem_cursor_resume", "source_authentication", "native_construction",
            "independent_qualification", "cold_open_semantic_tools", "ordinary_write_recovery",
            "signal_stop_resume", "actual_reader_progress", "representative_scale_feasibility"]}


def _files(layout: JobLayout, request: Mapping[str, Any]) -> RunFiles:
    return RunFiles(layout.runs, max_segment_bytes=resource_plan(request)["max_batch_bytes"])


def _close_component(component: Any, job: RetainedJob) -> None:
    primary = sys.exc_info()[0]
    try:
        component.close()
    except Exception:
        job.diagnostics_complete = False
        if primary is None:
            raise


def _bind_bulk_measurements(job: RetainedJob, files: RunFiles, native: NativeConstruction | None = None) -> None:
    """Read fixed counters only at the existing progress/result snapshot cadence."""
    def read() -> Mapping[str, Any]:
        measured = None
        if native is not None:
            status = native.control({"action": "assembly_status"})
            if set(status) != {"configured", "assembly"} or type(status["configured"]) is not bool:
                raise RebuildContractError("assembly measurement status differs")
            measured = status["assembly"]
            if not status["configured"] or measured is None:
                raise RebuildContractError("configured assembly measurement is unavailable")
        return {"runs": files.measurement_snapshot(), "native": measured}
    try:
        if job.measurements is not None:
            job.measurements.bulk_reader = read
    except Exception:
        job.diagnostics_complete = False


def _freeze_bulk_measurements(job: RetainedJob) -> None:
    try:
        if job.measurements is not None:
            job.measurements.freeze_bulk()
    except Exception:
        job.diagnostics_complete = False


def _extraction_observation(job: RetainedJob, progress: Mapping[str, Any]) -> None:
    phase, stage, unit, completed, total = "source_extraction", "source_projection", "source_rows", progress["source_rows"], None
    source_phase = progress["source_phase"]
    if progress["phase"] in {"receipts", "catalog", "gram_catalog", "outputs", "fields"}:
        suffix = progress["phase"]
        phase, stage, unit = "preparation", "preparation_" + suffix, "closure_rows"
        completed = progress[{"receipts": "receipts_checked", "catalog": "catalog_checked", "gram_catalog": "gram_catalog_checked",
                              "outputs": "outputs_checked", "fields": "fields_checked"}[suffix]]
        if suffix == "outputs":
            unit, total = "prepared_chunks", progress["prepared_chunks"]
        elif suffix == "fields":
            # Source emission owns exactly SEARCH_FIELDS per physical variant;
            # this phase starts only after that source inventory is complete.
            from .owner_content_projection import SEARCH_FIELDS
            unit = "source_fields"
            total = progress["physical_sources"] * len(SEARCH_FIELDS) if progress["source_complete"] else None
    elif source_phase == "journals":
        phase, stage, unit = "authentication", "source_journal", "journal_rows"
        completed, total = progress["authenticated_journal_prefix"], progress["journal_total"]
    elif source_phase == "source_authentication":
        phase, stage, unit, completed = "authentication", "source_authentication", "authentication_units", progress["authentication_units"]
    elif source_phase == "captures":
        phase, stage, unit, completed = "source_extraction", "capture_replay", "replayed_capture_units", progress["capture_units_completed"]
    elif source_phase in {"final_fields", "complete"}:
        phase, stage, unit, completed = "preparation", "field_preparation", "prepared_chunks", progress["prepared_chunks"]
    job.component_checkpoint(owner="extraction", sequence=progress["checkpoint_sequence"], phase=phase,
        completed_units=completed, completed_bytes=progress["bytes"], unit=unit)
    job.observe({"unit": unit, "completed_units": completed, "total_units": total,
        "pending_units": None if total is None else total - completed,
        "read_bytes": progress["authentication_bytes"] + progress["prepared_raw_bytes"] + progress["capture_bytes_completed"],
        "written_bytes": progress["prepared_folded_bytes"]}, stage=stage)
    if not progress["diagnostics_complete"]:
        job.diagnostics_complete = False


def _extract(job: RetainedJob, layout: JobLayout, files: RunFiles) -> Mapping[str, Any]:
    from .retained_rebuild_extraction import ExtractionStage, recover_frozen

    previous = job.state["components"].get("source", {}).get("frozen")
    if previous is not None:
        return previous
    database = layout.work / "sources.sqlite3"
    if database.exists() and not database.stat().st_mode & 0o222:
        reference = recover_frozen(database, job.request)
    else:
        connection = connect_working(database, create=not database.exists())
        stage = None
        try:
            present = connection.execute("SELECT 1 FROM sqlite_master WHERE name='rebuild_extraction_stage'").fetchone()
            closed = present and loads_strict_json_object(connection.execute(
                "SELECT state_json FROM rebuild_extraction_stage WHERE singleton=1").fetchone()[0])["phase"] == "closed"
            if closed:
                connection.close()
                reference = recover_frozen(database, job.request)
            else:
                attach(connection)
                config = native_configuration(job.request)
                connection.execute(f"PRAGMA cache_size=-{max(1, resource_plan(job.request)['sqlite_cache_bytes'] // 1024)}")
                native = NativeBulk(connection, config)
                identity = job.state["components"]["input"]["binding"]["database_file"]
                stage = ExtractionStage(Path(job.request["source"]["backup_root"]) / "workspace.sqlite3", connection,
                    job.request, source_file_identity=identity, native=native, files=files,
                    initialize=not bool(present), observe=lambda work: job.observe(work, stage="field_preparation"),
                    field_chunk_bytes=native.config["max_chunk_bytes"],
                    transaction_observer=lambda event: job.measure_transaction("extraction", event))
                while True:
                    job.stop.check()
                    layout.require_disk_headroom(job.request)
                    progress = stage.step({"max_units": 256, "max_bytes": min(job.request["resources"]["memory_bytes"] // 8, 64 * 1024 * 1024),
                        "deadline_monotonic": time.monotonic() + job.request["resources"]["unit_target_ms"] / 1000,
                        "stop_requested": lambda: job.stop.requested})
                    _extraction_observation(job, progress)
                    if progress["required_bytes"]:
                        raise RebuildContractError("source unit needs a larger admitted resource envelope", reason="resource_budget", operation="retained_input")
                    if progress["complete"]:
                        break
                    job.stop.check()
                reference = stage.freeze()
        finally:
            if stage is not None:
                _close_component(stage, job)
            else:
                _close_component(connection, job)

    def acknowledge(_connection, _budget):
        state = dict(job.state)
        state["components"] = {**state["components"], "source": {"frozen": reference}}
        state.update(phase="ordinary_build", unit="ordinary_pages", completed_units=0, completed_bytes=0)
        return state

    job.run_unit(acknowledge)  # Downstream acknowledgment, not extraction authority.
    return reference


def _build(job: RetainedJob, layout: JobLayout) -> None:
    if job.state["built"]:
        return
    if job.state["components"].get("input", {}).get("phase") != "done":
        stage = MaterializationStage(job, layout)
        try:
            while job.state["components"].get("input", {}).get("phase") != "done":
                job.stop.check()
                job.set_stage(job.state["phase"])
                stage.step()
        finally:
            _close_component(stage, job)
    from .retained_rebuild_extraction import verify_frozen
    from .retained_rebuild_construction import ConstructionStage

    with ExitStack() as components:
        files = _files(layout, job.request)
        components.callback(_close_component, files, job)
        components.callback(_freeze_bulk_measurements, job)
        _bind_bulk_measurements(job, files)
        reference = _extract(job, layout, files)  # Closes/drains preparation first.
        frozen = components.enter_context(verify_frozen(reference, job.request))
        if job.state["components"].get("closure") is None:
            frozen.validate_open()
            if any(row[1] not in {"main", "temp"} for row in job.connection.execute("PRAGMA database_list")):
                raise RebuildContractError("target has an unexpected construction attachment")
            plan = resource_plan(job.request)
            native = NativeConstruction(job.connection, format_id=job.request["software"]["format_id"])
            native.control(assembly_configuration(job.request))
            _bind_bulk_measurements(job, files, native)
            files.bind_residency(job.connection, job.attempt_id, plan["run_cache_bytes"])
            frozen.connection.execute(f"PRAGMA cache_size=-{max(1, plan['sqlite_cache_bytes'] // 1024)}")
            job.connection.execute("ATTACH DATABASE ? AS rebuild_source", (frozen.path.as_uri() + "?mode=ro&immutable=1",))
            job.connection.execute(f"PRAGMA rebuild_source.cache_size=-{max(1, plan['sqlite_cache_bytes'] // 1024)}")
            construction = ConstructionStage(job, layout, frozen, files,
                casefold_digest=frozen.construction_binding()["casefold_digest"],
                merge_fan_in=plan["merge_fan_in"], max_cursor_bytes=plan["max_cursor_bytes"])
            while not construction.step():
                job.stop.check()
                layout.require_disk_headroom(job.request)
            descriptor = construction.completed_manifest()
        else:
            descriptor = None  # Durable closure already retained this descriptor.
        publication = PublicationStage(job, layout, frozen, descriptor)
        while not publication.step():
            job.stop.check()


def _qualification_observation(job: RetainedJob, status: Mapping[str, Any]) -> None:
    # The composer returns actual active component work separately from its
    # checkpoint sequence; successful calls alone are not useful work counts.
    work = status["work"]
    # Actual derive/normalization/endpoint passes remain in qualification
    # context. Reuse their component timing stage instead of duplicating full
    # timing records, whose maximal envelope must fit the fixed 64-KiB bound.
    stage = "qualified" if status["qualification_complete"] else "verify_" + status["phase"]
    stage = {
        ("input", "journals"): "verify_input_journals",
        ("input", "source_authentication"): "verify_input_authentication",
        ("input", "captures"): "verify_input_captures",
        ("input", "final_fields"): "verify_input_fields",
        ("input", "field_prefix"): "verify_input_fields",
        ("timeline", "terms"): "verify_timeline_terms",
        ("timeline", "targets"): "verify_timeline_targets",
        ("timeline", "fragments"): "verify_timeline_fragments",
        ("timeline", "compare"): "verify_timeline_compare",
        ("graph", "walk"): "verify_graph_walk",
        ("graph", "coverage"): "verify_graph_coverage",
        ("graph", "inventory:pages"): "verify_graph_pages",
        ("graph", "inventory:blobs"): "verify_graph_blobs",
        ("graph", "inventory:blob_refs"): "verify_graph_blob_refs",
        ("cas", "inventory"): "verify_cas_inventory",
        ("cas", "hash"): "verify_cas_hash",
        ("cas", "fence"): "verify_cas_fence",
        ("cas", "closure"): "verify_cas_closure",
        ("cas", "expectations"): "verify_cas_expectations",
        ("cas", "directives"): "verify_cas_directives",
    }.get((status["phase"], status["subphase"]), stage)
    if status["phase"] == "cas" and status["subphase"].startswith("directives:"):
        stage = "verify_cas_directives"
    if status["phase"] == "input":
        if status["subphase"].startswith("source_authentication:"):
            stage = "verify_input_authentication"
        elif status["subphase"].startswith("captures:"):
            stage = "verify_input_captures"
    job.component_checkpoint(owner="verification", sequence=status["checkpoint_sequence"],
        phase="qualified" if status["qualification_complete"] else "qualification",
        completed_units=work["completed_units"], completed_bytes=work["written_bytes"], unit=work["unit"])
    # Content-free context is diagnostic only. Projection failure must neither
    # replace the committed scientific result nor forward the private component.
    from .retained_rebuild_contract import project_qualification
    context = None
    try:
        context = project_qualification(status["phase"], status.get("components", {}).get(status["phase"], {}))
    except Exception:
        job.diagnostics_complete = False
    job.observe(work, stage=stage, qualification=context)


def _qualify(job: RetainedJob, layout: JobLayout, *, evaluation=None,
             verification_path: Path | None = None, filesystem_capability=None, graph_reader=None,
             stop_before=None) -> None:
    from .retained_rebuild_execution import verify_completion_execution
    from .retained_rebuild_extraction import verify_frozen
    from .retained_rebuild_qualification import RetainedQualification

    if stop_before is not None and (evaluation is None or stop_before != "derive_spans"):
        raise RebuildContractError("derivation boundary is only an evaluator invocation policy")
    if not job.state["built"]:
        raise RebuildContractError("qualification requires a built artifact")
    # EvaluationJob writes elsewhere; provenance belongs to the original
    # retained target, never the evaluator's private work directory.
    verify_completion_execution(job.state["completion"], job.request, layout.root)
    verify_sealed(layout)
    job.state = {**job.state, "sealed": True}
    completion = job.state["completion"]
    descriptor = job.state["components"]["closure"]["descriptor"]
    manifest = read_bound_manifest(job.request)
    capability = (read_filesystem_capability(layout, job.request) if evaluation is None
                  else filesystem_capability)
    reference = job.state["components"]["source"]["frozen"]
    with ExitStack() as stack:
        frozen = stack.enter_context(verify_frozen(reference, job.request))
        source = stack.enter_context(closing(schema.open_immutable_snapshot_connection(Path(job.request["source"]["backup_root"]) / "workspace.sqlite3")))
        source.execute("PRAGMA query_only=ON")
        source.execute("BEGIN")
        job.connection.execute("PRAGMA query_only=ON")
        job.connection.execute("BEGIN")
        verification_path = layout.work / "verification.sqlite3" if verification_path is None else verification_path
        verifier = stack.enter_context(closing(connect_working(verification_path, create=not verification_path.exists())))
        attach(verifier)
        introduction = loads_strict_json_object(job.connection.execute("SELECT witness_json FROM rhx_store_profile WHERE singleton=1").fetchone()[0])
        index = NativeIndex(bridge_for(job.connection), descriptor)
        binding = {"request_sha256": job.request_sha256,
            "completion_sha256": hashlib.sha256(canonical_json_bytes(completion)).hexdigest(),
            "target_descriptor": descriptor, "project_id": job.request["source"]["project_id"],
            "source_cut": job.request["source"]["project_commit"], "target_cut": completion["target_commit"],
            "target_root_identity": layout.workspace.root_identity, "extraction_closure_sha256": reference["closure_sha256"],
            "filesystem_capability_sha256": job.request["software"]["filesystem_capability_sha256"]}
        qualifier = None
        observed_connections = (source, job.connection, verifier) + (() if graph_reader is None else (graph_reader.connection,))
        while True:
            job.stop.check()
            layout.require_disk_headroom(job.request)
            deadline = time.monotonic() + job.request["resources"]["unit_target_ms"] / 1000
            bounded_finishing = False
            expired = False

            def interrupted():
                nonlocal expired
                if bounded_finishing:
                    return 0
                expired = time.monotonic() >= deadline
                return int(job.stop.requested or expired)

            @contextmanager
            def finish_bounded_response():
                # Only an admitted graph response or lexical input prefix and
                # its scalar checkpoint may finish after target/requested stop.
                # Both owners check before admission; input header/source work
                # remains outside this context.
                nonlocal bounded_finishing
                bounded_finishing = True
                try:
                    yield
                finally:
                    bounded_finishing = False
            job.measure_transaction("verification", "begin")
            commit_attempted = False
            try:
                verifier.execute("BEGIN IMMEDIATE")
                for connection in observed_connections:
                    connection.set_progress_handler(interrupted, 10000)
                if qualifier is None:
                    qualifier = RetainedQualification.open(source, job.connection, verifier, index=index, binding=binding,
                        source_binding=job.request["source"], completion=completion, introduction=introduction,
                        manifest=manifest, target_root=layout.workspace.root, hash_step=sha256_step,
                        frozen_extraction=frozen, cas_capability=capability, evaluation=evaluation, graph_reader=graph_reader)
                status = qualifier.step({"max_units": 256, "max_bytes": min(job.request["resources"]["memory_bytes"] // 8, 64 * 1024 * 1024),
                    "deadline_monotonic": deadline, "stop_requested": lambda: job.stop.requested},
                    graph_completion=finish_bounded_response, input_completion=finish_bounded_response,
                    **({} if stop_before is None else {"stop_before": stop_before}))
                for connection in observed_connections:
                    connection.set_progress_handler(None, 0)
                commit_attempted = True
                job.measure_transaction("verification", "commit_start")
                verifier.execute("COMMIT")
                job.measure_transaction("verification", "committed")
            except BaseException as error:
                if commit_attempted:
                    # An exceptional COMMIT needs a fresh durable-owner read;
                    # no-active-transaction alone proves neither outcome.
                    job.checkpoint_verified = False
                for connection in observed_connections:
                    try:
                        connection.set_progress_handler(None, 0)
                    except Exception:
                        job.diagnostics_complete = False
                        job.checkpoint_verified = False
                try:
                    if verifier.in_transaction:
                        verifier.execute("ROLLBACK")
                        job.measure_transaction("verification", "rolled_back")
                    if verifier.in_transaction:
                        raise RebuildContractError("verification rollback did not end transaction")
                except Exception:
                    job.checkpoint_verified = False
                    job.diagnostics_complete = False
                if job.checkpoint_verified and is_sqlite_interrupt(error):
                    if job.stop.requested:
                        raise StopRequested() from error
                    if expired:
                        raise RebuildUnitExceeded("qualification unit exceeded selected execution target") from error
                raise
            finally:
                job.measure_transaction("verification", "end")
            _qualification_observation(job, status)
            if (stop_before is not None and status["phase"] == "derive"
                    and status["components"].get("derive", {}).get("phase") == stop_before):
                # Only a committed checkpoint earns the requested boundary.
                # The next fresh invocation may omit this policy and continue
                # the same verifier; no scientific/evaluation identity changes.
                job.stop_before_reached = True
                job.stop.request()
                job.stop.check()
            if status["qualification_complete"]:
                job.qualification_sha256 = status["qualification_sha256"]
                job.state = {**job.state, "qualified": True, "phase": "qualified"}
                return


def execute(action: str, request_path: Path, job_root: Path, attempt_id: str,
            *, stop: StopControl | None = None, execution_binding: Path | None = None) -> dict[str, Any]:
    from .retained_rebuild_execution import bind_execution, prepare_execution, require_execution_binding

    request = read_request(request_path)
    require_execution_binding(request, execution_binding)
    # Repair admission never creates a replacement for missing saved work.
    create = execution_binding is None and action in {"build", "resume"}
    layout = JobLayout.open(job_root, request, create=create)
    # A composing caller may retain the same requested state across a later
    # read-only check. Nested handler installation never resets this control.
    stop = StopControl() if stop is None else stop
    with held_attempt(layout, request, stop):
        execution = prepare_execution(request, request_path, layout.root, attempt_id, action, execution_binding)
        layout.require_disk_headroom(request)
        connection = open_target(layout, request, create=create, read_only=action == "qualify")
        job = None
        try:
            admitted_job = RetainedJob(connection, request, job_root=layout.root, attempt_id=attempt_id, action=action, stop=stop)
            bind_execution(admitted_job, layout, execution)
            # Admission failure has no result/progress mutation. Constructors
            # above only read saved work; only this admitted job may emit.
            job = admitted_job
            if not layout.workspace.database.stat().st_mode & 0o222:
                verify_sealed(layout)
                job.state = {**job.state, "sealed": True}
            job.emit("active", force=True)
            job.stop.check()
            if action in {"build", "resume"}:
                _build(job, layout)
            elif action == "seal":
                seal_target(job, layout)
            elif action == "qualify":
                _qualify(job, layout)
            return job.result("complete")
        except StopRequested:
            if job is None:
                raise
            return job.result("stopped")
        except BaseException as error:
            if job is None:
                raise
            return job.result("failed", error)
        finally:
            # Close task-owned handles only. There is intentionally no deletion.
            try:
                if job is not None and job.connection is not connection:
                    job.connection.close()
                connection.close()
            except Exception:
                pass  # Never replace the primary result/failure during close.


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=(*ACTIONS, "capabilities"))
    parser.add_argument("--request", type=Path)
    parser.add_argument("--job-root", type=Path)
    parser.add_argument("--attempt-id")
    parser.add_argument("--execution-binding", type=Path,
        help="fixed root-owned per-attempt compatible Python repair admission")
    arguments = parser.parse_args(argv)
    if arguments.action == "capabilities":
        print(canonical_json_bytes(capabilities()).decode())
        return 0
    if arguments.request is None or arguments.job_root is None or arguments.attempt_id is None:
        parser.error("operation requires --request, --job-root and --attempt-id")
    try:
        result = execute(arguments.action, arguments.request, arguments.job_root, arguments.attempt_id,
            execution_binding=arguments.execution_binding)
    except BaseException as error:
        # Startup may precede a safely opened job. Still retain bounded useful
        # facts on the supervisor's stderr, never raw traceback/source contents.
        print(json.dumps({"schema": "research_core.retained_rebuild_startup_failure.v1", "failure": safe_failure(error)}, separators=(",", ":")), file=sys.stderr)
        return 2
    print(canonical_json_bytes(result).decode())
    return 1 if result["status"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
