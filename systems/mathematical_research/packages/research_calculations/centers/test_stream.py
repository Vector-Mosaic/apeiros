"""Small storage, recovery and aggregation controls. The installed run exercises real centers."""

from __future__ import annotations

import copy
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if __package__:
    from . import stream as batch
else:
    import stream as batch

q = batch.q


def example():
    plan = {"schema": "level90-plan.v1", "center": {"x": [1, 8], "y": [1, 1]}, "n": 1009,
            "characters": [{"j": 4, "b": 0, "c": 0}],
            "terms": [{"pattern": 0, "x": 4, "y": 2, "sign": 1}]}
    other = copy.deepcopy(plan)
    other["center"]["x"] = [-2, 7]
    return {"schema": "level90-batch.v1", "plans": [plan, other, plan]}


class StreamTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.args = SimpleNamespace(out=root / "run", batch=root / "input",
                                    binary=Path(sys.executable), comparator=None)
        self.args.out.mkdir()
        self.args.batch.write_bytes(q.canonical(example()))
        self.invoked = []
        self.stop = None
        self.enterContext(patch.object(batch.geo, "ROWS", 2))
        self.enterContext(patch.object(batch, "STEPS", 3))
        self.enterContext(patch.object(batch, "invoke", self.simulate_center))
        self.enterContext(redirect_stdout(io.StringIO()))

    def simulate_center(self, args, index, plan, progress):
        # Exercise the actual numerical checkpoint format on two tiny rows.
        # No simulated arithmetic is used as numerical qualification.
        active = args.out / "active"
        active.mkdir(exist_ok=True)
        cases = [dict(plan_sha256=plan[1], rows=2, labels="plan")]
        blocks = {"jet-0": [0], "jet-1": [1]}
        state = q.Checkpoints(active, {"cases": cases, "blocks": blocks}, [*blocks, "jets"])
        self.invoked.append((index, state.finished_jets))
        data = bytes(batch.geo.WIDTH * batch.geo.COLUMNS)
        for key in blocks:
            if key not in state.done:
                q.publish(state.parts / (key + ".q144"), data)
                state.save(key, {"errors": ["0"], "sha256": q.sha(data)})
                if self.stop == index:
                    return None
        for name in ("center.request", "center.expected"):
            q.publish(active / name, data)
        real = 2**210 if index != 1 else 7 - 2**211
        outer = dict(real=str(real), imag="-9", denominator_bits=879, error_numerator="19",
                     error_denominator_bits=192, error_scope=dict(finite_error_numerator="17",
                     taylor_tail_upper_numerator="2", charged_jet_occurrences=batch.geo.SUPPORT))
        case = dict(**cases[0], patterns=1, records=1, outer=outer, input_sha256=q.sha(data),
                    response_sha256=q.sha(data), executed={"method": "sparse-fused", "sha256": q.sha(data)})
        state.save("jets", case)
        report = dict(cases=[case], binding_sha256=state.identity, input_kind="level-90-research-center",
                      outer_kind="research-plan")
        raw = q.canonical(report)
        q.publish(active / "report.json", raw)
        state.progress("completed")
        return {"status": "completed", "verified_cases": 1, "sha256": q.sha(raw)}

    def test_reject_invalid_batches_before_launch(self):
        sample = q.canonical(example())
        for raw in (b'{"schema":"level90-batch.v1","plans":[]}',
                    b'{"schema":"level90-batch.v1","plans":[],"plans":[]}',
                    sample.replace(b'"c":0', b'"c":0,"\\u0063":0', 1),
                    sample.replace(b'"pattern":0', b'"pattern":0,"pattern":0', 1),
                    sample.replace(b'"x":[1,8]', b'"x":[1,8],"x":[1,8]', 1),
                    sample.replace(b'"sign":1', b'"spare":1', 1),
                    sample.replace(b'"j":4', b'"j":true', 1),
                    sample.replace(b'"y":2', b'"y":2.0', 1),
                    q.canonical(dict(example(), plans=[["payload", "digest", 1, 1]])),
                    q.canonical(dict(example(), extra=True)),
                    q.canonical(dict(example(), plans=[*example()["plans"], {}]))):
            self.args.batch.write_bytes(raw)
            with self.assertRaises(ValueError):
                batch.run(self.args)
        self.assertEqual(self.invoked, [])

    def test_decode_once_preserves_canonical_order_and_compact_policy(self):
        sample = example()
        tail = sample["plans"][1]
        tail["characters"].append({"j": -3, "b": 5, "c": -90})
        tail["terms"].extend([{"pattern": 1, "x": -90, "y": 90, "sign": sign} for sign in (1, -1)])
        raw = json.dumps(sample, indent=2).encode()
        expected = []
        for obj in sample["plans"]:
            payload = q.canonical(obj)
            plan = batch.geo.parse_plan(payload)
            expected.append((payload, plan.sha256, len(plan.characters), len(plan.terms)))
        with patch.object(batch.geo, "parse_plan", side_effect=AssertionError("reparsed canonical plan")):
            self.assertEqual(batch.parse_batch(raw), expected)
            # Only the second center exceeds an expanded selector count.
            with patch.object(batch.geo, "SUPPORT", 1 << 31):
                with self.assertRaisesRegex(ValueError, "32-bit coverage"):
                    batch.parse_batch(raw)
                self.assertEqual(batch.parse_batch(raw, compact=True), expected)

    def test_transfer_mid_center_and_exact_ordered_sum(self):
        self.stop = 1
        self.assertEqual(batch.run(self.args), 75)
        old = self.args.out
        self.assertEqual(batch.read(old / "progress.json")["completed"], 4)
        self.assertEqual(self.invoked, [(0, 0), (1, 0)])
        self.args.batch.write_bytes(q.canonical(example()) + b"\n")
        with self.assertRaisesRegex(ValueError, "batch differs"):
            batch.run(self.args)
        self.args.batch.write_bytes(q.canonical(example()))
        # Restore just the transferable members in a fresh workspace.
        self.args.out = old.parent / "restored"
        out = self.args.out
        out.mkdir()
        (out / "active").mkdir()
        for name in ("binding.json", "active/binding.json"):
            shutil.copyfile(old / name, out / name)
        for name in ("partial", "active/partial"):
            shutil.copytree(old / name, out / name)
        self.stop = None
        self.assertEqual(batch.run(self.args), 0)
        self.assertEqual(self.invoked, [(0, 0), (1, 0), (1, 1), (2, 0)])
        snap = batch.read(out / "progress.json")
        self.assertEqual((snap["initialCompleted"], snap["completed"], snap["total"]), (4, 9, 9))
        report = batch.read(out / "report.json")
        self.assertEqual([e["index"] for e in report["center_results"]], [0, 1, 2])
        self.assertEqual(report["outer"]["real"], "7")
        self.assertEqual(report["outer"]["imag"], "-27")
        self.assertEqual(report["outer"]["error_numerator"], "57")
        self.assertEqual(report["max_active_allocated_bytes_before_release"],
                         max(e["active_allocated_bytes_before_release"] for e in report["center_results"]))
        self.assertFalse((out / "active").exists())
        self.assertFalse((out / "commit.json").exists())
        self.assertEqual(batch.run(self.args), 0)
        self.assertEqual(len(self.invoked), 4)
        part = out / "partial/center-1.json"
        changed = json.loads(part.read_bytes())
        changed["entry"]["outer"]["real"] = "100"
        part.write_bytes(q.canonical(changed))
        with self.assertRaisesRegex(ValueError, "partial digest"):
            batch.run(self.args)

    def test_restart_interrupted_cleanup_never_charges_center_twice(self):
        unlink = Path.unlink

        def interrupt(path, *args, **kwargs):
            if path == self.args.out / "active/center.request":
                raise OSError("interrupted cleanup")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", interrupt), self.assertRaisesRegex(OSError, "interrupted"):
            batch.run(self.args)
        self.assertTrue((self.args.out / "partial/center-0.json").exists())
        self.assertTrue((self.args.out / "commit.json").exists())
        self.assertEqual(batch.run(self.args), 0)
        self.assertEqual(self.invoked, [(0, 0), (1, 0), (2, 0)])

    def test_resume_after_payload_barrier_credits_only_manifests(self):
        self.stop = 0
        self.assertEqual(batch.run(self.args), 75)
        active = self.args.out / "active"
        binding = batch.read(active / "binding.json")
        state = q.Checkpoints(active, binding, [*binding["blocks"], "jets"])
        old = state.parts / "jet-1.q144"
        # Use distinct bytes so crediting or reusing the uncommitted block
        # would fail the later comparison against the simulated producer.
        payload = (1).to_bytes(batch.geo.WIDTH * batch.geo.COLUMNS, "little")
        block = ("jet-1", 1, payload, {"errors": ["0"], "sha256": q.sha(payload)})
        with q.ThreadPoolExecutor(1) as pool, patch.object(q, "sync_directory", side_effect=OSError("barrier")):
            with self.assertRaisesRegex(OSError, "barrier"):
                state.save_jets([block], pool)
        self.assertEqual(old.read_bytes(), payload)
        self.assertFalse(old.with_suffix(".json").exists())
        plan = binding["cases"][0]["plan_sha256"]
        rows, hashes = batch.active_state(active, plan, jet=q.jet_binding(None))
        self.assertEqual(rows, 1)
        self.assertNotIn("partial/jet-1.q144", hashes)
        self.assertEqual(old.read_bytes(), payload)
        self.stop = None
        self.assertEqual(batch.run(self.args), 0)
        self.assertEqual(self.invoked, [(0, 0), (0, 1), (1, 0), (2, 0)])
        self.assertEqual(batch.read(self.args.out / "progress.json")["initialCompleted"], 1)
        self.assertEqual(batch.read(self.args.out / "report.json")["outer"]["real"], "7")

    def test_orphan_exception_does_not_hide_damage_or_unknown_files(self):
        self.stop = 0
        self.assertEqual(batch.run(self.args), 75)
        active = self.args.out / "active"
        committed = active / "partial/jet-0.q144"
        pending = active / "partial/jet-1.q144"
        raw = committed.read_bytes()

        def reject(reason):
            with self.assertRaisesRegex(ValueError, reason):
                batch.run(self.args)
            self.assertEqual(self.invoked, [(0, 0)])

        pending.write_bytes(raw[:-1])
        reject("uncommitted chart size")
        pending.unlink()
        pending.symlink_to(committed)
        reject("nonregular")
        pending.unlink()
        pending.hardlink_to(committed)
        reject("shared")
        pending.unlink()
        pending.write_bytes(raw)
        foreign = active / "partial/jet-2.q144"
        foreign.write_bytes(raw)
        reject("orphan chart data")
        foreign.unlink()
        committed.write_bytes(bytes([1]) + raw[1:])
        reject("active chart data differs")
        committed.unlink()
        reject("active chart checkpoint differs")
        committed.write_bytes(raw)
        snapshot = active / "progress.json"
        q.publish(snapshot, q.canonical({**batch.read(snapshot), "completed": 2}))
        reject("missing acknowledged chart manifest")

    def test_completed_center_cannot_recompute_a_lost_manifest(self):
        active = self.args.out / "active"
        check = batch.checked_result

        def remove_manifest(*args):
            (active / "partial/jet-1.json").unlink()
            return check(*args)

        with patch.object(batch, "checked_result", remove_manifest):
            with self.assertRaisesRegex(ValueError, "missing chart manifest"):
                batch.run(self.args)
        # Reopening the directory also sees evidence of evaluation, even
        # without the latest progress snapshot or the completed flag.
        (active / "progress.json").unlink()
        with self.assertRaisesRegex(ValueError, "missing chart manifest"):
            batch.run(self.args)
        self.assertEqual(self.invoked, [(0, 0)])
        self.assertTrue((active / "partial/jet-1.q144").is_file())
        self.assertFalse((self.args.out / "partial/center-0.json").exists())

    def test_unexpected_files_and_corrupt_payload_stop_cleanup(self):
        out = self.args.out
        retire = batch.retire

        def extra(*args):
            (out / "active/unrelated").write_bytes(b"keep")
            return retire(*args)

        with patch.object(batch, "retire", extra), self.assertRaisesRegex(ValueError, "unexpected"):
            batch.run(self.args)
        self.assertEqual((out / "active/unrelated").read_bytes(), b"keep")
        (out / "active/unrelated").unlink()
        (out / "active/center.request").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed center scratch"):
            batch.run(self.args)
        self.assertTrue((out / "active/center.expected").is_file())
        self.assertFalse((out / "partial/center-0.json").exists())


if __name__ == "__main__":
    unittest.main()
