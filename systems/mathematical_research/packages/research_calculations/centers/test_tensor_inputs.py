"""Exact compact level-90 factors and streaming response checks."""
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import geometry as geo, tensor_inputs as tensor
else:
    import geometry as geo
    import tensor_inputs as tensor


def supplied():
    chars = [(4, 0, 0), (3, -2, 90), (-51, 13, -180), (4, 0, 0),
             (-(2**144), 2**94 + 1, 2**62 * 90), (0, 0, 0)]
    return json.dumps({"schema": "level90-plan.v1", "center": {"x": [-2, 7], "y": [4, 3]},
                       "n": 1009, "characters": [dict(j=j, b=b, c=c) for j,b,c in chars],
                       "terms": [dict(pattern=i, x=i, y=-2*i, sign=(-1)**i)
                                 for i in range(len(chars))]}).encode()


class TensorInputs(unittest.TestCase):
    def test_physical_hnf_matches_literal_all_zeros_and_signs(self):
        plan = geo.parse_plan(supplied(), compact=True)
        masks = tensor.encode(plan)
        tensor.check_characters(plan, masks)
        full = geo.supports(geo.ROWS, len(plan.characters), plan.n, characters=plan.characters)
        geo.verify_plan_supports(plan, full)
        inverse = geo.projective_inverse()
        for i, physical in enumerate(full):
            signs = memoryview(masks)[112*i:112*(i+1)].cast("b")
            expanded = [0]*geo.ROWS
            for pos, wire in enumerate(inverse):
                a, rest = divmod(pos, 8*12*84)
                b, rest = divmod(rest, 12*84)
                c, d = divmod(rest, 84)
                expanded[wire] = signs[a]*signs[8+b]*signs[16+c]*signs[28+d]
            self.assertEqual([s*j for j,s in enumerate(expanded,1) if s], list(physical))
        self.assertEqual(masks[:112], masks[3*112:4*112])
        out = io.BytesIO()
        tensor.write_header(out, len(full), masks)
        self.assertEqual(out.getvalue(), struct.pack("<8s4I", b"RHMATH01", 4, len(full), 64512, 212)+masks)
        k = next(i for i,x in enumerate(masks) if x)
        masks[k] = 256-masks[k]
        with self.assertRaises(ArithmeticError):
            tensor.check_characters(plan, masks)
        with self.assertRaises(ArithmeticError):
            tensor.check_characters(plan, masks[:-1])

    def test_storage_encoding_and_actual_coverage_are_different(self):
        with patch.object(geo, "SUPPORT", 1 << 31):
            with self.assertRaises(ValueError):
                geo.parse_plan(supplied())
            self.assertEqual(len(geo.parse_plan(supplied(), compact=True).characters), 6)
        self.assertEqual(geo.batch_method(8192, fixed=True), "tensor-fused")
        self.assertEqual(geo.batch_method(8192, fixed=False), "folded-fused")
        self.assertEqual(geo.batch_method(1, fixed=True), "sparse-fused")

    def test_measure_one_version_and_separate_outer_value(self):
        expected = b"z"*((1<<20)+271)
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)/"out"
            out.write_bytes(expected)
            with tensor.checked_matrix(out, len(expected)) as view:
                body, result = tensor.finish(hashlib.sha256(view), b"123", b"123")
                self.assertEqual(body, hashlib.sha256(expected).hexdigest())
                self.assertEqual(result, hashlib.sha256(expected+b"123").hexdigest())
                with self.assertRaises(ArithmeticError):
                    tensor.finish(hashlib.sha256(view), b"123", b"124")
            for wrong in (expected[:-1], expected+b"x"):
                out.write_bytes(wrong)
                with self.assertRaisesRegex(ArithmeticError, "size differs"):
                    with tensor.checked_matrix(out, len(expected)):
                        self.fail("changed size accepted")

    def test_reject_shared_or_changed_output_during_comparison(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)/"out"
            out.write_bytes(b"123")
            alias = Path(directory)/"alias"
            alias.hardlink_to(out)
            with self.assertRaisesRegex(ArithmeticError, "private file"):
                with tensor.checked_matrix(out, 3):
                    self.fail("hardlink accepted")
            alias.unlink()
            alias.symlink_to(out)
            with self.assertRaisesRegex(ArithmeticError, "private file"):
                with tensor.checked_matrix(alias, 3):
                    self.fail("symlink accepted")
            alias.unlink()
            with self.assertRaisesRegex(ArithmeticError, "changed"):
                with tensor.checked_matrix(out, 3):
                    alias.write_bytes(b"123")
                    alias.replace(out)
            with self.assertRaisesRegex(ArithmeticError, "changed"):
                with tensor.checked_matrix(out, 3):
                    out.write_bytes(b"124")
            # Detect even a write followed by restoration before the final
            # snapshot, with metadata held constant for this control.
            same = out.stat()
            with patch.object(tensor.os, "fstat", return_value=same), patch.object(Path, "lstat", return_value=same):
                with self.assertRaisesRegex(ArithmeticError, "changed"):
                    with tensor.checked_matrix(out, 3):
                        out.write_bytes(b"125")
                        out.write_bytes(b"124")

    def test_lazy_columns_keep_the_entire_signed_value(self):
        rows = [[(2**173+j)*(-1)**(i+j) for j in range(geo.COLUMNS)] for i in (0,1,2)]
        columns = tensor.Columns(b"".join(map(geo.encode, rows)))
        self.assertEqual(list(columns), rows)
        with self.assertRaises(IndexError):
            _ = columns[len(rows)]


if __name__ == "__main__":
    unittest.main()
