"""Staging checks of authoring, independent arithmetic and receipt handling. No device access."""

from array import array
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import sys
import unittest


ROOT = Path(os.environ.get("VM_RH_CALCULATION_ROOT", Path(__file__).resolve().parents[1])).resolve()
sys.path.insert(0, str(ROOT))
from engineering import expression, expression_examples
from engineering.expression import Coverage, Job, Mismatch, Program, output_size


ORACLE = "sha256:" + "d"*64
PACKAGE = dict(packageId="rh-calculations", identity="sha256:" + "1"*64)
RELEASE = "2"*64


def words(*values):
    return struct.pack(f"<{len(values)}I", *values)


def replace(data, offset, value):
    return data[:offset] + words(value) + data[offset+4:]


class ExpressionTest(unittest.TestCase):
    def test_examples(self):
        for module in (expression, expression_examples):
            self.assertEqual(Path(module.__file__).resolve().parent, ROOT / "engineering")
        for builder in (expression_examples.determinants, expression_examples.automata):
            job, direct = builder()
            control, same = builder(reuse=False)
            self.assertEqual(job.encode(), replace(control.encode(), 36, 1))
            self.assertEqual(direct, same)
            for current in (job, control):
                decoded = Job.decode(current.encode())
                self.assertEqual(decoded, current)
                self.assertEqual(decoded.reference(), direct)
                self.assertEqual(decoded.verify(direct), sha256(direct).hexdigest())
                self.assertEqual(len(direct), current.output_bytes)
                self.assertEqual(len(direct), output_size(current.encode(), len(current.encode())))

    def test_wire_and_frozen_data(self):
        a, b = [6, 10], array("I", [8, 18])
        p = Program(lanes=2, rounds=3, modulus=5, columns=(a, b))
        formula = p.finish(p.x + p.columns[0], p.y + p.columns[1])
        a[0] = b[0] = 0
        first, second = (0xFFFFFFFF, 4, 6, 8), (13, 2, 3, 0)
        job = formula.job((first, second))
        expected = (b"RHMATH02" + words(6, 2, 2, 2, 2, 2, 1, 1) + words(5, 3, 10, 11)
                    + words(1, 2, 8, 0, 1, 3, 9, 0) + words(6, 10, 8, 18) + words(*first, *second))
        self.assertEqual(job.encode(), expected)
        self.assertEqual(job.input_sha256, sha256(expected).hexdigest())
        self.assertEqual(job.reference(), words(3, 0, 1, 3))
        self.assertEqual(job.part(1, 2), Job.decode(expected).formula.job([second]))
        self.assertIs(job.part(0, 1).formula, job.formula)
        for bounds in ((0, 0), (-1, 1), (0, 3), (1, 0), (False, 1)):
            with self.assertRaises(ValueError):
                job.part(*bounds)

    def test_arithmetic_and_state(self):
        seeds = [(0xFFFFFFFF, 9, 3, 0), (0xFFFFFFFE, 7, 6, 1), (2, 2, 2, 2)]
        for modulus in (2, 6, 2**31 - 1, 0):
            p = Program(lanes=11, rounds=13, modulus=modulus)
            flag = p.choose(p.lane, p.x < p.y, p.x == p.y)
            x = p.choose(flag, p.x * p.s[2] + p.step, p.y - p.s[3] + p.lane)
            job = p.finish(x, -3 - p.x).job(seeds)
            want = []
            m = modulus or 2**32
            for a, b, c, d in seeds:
                for i in range(11):
                    x, y = a % m, b % m
                    for r in range(13):
                        take = x < y if i % m else x == y
                        x, y = ((x*c + r) if take else (y-d+i)) % m, (-3-x) % m
                    want.append(x)
            self.assertEqual(job.reference(), words(*want))
        p = Program(lanes=1, rounds=5)
        swap = p.finish(p.y, p.x)
        self.assertEqual(len(swap.nodes), 1)
        self.assertEqual(swap.job(seeds).reference(), words(9, 7, 2))

    def test_unsigned_word_operations(self):
        shifts = (0, 1, 31, 32, 33, 63, 255, 0xFFFFFFFF)
        rows = ((0xFFFFFFFF, 0xFFFFFFFF, 17, 0xFFFFFFFF), (0x80000000, 7, 1, 0x7FFFFFFF))
        p = Program(lanes=len(shifts), rounds=1, columns=(shifts,))
        shift, = p.columns
        value = p.mulhi(p.x, p.y) ^ (p.x*p.s[2])
        bits = ((value >> shift) | (1 << shift)) & p.s[3]
        job = p.finish(bits + 97*p.popcount(bits), 0).job(rows)
        expected = []
        for a, b, c, mask in rows:
            v = ((a*b) // 2**32) ^ (a*c % 2**32)
            for s in shifts:
                k = s % 32
                field = ((v // 2**k) | 2**k) & mask
                expected.append((field + 97*bin(field).count("1")) % 2**32)
        self.assertEqual(job.reference(), words(*expected))

    def test_limits_and_common_terms(self):
        p = Program(lanes=1, rounds=65535, columns=[[0]]*32)
        shared = p.x + p.y
        self.assertEqual(len(p.finish(shared * (p.x+p.y), p.x).nodes), 2)
        x = p.x
        for _ in range(255):
            x = x + p.y
        formula = p.finish(x, p.x)
        self.assertEqual(len(formula.nodes), 255)
        request = formula.job([(0, 1, 2, 3)]).encode()
        self.assertEqual(output_size(request[:4136], len(request)), 4)
        self.assertEqual(Job.decode(request).encode(), request)
        with self.assertRaises(ValueError):
            output_size(request[:4135], len(request))
        with self.assertRaises(ValueError):
            p.finish(x + p.y, p.x)
        self.assertEqual(len(p.finish(p.x * 2, 2).nodes), 2)

    def test_invalid_authoring(self):
        for kwargs in (dict(lanes=0), dict(lanes=-1), dict(lanes=True), dict(lanes=2**32),
                       dict(rounds=0), dict(rounds=65536), dict(rounds=1.0), dict(modulus=True),
                       dict(modulus=1), dict(modulus=2**31), dict(columns=[[0]]*33),
                       dict(columns=[[]]), dict(columns=[[True]]), dict(columns=[[-1]])):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Program(**(dict(lanes=1, rounds=1) | kwargs))
        p = Program(lanes=1, rounds=1, modulus=7)
        other = Program(lanes=1, rounds=1)
        with self.assertRaises(TypeError):
            bool(p.x == 1)
        for invalid in (lambda: p.x + other.y, lambda: p.x + False, lambda: p.finish(p.x, other.y),
                        lambda: p.x >> 2, lambda: p.mulhi(1, 2), lambda: p.popcount(p.y)):
            with self.assertRaises(ValueError):
                invalid()
        formula = p.finish(-1, 6)
        self.assertEqual(formula.nodes, ((0, 6, 0, 0),))
        for rows in ([], [(1, 2, 3)], [(1, 2, 3, 4, 5)], [(True, 2, 3, 4)], [(1, 2, -1, 4)],
                     [(0, 0, 0, 2**32)]):
            with self.assertRaises(ValueError):
                formula.job(rows)
        with self.assertRaises(ValueError):
            formula.job([(1, 2, 3, 4)], reuse=1)

    def test_malformed_requests(self):
        p = Program(lanes=1, rounds=3)
        data = p.finish(p.x+p.y, p.y).job([(5, 1, 0, 0)]).encode()
        bad = [data[:20], data[:-1], data + b"\0", b"RHMATH01" + data[8:]]
        for offset, value in ((8, 1), (12, 0), (16, 256), (20, 33), (24, 0), (28, 2), (32, 2),
                              (36, 2), (40, 1), (40, 2**31), (44, 0), (44, 65536), (48, 9), (52, 9),
                              (56, 14), (56, 12), (60, 8), (64, 8), (68, 1)):
            bad.append(replace(data, offset, value))
        bad.extend((replace(replace(data, 56, 6), 68, 8),       # select referencing itself
                    replace(replace(data, 56, 7), 40, 5),       # bitwise with a modulus
                    replace(data, 56, 0),                       # nonzero constant padding
                    replace(replace(replace(data, 56, 0), 64, 0), 40, 2)))  # literal == modulus
        for payload in bad:
            with self.subTest(request=payload.hex()):
                with self.assertRaises(ValueError):
                    Job.decode(payload)
                with self.assertRaises(ValueError):
                    output_size(payload, len(payload))
        # Claim a sparse input and a response too large for transport accounting.
        count = 200_000_000
        huge = replace(replace(data, 12, 2**32 - 1), 24, count)
        with self.assertRaisesRegex(ValueError, "transport extent"):
            output_size(huge, 72 + 16*count)


def transfer(tile, job_id, direct, *, phase="completed"):
    """Synthetic successful staging comparison. No filesystem or device state."""
    request, answer = sha256(tile.encode()).hexdigest(), sha256(direct).hexdigest()
    return dict(schema="rh.math.transfer.v1", job=job_id, verified=True,
                pin=dict(operation=6, input_sha256=request, input_bytes=len(tile.encode()),
                         expected_sha256=answer, expected_bytes=len(direct),
                         plan=dict(job=job_id, release=RELEASE, experiment="omit")),
                host=dict(schema="rh.math.stage.v1", job=job_id, release=dict(id=RELEASE),
                          phase=phase, request_sha256=request, result_sha256=answer,
                          release_evidence=dict(released=True)),
                guest=dict(verified=True, durable=True, result_sha256=answer,
                           compared_bytes=len(direct), logical_slices=tile.batches,
                           first_mismatch=None, first_mismatch_slice=None))


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        self.job, self.direct = expression_examples.determinants()
        self.coverage = Coverage(self.job, calculation_package=PACKAGE, release=RELEASE)

    def handoff(self, lo, hi, name):
        tile = self.job.part(lo, hi)
        extent = self.job.formula.lanes * 4
        answer = self.direct[lo*extent:hi*extent]
        reference = tile.pin(answer, oracle_identity=ORACLE)
        record = self.coverage.bind(lo, hi, job_id=name*32, reference=reference)
        receipt = transfer(tile, name*32, answer)
        return record, receipt, answer, reference

    def test_out_of_order_delivery_and_recovery(self):
        last, first = self.handoff(1, 3, "b"), self.handoff(0, 1, "a")
        record, receipt, answer, reference = last
        retained = self.coverage.accept(record, receipt, answer, reference=reference)
        self.assertNotIn("experiment", retained["pin"]["plan"])
        self.assertEqual(self.coverage.missing(), [(0, 1)])
        with self.assertRaises(ValueError):
            self.coverage.finish()
        for r, t, a, p in (last, self.handoff(0, 2, "c")):
            with self.assertRaisesRegex(ValueError, "overlapping"):
                self.coverage.accept(r, t, a, reference=p)

        restored = Job.decode(self.job.encode())
        restart = Coverage(restored, calculation_package=PACKAGE, release=RELEASE)
        pin = restored.part(1, 3).pin(answer, oracle_identity=ORACLE)
        a, b = json.loads(json.dumps([record, retained]))
        restart.accept(a, b, answer, reference=pin)
        self.assertEqual(restart.missing(), [(0, 1)])
        r, t, a, p = first
        t["host"]["phase"] = "acknowledged"
        restart.accept(r, t, a, reference=p)
        self.assertEqual(restart.missing(), [])
        self.assertEqual(restart.finish(), ((0, 1, "a"*32), (1, 3, "b"*32)))

    def test_repeated_parameters_need_distinct_deliveries(self):
        self.job = self.job.formula.job([(1, 0, 0, 0)] * 2)
        self.direct = self.job.reference()
        self.coverage = Coverage(self.job, calculation_package=PACKAGE, release=RELEASE)
        r, t, a, p = self.handoff(0, 1, "a")
        self.coverage.accept(r, t, a, reference=p)
        r, t, a, p = self.handoff(1, 2, "a")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.coverage.accept(r, t, a, reference=p)
        r, t, a, p = self.handoff(1, 2, "b")
        self.coverage.accept(r, t, a, reference=p)
        self.assertEqual(len(self.coverage.finish()), 2)

    def test_mismatch_diagnostics_no_partial_credit(self):
        record, receipt, answer, ref = self.handoff(0, 3, "e")
        offset = 4*(self.job.formula.lanes*2 + 4) + 2
        damaged = bytearray(answer)
        damaged[offset] ^= 0x10
        with self.assertRaises(Mismatch) as issue:
            self.coverage.accept(record, receipt, bytes(damaged), reference=ref)
        detail = issue.exception.detail
        self.assertEqual((detail["first_mismatch"], detail["batch"], detail["lane"]), (offset, 2, 4))
        self.assertEqual(detail["expected"] ^ detail["actual"], 0x100000)
        self.assertEqual(detail["result_sha256"], sha256(damaged).hexdigest())
        self.assertEqual(self.coverage.missing(), [(0, 3)])
        for invalid in (answer[:-4], answer + words(0)):
            with self.assertRaises(ValueError):
                self.job.verify(invalid, reference=ref)
            with self.assertRaises(ValueError):
                self.job.pin(invalid, oracle_identity=ORACLE)
        with self.assertRaises(ValueError):
            self.job.pin(replace(answer, 0, self.job.formula.modulus), oracle_identity=ORACLE)

    def test_changed_binding_and_false_confirmations(self):
        r, t, a, p = self.handoff(0, 3, "a")
        self.assertEqual(self.job.verify(a, reference=p), sha256(a).hexdigest())
        control, _ = expression_examples.determinants(reuse=False)
        with self.assertRaises(ValueError):
            control.verify(a, reference=p)
        with self.assertRaises(ValueError):
            self.job.pin(a, oracle_identity="unknown")
        for bad in (dict(r, parent_sha256="0"*64), dict(r, input_sha256="0"*64),
                    dict(r, oracle_identity="sha256:" + "9"*64), dict(r, release="0"*64),
                    dict(r, calculationPackage=dict(PACKAGE, identity=ORACLE)), dict(r, job="c"*32)):
            with self.assertRaises(ValueError):
                self.coverage.accept(bad, t, a, reference=p)
        for selector, value in (("verified", 1), ("verified", False), ("job", "b"*32),
                                ("guest.durable", False), ("guest.first_mismatch_slice", 1),
                                ("guest.first_mismatch", 0), ("guest.logical_slices", 2),
                                ("guest.compared_bytes", len(a)-4), ("host.phase", "deferred"),
                                ("host.release.id", "0"*64), ("host.release_evidence.released", False),
                                ("host.result_sha256", "0"*64), ("pin.expected_sha256", "f"*64),
                                ("pin.operation", 4), ("pin.input_bytes", 0),
                                ("pin.plan.expected_sha256", r["expected_sha256"]),
                                ("pin.plan.input_sha256", r["input_sha256"]),
                                ("pin.plan.predicate", "f"*64)):
            bad = deepcopy(t)
            *keys, field = selector.split(".")
            section = bad
            for key in keys:
                section = section[key]
            section[field] = value
            with self.subTest(field=selector), self.assertRaises(ValueError):
                self.coverage.accept(r, bad, a, reference=p)
        self.assertEqual(self.coverage.missing(), [(0, 3)])
        plan = t["pin"]["plan"]
        plan.update(input_sha256=r["input_sha256"], expected_sha256=r["expected_sha256"])
        for key in ("input_sha256", "expected_sha256"):
            changed = deepcopy(t)
            changed["pin"]["plan"][key] = "f"*64
            with self.assertRaises(ValueError):
                self.coverage.accept(r, changed, a, reference=p)
        kept = self.coverage.accept(r, t, a, reference=p)["pin"]["plan"]
        self.assertEqual(kept, {key: plan[key] for key in
                               ("job", "release", "input_sha256", "expected_sha256")})


if __name__ == "__main__":
    unittest.main()
