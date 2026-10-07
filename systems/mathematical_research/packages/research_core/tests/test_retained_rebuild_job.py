"""Targeted retained-job guards; execution belongs to RH staging."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research_core.json_support import loads_strict_json_object
from research_core.retained_rebuild_contract import (
    REQUEST_SCHEMA, RebuildContractError, request_digest, safe_failure,
    validate_progress, validate_request, validate_result,
)
from research_core.retained_rebuild_job import RetainedJob, StopControl, StopRequested


def request_fixture() -> dict:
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
                     "projection_digest": "9" * 64, "algorithm_id": "native-bulk-v1",
                     "filesystem_capability_sha256": "a" * 64},
        "resources": {"workers": 2, "memory_bytes": 8 * 1024 * 1024,
                      "disk_reserve_bytes": 1024, "unit_target_ms": 30_000,
                      "stop_timeout_seconds": 60},
    }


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


if __name__ == "__main__":
    unittest.main()
