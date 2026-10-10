"""Command/control guards, not a replacement for the loaded lifecycle fixture."""

import unittest
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
import signal
import sqlite3
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

from research_core.retained_rebuild import _close_component, capabilities
from research_core import retained_rebuild as command
from research_core.retained_rebuild_job import RebuildUnitExceeded, StopControl, StopRequested
from research_core.retained_rebuild_measurements import AttemptMeasurements
from test_retained_rebuild_job import request_fixture


class RetainedCommandTests(unittest.TestCase):
    def test_extraction_closure_uses_owned_totals(self):
        from research_core.owner_content_projection import SEARCH_FIELDS
        job = Mock(diagnostics_complete=True)
        progress = {"phase": "outputs", "source_phase": "complete", "source_complete": True,
            "source_rows": 91, "physical_sources": 7, "checkpoint_sequence": 51, "bytes": 100,
            "prepared_chunks": 39, "outputs_checked": 28, "fields_checked": 11,
            "authentication_bytes": 10, "prepared_raw_bytes": 20, "capture_bytes_completed": 3,
            "prepared_folded_bytes": 17, "diagnostics_complete": True}
        command._extraction_observation(job, progress)
        work = job.observe.call_args.args[0]
        self.assertEqual((work["unit"], work["completed_units"], work["total_units"], work["pending_units"]),
                         ("prepared_chunks", 28, 39, 11))
        progress["phase"] = "fields"
        command._extraction_observation(job, progress)
        work = job.observe.call_args.args[0]
        self.assertEqual((work["unit"], work["completed_units"], work["total_units"]),
                         ("source_fields", 11, 7 * len(SEARCH_FIELDS)))
        self.assertNotEqual(work["total_units"], progress["source_rows"] * len(SEARCH_FIELDS))
        progress["source_complete"] = False
        command._extraction_observation(job, progress)
        self.assertIsNone(job.observe.call_args.args[0]["total_units"])

    def test_verification_measurements_surround_actual_commit_and_exception_is_unknown(self):
        from research_core import retained_rebuild_extraction as extraction
        from research_core import retained_rebuild_qualification as qualification
        from research_core import retained_rebuild_execution as execution
        for mode in ("complete", "unknown_commit", "graph_elapsed", "input_elapsed", "graph_stop", "input_stop", "graph_sql_error",
                     "prefix_elapsed", "prefix_stop", "prefix_sql_error", "native_stop", "native_elapsed",
                     "native_unrequested", "native_noninterrupt_stop", "native_rollback_failure", "direct_unrequested"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                root = Path(directory)
                failed_commit = mode == "unknown_commit"
                failed_unit = (mode in {"input_elapsed", "input_stop", "graph_sql_error", "prefix_sql_error", "direct_unrequested"}
                               or mode.startswith("native_"))
                clock = [100.0]
                stack.enter_context(patch.object(command.time, "monotonic", side_effect=lambda: clock[0]))
                original = sqlite3.OperationalError("private commit outcome")
                if mode.startswith("native_"):
                    code = 11 if mode == "native_noninterrupt_stop" else 9
                    original = sqlite3.OperationalError("native operation=rebuild_reduce reason=unknown; "
                        f"native SQLite step: code={code} extended={code} query=" + "b" * 64)
                    original.sqlite_errorcode = sqlite3.SQLITE_ERROR
                elif mode == "direct_unrequested":
                    original.sqlite_errorcode = sqlite3.SQLITE_INTERRUPT
                class Verifier(sqlite3.Connection):
                    callback = None
                    def set_progress_handler(self, callback, steps):
                        self.callback = callback
                        return super().set_progress_handler(callback, steps)
                    def execute(self, statement, *args):
                        if statement == "ROLLBACK" and mode == "native_rollback_failure":
                            raise sqlite3.DatabaseError("rollback unavailable")
                        result = super().execute(statement, *args)
                        if statement == "COMMIT" and failed_commit:
                            raise original
                        return result
                verifier = sqlite3.connect(root / "verification.sqlite3", isolation_level=None, factory=Verifier)
                verifier.execute("CREATE TABLE done (n INTEGER)")
                target = sqlite3.connect(":memory:", isolation_level=None)
                stack.callback(target.close)
                target.execute("CREATE TABLE rhx_store_profile (singleton INTEGER, witness_json TEXT)")
                target.execute("INSERT INTO rhx_store_profile VALUES(1,'{}')")
                source = sqlite3.connect(":memory:", isolation_level=None)
                request = request_fixture()
                request["resources"]["unit_target_ms"] = 1000
                measured = AttemptMeasurements(root)
                job = SimpleNamespace(connection=target, request=request, request_sha256="a" * 64,
                    state={"built": True, "completion": {"target_commit": 18}, "components": {
                        "closure": {"descriptor": {}}, "source": {"frozen": {"closure_sha256": "b" * 64}}}},
                    stop=StopControl(), diagnostics_complete=True, checkpoint_verified=True,
                    measure_transaction=lambda owner, event: measured.event(owner, event, "verify_input"))
                layout = SimpleNamespace(root=root, work=root, workspace=SimpleNamespace(root=root, root_identity="fixture"),
                    require_disk_headroom=lambda _request: None)
                def step(_budget, *, graph_completion, input_completion):
                    self.assertTrue(verifier.in_transaction)
                    if mode.startswith("native_") or mode == "direct_unrequested":
                        verifier.execute("INSERT INTO done VALUES(1)")
                        if mode.endswith("stop") or mode == "native_rollback_failure":
                            job.stop.request()
                        elif mode == "native_elapsed":
                            clock[0] = 102.0
                            self.assertEqual(verifier.callback(), 1)
                        raise original
                    context = (graph_completion() if mode.startswith("graph_") else
                               input_completion() if mode.startswith("prefix_") else nullcontext())
                    with context:
                        if mode not in {"complete", "unknown_commit"}:
                            if mode.endswith("stop"):
                                job.stop.requested = True
                            else:
                                clock[0] = 102.0  # Same one-second target, no sleep.
                            # A real SQLite progress callback distinguishes the
                            # admitted graph/prefix from source authentication.
                            verifier.execute("WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM n WHERE x<2500) SELECT sum(x) FROM n").fetchone()
                        verifier.execute("INSERT INTO done VALUES(1)")
                        if mode in {"graph_sql_error", "prefix_sql_error"}:
                            verifier.execute("INSERT INTO absent_fixture_table VALUES(1)")
                    if mode in {"graph_elapsed", "graph_stop", "prefix_elapsed", "prefix_stop"}:
                        self.assertEqual(verifier.callback(), 1)  # Mask restored.
                    return {"qualification_complete": mode not in {"graph_stop", "prefix_stop"}, "qualification_sha256": "c" * 64}
                qualifier = SimpleNamespace(step=step)
                # This fixture owns transaction behavior. Publisher custody has
                # its own real execution-binding tests; this is not a completion.
                stack.enter_context(patch.object(execution, "verify_completion_execution"))
                for name in ("verify_sealed", "read_bound_manifest", "read_filesystem_capability", "attach", "bridge_for", "NativeIndex"):
                    stack.enter_context(patch.object(command, name, return_value=None))
                stack.enter_context(patch.object(extraction, "verify_frozen", return_value=nullcontext(object())))
                stack.enter_context(patch.object(command.schema, "open_immutable_snapshot_connection", return_value=source))
                stack.enter_context(patch.object(command, "connect_working", return_value=verifier))
                stack.enter_context(patch.object(qualification.RetainedQualification, "open", return_value=qualifier))
                observed = stack.enter_context(patch.object(command, "_qualification_observation",
                    side_effect=lambda *_args: self.assertFalse(verifier.in_transaction)))
                if failed_commit:
                    with self.assertRaises(sqlite3.OperationalError) as caught:
                        command._qualify(job, layout)
                    self.assertIs(caught.exception, original)
                    self.assertFalse(job.checkpoint_verified)
                    observed.assert_not_called()
                elif failed_unit:
                    error_type = {"input_elapsed": RebuildUnitExceeded, "input_stop": StopRequested,
                                  "native_elapsed": RebuildUnitExceeded, "native_stop": StopRequested}.get(mode, sqlite3.OperationalError)
                    with self.assertRaises(error_type) as caught:
                        command._qualify(job, layout)
                    if mode.startswith("native_") or mode == "direct_unrequested":
                        if error_type is sqlite3.OperationalError:
                            self.assertIs(caught.exception, original)
                        else:
                            self.assertIs(caught.exception.__cause__, original)
                        self.assertEqual(job.checkpoint_verified, mode != "native_rollback_failure")
                    observed.assert_not_called()
                    self.assertNotIn("qualified", job.state)
                    check = sqlite3.connect(root / "verification.sqlite3")
                    try:
                        self.assertEqual(check.execute("SELECT COUNT(*) FROM done").fetchone()[0], 0)
                    finally:
                        check.close()
                elif mode in {"graph_stop", "prefix_stop"}:
                    with self.assertRaises(StopRequested):
                        command._qualify(job, layout)
                    observed.assert_called_once()
                    self.assertNotIn("qualified", job.state)
                    check = sqlite3.connect(root / "verification.sqlite3")
                    try:
                        self.assertEqual(check.execute("SELECT COUNT(*) FROM done").fetchone()[0], 1)
                    finally:
                        check.close()
                else:
                    command._qualify(job, layout)
                    observed.assert_called_once()
                    self.assertTrue(job.state["qualified"])
                row = measured.snapshot()["transactions"]["verification"]
                self.assertEqual(row["calls"], 1)
                self.assertEqual(row["committed"], int(not failed_commit and not failed_unit))
                self.assertEqual(row["unknown"], int(failed_commit or mode == "native_rollback_failure"))
                self.assertEqual(row["rolled_back"], int(failed_unit and mode != "native_rollback_failure"))

    def test_shared_stop_survives_nested_handler_handoff_and_prevents_qualification(self):
        from research_core import retained_rebuild_execution as execution
        stop = StopControl()
        original = signal.getsignal(signal.SIGTERM)
        with stop.installed():
            outer = signal.getsignal(signal.SIGTERM)
            with stop.installed():
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            self.assertIs(signal.getsignal(signal.SIGTERM), outer)
            self.assertTrue(stop.requested)
        self.assertIs(signal.getsignal(signal.SIGTERM), original)
        self.assertTrue(stop.requested)
        connection = Mock()
        layout = Mock()
        layout.workspace.database.stat.return_value = SimpleNamespace(st_mode=0o600)
        job = Mock(connection=connection, stop=stop)
        job.result.side_effect = lambda status: {"status": status}

        @contextmanager
        def held(_layout, _request, shared):
            self.assertIs(shared, stop)
            with shared.installed():
                yield

        with patch.object(execution, "require_execution_binding"), \
                patch.object(execution, "prepare_execution", return_value=None), \
                patch.object(execution, "bind_execution"), \
                patch.object(command, "read_request", return_value={}), \
                patch.object(command.JobLayout, "open", return_value=layout), \
                patch.object(command, "held_attempt", held), \
                patch.object(command, "open_target", return_value=connection), \
                patch.object(command, "RetainedJob", return_value=job) as owner, \
                patch.object(command, "_qualify") as qualify:
            self.assertEqual(command.execute("qualify", Path("request"), Path("state"), "a" * 32,
                                            stop=stop), {"status": "stopped"})
        self.assertIs(owner.call_args.kwargs["stop"], stop)
        qualify.assert_not_called()
        self.assertTrue(stop.requested)

    def test_capability_report_does_not_self_qualify_or_advertise_capture(self):
        value = capabilities()
        from research_core.owner_content_projection import projection_profile_digest
        self.assertEqual(value["projection_digest"], projection_profile_digest())
        self.assertFalse(value["runtime_qualified"])
        self.assertIsNone(value["qualification_evidence"])
        self.assertEqual(value["actions"], ["build", "resume", "seal", "qualify"])
        self.assertIn("actual_reader_progress", value["required_evidence"])
        self.assertIn("representative_scale_feasibility", value["required_evidence"])

    def test_secondary_close_failure_does_not_replace_primary_source_failure(self):
        class Component:
            def close(self):
                raise OSError("private close detail")
        class Job:
            diagnostics_complete = True
        job = Job()
        original = ValueError("original scientific failure")
        try:
            try:
                raise original
            finally:
                _close_component(Component(), job)
        except ValueError as error:
            self.assertIs(error, original)
        self.assertFalse(job.diagnostics_complete)
        with self.assertRaises(OSError):
            _close_component(Component(), job)
