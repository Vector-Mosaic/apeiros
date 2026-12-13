"""Opt-in, complete-plan Cartesian charts. See README.md for the two-radius bound."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction as F
import math
import os
from pathlib import Path
import time

if __package__:
    from . import chart_fixed as fixed
else:
    import chart_fixed as fixed

cf = fixed.cf
geo = cf.geo
METHOD = "chart-fixed"
MODEL_ERROR = "6.46e-50"
MODEL = math.ceil(F(MODEL_ERROR) * cf.U)
# The native call has already evaluated all missing wires when it begins
# publication. Coalesce contiguous rows while retaining independent digests.
BLOCK = 2048


def certificate():
    """Separate the error in the first 180 coefficients from the true chart tail."""
    fixed.proof()
    fourier, _ = cf.bound()
    # Cauchy on the primary radius 1/4 for each of the 106 coefficients.
    first = 106 * F(160, 81) * 180 * fourier
    # A smaller primary circle is useful *only* for the true secondary tail.
    p = F(316, 1000)
    gap = p - F(10, 63)
    if gap <= 0 or gap*gap < F(2, 81):
        raise ArithmeticError("invalid inner Cartesian image bound")
    ratio = p / F(995, 1000)
    tail = ((2**106 - 1) * F(640, 441) * 90**3 * 200
            * ratio**180 / (1 - ratio))
    if first + tail >= F(MODEL_ERROR):
        raise ArithmeticError("Cartesian chart certificate exceeded")
    return first, tail


def binding(library):
    """The installed .so binds the translation unit and its included native headers."""
    certificate()
    if library.is_symlink() or not library.is_file():
        raise ValueError("expected a regular staged chart library")
    producers = (__file__, fixed.__file__, cf.__file__, cf.sheet_orbits.__file__,
                 cf.form.__file__, geo.__file__, cf.q.__file__)
    return {"method": METHOD, "library_sha256": cf.q.file_sha(library),
            "model": MODEL_ERROR,
            "sources": {Path(f).name: cf.q.file_sha(Path(f)) for f in producers}}


def partition():
    """Consecutive wire rows, independent of the subset still to be generated."""
    return {f"jet-{i//BLOCK}": list(range(i, min(i+BLOCK, geo.ROWS)))
            for i in range(0, geo.ROWS, BLOCK)}


def check_orbit():
    orbit = geo.orbit()
    if (geo.ROWS != 64512 or len(orbit) != geo.ROWS or geo.DIVISORS != cf.form.DIVISORS_M
            or {index for index, _, _ in orbit} != set(range(geo.ROWS))
            or any(m not in cf.form.FIRST or not 0 <= k < geo.L//m
                   or index != cf.form.FIRST[m] + k for index, m, k in orbit)):
        raise ArithmeticError("inconsistent complete Cartesian HNF orbit")


def check_errors(errors):
    # The IFMA kernel adds exactly 2^-146, plus the measured Q180 to Q144
    # residuals on all 212 components. No negative adjustment to this part.
    floor = 1 << 46
    ceiling = floor + 106 * (1 << 48)
    for value in errors:
        if type(value) is not int or not floor <= value - MODEL <= ceiling or (value - MODEL) % (1 << 12):
            raise ArithmeticError("missing or invalid Cartesian arithmetic allowance")


def replace_model(errors):
    # Native.generate includes the original Cartesian model exactly once.
    # Check the fixed-point charge after removing that precise integer.
    replaced = [e - cf.MODEL + MODEL for e in errors]
    check_errors(replaced)
    return replaced


def _compute(state, pending, layout, library, signature):
    """One child owns all OpenMP and checkpoint threads. It never forks."""
    if signature["library_sha256"] != cf.q.file_sha(library):
        raise ValueError("changed Cartesian library")
    begin = time.perf_counter()
    (matrix, errors), phases = fixed.Fixed(library).generate(layout)
    count = sum(len(positions) for _, positions in pending)
    if len(matrix) != count * cf.STRIDE or len(errors) != count:
        raise ArithmeticError("incomplete Cartesian matrix")
    errors = replace_model(errors)
    numerical = time.perf_counter() - begin

    # Slice a single native matrix rather than transmitting a 328 MB result
    # through a pipe. Each distinct group retains its own two durability barriers.
    begin = time.perf_counter()
    workers = min(len(pending), len(os.sched_getaffinity(0)))
    offset = 0
    with ThreadPoolExecutor(max_workers=workers) as pool, memoryview(matrix) as view:
        for start in range(0, len(pending), workers):
            group = []
            for key, positions in pending[start:start+workers]:
                end = offset + len(positions)
                payload = view[offset*cf.STRIDE:end*cf.STRIDE]
                record = {"errors": list(map(str, errors[offset:end])), "sha256": cf.q.sha(payload)}
                group.append((key, len(positions), payload, record))
                offset = end
            state.save_jets(group, pool)
    return {"native_seconds": phases, "numerical_seconds": numerical,
            "checkpoint_seconds": time.perf_counter() - begin}


def generate(state, blocks, center, library, signature, stopping):
    """Compute only missing physical rows. Drain a dispatched native call on soft stop."""
    check_orbit()
    if blocks != partition() or state.jet_count != geo.ROWS:
        raise ArithmeticError("invalid Cartesian checkpoint partition")
    pending = [(key, ids) for key, ids in blocks.items() if key not in state.done]
    if not pending or stopping():
        return {"rows": 0}
    state.progress("chart-fixed.geometry")
    begin = time.perf_counter()
    positions = [i for _, ids in pending for i in ids]
    data = cf.layout(center, positions)
    stats = data.stats()
    if stats["rows"] != len(positions):
        raise ArithmeticError("incomplete Cartesian geometry")
    stats["geometry_seconds"] = time.perf_counter() - begin
    if stopping():
        return {"rows": 0}
    state.progress("chart-fixed.generate")
    # The coordinator subsequently forks for the independent support and
    # exact contraction controls. Only its short-lived child opens the .so.
    (timing,) = geo.ordered_blocks([None], lambda _: _compute(state, pending, data, library, signature))
    state.restore_jets([key for key, _ in pending])
    if state.finished_jets != geo.ROWS:
        raise ArithmeticError("missing Cartesian checkpoints")
    return {**stats, **timing}
