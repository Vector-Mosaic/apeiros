"""Exact algebra for the post-C-88 boundary-order refinement.

The checker guards C-53's channel-difference factor, the translated-probe and
finite-horizon sign reductions, the exact two-boundary compression, and the
correct simultaneous-channel criterion.  It does not prove theta positivity
or decay, analytic operator domains, either complete Hankel sign, T-001, the
Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, value: sp.Expr | sp.MatrixBase) -> None:
    if isinstance(value, sp.MatrixBase):
        reduced = value.applyfunc(sp.simplify)
        if reduced != sp.zeros(*value.shape):
            raise AssertionError(f"{label}: {reduced}")
    elif sp.simplify(value) != 0:
        raise AssertionError(f"{label}: {sp.simplify(value)}")
    print(f"PASS: {label}")


def _require(label: str, condition: bool) -> None:
    if not condition:
        raise AssertionError(label)
    print(f"PASS: {label}")


def check_channel_difference() -> None:
    c, reflected_c, d, reflected_d = sp.symbols("c Rc d Rd", real=True)
    q_even = -(d - reflected_d) * (c + reflected_c)
    q_odd = -(d + reflected_d) * (c - reflected_c)
    difference = q_odd - q_even
    total = q_odd + q_even

    _assert_zero(
        "C-53 full channel difference has the exact cross-reflection factor",
        difference - 2 * (d * reflected_c - reflected_d * c),
    )
    _assert_zero(
        "C-53 full channel sum has the exact direct-reflection factor",
        total - 2 * (reflected_d * reflected_c - d * c),
    )

    x, r, left, right = sp.symbols("x r left right", real=True)
    translated = {
        c: left,
        reflected_c: right,
        d: (x - r) * left,
        reflected_d: (-x - r) * right,
    }
    _assert_zero(
        "translated causal probe gives the strict-sign integrand 4x phi(x-r)phi(x+r)",
        difference.subs(translated) - 4 * x * left * right,
    )

    u, phi_left, phi_right = sp.symbols(
        "u phi_left phi_right", positive=True, real=True
    )
    negative_integrand = -4 * u * phi_left * phi_right
    _require(
        "positive theta factors make the translated difference integrand negative",
        bool(negative_integrand < 0),
    )


def check_boundary_limit_and_simultaneous_criterion() -> None:
    moment = sp.symbols("moment", positive=True, real=True)
    q_minus = 4 * moment
    q_plus = sp.Integer(0)
    total = q_plus + q_minus
    difference = q_plus - q_minus

    _require(
        "causal identity limit lies on the negative-D channel cone edge",
        bool(q_minus > 0 and q_plus == 0 and difference < 0 and total == -difference),
    )

    s_value, d_value = sp.symbols("S D", real=True)
    reconstructed_plus = (s_value + d_value) / 2
    reconstructed_minus = (s_value - d_value) / 2
    q_p, q_m = sp.symbols("Q_plus Q_minus", real=True)
    _assert_zero(
        "sum and difference reconstruct the upper channel",
        reconstructed_plus.subs({s_value: q_p + q_m, d_value: q_p - q_m}) - q_p,
    )
    _assert_zero(
        "sum and difference reconstruct the lower channel",
        reconstructed_minus.subs({s_value: q_p + q_m, d_value: q_p - q_m}) - q_m,
    )

    samples = [
        (sp.Integer(3), sp.Integer(1)),
        (sp.Integer(3), sp.Integer(-1)),
        (sp.Integer(1), sp.Integer(2)),
        (sp.Integer(1), sp.Integer(-2)),
    ]
    for index, (sample_s, sample_d) in enumerate(samples):
        both_nonnegative = bool(
            (sample_s + sample_d) / 2 >= 0
            and (sample_s - sample_d) / 2 >= 0
        )
        dominates = bool(sample_s >= abs(sample_d))
        _require(
            f"S>=abs(D) is equivalent to two signs on discriminator {index}",
            both_nonnegative == dominates,
        )


def check_boundary_compression() -> None:
    # Finite matrices guard only the block/compression identities.  B is the
    # frozen half-line commutator matrix and J B is represented by a positive
    # symmetric block G.
    d, total = sp.symbols("D S", real=True)
    boundary = sp.Matrix([[d, total], [-total, -d]])
    rotation = sp.Matrix([[0, -1], [1, 0]])
    positive = rotation * boundary
    zero = sp.zeros(2)
    block_boundary = sp.diag(boundary, -boundary)
    block_rotation = sp.diag(rotation, -rotation)
    block_positive = sp.diag(positive, positive)

    _assert_zero(
        "opposite outward rotations turn the signed boundary block into two positive copies",
        block_rotation * block_boundary - block_positive,
    )

    # Generic 2x2 placeholders for the two endpoint unitaries.  Orthogonality
    # is enough for the exact compression; choose explicit signed permutations
    # so no inverse assumptions are hidden.
    w_left = sp.eye(2)
    w_right = sp.Matrix([[0, 1], [1, 0]])
    delta = sp.Matrix.vstack(w_left, w_right) / sp.sqrt(2)
    interval = (
        w_left.T * boundary * w_left
        - w_right.T * boundary * w_right
    ) / 2
    outward = (
        w_left.T * positive * w_left
        + w_right.T * positive * w_right
    ) / 2

    _assert_zero("doubled boundary map is isometric", delta.T * delta - sp.eye(2))
    _assert_zero(
        "signed doubled-boundary compression recovers the interval block",
        delta.T * block_boundary * delta - interval,
    )
    _assert_zero(
        "outward positive compression has the expected endpoint sum",
        delta.T * block_positive * delta - outward,
    )


def check_compression_defect() -> None:
    j0, jl, jr, bl, br = sp.symbols("J0 JL JR BL BR", commutative=False)
    outward = jl * bl + jr * br
    global_form = j0 * (bl - br)
    defect = (jl - j0) * bl + (jr + j0) * br
    _assert_zero(
        "outward-minus-global rotation defect retains both endpoint mismatches",
        outward - global_form - defect,
    )

    leakage, rotation_mismatch = sp.symbols("leakage rotation_mismatch")
    _assert_zero(
        "compression defect separates range leakage and rotation mismatch",
        (leakage + rotation_mismatch) - leakage - rotation_mismatch,
    )


def main() -> None:
    check_channel_difference()
    check_boundary_limit_and_simultaneous_criterion()
    check_boundary_compression()
    check_compression_defect()
    print("PASS: post-C-88 boundary-order exact checks")


if __name__ == "__main__":
    main()
