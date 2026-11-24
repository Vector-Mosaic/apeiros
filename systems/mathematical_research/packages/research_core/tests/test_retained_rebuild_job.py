"""Targeted retained-job guards; execution belongs to RH staging."""

from __future__ import annotations

import copy
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research_core.json_support import canonical_json_bytes, loads_strict_json_object
from research_core.retained_rebuild_contract import (
    REQUEST_SCHEMA, PHASES, STAGES, WORK_UNITS, MEASUREMENT_OWNERS, MAX_RESULT_BYTES, MAX_PROGRESS_BYTES,
    RebuildContractError, request_digest, safe_failure, is_sqlite_interrupt,
    validate_progress, validate_request, validate_result, CONSTRUCTION_PHASES,
    CONSTRUCTION_ORDINARY_ROLES, construction_checkpoint_phase, BULK_RUN_COUNTERS, BULK_NATIVE_COUNTERS,
    POSTING_GRAPH_PHASES, QUALIFICATION_NUMBERS, QUALIFICATION_PHASES, project_qualification,
)
from research_core.retained_rebuild_job import RetainedJob, RebuildUnitExceeded, StopControl, StopRequested


def request_fixture() -> dict:
    # Consumer guards must reach the selected implementation's actual boundary,
    # not fail earlier because this shared synthetic request names an old builder.
    from research_core.retained_rebuild_runtime import ALGORITHM_ID

    return {
        "schema": REQUEST_SCHEMA, "job_id": "1" * 32,
        "source": {"backup_root": "/immutable/backup", "manifest_sha256": "2" * 64,
                   "database_sha256": "3" * 64, "project_id": "fixture-project",
                   "project_commit": 17, "root_digest": "4" * 64,
                   "transition_head_digest": "5" * 64,
                   "canonical_authority_digest": "6" * 64,
                   "captured_at": "2026-10-07T00:00:00Z"},
        "software": {"release_sha": "7" * 40, "native_sha256": "8" * 64,
                     "format_id": "rhx-temporal-compact-v2",
                     "projection_digest": "9" * 64, "algorithm_id": ALGORITHM_ID,
                     "filesystem_capability_sha256": "a" * 64},
        "resources": {"workers": 2, "memory_bytes": 8 * 1024 * 1024,
                      "disk_reserve_bytes": 1024, "unit_target_ms": 30_000,
                      "stop_timeout_seconds": 60},
    }


def construction_fixture() -> dict:
    return {"phase": "fields", "ordinary_role": None, "fields_completed": 2, "fields_total": 12,
            "current_field": "relationships", "merge_pass": 1, "completed_groups": 2, "groups_total": 3,
            "temporal_height": None, "history_cut": None, "history_horizon": None}


class RetainedRebuildJobTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory(prefix="rh-retained-job-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.database = self.root / "target.sqlite"
        self.connection = sqlite3.connect(self.database, isolation_level=None)
        self.addCleanup(self.connection.close)
        self.connection.execute("PRAGMA synchronous=FULL")
        self.connection.execute("BEGIN IMMEDIATE")
        RetainedJob.initialize(self.connection, request_fixture())
        self.connection.execute("CREATE TABLE built_output (key INTEGER PRIMARY KEY, value BLOB NOT NULL)")
        self.connection.execute("COMMIT")
        self.stop = StopControl()
        self.job = self.open_job()

    def open_job(self, request: dict | None = None) -> RetainedJob:
        return RetainedJob(self.connection, request or request_fixture(), job_root=self.root,
                           attempt_id="a" * 32, action="build", stop=self.stop)

    def unit(self, connection: sqlite3.Connection, _budget: dict) -> dict:
        state = dict(self.job.state)
        ordinal = state["completed_units"] + 1
        connection.execute("INSERT INTO built_output VALUES (?,?)", (ordinal, b"output"))
        state.update(completed_units=ordinal, completed_bytes=ordinal * 6)
        return state

    @staticmethod
    def native_sql_error(code=9):
        error = sqlite3.OperationalError(
            "native operation=rebuild_reduce reason=unknown; "
            f"native SQLite step: code={code} extended={code} query=" + "b" * 64)
        error.sqlite_errorcode = sqlite3.SQLITE_ERROR
        return error

    def test_interrupt_recognition_uses_only_exact_immediate_cause(self):
        native = self.native_sql_error()
        self.assertTrue(is_sqlite_interrupt(native))
        direct = sqlite3.OperationalError("interrupted")
        direct.sqlite_errorcode = sqlite3.SQLITE_INTERRUPT
        self.assertTrue(is_sqlite_interrupt(direct))
        for message in ("interrupted", "prefix " + str(native), str(native) + " suffix",
                        str(native).replace("rebuild_reduce", "unrecognized"),
                        str(native).replace("reason=unknown", "reason=unrecognized"),
                        str(native).replace("extended=9", "extended=10")):
            error = sqlite3.OperationalError(message)
            error.sqlite_errorcode = sqlite3.SQLITE_ERROR
            error.__context__ = native
            with self.subTest(message=message):
                self.assertFalse(is_sqlite_interrupt(error))
        self.assertFalse(is_sqlite_interrupt(RuntimeError(str(native))))
        self.assertFalse(is_sqlite_interrupt(self.native_sql_error(11)))
        native.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
        self.assertFalse(is_sqlite_interrupt(native))

    def test_native_interrupt_stop_rolls_back_and_resumes_saved_prefix(self):
        self.job.run_unit(self.unit)
        before = self.job.checkpoint()
        original = self.native_sql_error()

        def interrupted(connection, budget):
            self.unit(connection, budget)
            self.stop.request()
            raise original

        with self.assertRaises(StopRequested) as caught:
            self.job.run_unit(interrupted)
        self.assertIs(caught.exception.__cause__, original)
        self.assertEqual(self.job.checkpoint(), before)
        self.assertFalse(self.connection.in_transaction)
        self.assertEqual(self.connection.execute("SELECT key FROM built_output").fetchall(), [(1,)])
        stopped = self.job.result("stopped")
        self.assertTrue(stopped["checkpoint"]["verified"])
        self.assertIsNone(stopped["failure"])
        self.assertEqual(self.connection.execute("SELECT 1").fetchone()[0], 1)
        terminal = (self.root / "result.json").read_bytes()
        self.stop = StopControl()
        self.job = RetainedJob(self.connection, request_fixture(), job_root=self.root,
            attempt_id="b" * 32, action="resume", stop=self.stop)
        self.job.run_unit(self.unit)
        self.assertEqual(self.connection.execute("SELECT key FROM built_output ORDER BY key").fetchall(), [(1,), (2,)])
        self.assertEqual((self.root / "result.json").read_bytes(), terminal)
        self.assertTrue(self.job.diagnostics_complete)

    def test_native_interrupt_owned_deadline_is_unit_failure_not_stop(self):
        self.job.run_unit(self.unit)
        before = self.job.checkpoint()
        original = self.native_sql_error()
        clock = [100.0]
        connection = self.connection

        class CaptureHandler:
            handler = None
            def __getattr__(self, name):
                return getattr(connection, name)
            def set_progress_handler(self, callback, steps):
                self.handler = callback
                return connection.set_progress_handler(callback, steps)

        wrapped = CaptureHandler()
        self.job.connection = wrapped

        def interrupted(conn, budget):
            self.unit(conn, budget)
            clock[0] = budget["deadline_monotonic"] + 1
            self.assertEqual(wrapped.handler(), 1)
            raise original

        with patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(RebuildUnitExceeded) as caught:
                self.job.run_unit(interrupted)
        self.assertIs(caught.exception.__cause__, original)
        self.assertEqual(self.job.checkpoint(), before)
        self.assertFalse(self.stop.requested)
        self.assertFalse(self.connection.in_transaction)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM built_output").fetchone()[0], 1)

    def test_interrupt_requires_owned_intent_and_verified_recovery(self):
        for mode in ("unrequested", "other_error", "reload_failure", "rollback_failure"):
            with self.subTest(mode=mode):
                self.stop = StopControl()
                self.job = self.open_job()
                before = self.job.checkpoint()
                original = self.native_sql_error(11 if mode == "other_error" else 9)

                def interrupted(connection, budget):
                    self.unit(connection, budget)
                    if mode != "unrequested":
                        self.stop.request()
                    raise original

                connection = self.connection
                class FailedRollback:
                    def __getattr__(self, name):
                        return getattr(connection, name)
                    def execute(self, sql, *args):
                        if sql == "ROLLBACK":
                            raise sqlite3.DatabaseError("rollback unavailable")
                        return connection.execute(sql, *args)

                if mode == "rollback_failure":
                    self.job.connection = FailedRollback()
                with patch.object(self.job, "_load", side_effect=(
                        sqlite3.DatabaseError("reload unavailable") if mode == "reload_failure"
                        else self.job._load)):
                    with self.assertRaises(sqlite3.OperationalError) as caught:
                        self.job.run_unit(interrupted)
                self.assertIs(caught.exception, original)
                if mode in {"reload_failure", "rollback_failure"}:
                    self.assertFalse(self.job.checkpoint_verified)
                    self.assertFalse(self.job.diagnostics_complete)
                else:
                    self.assertEqual(self.job.checkpoint(), before)
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM built_output").fetchone()[0], 0)

    def test_output_and_checkpoint_survive_reopen_without_repeating_units(self) -> None:
        self.job.run_unit(self.unit)
        first = self.job.checkpoint()
        self.job = self.open_job()
        self.assertEqual(self.job.checkpoint(), first)
        self.job.run_unit(self.unit)
        self.assertEqual(self.job.checkpoint()["sequence"], 2)
        self.assertEqual(self.connection.execute("SELECT key FROM built_output ORDER BY key").fetchall(), [(1,), (2,)])
        self.job.emit("active", force=True)
        progress = loads_strict_json_object((self.root / "progress.json").read_bytes())
        self.assertEqual(validate_progress(progress)["checkpoint"]["sequence"], 2)

    def test_source_failure_rolls_back_output_and_retains_original_error(self) -> None:
        self.job.run_unit(self.unit)
        original = RuntimeError("private source contents must never enter readback")

        def failed(connection: sqlite3.Connection, budget: dict) -> dict:
            self.unit(connection, budget)
            raise original

        with self.assertRaises(RuntimeError) as caught:
            self.job.run_unit(failed)
        self.assertIs(caught.exception, original)
        self.assertEqual(self.job.checkpoint()["sequence"], 1)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM built_output").fetchone()[0], 1)
        result = self.job.result("failed", original)
        self.assertFalse(result["built"])
        self.assertNotIn("private source", (self.root / "result.json").read_text())
        self.assertEqual(validate_result(result)["failure"]["category"], "operation_error")

    def test_cooperative_stop_preserves_durable_work_and_does_not_claim_success(self) -> None:
        self.job.run_unit(self.unit)
        self.stop.request()
        with self.assertRaises(StopRequested):
            self.job.run_unit(self.unit)
        result = self.job.result("stopped")
        self.assertEqual(result["checkpoint"]["sequence"], 1)
        self.assertFalse(result["qualified"])
        self.assertEqual(result["status"], "stopped")

    def test_owned_sqlite_interrupt_rolls_back_only_current_unit(self) -> None:
        self.job.run_unit(self.unit)

        def stopped(connection: sqlite3.Connection, budget: dict) -> dict:
            self.unit(connection, budget)
            self.stop.request()
            connection.execute(
                "WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<100000) SELECT sum(x) FROM n"
            ).fetchone()
            raise AssertionError("SQLite cooperative stop not delivered")

        with self.assertRaises(StopRequested):
            self.job.run_unit(stopped)
        self.assertEqual(self.job.checkpoint()["sequence"], 1)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM built_output").fetchone()[0], 1)
        # Handler is removed before the next ordinary use; no cancellation leak.
        self.assertEqual(self.connection.execute("SELECT 1").fetchone()[0], 1)

    def test_changed_input_or_software_cannot_resume_same_job(self) -> None:
        self.job.run_unit(self.unit)
        for group, key in (("source", "database_sha256"), ("software", "native_sha256")):
            with self.subTest(group=group):
                request = request_fixture()
                request[group][key] = "f" * 64
                with self.assertRaises(RebuildContractError):
                    self.open_job(request)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM built_output").fetchone()[0], 1)

    def test_readback_failure_never_replaces_commit_or_source_error(self) -> None:
        with patch("research_core.retained_rebuild_job.atomic_snapshot", side_effect=OSError("private path")):
            self.job.run_unit(self.unit)
            self.assertEqual(self.job.checkpoint()["sequence"], 1)
            self.assertFalse(self.job.diagnostics_complete)
            original = ValueError("private content")
            with self.assertRaises(ValueError) as caught:
                self.job.run_unit(lambda _connection, _budget: (_ for _ in ()).throw(original))
            self.assertIs(caught.exception, original)
            result = self.job.result("failed", original)
            self.assertFalse(result["diagnostics_complete"])
            self.assertEqual(result["checkpoint"]["sequence"], 1)

    def test_invalid_observation_cannot_publish_partial_numeric_frame(self) -> None:
        work = {"unit": "bytes", "completed_units": 1, "total_units": 10,
                "pending_units": 9, "read_bytes": 6, "written_bytes": 6}
        self.job.observe(work)
        prior = dict(self.job._work)
        with patch("research_core.retained_rebuild_job.time.time_ns", side_effect=ValueError):
            self.job.observe({**work, "completed_units": 2})
        self.assertEqual(self.job._work, prior)
        self.job.observe({**work, "written_bytes": "private content"})
        self.assertEqual(self.job._work, prior)
        self.assertFalse(self.job.diagnostics_complete)

    def test_postcommit_observation_precedes_cadenced_snapshot_and_cannot_undo_commit(self) -> None:
        work = {"unit": "source_rows", "completed_units": 3, "total_units": 5,
                "pending_units": 2, "read_bytes": None, "written_bytes": None}
        self.job.run_unit(self.unit, observation=lambda: self.job.observe(work, stage="source_projection"))
        retained = validate_progress(loads_strict_json_object((self.root / "progress.json").read_bytes()))
        self.assertEqual(retained["work"], work)
        self.assertEqual(retained["stage"], "source_projection")
        self.assertEqual(retained["checkpoint"]["sequence"], 1)
        self.job.run_unit(self.unit, observation=lambda: (_ for _ in ()).throw(ValueError("private")))
        self.assertEqual(self.job.checkpoint()["sequence"], 2)
        self.assertFalse(self.job.diagnostics_complete)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM built_output").fetchone()[0], 2)

    def test_external_checkpoint_sequence_is_not_meaningful_work_or_unknown_outcome_proof(self) -> None:
        facts = dict(owner="verification", phase="qualification", completed_units=4,
                     completed_bytes=None, unit="compared_content_items")
        self.job.component_checkpoint(sequence=1, **facts)
        first_meaningful = self.job.meaningful_unix_ns
        self.job.component_checkpoint(sequence=2, **facts)
        self.assertEqual(self.job.meaningful_unix_ns, first_meaningful)
        # Existing inner completed work can advance while the outer file/cell/
        # edge count stays fixed. Merely discovering more frontier is not that.
        cases = [
            ("derive", {"phase": "derive_relation", "relation_fact_visits": 10, "relation_fact_visits_upper_bound": 20},
             "relation_fact_visits", "derived_source_facts"),
            ("derive", {"phase": "normalize_expected", "expected_normalized_rows": 10, "span_rows": 20},
             "expected_normalized_rows", "normalized_interval_rows"),
            ("timeline", {"timeline_phase": "endpoint", "endpoint_sources_complete": 10, "sources": 20},
             "endpoint_sources_complete", "checked_endpoint_sources"),
            ("graph", {"phase": "coverage", "edges_checked": 4, "incoming_edges": 8, "coverage_epochs_checked": 10},
             "coverage_epochs_checked", "checked_temporal_edges"),
            ("preservation", {"phase": "source", "cells": 4, "bytes": 10}, "bytes", "compared_scientific_cells"),
            ("preservation", {"phase": "target", "cells": 4, "foreign_keys": 10}, "foreign_keys", "compared_scientific_cells"),
            ("cas", {"phase": "hash", "hashed_files": 4, "expected_files": 8, "hashed_bytes": 10, "expected_bytes": 30},
             "hashed_bytes", "hashed_cas_files"),
            ("graph", {"phase": "walk", "objects": 8, "objects_checked": 4,
                       "last_object": {"kind": "blob", "checked_rows": 10, "total_rows": 30, "body_bytes": 4096}},
             "last_object", "checked_graph_objects"),
        ]
        sequence = 2
        for component, source, changed, unit in cases:
            with self.subTest(component=component, changed=changed):
                sequence += 1
                self.job.component_checkpoint(sequence=sequence, **{**facts, "unit": unit})
                work = {"unit": unit, "completed_units": 4, "total_units": None,
                        "pending_units": None, "read_bytes": None, "written_bytes": None}
                self.job.observe(work, qualification=project_qualification(component, source))
                before = self.job.meaningful_unix_ns
                sequence += 1
                self.job.component_checkpoint(sequence=sequence, **{**facts, "unit": unit})
                advanced = copy.deepcopy(source)
                if changed == "last_object":
                    advanced[changed]["checked_rows"] += 1
                else:
                    advanced[changed] += 1
                with patch("research_core.retained_rebuild_job.time.time_ns", return_value=before + 100):
                    self.job.observe(work, qualification=project_qualification(component, advanced))
                self.assertEqual(self.job.meaningful_unix_ns, before + 100)
        saved_context = copy.deepcopy(self.job._qualification)
        source = copy.deepcopy(advanced)
        source["objects"] += 1
        self.job.observe(work, qualification=project_qualification("graph", source))
        self.assertEqual(self.job.meaningful_unix_ns, before + 100)
        context = project_qualification("graph", source)
        self.job.observe(work, qualification=context)
        context["last_object"]["checked_rows"] = 29
        self.job.emit("active", force=True)
        observed = validate_progress(loads_strict_json_object((self.root / "progress.json").read_bytes()))
        self.assertEqual(observed["qualification"]["last_object"], saved_context["last_object"])
        self.assertIsNone(observed["work"]["total_units"])
        # Same-checkpoint diagnostic failure preserves the prior truthful frame;
        # a newer checkpoint without its observer must not inherit that context.
        with patch("research_core.retained_rebuild_job.time.time_ns", side_effect=RuntimeError("diagnostic clock")):
            self.job.observe(work, qualification=project_qualification("graph", source))
        self.job.emit("active", force=True)
        observed = validate_progress(loads_strict_json_object((self.root / "progress.json").read_bytes()))
        self.assertFalse(observed["diagnostics_complete"])
        self.assertIsNotNone(observed["qualification"])
        self.job.component_checkpoint(sequence=sequence + 1, **{**facts, "unit": unit})
        self.job.emit("active", force=True)
        observed = validate_progress(loads_strict_json_object((self.root / "progress.json").read_bytes()))
        self.assertIsNone(observed["qualification"])
        self.job.checkpoint_verified = False
        result = self.job.result("failed", RuntimeError("private"))
        self.assertFalse(result["checkpoint"]["verified"])
        self.assertIsNone(result["checkpoint"]["completed_bytes"])

    def test_capabilities_and_flags_cannot_fabricate_completed_result(self) -> None:
        with self.assertRaises(RebuildContractError):
            self.job.result("complete")
        result = self.job.result("stopped")
        with self.assertRaises(RebuildContractError):
            validate_result({**result, "qualified": True})
        request = request_fixture()
        request["resources"]["unit_target_ms"] = 30001
        with self.assertRaises(RebuildContractError):
            validate_request(request)

    def test_safe_native_sqlite_cause_preserves_codes_but_not_content(self) -> None:
        error = RuntimeError("sensitive prefix native SQLite step: code=11 extended=267 query=" + "b" * 64 + " secret suffix")
        safe = safe_failure(error)
        self.assertEqual(safe["sqlite_code"], 11)
        self.assertEqual(safe["sqlite_extended_code"], 267)
        self.assertEqual(safe["statement_sha256"], "b" * 64)
        self.assertEqual(set(safe), {"category", "sqlite_code", "sqlite_extended_code", "statement_sha256", "native_action", "causes"})
        self.assertEqual(request_digest(request_fixture()), request_digest(validate_request(request_fixture())))

    def test_typed_failure_frames_errno_and_native_reason_survive_result_readback(self) -> None:
        from research_core.retained_rebuild_native import sha256_step
        try:
            try:
                raise OSError(28, "private filesystem path")
            except OSError:
                sha256_step(None, b"bad private checkpoint", b"", False)
        except RebuildContractError as error:
            result = self.job.result("failed", error)
        retained = validate_result(loads_strict_json_object((self.root / "result.json").read_bytes()))
        self.assertEqual(retained, result)
        causes = retained["failure"]["causes"]
        self.assertEqual(causes[0]["reason"], "invalid_cursor")
        self.assertEqual(causes[0]["operation"], "sha256_step")
        self.assertEqual(causes[0]["frames"][-1]["module"], "research_core.retained_rebuild_native")
        self.assertEqual(causes[0]["frames"][-1]["function"], "sha256_step")
        self.assertEqual(causes[1]["errno"], 28)
        self.assertNotIn("private", (self.root / "result.json").read_text())
        native = RuntimeError("native operation=rebuild_reduce reason=invalid_checksum; private body")
        self.assertEqual(safe_failure(native)["causes"][0]["reason"], "invalid_checksum")
        unknown = RuntimeError("not a typed native failure private body")
        self.assertEqual(safe_failure(unknown)["causes"][0]["reason"], "unknown")

    def test_attempt_measurements_retain_commit_rollback_and_fresh_resume_baseline(self):
        self.job.set_stage("field_build")
        self.job.run_unit(self.unit)
        original = ValueError("private failure")
        with self.assertRaises(ValueError):
            self.job.run_unit(lambda _connection, _budget: (_ for _ in ()).throw(original))
        first = self.job.result("failed", original)
        retained = self.root / "attempt-results" / ("a" * 32 + ".json")
        self.assertEqual(validate_result(loads_strict_json_object(retained.read_bytes())), first)
        row = first["measurements"]["transactions"]["target"]
        self.assertEqual((row["calls"], row["committed"], row["rolled_back"], row["unknown"]), (2, 1, 1, 0))
        self.assertEqual((row["timed_calls"], row["commit_calls"], row["commit_timed_calls"]), (2, 1, 1))
        self.assertLessEqual(row["commit_elapsed_ns"], row["elapsed_ns"])
        self.assertIn("field_build", first["measurements"]["stages"])
        prior = retained.read_bytes()
        resumed = RetainedJob(self.connection, request_fixture(), job_root=self.root,
            attempt_id="b" * 32, action="resume", stop=StopControl())
        result = resumed.result("stopped")
        fresh = result["measurements"]["transactions"]["target"]
        self.assertEqual(fresh["calls"], 0)
        self.assertEqual(fresh["first_observed_checkpoint"]["checkpoint"]["sequence"], 1)
        self.assertNotIn("field_build", result["measurements"]["stages"])
        self.assertEqual(retained.read_bytes(), prior)
        self.assertTrue((self.root / "attempt-results" / ("b" * 32 + ".json")).is_file())
        # Qualification is another attempt, never an extension of a build's
        # measurement dictionary. This tests measurement lifetime only, not a
        # sealed target or execution of the scientific qualifier.
        qualifier = RetainedJob(self.connection, request_fixture(), job_root=self.root,
            attempt_id="c" * 32, action="qualify", stop=StopControl())
        self.assertIsNot(qualifier.measurements, self.job.measurements)
        self.assertEqual(set(qualifier.measurements.value["stages"]), {qualifier.state["phase"]})
        qualifier.set_stage("verify_graph_walk")
        separate = qualifier.result("stopped")
        self.assertEqual(set(separate["measurements"]["stages"]), {qualifier.state["phase"], "verify_graph_walk"})
        self.assertEqual(separate["measurements"]["transactions"]["target"]["calls"], 0)
        self.assertEqual(retained.read_bytes(), prior)

    def test_measurement_clock_recorder_and_sample_failure_preserve_primary_outcome(self):
        with patch("research_core.retained_rebuild_measurements._clock", side_effect=ValueError("private clock")):
            self.job.run_unit(self.unit)
        self.assertEqual(self.job.checkpoint()["sequence"], 1)
        original = ValueError("original source error")
        with patch.object(self.job.measurements, "event", side_effect=RuntimeError("private recorder")):
            with self.assertRaises(ValueError) as caught:
                self.job.run_unit(lambda _connection, _budget: (_ for _ in ()).throw(original))
        self.assertIs(caught.exception, original)
        with patch.object(self.job.measurements, "snapshot", side_effect=OSError("private sample")):
            result = self.job.result("failed", original)
        self.assertFalse(result["diagnostics_complete"])
        self.assertFalse(result["measurements"]["complete"])
        self.assertIsNone(result["measurements"]["elapsed_ns"])
        self.assertEqual(self.connection.execute("SELECT count(*) FROM built_output").fetchone()[0], 1)

    def test_commit_exception_is_unknown_and_reset_work_is_not_summed(self):
        connection = self.connection
        original = sqlite3.OperationalError("private exceptional commit")
        class ExceptionalCommit:
            def __getattr__(self, name):
                return getattr(connection, name)
            def execute(self, statement, *args):
                result = connection.execute(statement, *args)
                if statement == "COMMIT":
                    raise original
                return result
        self.job.connection = ExceptionalCommit()
        with self.assertRaises(sqlite3.OperationalError) as caught:
            self.job.run_unit(self.unit)
        self.assertIs(caught.exception, original)
        # Actual durable reread sees the commit, but a timing observer cannot
        # turn an exceptional COMMIT into an observed successful one.
        self.assertEqual(self.job.checkpoint()["sequence"], 1)
        for completed in (9, 2):
            self.job.observe({"unit": "closure_rows", "completed_units": completed, "total_units": None,
                "pending_units": None, "read_bytes": None, "written_bytes": None}, stage="facts")
        result = self.job.result("failed", original)
        row = result["measurements"]["transactions"]["target"]
        self.assertEqual((row["committed"], row["rolled_back"], row["unknown"]), (0, 0, 1))
        facts = result["measurements"]["stages"]["facts"]
        self.assertEqual(facts["first_work"]["completed_units"], 9)
        self.assertEqual(facts["last_work"]["completed_units"], 2)
        self.assertIsNone(facts["last_work"]["total_units"])
        # Extraction has a different authoritative connection. Even if its
        # COMMIT callback's timing fails, the previous read is no longer a
        # verified latest checkpoint until the actual owner is read again.
        self.job.component_checkpoint(owner="extraction", sequence=4, phase="authentication",
            completed_units=7, completed_bytes=11, unit="journal_rows")
        self.job.measure_transaction("extraction", "begin")
        with patch.object(self.job.measurements, "event", side_effect=ValueError("private clock")):
            self.job.measure_transaction("extraction", "commit_start")
        self.assertFalse(self.job.checkpoint()["verified"])
        self.assertFalse(self.job.measurements.complete)
        self.job.measure_transaction("extraction", "end")
        self.assertIsNone(result["measurements"]["transactions"]["extraction"]["first_observed_checkpoint"])
        self.job.component_checkpoint(owner="extraction", sequence=5, phase="authentication",
            completed_units=8, completed_bytes=12, unit="journal_rows")
        self.assertTrue(self.job.checkpoint()["verified"])
        endpoints = self.job.measurement_snapshot()["transactions"]["extraction"]
        self.assertEqual(endpoints["first_observed_checkpoint"]["checkpoint"]["sequence"], 4)
        self.assertEqual(endpoints["last_observed_checkpoint"]["checkpoint"]["sequence"], 5)

    def test_construction_observation_is_atomic_and_bound_to_exact_durable_checkpoint(self):
        def operation(connection, budget):
            return {**self.unit(connection, budget), "phase": "ordinary_build"}
        self.job.run_unit(operation)
        context = construction_fixture()
        work = {"unit": "closure_rows", "completed_units": 3, "total_units": 8,
                "pending_units": 5, "read_bytes": 12, "written_bytes": 9}
        self.job.observe(work, stage="run_merge", construction=context)
        self.job.emit("active", force=True)
        first = loads_strict_json_object((self.root / "progress.json").read_bytes())
        self.assertEqual(validate_progress(first)["construction"], context)
        # Caller mutation cannot change the retained snapshot.
        context["fields_completed"] = 10
        self.assertEqual(first["construction"]["fields_completed"], 2)
        newer = {**work, "completed_units": 4, "pending_units": 4}
        self.job.observe(newer, construction={**context, "fields_total": 1})
        self.assertEqual(self.job._work, work)
        self.assertEqual(self.job._construction["fields_completed"], 2)
        self.assertFalse(self.job.diagnostics_complete)
        with patch("research_core.retained_rebuild_job.time.time_ns", side_effect=OSError("private")):
            self.job.observe(newer, construction=context)
        self.assertEqual(self.job._work, work)
        self.assertEqual(self.job._construction["fields_completed"], 2)
        # A genuine later commit with a broken observer must not borrow the old
        # field/merge position and claim it describes the new durable prefix.
        def broken():
            raise RuntimeError("private diagnostic failure")
        self.job.run_unit(operation, observation=broken)
        self.job.emit("active", force=True)
        later = loads_strict_json_object((self.root / "progress.json").read_bytes())
        self.assertGreater(later["checkpoint"]["sequence"], first["checkpoint"]["sequence"])
        self.assertIsNone(later["construction"])
        self.job.observe(newer, construction=context)
        self.job.checkpoint_verified = False
        self.job.emit("active", force=True)
        self.assertIsNone(loads_strict_json_object((self.root / "progress.json").read_bytes())["construction"])
        self.job.checkpoint_verified = True
        self.job.observe(newer)  # Non-construction owner clears context.
        self.job.emit("active", force=True)
        self.assertIsNone(loads_strict_json_object((self.root / "progress.json").read_bytes())["construction"])
        malformed = copy.deepcopy(first)
        for difference in ({"owner": "extraction"}, {"verified": False}, {"phase": "source_extraction"}):
            malformed["checkpoint"] = {**first["checkpoint"], **difference}
            with self.assertRaises(RebuildContractError):
                validate_progress(malformed)
        missing = {key: value for key, value in first.items() if key != "construction"}
        with self.assertRaises(RebuildContractError):
            validate_progress(missing)
        # New nested context is owned by the observation, not caller buffers.
        nested = {**construction_fixture(), "phase": "facts", "current_field": None,
                  "input_rows": {"completed": 3, "total": 7}, "joined_lifetimes": 91}
        self.job.observe(newer, construction=nested)
        nested["input_rows"]["completed"] = 7
        self.assertEqual(self.job._construction["input_rows"]["completed"], 3)
        # Cleanup describes a separate closure checkpoint, not construction.
        def closure(connection, budget):
            return {**self.unit(connection, budget), "phase": "closure"}
        self.job.run_unit(closure)
        cleanup = {"completed_tables": 2, "total_tables": 16}
        self.job.observe(work, stage="build_cleanup", cleanup=cleanup)
        self.job.emit("active", force=True)
        observed = validate_progress(loads_strict_json_object((self.root / "progress.json").read_bytes()))
        self.assertEqual(observed["cleanup"], cleanup)
        self.assertIsNone(observed["construction"])
        # Additive reader accepts old records with no cleanup member.
        validate_progress({key: value for key, value in observed.items() if key != "cleanup"})
        self.job.observe(newer, cleanup={"completed_tables": 17, "total_tables": 16})
        self.assertEqual(self.job._cleanup, cleanup)
        self.assertFalse(self.job.diagnostics_complete)
        self.job.run_unit(closure, observation=broken)
        self.job.emit("active", force=True)
        self.assertIsNone(loads_strict_json_object((self.root / "progress.json").read_bytes())["cleanup"])
        for changes in ({"phase": "ordinary_build"}, {"checkpoint": {**observed["checkpoint"], "verified": False}},
                        {"cleanup": {"completed_tables": True, "total_tables": 16}},
                        {"cleanup": {**cleanup, "table_name": "private"}}):
            with self.subTest(changes=changes), self.assertRaises(RebuildContractError):
                validate_progress({**observed, **changes})

    def test_maximal_measurements_and_failure_fit_closed_readback(self):
        self.job.run_unit(self.unit)
        result = self.job.result("failed", ValueError("private"))
        measure = result["measurements"]
        maximum = (1 << 63) - 1
        measure["bulk"] = {"runs": {name: maximum for name in BULK_RUN_COUNTERS},
                           "native": {name: maximum for name in BULK_NATIVE_COUNTERS}}
        endpoint = {"unit": max(WORK_UNITS, key=len), "completed_units": maximum, "total_units": maximum}
        phase = {"calls": maximum, "timed_calls": maximum, "elapsed_ns": maximum,
            "max_ns": maximum, "wall_ns": maximum, "entries": maximum,
            "first_work": endpoint, "last_work": endpoint}
        measure["stages"] = {name: copy.deepcopy(phase) for name in STAGES}
        for name in MEASUREMENT_OWNERS:
            row = measure["transactions"][name]
            for key in row:
                if key not in ("first_observed_checkpoint", "last_observed_checkpoint"):
                    row[key] = maximum
            row.update(rolled_back=0, unknown=0)
            checkpoint = {"owner": name, "sequence": maximum, "phase": "qualification",
                "completed_units": maximum, "completed_bytes": maximum, "verified": True}
            row.update(first_observed_checkpoint={"checkpoint": checkpoint, "unit": endpoint["unit"]},
                last_observed_checkpoint={"checkpoint": checkpoint, "unit": endpoint["unit"]})
        frame = {"module": "research_core." + "m" * (128 - len("research_core.")),
            "function": "f" * 128, "line": maximum}
        cause = {"type": "T" * 128, "errno": maximum, "reason": "unsupported_operation",
            "operation": "retained_checkpoint", "frames": [copy.deepcopy(frame) for _ in range(8)]}
        result["failure"]["causes"] = [copy.deepcopy(cause) for _ in range(8)]
        encoded = canonical_json_bytes(result)
        self.assertLessEqual(len(encoded), MAX_RESULT_BYTES)
        self.assertEqual(validate_result(loads_strict_json_object(encoded)), result)
        progress = loads_strict_json_object((self.root / "progress.json").read_bytes())
        progress.update(measurements=measure, failure=result["failure"])
        raw = canonical_json_bytes(progress)
        self.assertLessEqual(len(raw), MAX_PROGRESS_BYTES)
        self.assertEqual(validate_progress(loads_strict_json_object(raw)), progress)
        # The privileged reader executes the authenticated contract without __file__.
        from research_core import retained_rebuild_contract as contract
        path = Path(contract.__file__).resolve()
        namespace = {"__name__": "research_core._measurement_reader", "__package__": "research_core"}
        exec(compile(path.read_bytes(), str(path), "exec"), namespace)
        self.assertEqual(namespace["validate_result"](loads_strict_json_object(encoded)), result)
        # Exact source-bound loader, with every reachable assembly/role context
        # and maximum-width public counters alongside the full timing/failure
        # envelope. No source IDs or impossible simultaneous field/role labels.
        for phase in CONSTRUCTION_PHASES:
            roles = CONSTRUCTION_ORDINARY_ROLES if phase == "ordinary_pages" else (None,)
            for role in roles:
                context = {**construction_fixture(), "phase": phase, "ordinary_role": role,
                    "fields_completed": maximum, "fields_total": maximum,
                    "current_field": "relationships" if phase == "fields" else None,
                    "merge_pass": maximum, "completed_groups": maximum, "groups_total": maximum,
                    "temporal_height": maximum if phase == "temporal_pages" else None,
                    "history_cut": maximum if phase == "temporal_pages" else None,
                    "history_horizon": maximum if phase in ("temporal_pages", "selection_lifetimes", "temporal_union") else None}
                if phase in ("facts", "selection_lifetimes"):
                    context["input_rows"] = {"completed": maximum, "total": maximum}
                if phase == "facts":
                    context["joined_lifetimes"] = maximum
                if phase == "selection_lifetimes":
                    context["selection"] = {"phase": "Resolve", "sources_resolved": maximum,
                        "memberships_processed": maximum, "old_memberships_remaining": maximum,
                        "new_memberships": maximum, "catalog_finished": True}
                if phase == "temporal_pages":
                    context["temporal"] = {"phase": "Close", "rows_processed": maximum,
                        "repair_epochs_checked": maximum, "expanded_epochs": maximum,
                        "sealing": True, "event_input_exhausted": True,
                        "closing": {"physical_rows": maximum, "live_rows": maximum}, "window": {"live_rows": maximum}}
                broad_phase = construction_checkpoint_phase(phase)
                progress.update(phase=broad_phase, construction=context,
                    checkpoint={**progress["checkpoint"], "owner": "target", "phase": broad_phase, "verified": True})
                raw = canonical_json_bytes(progress)
                self.assertLessEqual(len(raw), MAX_PROGRESS_BYTES)
                decoded = loads_strict_json_object(raw)
                self.assertEqual(validate_progress(decoded), progress)
                self.assertEqual(namespace["validate_progress"](decoded), progress)
        progress.update(phase="closure", construction=None, cleanup={"completed_tables": maximum, "total_tables": maximum},
            checkpoint={**progress["checkpoint"], "phase": "closure"})
        raw = canonical_json_bytes(progress)
        self.assertLessEqual(len(raw), MAX_PROGRESS_BYTES)
        self.assertEqual(namespace["validate_progress"](loads_strict_json_object(raw)), progress)
        # execute dispatches exactly one action and every RetainedJob (including
        # EvaluationJob) creates fresh AttemptMeasurements. A qualifier cannot
        # inherit the preceding build/seal stages. Include ALL possible initial
        # durable PHASES plus every verify_* stage: a conservative superset of
        # one qualifier attempt, not a lowered counter or omitted diagnostic.
        # The stronger all-stage stress cases above remain unchanged.
        qualifier_stages = {name for name in STAGES if name in PHASES or name.startswith("verify_")}
        qualifier_measure = copy.deepcopy(measure)
        qualifier_measure["complete"] = False  # Longest boolean encoding too.
        qualifier_measure["stages"] = {name: copy.deepcopy(measure["stages"][name]) for name in qualifier_stages}
        for key in ("elapsed_ns", "process_cpu_ns", "process_peak_rss_bytes"):
            qualifier_measure[key] = maximum
        qualifier_measure["storage"] = {key: maximum for key in qualifier_measure["storage"]}
        progress.update(action="qualify", stage=max(qualifier_stages, key=len), measurements=qualifier_measure,
            diagnostics_complete=False,
            observation_sequence=maximum, observed_unix_ns=maximum, meaningful_unix_ns=maximum,
            checkpoint={"owner": "verification", "sequence": maximum, "phase": "qualification",
                "completed_units": maximum, "completed_bytes": maximum, "verified": True},
            work={**endpoint, "pending_units": 0, "read_bytes": maximum, "written_bytes": maximum},
            recovery={"replay_units": None, "unit_target_ms": 30_000, "stop_timeout_seconds": 60})
        # Every reachable qualifier context retains maximum-width counters,
        # local extents, and the same full failure detail under the fixed bound.
        for component, phases in QUALIFICATION_PHASES.items():
            for phase_name in phases:
                context = {"component": component, "phase": phase_name,
                           **{name: maximum for name in QUALIFICATION_NUMBERS[component]}}
                if component == "graph":
                    context.update(discovered_pending=0, last_object=None, coverage=None)
                    if phase_name in POSTING_GRAPH_PHASES:
                        context.update(posting_rows_checked=maximum, posting_rows_total=maximum)
                    elif phase_name == "walk":
                        context["last_object"] = {"kind": "temporal_page", "checked_rows": maximum,
                                                  "total_rows": maximum, "body_bytes": maximum}
                    elif phase_name == "coverage":
                        context["coverage"] = {"start_cut": maximum, "checked_until_cut": maximum, "end_cut": maximum}
                elif component == "preservation":
                    context["cell"] = {name: maximum for name in ("column_index", "byte_offset", "cell_bytes", "fk_index")}
                progress.update(phase="qualification", construction=None, cleanup=None, qualification=context,
                    checkpoint={**progress["checkpoint"], "owner": "verification", "phase": "qualification", "verified": True})
                raw = canonical_json_bytes(progress)
                self.assertLessEqual(len(raw), MAX_PROGRESS_BYTES)
                self.assertEqual(namespace["validate_progress"](loads_strict_json_object(raw)), progress)
                self.assertEqual(validate_progress(loads_strict_json_object(raw)), progress)

    def test_bulk_measurement_reader_is_bounded_best_effort_and_never_checkpoint_authority(self):
        supplied = {"runs": {name: 7 for name in BULK_RUN_COUNTERS}, "native": None}
        measurements = self.job.measurements
        measurements.bulk_reader = lambda: supplied
        self.job.run_unit(self.unit)
        expected = copy.deepcopy(self.job.measurement_snapshot()["bulk"])
        self.assertEqual(expected, supplied)
        # Diagnostic snapshot owns its own values, not the producer's buffers.
        supplied["runs"]["run_bytes_produced"] = 9
        self.assertEqual(measurements.value["bulk"], expected)
        before = self.job.state["sequence"]
        with patch.object(measurements, "bulk_reader", side_effect=OSError("private content")):
            self.job.run_unit(self.unit)
            failed = self.job.measurement_snapshot()
        self.assertEqual(self.job.state["sequence"], before + 1)
        self.assertFalse(failed["complete"])
        self.assertEqual(failed["bulk"], expected)
        measurements.bulk_reader = lambda: supplied
        measurements.freeze_bulk()
        self.assertIsNone(measurements.bulk_reader)
        self.assertEqual(measurements.value["bulk"]["runs"]["run_bytes_produced"], 9)
        from research_core.retained_rebuild_contract import validate_bulk_measurements
        for malformed in ({"runs": None, "native": None},
                {**expected, "runs": {**expected["runs"], "path": "private"}},
                {**expected, "native": {name: True for name in BULK_NATIVE_COUNTERS}}):
            with self.assertRaises(RebuildContractError):
                validate_bulk_measurements(malformed)

    def test_measurement_storage_is_fixed_path_sample_and_malformed_data_fails_closed(self):
        from research_core.retained_rebuild_contract import validate_measurements
        workspace = self.root / "workspace"
        workspace.mkdir()
        (workspace / "workspace.sqlite3").write_bytes(b"x" * 31)
        (workspace / "workspace.sqlite3-wal").write_bytes(b"y" * 7)
        (self.root / "unrelated-run").write_bytes(b"z" * 100)
        with patch.object(Path, "rglob", side_effect=AssertionError("no recursive sampling")):
            measured = self.job.measurement_snapshot()
        self.assertEqual(measured["storage"]["known_files_bytes"], 38)
        self.assertEqual(measured["storage"]["known_files_peak_bytes"], 38)
        (workspace / "workspace.sqlite3-wal").unlink()
        smaller = self.job.measurement_snapshot()
        self.assertEqual(smaller["storage"]["known_files_bytes"], 31)
        self.assertEqual(smaller["storage"]["known_files_peak_bytes"], 38)
        for malformed in ({**smaller, "elapsed_ns": -1},
                {**smaller, "stages": {"unowned": {}}},
                {**smaller, "storage": {**smaller["storage"], "samples": 0}},
                {**smaller, "storage": {**smaller["storage"], "known_files_peak_bytes": 0}}):
            with self.assertRaises(RebuildContractError):
                validate_measurements(malformed)
        missing_timing = copy.deepcopy(smaller)
        missing_timing["transactions"]["target"].update(calls=1, committed=1, commit_calls=1)
        with self.assertRaises(RebuildContractError):
            validate_measurements(missing_timing)
        with patch("research_core.retained_rebuild_measurements.shutil.disk_usage", side_effect=OSError("private")):
            failed = self.job.measurement_snapshot()
        self.assertFalse(failed["complete"])
        self.assertEqual(failed["storage"]["known_files_peak_bytes"], 38)


if __name__ == "__main__":
    unittest.main()
