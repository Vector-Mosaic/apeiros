"""Compare the compact tensor route to independently expanded full centers."""

import array
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

if __package__:
    from . import geometry as geo
else:
    import geometry as geo


N = 1_000_000_007
STRIDE = geo.COLUMNS * geo.WIDTH
SHAPE = struct.Struct("<8s4I")


def mask(description):
    return [geo._character_weights(q, description, N) for q in geo.MODULI]


def signed(factors, reverse=()):
    return struct.pack("112b", *(v*(-1 if i in reverse else 1)
                                for i, axis in enumerate(factors) for v in axis))


class TensorContract(unittest.TestCase):
    def setUp(self):
        self.exe = Path(os.environ["CENTER_CONTRACT"]).resolve(strict=True)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.request = self.root / "center.tensor"
        self.schedule = self.root / "terms.le"
        self.answer = self.root / "center.answer"

    def command(self, terms):
        self.schedule.write_bytes(b"".join(geo.TERM.pack(*term) for term in terms))
        return [self.exe, "run", "tensor", "fused", self.request, self.answer, self.root,
                "19", str(len(terms)), "parallel", "plan", self.schedule]

    def prepare(self, masks):
        with self.request.open("wb") as f:
            f.write(SHAPE.pack(b"RHMATH01", 4, len(masks), geo.ROWS, geo.COLUMNS))
            f.writelines(masks)
            start = f.tell()
            f.truncate(start + geo.ROWS*STRIDE)
        return start

    def compare(self, command, columns, terms):
        result = json.loads(subprocess.check_output(command))
        expected = geo.direct(columns, [0]*len(columns), len(terms), 19, terms=terms, parallel=False)
        self.assertEqual(self.answer.read_bytes(), b"".join(map(geo.encode, columns)))
        self.answer.unlink()
        for key in ("real", "imag", "denominator_bits"):
            self.assertEqual(result[key], expected[key])
        for key, value in (("patterns", len(columns)), ("rows", geo.ROWS),
                           ("columns", geo.COLUMNS), ("terms", geo.SUPPORT*len(columns)),
                           ("effective_terms", geo.SUPPORT*len(columns)), ("labels", "plan"),
                           ("outer_records", len(terms)), ("schedule_bytes", 16*len(terms)),
                           ("scratch_bytes", 0), ("reader", "parallel")):
            self.assertEqual(result[key], value)

    def test_full_physical_layout_against_op3_and_closed_form(self):
        descriptions = [geo.chart(p, N) for p in (6, 0, 2, 3, 5, 17, 22, 14, 1, 44, 97, 223)]
        # An exact duplicate, then change only the q=83 and q=11 factors.
        j, b, c = descriptions[0]
        descriptions.extend([(j, b, c), (j+8*7*11, b, c), (j+8*7*83, b, c)])
        supports = geo.supports(geo.ROWS, len(descriptions), N, characters=descriptions)
        masks = [signed(mask(d)) for d in descriptions]
        for flip in ((0,), (1,), (2,), (3,), (0, 1), (1, 2, 3)):
            masks.append(signed(mask(descriptions[0]), flip))
            supports.append(array.array("i", (w*(-1)**len(flip) for w in supports[0])))
        start = self.prepare(masks)
        with self.request.open("r+b") as f:
            f.seek(start)
            subprocess.run([self.exe, "fixture", str(geo.ROWS), "19"], stdout=f, check=True)
        expected, _ = geo.oracle(geo.ROWS, supports, 1, 19)
        columns = [geo.decode(expected[p:p+STRIDE]) for p in range(0, len(expected), STRIDE)]
        terms = [(p, 3*p-90, 90-p, 1-2*(p % 2)) for p in reversed(range(len(masks)))]
        terms.extend([(0, 90, -90, -1), (0, 90, -90, 1), (2, 0, 0, -1)])
        cmd = self.command(terms)
        self.compare(cmd, columns, terms)
        expanded = self.root / "center.expanded"
        with expanded.open("wb") as out, self.request.open("rb") as source:
            geo.write_header(out, geo.ROWS, supports)
            source.seek(start)
            shutil.copyfileobj(source, out)
        cmd[2], cmd[4] = "sparse", expanded
        self.compare(cmd, columns, terms)
        cmd[2] = "tensor"
        self.reject(cmd)

    def test_all_active_rows_at_bound_and_concentrated_prefix(self):
        d = geo.chart(11, N)
        factors = mask(d)
        support, = geo.supports(geo.ROWS, 1, N, characters=[d])
        # Align each active row with its sign so all 19,680 contributions
        # add. Test opposite signs, carries and all four 48-bit boundaries.
        limit = (1 << 174) - 1
        digits = [limit, -limit, -1, 1, 0] + [
            s*((1 << e) + d) for e in (48, 96, 144) for d in (-1, 0, 1) for s in (-1, 1)]
        row = [digits[i % len(digits)] for i in range(geo.COLUMNS)]
        encoded = {s: geo.encode([s*v for v in row]) for s in (-1, 1)}
        signs = [(-1 if i % 3 == 0 else 1) for i in range(257)]
        start = self.prepare([signed(factors, (3,) if s < 0 else ()) for s in signs])
        with self.request.open("r+b") as f:
            for w in support:
                f.seek(start + (abs(w)-1)*STRIDE)
                f.write(encoded[1 if w > 0 else -1])
        columns = [[s*geo.SUPPORT*v for v in row] for s in signs]
        terms = [(p, -90, 90, s) for p, s in enumerate(signs)]
        self.compare(self.command(terms), columns, terms)

    def reject(self, cmd):
        run = subprocess.run(cmd, capture_output=True)
        self.assertEqual(run.returncode, 1, run)
        self.assertFalse(self.answer.exists())

    def test_output_crosses_two_release_boundaries_and_handles_short_write(self):
        d = geo.chart(97, N)
        support, = geo.supports(geo.ROWS, 1, N, characters=[d])
        wire = support[0]
        # One nonzero input makes the complete expected row cheap to derive
        # for every index, including the one-row tail and both boundaries.
        block = 2048
        count = 2*block + 1
        signs = [1 if geo.mix(p) >> 63 else -1 for p in range(count)]
        signs[block-1:block+1] = [-1, 1]
        signs[-2:] = [1, -1]
        factors = mask(d)
        masks = {1: signed(factors), -1: signed(factors, (3,))}
        start = self.prepare([masks[s] for s in signs])
        row = [(-1)**k * ((1 << 173) + k) for k in range(geo.COLUMNS)]
        encoded = {s: geo.encode([s*x for x in row]) for s in masks}
        with self.request.open("r+b") as f:
            f.seek(start + (abs(wire)-1)*STRIDE)
            f.write(encoded[1 if wire > 0 else -1])
        terms = [(p, p%181-90, 90-p%179, 1 if p%3 else -1) for p in reversed(range(count))]
        terms.extend([(0, 0, 0, -1), (block-1, -90, 90, 1), (block, -90, 90, -1)])
        cmd = self.command(terms)
        result = json.loads(subprocess.check_output(cmd))
        self.assertEqual((result["patterns"], result["outer_records"]), (count, len(terms)))
        expected = geo.direct([row], [0], len(terms), 19, parallel=False,
                              terms=[(0, x, y, s*signs[p]) for p, x, y, s in terms])
        for key in ("real", "imag", "denominator_bits"):
            self.assertEqual(result[key], expected[key])
        with self.answer.open("rb") as f:
            for i, sign in enumerate(signs):
                self.assertEqual(f.read(STRIDE), encoded[sign], f"row {i}")
            self.assertEqual(f.read(1), b"")
        self.answer.unlink()

        # Limit this child only. The first chunk is already gone when the
        # second write is truncated. Never publish a success receipt.
        limit = block*STRIDE + STRIDE//2
        launcher = """import os, resource, signal, sys
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (int(sys.argv[1]),)*2)
os.execv(sys.argv[2], sys.argv[2:])
"""
        failed = subprocess.run([sys.executable, "-I", "-B", "-c", launcher, str(limit), *cmd],
                                capture_output=True)
        self.assertEqual(failed.returncode, 1, failed)
        self.assertIn(b"short write", failed.stderr)
        self.assertFalse(failed.stdout)
        self.assertEqual(self.answer.stat().st_size, limit)

    def test_protocol_and_mask_validation(self):
        factors = mask(geo.chart(3, N))
        good = signed(factors)
        start = self.prepare([good])
        size = self.request.stat().st_size
        cmd = self.command([(0, 1, -1, 1)])
        self.reject(cmd[:-2])
        for index, replacement in ((2, "folded"), (2, "sparse"), (3, "sorted"), (9, "serial")):
            self.reject([*cmd[:index], replacement, *cmd[index+1:]])
        for delta in (-1, 1):
            with self.request.open("r+b") as f:
                f.truncate(size + delta)
            self.reject(cmd)
        for field, value in ((0, b"RHMATH02"), (1, 3), (2, 0), (2, 1 << 29),
                             (3, geo.ROWS-1), (4, 211)):
            self.prepare([good])
            shape = [b"RHMATH01", 4, 1, geo.ROWS, geo.COLUMNS]
            shape[field] = value
            with self.request.open("r+b") as f:
                f.write(SHAPE.pack(*shape))
            self.reject(cmd)
        invalid = [struct.pack("8b", *axis) + good[8:] for axis in (
            (1, 1, 0, 0, -1, -1, 0, 0), (1, 0, 1, 0, 1, 0, -1, 0), (0,)*8)]
        for lo, hi in ((0, 8), (8, 16), (16, 28), (28, 112)):
            active = next(i for i in range(lo, hi) if good[i])
            zero = next(i for i in range(lo, hi) if not good[i])
            for pos, byte in ((active, 0), (active, 2), (active, 128), (zero, 255)):
                invalid.append(good[:pos] + bytes([byte]) + good[pos+1:])
        for bad in invalid:
            self.prepare([bad])
            self.reject(cmd)
        self.prepare([good])
        for bad in (1 << 174, -(1 << 174), -(1 << 174)-1):
            with self.request.open("r+b") as f:
                f.seek(start + geo.ROWS*STRIDE - geo.WIDTH)
                f.write(bad.to_bytes(geo.WIDTH, "little", signed=True))
            self.reject(cmd)
        self.prepare([good, good])
        self.reject(self.command([(0, 0, 0, 1), (0, 0, 0, -1)]))
        self.reject(self.command([(0, 0, 0, 1), (1, 91, 0, 1)]))


if __name__ == "__main__":
    unittest.main()
