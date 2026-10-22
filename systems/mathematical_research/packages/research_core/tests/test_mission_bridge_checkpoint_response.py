from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import signal
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_rh_mission_cli import TOOL, _bridge_request, _epoch_projection, _orientation_result, _request
from research_core.observability import (
    CaptureWorkspaceObserver, EventKind, ObservationEnvironment, ObservationLevel,
    emit_event_safely,
)
from research_core.workspace_store import (
    CheckpointSourceHandoffResult, WorkspaceCheckpointSource, _issue_writer_lease,
)


INCIDENT_CHECKPOINT_ID = (
    "checkpoint:fixture-e3ad03c1bf4f16c0"
)


def _handoff(checkpoint_id, *, status="published", reason=None, teardown=False):
    lease = _issue_writer_lease(project_id="project.rh", epoch=3, owner="fixture")
    source = None
    if status == "published":
        source = WorkspaceCheckpointSource(
            path=Path("unused-source.sqlite3"), state="latest_unclaimed", claim_id=None,
            mission_id="mission.1", checkpoint_id=checkpoint_id, checkpoint_sha256="a" * 64,
            checkpoint_project_commit=17, project_id="project.rh", source_root_identity="b" * 64,
            canonical_authority_digest="c" * 64, prior_writer_epoch=2, prior_writer_owner="fixture",
            project_commit=17, root_digest="d" * 64, transition_head_digest=None,
            schema_version=12, operating_mode="direct_mission", root_digest_version=6,
            migration_digest="e" * 64, schema_object_digest="f" * 64, byte_length=4096,
            source_incarnation="1" * 64, database_sha256="2" * 64,
        )
    skipped = status == "snapshot_skipped_writer_preserved"
    return CheckpointSourceHandoffResult(
        status=status, checkpoint_completed=True, source=source,
        successor_lease=None if skipped else lease, preserved_lease=lease if skipped else None,
        database_bytes=4096, handoff_elapsed_ms=7,
        capture_failure_code=reason, capture_failure_message="fixture" if reason else None,
        operation_failure_code="checkpoint_source_lock_unsafe" if teardown else None,
        operation_failure_message="fixture" if teardown else None,
    )


class MissionBridgeCheckpointResponseTests(unittest.TestCase):
    def test_setup_binding_scope_ends_before_semantic_dispatch(self):
        epoch, epoch_id = _epoch_projection()
        held = []
        events = []

        @contextmanager
        def opened(*_args, **_kwargs):
            held.append(True)
            events.append("open")
            try:
                yield facade
            finally:
                held.pop()
                events.append("close")

        def binding():
            self.assertTrue(held)
            events.append("binding")
            return epoch

        def execute(request, *, executive_epoch_id):
            self.assertFalse(held)
            self.assertEqual(executive_epoch_id, epoch_id)
            events.append("execute")
            return _orientation_result()

        facade = SimpleNamespace(current_epoch=binding, execute_semantic_operation=execute)
        with patch.object(TOOL.MissionInterface, "open_read_setup", side_effect=opened):
            actual = TOOL._dispatch_host_bridge_attempt(
                workspace_root="unused", project_id="project.rh", mission_id="mission.1",
                action="execute_semantic_operation",
                payload={"request": _request("orient", {}), "binding": {
                    "rootThreadId": "thread.root", "executiveEpochId": epoch_id,
                }},
            )
        self.assertEqual(actual, _orientation_result())
        self.assertEqual(events, ["open", "binding", "close", "execute"])

    @unittest.skipUnless(hasattr(signal, "SIGUSR2"), "Linux owner signal contract")
    def test_checkpoint_milestone_keeps_original_response_and_finalizer_separate(self):
        self._checkpoint(disposition="cancelled")

    @unittest.skipUnless(hasattr(signal, "SIGUSR2"), "Linux owner signal contract")
    def test_late_fatal_preserves_committed_response_and_typed_error(self):
        self._checkpoint(disposition="fatal")

    @unittest.skipUnless(hasattr(signal, "SIGUSR2"), "Linux owner signal contract")
    def test_incident_checkpoint_receipt_survives_privacy_filter_rejection(self):
        self._checkpoint(disposition="published", checkpoint_id=INCIDENT_CHECKPOINT_ID)

    @unittest.skipUnless(hasattr(signal, "SIGUSR2"), "Linux owner signal contract")
    def test_published_receipt_survives_noop_observer(self):
        self._checkpoint(disposition="published", observer_mode="noop")

    @unittest.skipUnless(hasattr(signal, "SIGUSR2"), "Linux owner signal contract")
    def test_published_receipt_survives_rejecting_observer(self):
        self._checkpoint(disposition="published", observer_mode="rejecting")

    @unittest.skipUnless(hasattr(signal, "SIGUSR2"), "Linux owner signal contract")
    def test_safe_capture_failure_keeps_failed_disposition(self):
        self._checkpoint(disposition="failed")

    @unittest.skipUnless(hasattr(signal, "SIGUSR2"), "Linux owner signal contract")
    def test_safe_teardown_failure_is_not_promoted_to_published(self):
        self._checkpoint(disposition="teardown")

    @unittest.skipUnless(hasattr(signal, "SIGUSR2"), "Linux owner signal contract")
    def test_pre_release_skip_has_no_async_response_or_finalizer(self):
        self._checkpoint(disposition="skipped")

    @unittest.skipUnless(hasattr(signal, "SIGUSR2"), "Linux owner signal contract")
    def test_missing_owner_disposition_is_not_reconstructed_from_telemetry(self):
        self._checkpoint(disposition="missing")

    @unittest.skipUnless(hasattr(signal, "SIGUSR2"), "Linux owner signal contract")
    def test_malformed_owner_disposition_preserves_committed_response_and_fails(self):
        self._checkpoint(disposition="malformed")

    @unittest.skipUnless(hasattr(signal, "SIGUSR2"), "Linux owner signal contract")
    def test_duplicate_owner_disposition_preserves_committed_response_and_fails(self):
        self._checkpoint(disposition="duplicate")

    def test_handoff_receipt_rejects_another_checkpoint_or_cut(self):
        handoff = _handoff(INCIDENT_CHECKPOINT_ID)
        for checkpoint_id, commit in (("checkpoint:other", 17), (INCIDENT_CHECKPOINT_ID, 18)):
            with self.subTest(checkpoint_id=checkpoint_id, commit=commit):
                with self.assertRaises(ValueError):
                    TOOL._checkpoint_source_handoff_receipt(checkpoint_id, commit, handoff)

    def _checkpoint(self, *, disposition, checkpoint_id="checkpoint:bridge-fixture",
                    observer_mode="capture"):
        epoch, epoch_id = _epoch_projection()
        semantic = {
            "schema_version": TOOL.MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": "checkpoint", "status": "completed",
            "result": {"checkpoint_id": checkpoint_id,
                       "executive_epoch_id": epoch_id, "state": "checkpointed"},
            "error": None,
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            request = root / "request.json"
            response = root / "response.json"
            finalizer = Path(str(response) + ".finalizer")
            request.write_text(json.dumps(_bridge_request("execute_semantic_operation", {
                "request": _request("checkpoint", {}),
                "binding": {"rootThreadId": "thread.root", "executiveEpochId": epoch_id},
            })), encoding="utf-8")
            milestones, progress = [], []
            observers, event_results, receipts = [], [], []
            original_handlers = {sig: signal.getsignal(sig)
                                 for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGUSR2)}

            def notify():
                self.assertTrue(response.is_file())
                self.assertFalse(finalizer.exists())
                milestones.append(response.read_bytes())

            class Observer(CaptureWorkspaceObserver):
                def emit_event(self, event):
                    if observer_mode == "noop":
                        return
                    if observer_mode == "rejecting":
                        raise RuntimeError("optional observer rejected event")
                    super().emit_event(event)

            def opened(*_args, **kwargs):
                observer = kwargs["observer"]
                observers.append(observer)

                def execute(_request, *, executive_epoch_id,
                            checkpoint_source_acquired, checkpoint_source_cancelled,
                            checkpoint_source_progress, checkpoint_source_finalized):
                    self.assertEqual(executive_epoch_id, epoch_id)
                    self.assertFalse(checkpoint_source_cancelled())
                    if disposition != "skipped":
                        checkpoint_source_acquired(semantic)
                        self.assertEqual(len(milestones), 1)
                        checkpoint_source_progress("copy", 0, 4096)
                    if disposition == "cancelled":
                        # Exercise cooperative cancellation without killing the test.
                        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
                        self.assertTrue(checkpoint_source_cancelled())
                    if disposition == "fatal":
                        raise TOOL.CheckpointCommittedSourceHandoffError(
                            semantic_result=semantic, cause=RuntimeError("finalizer proof failed"),
                        )
                    reason = {
                        "cancelled": "checkpoint_source_cancelled",
                        "failed": "checkpoint_source_capture_failed",
                        "skipped": "checkpoint_source_busy",
                    }.get(disposition)
                    status = ("snapshot_skipped_writer_preserved" if disposition == "skipped"
                              else "capture_failed_writer_reacquired" if reason else "published")
                    handoff = _handoff(checkpoint_id, status=status, reason=reason,
                                       teardown=disposition == "teardown")
                    attributes = {
                        "project_id": "project.rh", "project_commit": 17,
                        "checkpoint_id": checkpoint_id, "writer_epoch": 3,
                        "status": "checkpoint_source_" + status,
                        "byte_count": 4096, "duration_seconds": 0.007,
                    }
                    if reason is not None:
                        attributes["reason_code"] = reason
                    event_results.append(emit_event_safely(observer,
                        kind=EventKind.BACKUP_CHANGED, occurred_at="2026-10-21T00:00:00Z",
                        level=ObservationLevel.WARN, environment=ObservationEnvironment.PROD,
                        attributes=attributes,
                    ))
                    if disposition != "missing":
                        try:
                            checkpoint_source_finalized(
                                checkpoint_id, 17, {} if disposition == "malformed" else handoff)
                            if disposition == "duplicate":
                                checkpoint_source_finalized(checkpoint_id, 17, handoff)
                        except Exception as exc:
                            # The real MissionInterface wraps post-commit callback failures.
                            raise TOOL.CheckpointCommittedSourceHandoffError(
                                semantic_result=semantic, cause=exc) from exc
                        receipts.append(TOOL._checkpoint_source_handoff_receipt(checkpoint_id, 17, handoff))
                    return semantic

                return SimpleNamespace(current_epoch=lambda: epoch, execute_semantic_operation=execute)

            with (patch.object(TOOL, "checkpoint_response_notifier", return_value=notify),
                  patch.object(TOOL, "CaptureWorkspaceObserver", Observer),
                  patch.object(TOOL, "checkpoint_progress_notifier",
                               return_value=lambda *args: progress.append(args)),
                  patch.object(TOOL.MissionInterface, "open", side_effect=opened)):
                code = TOOL.main(["host-bridge", "--workspace-root", str(root),
                                  "--project-id", "project.rh", "--mission-id", "mission.1",
                                  "--request", str(request), "--response", str(response),
                                  "--format", "json"])
            final_failure = disposition in {"fatal", "malformed", "duplicate"}
            self.assertEqual(code, 1 if final_failure else 0)
            self.assertEqual({sig: signal.getsignal(sig) for sig in original_handlers}, original_handlers)
            if disposition == "skipped":
                self.assertEqual(milestones, [])
                self.assertEqual(progress, [])
                self.assertFalse(finalizer.exists())
                self.assertNotIn("checkpoint_source_finalizer", json.loads(response.read_text()))
                self.assertEqual(receipts, [{"status": "skipped", "checkpoint_id": checkpoint_id,
                                             "project_commit": 17, "reason_code": "checkpoint_source_busy"}])
                return
            self.assertEqual(response.read_bytes(), milestones[0])
            self.assertEqual(json.loads(response.read_text())["data"], semantic)
            late = json.loads(finalizer.read_text())
            self.assertEqual(progress, [("copy", 0, 4096)])
            if final_failure:
                self.assertEqual(late["status"], "error")
                self.assertEqual(late["data"]["continuation_safety"], "unverified")
                self.assertEqual(late["errors"][0]["code"], "checkpoint_committed_source_handoff_failed")
                self.assertNotIn("checkpoint_source_finalizer", late)
            elif disposition == "missing":
                self.assertEqual(late["status"], "ok")
                self.assertNotIn("checkpoint_source_finalizer", late)
                self.assertEqual(len(observers[0].events), 1)
            else:
                self.assertEqual(late["data"], semantic)
                self.assertEqual(late["checkpoint_source_finalizer"], {
                    "status": "failed" if disposition == "teardown" else disposition,
                    "checkpoint_id": checkpoint_id, "project_commit": 17,
                    "reason_code": {"cancelled": "checkpoint_source_cancelled",
                                    "failed": "checkpoint_source_capture_failed",
                                    "teardown": "checkpoint_source_published"}.get(disposition),
                })
                if disposition == "cancelled":
                    self.assertEqual(late["warnings"][0]["reason_code"], "checkpoint_source_cancelled")
            if checkpoint_id == INCIDENT_CHECKPOINT_ID or observer_mode != "capture":
                self.assertEqual(observers[0].events, ())
                self.assertEqual(event_results, [observer_mode == "noop"])
