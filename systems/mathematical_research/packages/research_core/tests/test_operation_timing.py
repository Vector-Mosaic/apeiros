"""Focused, deterministic checks of the optional numeric timing boundary."""

from __future__ import annotations

from contextvars import Context
from pathlib import Path
import sys
import unittest
from unittest import mock


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import operation_timing
from research_core.operation_timing import capture_operation_timing, operation_timing_stage


class OperationTimingTests(unittest.TestCase):
    def test_nested_stages_are_inclusive_and_accumulate(self) -> None:
        with mock.patch.object(operation_timing.time, "perf_counter", side_effect=[10, 12, 15, 20, 25, 28]), \
                mock.patch.object(operation_timing.time, "process_time", side_effect=[100, 101, 102, 105, 109, 110]):
            with capture_operation_timing() as timings:
                with operation_timing_stage("bridge_dispatch"):
                    with operation_timing_stage("index_update"):
                        pass
                with operation_timing_stage("bridge_dispatch"):
                    pass
        self.assertEqual(timings.snapshot(), {
            "bridge_dispatch": {
                "calls": 2, "failed_calls": 0,
                "wall_inclusive_seconds": 13.0, "cpu_inclusive_seconds": 6.0,
            },
            "index_update": {
                "calls": 1, "failed_calls": 0,
                "wall_inclusive_seconds": 3.0, "cpu_inclusive_seconds": 1.0,
            },
        })
        detached = timings.snapshot()
        detached["bridge_dispatch"]["calls"] = 999
        self.assertEqual(timings.snapshot()["bridge_dispatch"]["calls"], 2)
        substages = ("index_event_preimages", "index_page_pack", "index_page_persist", "index_lifetime_edges",
                     "native_apply", "native_finalize", "native_read")
        with mock.patch.object(operation_timing.time, "perf_counter", side_effect=range(2 * len(substages))), \
                mock.patch.object(operation_timing.time, "process_time", side_effect=range(2 * len(substages))):
            with capture_operation_timing() as measured:
                for stage in substages:
                    with operation_timing_stage(stage):
                        pass
        self.assertEqual(measured.snapshot(), {stage: {
            "calls": 1, "failed_calls": 0,
            "wall_inclusive_seconds": 1.0, "cpu_inclusive_seconds": 1.0,
        } for stage in substages})

    def test_checkpoint_source_stages_are_inclusive_and_accumulate(self) -> None:
        with mock.patch.object(operation_timing.time, "perf_counter",
                               side_effect=[10, 12, 16, 17, 21, 22, 25, 26, 28, 30]), \
                mock.patch.object(operation_timing.time, "process_time",
                                  side_effect=[100, 101, 103, 104, 105, 106, 108, 109, 110, 112]):
            with capture_operation_timing() as timings:
                with operation_timing_stage("checkpoint_source_handoff"):
                    for stage in ("checkpoint_source_copy", "checkpoint_source_readback",
                                  "checkpoint_source_verify", "checkpoint_source_verify"):
                        with operation_timing_stage(stage):
                            pass
        self.assertEqual(timings.snapshot(), {
            "checkpoint_source_handoff": {
                "calls": 1, "failed_calls": 0,
                "wall_inclusive_seconds": 20.0, "cpu_inclusive_seconds": 12.0,
            },
            "checkpoint_source_copy": {
                "calls": 1, "failed_calls": 0,
                "wall_inclusive_seconds": 4.0, "cpu_inclusive_seconds": 2.0,
            },
            "checkpoint_source_readback": {
                "calls": 1, "failed_calls": 0,
                "wall_inclusive_seconds": 4.0, "cpu_inclusive_seconds": 1.0,
            },
            "checkpoint_source_verify": {
                "calls": 2, "failed_calls": 0,
                "wall_inclusive_seconds": 5.0, "cpu_inclusive_seconds": 3.0,
            },
        })

    def test_scopes_are_isolated_and_inactive_stages_do_not_read_clocks(self) -> None:
        with mock.patch.object(operation_timing.time, "perf_counter") as inactive_wall, \
                mock.patch.object(operation_timing.time, "process_time") as inactive_cpu:
            for stage in ("index_event_preimages", "index_page_pack", "index_page_persist", "index_lifetime_edges",
                          "native_apply", "native_finalize", "native_read",
                          "checkpoint_source_handoff", "checkpoint_source_copy",
                          "checkpoint_source_readback", "checkpoint_source_verify"):
                with operation_timing_stage(stage):
                    pass
        inactive_wall.assert_not_called()
        inactive_cpu.assert_not_called()
        with mock.patch.object(operation_timing.time, "perf_counter", side_effect=[1, 2, 3, 4, 5, 6]) as wall, \
                mock.patch.object(operation_timing.time, "process_time", side_effect=[1, 2, 3, 4, 5, 6]) as cpu:
            with operation_timing_stage("owner_open"):
                pass
            with capture_operation_timing() as outer:
                with operation_timing_stage("owner_open"):
                    pass
                with capture_operation_timing() as inner:
                    with operation_timing_stage("index_update"):
                        pass
                with operation_timing_stage("owner_open"):
                    pass
                with operation_timing_stage("unknown private source text"):
                    pass
                def isolated() -> None:
                    with operation_timing_stage("owner_open"):
                        pass
                Context().run(isolated)
            with operation_timing_stage("owner_open"):
                pass
        self.assertEqual(wall.call_count, 6)
        self.assertEqual(cpu.call_count, 6)
        self.assertEqual(set(outer.snapshot()), {"owner_open"})
        self.assertEqual(outer.snapshot()["owner_open"]["calls"], 2)
        self.assertEqual(set(inner.snapshot()), {"index_update"})

    def test_failed_stages_keep_partial_timings_and_original_exception(self) -> None:
        failure = ValueError("owner failure must propagate unchanged")
        with mock.patch.object(operation_timing.time, "perf_counter", side_effect=[10, 14]), \
                mock.patch.object(operation_timing.time, "process_time", side_effect=[50, 51]):
            with self.assertRaises(ValueError) as caught:
                with capture_operation_timing() as timings:
                    with operation_timing_stage("transaction"):
                        raise failure
        self.assertIs(caught.exception, failure)
        self.assertEqual(timings.snapshot(), {
            "transaction": {
                "calls": 1, "failed_calls": 1,
                "wall_inclusive_seconds": 4.0, "cpu_inclusive_seconds": 1.0,
            },
        })
        with mock.patch.object(operation_timing.time, "perf_counter", side_effect=[10, RuntimeError("clock unavailable")]), \
                mock.patch.object(operation_timing.time, "process_time", return_value=1):
            with self.assertRaises(ValueError) as caught:
                with capture_operation_timing() as unavailable:
                    with operation_timing_stage("transaction"):
                        raise failure
        self.assertIs(caught.exception, failure)
        self.assertEqual(unavailable.snapshot(), {})

    def test_native_stages_preserve_the_original_failure(self) -> None:
        failure = ValueError("native owner failure must propagate unchanged")
        for stage in ("native_apply", "native_finalize", "native_read"):
            with self.subTest(stage=stage), \
                    mock.patch.object(operation_timing.time, "perf_counter", side_effect=[10, 14]), \
                    mock.patch.object(operation_timing.time, "process_time", side_effect=[50, 51]):
                with self.assertRaises(ValueError) as caught:
                    with capture_operation_timing() as timings:
                        with operation_timing_stage(stage):
                            raise failure
                self.assertIs(caught.exception, failure)
                self.assertEqual(timings.snapshot(), {
                    stage: {
                        "calls": 1, "failed_calls": 1,
                        "wall_inclusive_seconds": 4.0, "cpu_inclusive_seconds": 1.0,
                    },
                })

    def test_checkpoint_source_stages_preserve_the_original_failure(self) -> None:
        failure = ValueError("checkpoint source owner failure must propagate unchanged")
        for stage in ("checkpoint_source_handoff", "checkpoint_source_copy",
                      "checkpoint_source_readback", "checkpoint_source_verify"):
            with self.subTest(stage=stage), \
                    mock.patch.object(operation_timing.time, "perf_counter", side_effect=[10, 14]), \
                    mock.patch.object(operation_timing.time, "process_time", side_effect=[50, 51]):
                with self.assertRaises(ValueError) as caught:
                    with capture_operation_timing() as timings:
                        with operation_timing_stage(stage):
                            raise failure
                self.assertIs(caught.exception, failure)
                self.assertEqual(timings.snapshot(), {
                    stage: {
                        "calls": 1, "failed_calls": 1,
                        "wall_inclusive_seconds": 4.0, "cpu_inclusive_seconds": 1.0,
                    },
                })
            with self.subTest(stage=stage, clock="unavailable"), \
                    mock.patch.object(operation_timing.time, "perf_counter",
                                      side_effect=[10, RuntimeError("clock unavailable")]), \
                    mock.patch.object(operation_timing.time, "process_time", return_value=1):
                with self.assertRaises(ValueError) as caught:
                    with capture_operation_timing() as unavailable:
                        with operation_timing_stage(stage):
                            raise failure
                self.assertIs(caught.exception, failure)
                self.assertEqual(unavailable.snapshot(), {})

if __name__ == "__main__":
    unittest.main()
