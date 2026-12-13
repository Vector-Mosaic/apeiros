"""Independent finite controls for the center comparison on staging."""

from __future__ import annotations

import array
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from fractions import Fraction
from itertools import islice
from types import SimpleNamespace
from unittest.mock import patch

if __package__:
    from . import geometry as geo
    from . import qualify
else:
    import geometry as geo
    import qualify


def raw_character(m, k, pattern, n):
    # Use actual HNF rows and a set of squares, bypassing both the normalized
    # line coordinates and Euler's criterion in the producer.
    j, b, c = geo.chart(pattern, n)
    value = 1
    for q in (7, 11, 83, 8):
        x, y = (m, k) if m % q else (0, geo.L // m)
        u, v = x - c*y, y - b*(x - c*y)
        t = u * (j*u + n*v) % q
        if not t or (q == 8 and t % 2 == 0):
            return 0
        if q == 8:
            value *= 1 if t < 4 else -1
        elif t not in SQUARES[q]:
            value *= -1
    return value


SQUARES = {p: {x*x % p for x in range(1, p)} for p in (7, 11, 83)}


def example_plan():
    return {
        "schema": "level90-plan.v1", "center": {"x": [-2, 7], "y": [4, 3]}, "n": 1009,
        "characters": [{"j": 37, "b": -5, "c": 180}, {"j": -7, "b": 8, "c": -90}],
        "terms": [{"pattern": 1, "x": 90, "y": -90, "sign": -1},
                  {"pattern": 0, "x": 0, "y": 0, "sign": 1},
                  {"pattern": 1, "x": -3, "y": 4, "sign": 1}],
    }


class Geometry(unittest.TestCase):
    def test_private_pipes_preserve_order_and_drain_only_admitted_work(self):
        parent = os.getpid()
        # Larger than a typical pipe buffer, like an actual 64-row Q144 block.
        size = 64 * geo.COLUMNS * geo.WIDTH

        def compute(i):
            return os.getpid(), bytes([i]) * size

        with patch.object(os, "sched_getaffinity", return_value={0, 1}):
            rows = geo.ordered_blocks(range(6), compute)
            self.assertEqual(len({pid for pid, _ in rows}), 2)
            self.assertNotIn(parent, {pid for pid, _ in rows})
            self.assertEqual([v for _, v in rows], [bytes([i]) * size for i in range(6)])
            completed = {}
            geo.process_blocks(range(6), compute, completed.__setitem__, lambda: bool(completed))
            self.assertEqual(set(completed), {0, 1})
            for index, (_, value) in completed.items():
                self.assertEqual(value, bytes([index]) * size)

    def test_private_pipe_failure_is_terminal_and_reaps_children(self):
        parent = os.getpid()

        def fail(i):
            if i:
                return i
            raise ArithmeticError("invalid mask")

        def abandon(_):
            if os.getpid() == parent:
                raise AssertionError("expected child process")
            os._exit(2)

        def reject(index, value):
            raise ValueError("publication failed")

        before = {child.pid for child in geo.multiprocessing.active_children()}
        with self.assertRaisesRegex(ArithmeticError, "invalid mask"):
            geo.ordered_blocks([0, 1], fail)
        with self.assertRaisesRegex(RuntimeError, "without its block"):
            geo.ordered_blocks([0], abandon)
        with self.assertRaisesRegex(ValueError, "publication failed"):
            geo.process_blocks([1, 2], fail, reject)
        self.assertFalse({child.pid for child in geo.multiprocessing.active_children()} - before)

    def test_grouped_admission_stops_and_reaps_on_failed_commit(self):
        seen = {}
        def commit(batch):
            for i, value in batch:
                self.assertNotIn(i, seen)
                seen[i] = value

        before = {child.pid for child in geo.multiprocessing.active_children()}
        with patch.object(os, "sched_getaffinity", return_value={0, 1, 2}):
            geo.process_blocks(range(10), lambda i: i*i, commit, lambda: bool(seen), grouped=True)
            self.assertEqual(seen, {0: 0, 1: 1, 2: 4})
            with self.assertRaisesRegex(OSError, "group failed"):
                def fail(_):
                    raise OSError("group failed")
                geo.process_blocks(range(10), lambda i: i, fail, grouped=True)
        self.assertFalse({child.pid for child in geo.multiprocessing.active_children()} - before)

    def test_durable_group_order_recovery_and_rejection(self):
        with tempfile.TemporaryDirectory() as tmp, qualify.ThreadPoolExecutor(3) as pool:
            blocks = {"jet-0": [1], "jet-1": [0], "jet-2": [2]}
            def reopen():
                return qualify.Checkpoints(Path(tmp), {"blocks": blocks}, list(blocks))

            def row(index):
                data = bytes([index+1]) * (geo.WIDTH*geo.COLUMNS)
                return f"jet-{index}", 1, data, {"errors": [str(index)], "sha256": qualify.sha(data)}

            first, second, last = map(row, range(3))
            original = qualify._replace_synced_file
            state = reopen()
            with self.assertRaisesRegex(ValueError, "coverage"):
                state.save_jets([first, first], pool)
            with self.assertRaisesRegex(ValueError, "digest"):
                state.save_jets([(*first[:3], second[3])], pool)
            self.assertFalse(list(state.parts.iterdir()))

            # The first directory sync must see all payloads and no
            # manifests. A failure there leaves the whole group pending.
            def fail(directory):
                self.assertEqual(set(p.name for p in directory.iterdir()),
                                 {"jet-0.q144", "jet-1.q144"})
                raise OSError("payload barrier failed")
            with patch.object(qualify, "sync_directory", fail), self.assertRaisesRegex(OSError, "payload barrier"):
                state.save_jets([second, first], pool)
            state = reopen()
            self.assertFalse(state.done)

            # Interrupt one manifest after the other has been renamed.
            def admit_one(path, data):
                if path.name == "jet-1.json":
                    raise OSError("manifest failed")
                original(path, data)
            with qualify.ThreadPoolExecutor(1) as serial, patch.object(qualify, "_replace_synced_file", admit_one):
                with self.assertRaisesRegex(OSError, "manifest failed"):
                    state.save_jets([first, second], serial)
            state = reopen()
            self.assertEqual(list(state.done), ["jet-0"])
            state.save_jets([last, second], pool)
            events = [json.loads(line) for line in (state.out / "progress.jsonl").read_bytes().splitlines()]
            self.assertEqual([(e["phase"], e["completed_jets"]) for e in events[-2:]],
                             [("jet-2", 2), ("jet-1", 3)])
            self.assertEqual(qualify.checked_json(state.out / "progress.json")["completed"], 3)
            values, errors = qualify.collect_jets(reopen(), blocks)
            self.assertEqual(values, second[2]+first[2]+last[2])
            self.assertEqual(errors, [1, 0, 2])
            with self.assertRaisesRegex(RuntimeError, "already committed"):
                state.save_jets([first], pool)
            (state.parts / "jet-1.q144").write_bytes(first[2])
            with self.assertRaisesRegex(ValueError, "incorrect orbit"):
                qualify.collect_jets(reopen(), blocks)

    def test_private_plan_validation_and_mask_control(self):
        raw = qualify.canonical(example_plan())
        plan = geo.parse_plan(raw)
        self.assertEqual(plan.center, (Fraction(-2, 7), Fraction(4, 3)))
        self.assertEqual(plan.sha256, qualify.sha(raw))
        self.assertNotEqual(plan.sha256, geo.parse_plan(raw + b" ").sha256)
        masks = geo.supports(geo.ROWS, 2, plan.n, characters=plan.characters)
        geo.verify_plan_supports(plan, masks, parallel=True)
        masks[1][17] *= -1
        with self.assertRaisesRegex(ArithmeticError, "direct character"):
            geo.verify_plan_supports(plan, masks)
        for path, value in (
            (["schema"], "unknown"), (["unknown"], 1), (["n"], 0), (["n"], 83),
            (["center", "x"], [0, 0]), (["center", "y"], [-1, 2]), (["center", "x"], 0.5),
            (["characters"], []), (["characters", 0, "c"], 2), (["characters", 1, "b"], True),
            (["terms"], []), (["terms", 1, "sign"], 0), (["terms", 2, "x"], 91),
            (["terms", 0, "y"], -91), (["terms", 1, "pattern"], 1), (["terms", 0, "pattern"], -1),
        ):
            with self.subTest(path=path, value=value):
                sample = example_plan()
                obj = sample
                for field in path[:-1]:
                    obj = obj[field]
                obj[path[-1]] = value
                with self.assertRaises(ValueError):
                    geo.parse_plan(qualify.canonical(sample))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            geo.parse_plan(b'{"n":17,' + raw[1:])

    def test_plan_denominator_and_point_specific_tail(self):
        # P(z) = (3-2i) + (7+5i)z. Check the rational evaluation of the
        # signed plan independently of both Horner and the moment recurrence.
        terms = ((0, 3, 4, -1), (0, 0, 0, 1), (0, -3, 4, 1))
        row = [3 << 144, -2 << 144, 7 << 144, 5 << 144] + [0] * (geo.COLUMNS - 4)
        outer = geo.direct([row], [0], len(terms), 1, terms=terms)
        self.assertEqual(outer["denominator_bits"], 879)
        real = sum(s * (3 + Fraction(7*x - 5*y, 128)) for _, x, y, s in terms)
        imag = sum(s * (-2 + Fraction(5*x + 7*y, 128)) for _, x, y, s in terms)
        self.assertEqual(Fraction(int(outer["real"]), 1 << 879), real)
        self.assertEqual(Fraction(int(outer["imag"]), 1 << 879), imag)
        module = qualify.jets_module()
        occurrence = 3 * geo.SUPPORT
        finite = int(Fraction(module.MODEL_ERROR) * occurrence * (1 << geo.ERROR_BITS)) + 100
        outer["error_numerator"] = str(finite)
        scope = qualify.analytic_error([range(geo.SUPPORT)], 3, 1, False, outer, terms)
        self.assertEqual(scope["charged_jet_occurrences"], occurrence)
        tail = int(scope["taylor_tail_upper_numerator"])
        direct = module.taylor_tail(Fraction(5, 128)) * 2 * geo.SUPPORT * (1 << geo.ERROR_BITS)
        self.assertTrue(direct <= tail < direct + 1)
        self.assertEqual(int(outer["error_numerator"]), finite + tail)
        self.assertEqual(int(scope["finite_error_numerator"]), finite)

    def test_exact_geometric_division(self):
        for x, y in ((0, 0), (-90, 90), (90, 90), (1, -5), (80, 41)):
            for expected in geo._finite_sums(x, y):
                a, b, u, v = 0, 0, 1, 0
                for j in range(106):
                    a += u << (8 * (105-j))
                    b += v << (8 * (105-j))
                    u, v = u*x - v*y, u*y + v*x
                self.assertEqual(expected, (a, b))
                x, y = -y, x

    def test_orbit_and_all_signs(self):
        rows = geo.orbit()
        self.assertEqual(sorted(i for i, _, _ in rows), list(range(64512)))
        self.assertEqual(set(m for _, m, _ in rows[:8]), set(geo.DIVISORS))
        for p, pattern in enumerate(geo.supports(len(rows), 3, 1009)):
            expected = []
            for i, (_, m, k) in enumerate(rows, 1):
                weight = raw_character(m, k, p, 1009)
                if weight:
                    expected.append(i * weight)
            self.assertEqual(len(expected), 19680)
            self.assertEqual(pattern.tolist(), expected)
        with self.assertRaises(ValueError):
            geo.supports(17, 3, 7)

    def test_distinct_charts_up_to_sign(self):
        n = 1_000_000_007
        after = next(islice(geo._chart_indices(n), geo.L, None))
        self.assertEqual(after, (n - 1 - 3 + 16) // 17)
        for q in geo.MODULI:
            self.assertEqual(geo._weights(q, geo.L, n), geo._weights(q, 0, n))
        ids = geo.distinct_charts(1024, 1009)
        self.assertEqual(len(ids), 1024)
        self.assertEqual(sorted(set(ids)), ids)
        # Compare raw signed supports at both ends of the generated sequence.
        subset = ids[:4] + ids[-4:]
        signatures = set()
        controls = geo.supports(geo.ROWS, len(subset), 1009, chart_ids=subset)
        for support in controls:
            signatures.add(tuple(support) if support[0] > 0 else tuple(-x for x in support))
        self.assertEqual(len(signatures), len(subset))
        self.assertEqual(controls, geo.supports(geo.ROWS, len(subset), 1009, chart_ids=subset, parallel=True))
        self.assertEqual(geo.oracle(geo.ROWS, controls, len(subset), 19, distinct=True),
                         geo.oracle(geo.ROWS, controls, len(subset), 19, distinct=True, parallel=True))
        with self.assertRaises(ValueError):
            geo.supports(8, len(subset), 1009, chart_ids=subset)
        with self.assertRaises(ValueError):
            geo._geometric_outer([None] * 3, [], 3, 7, True)
        self.assertEqual(sorted(p for p, _ in geo.labels(1024, 1024, 19, True)), list(range(1024)))

    def test_quantization_encloses_all_terms(self):
        from flint import acb, arb, ctx
        with ctx.workprec(320):
            jet = [acb(arb((-1)**j * (j + 1))/3, arb(j + 1)/7) for j in range(106)]
            # Exercise exact ties and a broad input ball.
            jet[0] = acb(arb(1)/(1 << 145), arb("1 +/- 1e-31"))
            jet[1] = acb(-arb(3)/(1 << 143))
            model = "1.623e-38"
            values, error = geo.quantize(jet, model)
            self.assertEqual(geo.decode(geo.encode(values)), values)
            delta = sum((jet[j] / (1 << (2*j))
                         - acb(*values[2*j:2*j+2]) / (1 << 144)).abs_upper()
                        for j in range(106))
            self.assertGreaterEqual(arb(error)/(1 << geo.ERROR_BITS), delta + arb(model))
            jet[1] = acb(1 << 32)
            with self.assertRaises(OverflowError):
                geo.quantize(jet, model)
            with self.assertRaises(ValueError):
                geo.quantize(jet, "-1")
            with self.assertRaises(ValueError):
                geo.quantize(jet[:-1], "0")


class Native(unittest.TestCase):
    def setUp(self):
        self.exe = Path(os.environ["CENTER_CONTRACT"]).resolve(strict=True)
        space = tempfile.TemporaryDirectory()
        self.addCleanup(space.cleanup)
        self.root = Path(space.name)

    def test_external_schedule_consumption_and_rejection(self):
        plan = geo.parse_plan(qualify.canonical(example_plan()))
        terms = plan.terms
        masks = [array.array("i", [1, -2, 4]), array.array("i", [-2, 3])]
        data = [[(j*i - 17) << (70 + (i+j) % 70) for j in range(geo.COLUMNS)] for i in range(4)]
        request, answer, schedule = (self.root / f for f in ("input", "actual", "terms.le"))
        with request.open("wb") as stream:
            geo.write_header(stream, 4, masks)
            stream.write(b"".join(map(geo.encode, data)))
        command = [self.exe, "run", "sparse", "fused", request, answer, self.root, "1",
                   str(len(terms)), "parallel", "plan", schedule]
        for selected in (terms, terms[:2]):
            expected, outer = geo.oracle(4, masks, len(selected), 1, (data, [0]*4), terms=selected)
            schedule.write_bytes(b"".join(geo.TERM.pack(*t) for t in selected))
            command[8] = str(len(selected))
            for kernel, route in (("dense", "sorted"), ("sparse", "sorted"), ("sparse", "fused")):
                command[2:4] = [kernel, route]
                actual = json.loads(subprocess.check_output(command))
                self.assertEqual(actual["labels"], "plan")
                self.assertEqual(actual["schedule_bytes"], len(selected)*16)
                self.assertEqual(answer.read_bytes(), expected)
                for field in ("real", "imag", "denominator_bits"):
                    self.assertEqual(actual[field], outer[field])
                answer.unlink()
        good = schedule.read_bytes()
        for bad in (good[:-1], good + b"x", good[:16]*2,
                    *(geo.TERM.pack(*t) + good[16:] for t in
                      ((2, 0, 0, 1), (1, -91, 3, 1), (1, 5, 91, 1), (1, 7, 8, 0)))):
            schedule.write_bytes(bad)
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 1)
            self.assertFalse(answer.exists())
        self.assertNotEqual(subprocess.run(command[:-1], capture_output=True).returncode, 0)

    def test_exact_carries_and_rejected_inputs(self):
        n = 19
        lim = (1 << 174) - 1
        values = [0, 1, -1, lim, -lim, (1 << 64)-1, -(1 << 127), (1 << 160)-1]
        data = [[values[(i+j) % len(values)] for i in range(geo.COLUMNS)] for j in range(n)]
        weights = [array.array("i", w) for w in ([], [1, -2, 19],
                   [i if i % 2 else -i for i in range(1, n+1)])]
        expected, total = geo.oracle(n, weights, 67, 3, (data, [0] * n))
        packed = b"".join(geo.encode(row) for row in data)
        self.assertEqual(geo.oracle(n, weights, 67, 3, (packed, [0] * n)), (expected, total))
        tiled = [*weights, array.array("i", [2, -5, 6])]
        radii = [2**70 + i for i in range(n)]
        direct = geo.oracle(n, tiled, 4, 19, (data, radii), distinct=True)
        self.assertEqual(geo.oracle(n, tiled, 4, 19, (packed, radii), distinct=True, parallel=True), direct)
        self.assertEqual(int(direct[1]["error_numerator"]),
                         sum(radii[abs(w)-1] for pat in tiled for w in pat))
        request, result = self.root / "request", self.root / "actual"
        with request.open("wb") as stream:
            geo.write_header(stream, n, weights)
            for row in data:
                stream.write(geo.encode(row))
        cmd = [self.exe, "run", "sparse", "fused", request, result, self.root, "3", "67"]
        for mode, route, reader in (("dense", "sorted", "parallel"),
                                    ("sparse", "sorted", "parallel"),
                                    ("sparse", "fused", "serial"),
                                    ("sparse", "fused", "parallel")):
            cmd[2:4] = [mode, route]
            got = json.loads(subprocess.check_output([*cmd, reader]))
            self.assertEqual(got["reader"], reader)
            self.assertEqual(result.read_bytes(), expected)
            for field in ("real", "imag", "denominator_bits"):
                self.assertEqual(got[field], total[field])
            self.assertEqual(got["scratch_bytes"] == 0, route == "fused")
            result.unlink()

        good = request.read_bytes()
        index = 24 + 4*(len(weights) + 1)
        start = index + sum(map(len, weights))*4
        for corrupt in (b"bad" + good[3:], good[:-1], good+b"x",
                        good[:28] + struct.pack("<I", 4) + good[32:],
                        good[:index] + struct.pack("<i", -(1 << 31)) + good[index+4:],
                        good[:index] + struct.pack("<i", n+1) + good[index+4:],
                        good[:index+4] + struct.pack("<i", 1) + good[index+8:],
                        good[:start] + (1 << 174).to_bytes(24, "little") + good[start+24:]):
            request.write_bytes(corrupt)
            failure = subprocess.run(cmd, capture_output=True)
            self.assertEqual(failure.returncode, 1)
            self.assertFalse(result.exists())

    def test_distinct_scratch_against_closed_form(self):
        patterns = geo.supports(137, 8, 1009)
        expected, outer = geo.oracle(137, patterns, 8, 19, distinct=True)
        request, result = self.root / "request", self.root / "actual"
        with request.open("wb") as stream:
            geo.write_header(stream, 137, patterns)
            stream.write(subprocess.check_output([self.exe, "fixture", "137", "19"]))
        for route, reader in (("sorted", "serial"), ("fused", "parallel")):
            cmd = [self.exe, "run", "sparse", route, request, result, self.root, "19", "8", reader, "distinct"]
            answer = json.loads(subprocess.check_output(cmd))
            self.assertEqual(result.read_bytes(), expected)
            for field in ("real", "imag", "denominator_bits"):
                self.assertEqual(answer[field], outer[field])
            result.unlink()
        cmd[-3] = "7"
        failed = subprocess.run(cmd, capture_output=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(b"power-of-two pattern bijection", failed.stderr)
        self.assertFalse(result.exists())

    def test_folded_full_orbit_and_incompatible_signs(self):
        # A sparse file has a complete declared orbit. Include nonzero rows
        # from all eight dyadic positions and carry-sensitive extreme digits.
        ids = geo.distinct_charts(4, 1009)
        patterns = geo.supports(geo.ROWS, len(ids), 1009, chart_ids=ids)
        active = [i for i, (_, m, k) in enumerate(geo.orbit())
                  if k % (6391 // m) < 2]
        limit = (1 << 174) - 1
        data = [[(limit - i - j) * (-1 if (i*j) % 3 == 0 else 1)
                 for j in range(geo.COLUMNS)] for i in active]
        # Arrange D_0 = 2^174 and D_2 = 0 for the first odd group. Internal
        # folds are safe but exporting this input would violate the wire bound.
        for i, row in zip(active, data):
            _, m, k = geo.orbit()[i]
            if m == 1 and not k % 6391:
                row[0] = {0: limit, 4: -1}.get(k % 8, 0)
        index = {r + 1: i + 1 for i, r in enumerate(active)}
        compressed = [[index[abs(w)] * (1 if w > 0 else -1) for w in pat if abs(w) in index]
                      for pat in patterns]
        expected, outer = geo.oracle(len(active), compressed, 67, 5, (data, [0] * len(active)))
        request, result = self.root / "request", self.root / "actual"
        with request.open("wb") as stream:
            geo.write_header(stream, geo.ROWS, patterns)
            start = stream.tell()
            stride = geo.COLUMNS * geo.WIDTH
            stream.truncate(start + geo.ROWS * stride)
            for i, digits in zip(active, data):
                stream.seek(start + i * stride)
                stream.write(geo.encode(digits))
        command = [self.exe, "run", "folded", "fused", request, result, self.root, "5", "67"]
        got = json.loads(subprocess.check_output(command))
        self.assertEqual(got["terms"], 4 * got["effective_terms"])
        self.assertEqual(result.read_bytes(), expected)
        for field in ("real", "imag", "denominator_bits"):
            self.assertEqual(got[field], outer[field])
        result.unlink()
        export_config = SimpleNamespace(binary=self.exe, out=self.root)
        case = dict(seed=5, patterns=4, records=67, labels="repeated")
        rejected = qualify.export_folded(export_config, case, request, result, expected, outer)
        self.assertFalse(rejected["eligible"])
        self.assertEqual(rejected["reason"], "component_bound")
        self.assertFalse((self.root / "center.folded.request").exists())
        self.assertFalse((self.root / "center.folded.expected").exists())

        scaled = [[x // 4 for x in row] for row in data]
        expected, outer = geo.oracle(len(active), compressed, 67, 5, (scaled, [0] * len(active)))
        with request.open("r+b") as stream:
            for i, row in zip(active, scaled):
                stream.seek(start + i * stride)
                stream.write(geo.encode(row))
        export = qualify.export_folded(export_config, case, request, result, expected, outer)
        self.assertTrue(export["eligible"])
        self.assertEqual(export["terms"], 4 * 4920)
        self.assertEqual(export["rows"], 32256)
        self.assertEqual((self.root / "center.folded.expected").read_bytes(), expected)
        for kind in ("request", "expected"):
            self.assertEqual((self.root / ("center.folded." + kind)).stat().st_nlink, 1)
        result.unlink()
        terms = ((2, -15, 27, -1), (0, 90, -90, 1), (1, 8, 0, 1), (3, 14, 14, -1), (2, 0, 0, 1))
        schedule = self.root / "terms.le"
        schedule.write_bytes(b"".join(geo.TERM.pack(*t) for t in terms))
        expected, outer = geo.oracle(len(active), compressed, len(terms), 1,
                                     (scaled, [0] * len(active)), terms=terms)
        actual = json.loads(subprocess.check_output([*command[:-2], "1", str(len(terms)), "parallel",
                                                      "plan", schedule]))
        self.assertEqual(result.read_bytes(), expected)
        for field in ("real", "imag", "denominator_bits"):
            self.assertEqual(actual[field], outer[field])
        result.unlink()
        with request.open("r+b") as stream:
            stream.seek(24 + 4 * (len(ids) + 1))
            stream.write(struct.pack("<i", -patterns[0][0]))
        failed = subprocess.run(command, capture_output=True)
        self.assertEqual(failed.returncode, 1)
        self.assertIn(b"invalid dyadic character signs", failed.stderr)
        self.assertFalse(result.exists())

    def test_signal_recovery_and_corruption(self):
        work = self.root / "replay"
        command = [sys.executable, "-B", Path(__file__).with_name("qualify.py"),
                   "--binary", self.exe, "--out", work, "--profile", "smoke", "--rounds", "2"]
        with subprocess.Popen(command) as process:
            progress = work / "progress.json"
            while process.poll() is None:
                if progress.exists() and json.loads(progress.read_bytes())["completed"] > 0:
                    process.send_signal(signal.SIGTERM)
                    break
                time.sleep(0.001)
            self.assertEqual(process.wait(), 75)
        snap = json.loads(progress.read_bytes())
        self.assertGreater(snap["completed"], 0)
        self.assertLess(snap["completed"], snap["total"])
        first = work / "partial" / "sparse.json"
        exact_first = first.read_bytes()
        resumed = json.loads(subprocess.check_output(command))
        self.assertEqual(resumed["resumed_steps"], snap["completed"])
        self.assertEqual(first.read_bytes(), exact_first)
        report = json.loads((work / "report.json").read_bytes())
        self.assertEqual(len(report["cases"]), 3)
        self.assertEqual(len(report["held_out"]), 3)
        self.assertEqual(json.loads(subprocess.check_output(command))["sha256"], resumed["sha256"])

        def fails(args, reason):
            r = subprocess.run(args, capture_output=True)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn(reason.encode(), r.stderr)

        fails(command[:-1] + ["1"], "differs from checkpoint")
        broken = json.loads(exact_first)
        broken["entry"]["result"]["outer"]["real"] = "777"
        first.write_text(json.dumps(broken))
        fails(command, "checkpoint coverage or digest mismatch")
        first.write_bytes(exact_first)
        (work / "center.expected").write_bytes(b"x")
        fails(command, "retained request or answer corrupted")

    @unittest.skipUnless(os.getenv("CENTER_COMPARATOR"), "supply the staged vm-performance executable")
    def test_jet_report_reuse_checks_selected_and_stale_invocations(self):
        command = [sys.executable, "-B", Path(__file__).with_name("qualify.py"),
                   "--binary", self.exe, "--comparator", os.environ["CENTER_COMPARATOR"],
                   "--profile", "jet"]

        def run(name, samples=8, *options):
            out = self.root / name
            status = json.loads(subprocess.check_output(
                [*command, "--samples", str(samples), "--out", out, *options]))
            self.assertEqual(status["status"], "completed")
            return json.loads((out / "report.json").read_bytes())

        measured = run("measured")
        first = measured["cases"][0]
        comparison = first["comparison"]
        self.assertEqual(len(first["trials"]), 24)
        # Make an isolated selector test fixture with a known nonbaseline
        # winner, irrespective of host timing noise. Leave the measured report
        # unmodified on disk. Its cached winner must not drive dispatch.
        for row in comparison["measured"]["evidence"]["series"]:
            row["samples_ns"] = [1 if row["name"] == "dense-sorted" else 10] * 8
        comparison["selection"]["winner"] = "sparse-sorted"
        prior = self.root / "selector-control.json"
        prior.write_bytes(qualify.canonical(measured))
        reused = run("reused", 8, "--reuse", prior)["cases"][0]
        self.assertNotIn("comparison", reused)
        self.assertEqual(reused["trials"], [])
        self.assertEqual(reused["reuse"]["report_sha256"], qualify.file_sha(prior))
        self.assertEqual(reused["executed"]["method"], "dense-sorted")
        self.assertEqual(reused["executed"]["sha256"], first["executed"]["sha256"])
        self.assertEqual(reused["outer"], first["outer"])
        stale = run("stale", 9, "--reuse", prior)["cases"][0]
        self.assertEqual(stale["trials"], [])
        self.assertEqual(stale["executed"]["method"], "sparse-fused")
        self.assertNotEqual(stale["input_sha256"], first["input_sha256"])
        self.assertNotEqual(stale["executed"]["sha256"], first["executed"]["sha256"])

        # A changed report cannot reuse a previous checkpoint silently.
        comparison["selection"]["winner"] = "other"
        prior.write_bytes(qualify.canonical(measured))
        fail = subprocess.run([*command, "--samples", "8", "--out", self.root / "reused",
                               "--reuse", prior], capture_output=True)
        self.assertNotEqual(fail.returncode, 0)
        self.assertIn(b"differs from checkpoint", fail.stderr)
        comparison["measured"]["action"] = "run"
        prior.write_bytes(qualify.canonical(measured))
        with self.assertRaisesRegex(ValueError, "passive"):
            qualify.prior_comparison(prior)

    def test_analytic_checkpoint_and_error(self):
        work = self.root / "jets"
        command = [sys.executable, "-B", Path(__file__).with_name("qualify.py"),
                   "--binary", self.exe, "--out", work, "--profile", "jet", "--samples", "16"]
        verdict = json.loads(subprocess.check_output(command))
        self.assertEqual(json.loads(subprocess.check_output(command))["sha256"], verdict["sha256"])
        report = json.loads((work / "report.json").read_bytes())
        self.assertEqual(report["generation"]["rows"], 16)
        outer = report["cases"][0]["outer"]
        scope = outer["error_scope"]
        occurrences = scope["charged_jet_occurrences"]
        allowance = Fraction(scope["model_allowance_total"])
        self.assertEqual(allowance, occurrences * Fraction(report["generation"]["model_error_per_jet"]))
        total = int(outer["error_numerator"])
        self.assertGreater(total, 0)
        self.assertGreaterEqual(total, allowance * (1 << geo.ERROR_BITS))
        self.assertEqual(total - int(scope["remaining_radius_upper_numerator"]),
                         int(allowance * (1 << geo.ERROR_BITS)))
        for arguments, reason in ((["--patterns", "8"], b"requires all 64512 rows"),
                                  (["--plan", "unused.json"], b"requires a full jet center"),
                                  (["--emit-folded"], b"requires a complete 64512-row orbit"),
                                  (["--patterns", "7"], b"positive power of two"),
                                  (["--patterns", "262144"], b"positive power of two")):
            failed = subprocess.run([*command, *arguments], capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn(reason, failed.stderr)
        part = next((work / "partial").glob("*.q144"))
        data = bytearray(part.read_bytes())
        data[-1] ^= 1
        part.write_bytes(data)
        error = subprocess.run(command, capture_output=True)
        self.assertNotEqual(error.returncode, 0)
        self.assertIn(b"incorrect orbit sample", error.stderr)


if __name__ == "__main__":
    unittest.main()
