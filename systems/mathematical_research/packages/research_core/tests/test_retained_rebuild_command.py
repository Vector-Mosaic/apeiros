"""Command/control guards, not a replacement for the loaded lifecycle fixture."""

import unittest
from contextlib import contextmanager
from pathlib import Path
import signal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from research_core.retained_rebuild import _close_component, capabilities
from research_core import retained_rebuild as command
from research_core.retained_rebuild_job import StopControl


class RetainedCommandTests(unittest.TestCase):
    def test_shared_stop_survives_nested_handler_handoff_and_prevents_qualification(self):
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

        with patch.object(command, "read_request", return_value={}), \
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
