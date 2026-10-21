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
        self._checkpoint(final_failure=False)

    @unittest.skipUnless(hasattr(signal, "SIGUSR2"), "Linux owner signal contract")
    def test_late_fatal_preserves_committed_response_and_typed_error(self):
        self._checkpoint(final_failure=True)

    def _checkpoint(self, *, final_failure):
        from research_core.observability import (
            EventKind, ObservationEnvironment, ObservationLevel, StructuredEvent,
        )
        epoch, epoch_id = _epoch_projection()
        semantic = {
            "schema_version": TOOL.MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": "checkpoint", "status": "completed",
            "result": {"checkpoint_id": "checkpoint:bridge-fixture",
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
            original_handlers = {sig: signal.getsignal(sig)
                                 for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGUSR2)}

            def notify():
                self.assertTrue(response.is_file())
                self.assertFalse(finalizer.exists())
                milestones.append(response.read_bytes())

            def opened(*_args, **kwargs):
                observer = kwargs["observer"]

                def execute(_request, *, executive_epoch_id,
                            checkpoint_source_acquired, checkpoint_source_cancelled,
                            checkpoint_source_progress):
                    self.assertEqual(executive_epoch_id, epoch_id)
                    self.assertFalse(checkpoint_source_cancelled())
                    checkpoint_source_acquired(semantic)
                    self.assertEqual(len(milestones), 1)
                    checkpoint_source_progress("copy", 0, 4096)
                    # Exercise cooperative cancellation without killing the test.
                    signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
                    self.assertTrue(checkpoint_source_cancelled())
                    if final_failure:
                        raise TOOL.CheckpointCommittedSourceHandoffError(
                            semantic_result=semantic, cause=RuntimeError("finalizer proof failed"),
                        )
                    observer.emit_event(StructuredEvent(
                        kind=EventKind.BACKUP_CHANGED, occurred_at="2026-10-21T00:00:00Z",
                        level=ObservationLevel.WARN, environment=ObservationEnvironment.PROD,
                        attributes={"project_id": "project.rh", "project_commit": 17,
                                    "checkpoint_id": "checkpoint:bridge-fixture", "writer_epoch": 3,
                                    "status": "checkpoint_source_capture_failed_writer_reacquired",
                                    "reason_code": "checkpoint_source_cancelled", "byte_count": 4096,
                                    "duration_seconds": 0.007},
                    ))
                    return semantic

                return SimpleNamespace(current_epoch=lambda: epoch, execute_semantic_operation=execute)

            with (patch.object(TOOL, "checkpoint_response_notifier", return_value=notify),
                  patch.object(TOOL, "checkpoint_progress_notifier",
                               return_value=lambda *args: progress.append(args)),
                  patch.object(TOOL.MissionInterface, "open", side_effect=opened)):
                code = TOOL.main(["host-bridge", "--workspace-root", str(root),
                                  "--project-id", "project.rh", "--mission-id", "mission.1",
                                  "--request", str(request), "--response", str(response),
                                  "--format", "json"])
            self.assertEqual(code, 1 if final_failure else 0)
            self.assertEqual(response.read_bytes(), milestones[0])
            self.assertEqual(json.loads(response.read_text())["data"], semantic)
            late = json.loads(finalizer.read_text())
            self.assertEqual(progress, [("copy", 0, 4096)])
            if final_failure:
                self.assertEqual(late["status"], "error")
                self.assertEqual(late["data"]["continuation_safety"], "unverified")
                self.assertEqual(late["errors"][0]["code"], "checkpoint_committed_source_handoff_failed")
                self.assertNotIn("checkpoint_source_finalizer", late)
            else:
                self.assertEqual(late["data"], semantic)
                self.assertEqual(late["checkpoint_source_finalizer"], {
                    "status": "cancelled", "checkpoint_id": "checkpoint:bridge-fixture",
                    "project_commit": 17, "reason_code": "checkpoint_source_cancelled",
                })
                self.assertEqual(late["warnings"][0]["reason_code"], "checkpoint_source_cancelled")
            self.assertEqual({sig: signal.getsignal(sig) for sig in original_handlers}, original_handlers)
