"""Provider-free contract guards, not implementation performance qualification."""
from concurrent.futures import Future
import json
import unittest
from dataclasses import replace

from full_store_workload import (
    CASES, COMMITTED, REJECTED, UNKNOWN, Observation, Operation, Outcome, ReadItem,
    ReadRequest, ResourceSnapshot, Seed, SixSaveWorkload, assert_observation,
    assert_reconciled, assert_scientific_extension, drive_saves, growth_accounting,
    literal_search_oracle, synthetic_schedule,
)


def _workload(namespace="fixture.one"):
    return SixSaveWorkload(Seed("mission.fixture", "strategy:strategy.fixture@12",
        "context.science", 4, "a" * 64,
        json.dumps({"schema_version": 3, "context_id": "context.science",
            "treatments": {"original": {"account": "Conditional, not established."}},
            "exposed_treatments": [], "qualifications": ["unchanged"]}).encode()),
        namespace, "2026-10-04T00:00:00+00:00")


def _committed(operation, cut="cut-local-1"):
    references = (("material_id", "capture:" + operation.operation_id),) if operation.case.endswith("_capture") else ()
    return Outcome(operation.operation_id, operation.request_sha256, COMMITTED, references, cut)


class FullStoreWorkloadTests(unittest.TestCase):
    def test_six_save_requests_are_exact_and_dependencies_are_durable(self):
        workload = _workload()
        with self.assertRaisesRegex(ValueError, "dependency"):
            workload.request("context_revision", {})
        known = {}
        for case in CASES:
            operation = workload.request(case, known)
            original = operation.request_sha256
            body = json.loads(operation.payload)
            body["value"]["not_part_of_original"] = True
            self.assertEqual(operation.request_sha256, original)
            known[operation.operation_id] = _committed(operation)
        evidence = json.loads(workload.request("evidence", known).payload)["value"]
        self.assertEqual(evidence["capture_scopes"][0]["captured_material_id"],
                         "capture:" + workload.identity("output_capture"))
        compound = json.loads(workload.request("evidence_context", known).payload)["value"]
        update = compound["scientific_continuation"]["updates"][0]
        self.assertEqual(update["expected_head"]["revision"], 4)
        self.assertEqual(update["expected_head"]["payload_sha256"], "a" * 64)
        self.assertEqual(update["patch"]["remove"], [])
        next_workload = replace(workload, namespace="fixture.two",
                                scientific_predecessor=workload.identity("evidence_context"))
        previous = workload.request("evidence_context", known)
        known[previous.operation_id] = Outcome(previous.operation_id, previous.request_sha256, COMMITTED,
            (("scientific_context_id", "context.science"), ("scientific_context_revision", "5"),
             ("scientific_context_payload_sha256", "c" * 64)), "compound-cut")
        for case in CASES[:-1]:
            item = next_workload.request(case, known)
            known[item.operation_id] = _committed(item)
        chained = next_workload.request("evidence_context", known)
        chained_head = json.loads(chained.payload)["value"]["scientific_continuation"]["updates"][0]["expected_head"]
        self.assertEqual(chained_head["revision"], 5)
        self.assertEqual(chained_head["payload_sha256"], "c" * 64)
        known[workload.identity("output_capture")] = Outcome(
            workload.identity("output_capture"), "b" * 64, UNKNOWN)
        with self.assertRaisesRegex(ValueError, "durable"):
            workload.request("evidence", known)

    def test_synthetic_arrivals_do_not_wait_for_prior_completion_or_retry_unknown(self):
        elapsed, waiting, submitted = [0.0], [], []

        class Adapter:
            def submit(self, operation):
                future = Future()
                submitted.append((operation.case, elapsed[0]))
                # Lost acknowledgment may still represent a committed Store write.
                waiting.append((elapsed[0] + .01, operation, future))
                return future

        def sleep(seconds):
            elapsed[0] += seconds
            for due, operation, future in waiting:
                if not future.done() and elapsed[0] >= due:
                    if operation.case == "output_capture":
                        future.set_exception(ConnectionError("do not expose body"))
                    else:
                        future.set_result(_committed(operation))

        schedule = synthetic_schedule([_workload()], cycle_seconds=1,
                                      case_offsets=(0, 0, 0, 0, 0, 0))
        result = drive_saves(Adapter(), schedule, observation_seconds=.04,
                             clock=lambda: elapsed[0], sleep=sleep)
        first = {case: at for case, at in submitted}
        self.assertEqual(first["context_create"], 0)
        self.assertEqual(first["assignment_capture"], 0)
        self.assertEqual(first["output_capture"], 0)
        self.assertGreaterEqual(first["context_revision"], .01)
        self.assertNotIn("evidence", first)
        self.assertEqual(len(result["unknown_outcomes"]), 1)
        self.assertEqual(len(submitted), 4)  # No retry or duplicate submission.
        self.assertEqual(set(result["not_submitted"]), {
            "fixture.one:evidence", "fixture.one:evidence_context"})
        self.assertEqual(result["load_origin"], "synthetic")
        self.assertLess(elapsed[0], .04)  # Only indeterminate dependents remain.
        # An independent request released later must not be mistaken for a
        # permanently blocked dependency merely because no write is pending.
        elapsed[0], waiting[:], submitted[:] = 0.0, [], []
        delayed_schedule = synthetic_schedule([_workload()], cycle_seconds=1,
            case_offsets=(0, 0, .025, 0, 0, 0))
        delayed = drive_saves(Adapter(), delayed_schedule, observation_seconds=.06,
            clock=lambda: elapsed[0], sleep=sleep)
        self.assertGreaterEqual(dict(submitted)["assignment_capture"], .025)
        self.assertEqual(len(delayed["unknown_outcomes"]), 1)
        late_clock = [0.0]

        class LateAdapter:
            def submit(self, operation):
                future = Future()
                future.set_result(_committed(operation))
                return future

        late = drive_saves(LateAdapter(), schedule, observation_seconds=.04,
            clock=lambda: late_clock[0], sleep=lambda seconds: late_clock.__setitem__(0, .05))
        self.assertEqual(late["measurements"], ())  # Not observed within the cut.
        self.assertEqual(len(late["pending_requests"]), 3)

    def test_fixed_cut_order_gap_and_literal_query_oracles(self):
        request = ReadRequest.make("read1", "mission.fixture", "fixture-executive", "history",
                                   {"page_size": 3}, cut="adapter-local-cut")
        expected = (ReadItem.make("revision2", "readable", {"qualified": True}),
                    ReadItem.make("revision3", "historical_format_gap"),
                    ReadItem.make("absent", "not_found"))
        actual = Observation(request.request_id, request.mission_id, request.caller_scope,
                             request.cut, expected, True)
        assert_observation(request, actual, expected)
        with self.assertRaises(AssertionError):
            assert_observation(request, Observation(request.request_id, request.mission_id,
                request.caller_scope, "later-cut", expected, True), expected)
        with self.assertRaises(AssertionError):
            assert_observation(request, actual, expected[:1] + expected[2:])
        self.assertEqual(literal_search_oracle((('a', 'δ Ω Straße'), ('b', 'unrelated')), 'STRASSE'), ('a',))
        self.assertEqual(literal_search_oracle((('a', 'ab xx cd'),), 'abcd'), ())
        with self.assertRaises(ValueError):
            ReadItem.make("broken", "unavailable", {"pretend_empty": True})

    def test_exact_reconciliation_and_scientific_preservation(self):
        operation = _workload().request("context_create", {})
        unknown = Outcome(operation.operation_id, operation.request_sha256, UNKNOWN)
        committed = _committed(operation)
        assert_reconciled(operation, unknown, committed)
        assert_reconciled(operation, unknown, unknown)
        with self.assertRaises(AssertionError):
            assert_reconciled(operation, committed, Outcome(operation.operation_id,
                operation.request_sha256, REJECTED, reason="contradictory"))
        changed = Operation.make(operation.operation_id, operation.case,
                                 operation.logical_time, {"changed": True})
        with self.assertRaises(AssertionError):
            assert_reconciled(changed, unknown, committed)
        seed = _workload().seed
        document = json.loads(seed.scientific_document)
        document["treatments"]["new"] = {"account": "Qualified new interpretation"}
        expected_first = assert_scientific_extension(seed, document, "new", document["treatments"]["new"])
        document["treatments"]["second"] = {"account": "Another qualified interpretation"}
        assert_scientific_extension(seed, document, "second", document["treatments"]["second"],
                                    previous_expected_document=expected_first)
        with self.assertRaises(AssertionError):
            assert_scientific_extension(seed, document, "second", document["treatments"]["second"])
        document["qualifications"] = []
        with self.assertRaises(AssertionError):
            assert_scientific_extension(seed, document, "second", document["treatments"]["second"],
                                        previous_expected_document=expected_first)

    def test_storage_debt_and_maintenance_are_not_hidden(self):
        before = ResourceSnapshot(0, 0, 100, 1000, 0, (("merge_input_bytes", 0),))
        after = ResourceSnapshot(10, 9, 200, 1500, 100, (("merge_input_bytes", 300),))
        settled = ResourceSnapshot(12, 11, 120, 1200, 0, (("merge_input_bytes", 0),))
        result = growth_accounting(before, after, settled)
        self.assertEqual(result["write_storage_delta_bytes"], 500)
        self.assertEqual(result["settled_storage_delta_bytes"], 200)
        self.assertEqual(result["maintenance_cpu_seconds"], 2)
        self.assertEqual(result["maintenance_wall_seconds"], 2)
        self.assertEqual(result["debt_after_writes"], (("merge_input_bytes", 300),))
        with self.assertRaises(ValueError):
            growth_accounting(after, before, settled)
