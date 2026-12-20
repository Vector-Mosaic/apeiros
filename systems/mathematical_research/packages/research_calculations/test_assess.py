from datetime import datetime, timedelta, timezone
import json
import unittest
import assess


class Assessment(unittest.TestCase):
    def test_decision_and_unknown(self):
        decision = dict(assess.EXAMPLE)
        for state in ("planned", "declined", "reduced", "deferred", "completed"):
            result = assess.assess(dict(decision, disposition=state))
            self.assertIn(f"{state} [calculation-storage]", result["evidenceDraft"])
            self.assertEqual(result["sequentialMeasuredPhasesSeconds"], 200)
            self.assertEqual(result["storage"]["comparison"], "unknown")
        result = assess.assess(dict(decision, phases=[]))
        self.assertIsNone(result["sequentialMeasuredPhasesSeconds"])
        for extra in ({"typo": False}, {"phases": [dict(decision["phases"][0], pilotSeconds=0)]},
                      {"obstacle": "private/log"}, {"unsettled": "  "}, {"disposition": "done"},
                      {"storage": None}, {"peakAdditionalBytes": True}):
            with self.assertRaises(ValueError):
                assess.assess(dict(decision, **extra))

    def test_large_forecasts_keep_exact_scope_and_finite_output(self):
        def project(*phases):
            result = assess.assess(dict(assess.EXAMPLE, peakAdditionalBytes="65000000000000000000",
                                        storage={"workspaceAvailableBytes": 2**41}, phases=list(phases)))
            return json.loads(json.dumps(result, allow_nan=False))
        phase = dict(assess.EXAMPLE["phases"][0], total=str(2**858), pilotUnits=2, pilotSeconds=1)
        result = project(phase)
        self.assertEqual(result["storage"]["comparison"], "exceeds_observed_space")
        self.assertEqual(result["storage"]["peakAdditionalBytes"], "65000000000000000000")
        self.assertEqual(result["phases"][0]["total"], str(2**858))
        self.assertEqual(result["sequentialMeasuredPhasesSeconds"], 2**857)
        self.assertEqual(project(dict(phase, done=str(2**858-3)))["sequentialMeasuredPhasesSeconds"], 1.5)
        huge = dict(phase, total=str(10**600))
        self.assertIsNone(project(huge)["phases"][0]["remainingSecondsAtPilotRate"])
        self.assertIn("exceeds the numeric range", project(huge)["evidenceDraft"])
        large = dict(phase, total=str(2 * 10**308))
        self.assertEqual(project(large)["sequentialMeasuredPhasesSeconds"], 1e308)
        self.assertIsNone(project(large, large)["sequentialMeasuredPhasesSeconds"])

    def test_large_forecasts_preserve_strict_pilot_and_telemetry_types(self):
        phase = assess.EXAMPLE["phases"][0]
        for value in (None, -1, False, 2**53, 1.2, " 1", "01", "-3", "1e2", "42\n", "٣"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                assess.assess(dict(assess.EXAMPLE, peakAdditionalBytes=value))
        for changes in (dict(done="1000001"), dict(total="0"), dict(pilotUnits="1"),
                        dict(pilotSeconds=1e-320), dict(pilotUnits=2**53)):
            with self.assertRaises(ValueError):
                assess.assess(dict(assess.EXAMPLE, phases=[dict(phase, **changes)]))
        for observed in (str(2**70), 2**70, True):
            with self.assertRaises(ValueError):
                assess.assess(dict(assess.EXAMPLE, storage={"workspaceAvailableBytes": observed}))

    def test_shared_physical_headroom_is_independent_of_guest(self):
        now = datetime.now(timezone.utc)
        def check(age, available):
            physical = dict(state="observed", sampledAt=(now-timedelta(seconds=age)).isoformat(),
                            volume="example", physicalAvailableBytes=available)
            return assess.storage(dict(workspaceAvailableBytes=1024, selectedVolume="example", physical=physical), 700)
        self.assertEqual(check(1, 700)["comparison"], "within_both_observations")
        self.assertEqual(check(1, 699)["comparison"], "exceeds_observed_space")
        for age in (121, -60):
            result = check(age, 699)
            self.assertEqual(result["comparison"], "unknown")
            self.assertIsNone(result["physicalAvailableBytes"])
