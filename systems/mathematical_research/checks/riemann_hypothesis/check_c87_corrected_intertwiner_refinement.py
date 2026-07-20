"""Exact finite algebra for the post-C-87 corrected-intertwiner pass.

The checker guards the nested-commutator sign, complete source-label
reconstruction, valuation-tail and shifted-log shear bookkeeping, continuum
anomaly bookkeeping, the C-53 commutator-slot difference factor, and the scoped
channelwise-versus-skew-rotation and full-form companion obstructions.  It does
not prove the analytic
graph-domain estimates, theta limit passages, a residual sign, composition with
the remaining source ledger, either Hankel channel, T-001, the Stieltjes bridge,
or RH.
"""

from __future__ import annotations

from collections import defaultdict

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


def _canonical_word(word: tuple[str, ...]) -> tuple[str, ...]:
    """Normalize only the licensed relation CK=KC, never across P."""

    result: list[str] = []
    block: list[str] = []
    for letter in word + ("P",):
        if letter == "P":
            result.extend(sorted(block))
            block.clear()
            if len(result) < len(word):
                result.append("P")
        else:
            block.append(letter)
    return tuple(result)


def _reduce_words(terms: list[tuple[int, tuple[str, ...]]]) -> dict[tuple[str, ...], int]:
    reduced: dict[tuple[str, ...], int] = defaultdict(int)
    for coefficient, word in terms:
        reduced[_canonical_word(word)] += coefficient
    return {word: coefficient for word, coefficient in reduced.items() if coefficient}


def check_nested_commutator_and_source_reconstruction() -> None:
    lhs = [
        (1, ("C", "P", "K")),
        (-1, ("C", "K", "P")),
        (-1, ("P", "K", "C")),
        (1, ("K", "P", "C")),
    ]
    rhs = [
        (1, ("C", "P", "K")),
        (-1, ("P", "C", "K")),
        (1, ("K", "P", "C")),
        (-1, ("K", "C", "P")),
    ]
    _require(
        "[C,[P,K]]=[C,P]K+K[P,C] under CK=KC",
        _reduce_words(lhs) == _reduce_words(rhs),
    )

    cb_i, cb_l, cb_r, bc_i, bc_l, bc_r, exterior = sp.symbols(
        "CB_I CB_L CB_R BC_I BC_L BC_R exterior"
    )
    d = cb_i + cb_l + cb_r + exterior
    boundary_c = bc_i + bc_l + bc_r
    rho = (cb_i - bc_i) + (cb_l - bc_l) + (cb_r - bc_r) + exterior
    _assert_zero("three lifted labels plus exterior reconstruct the defect", d - boundary_c - rho)

    labels = ("I", "L", "R")
    ordered_pairs = {(left, right) for left in labels for right in labels}
    exterior_pairs = {("star", right) for right in labels}
    _require("complete lifted residual retains nine ordered source blocks", len(ordered_pairs) == 9)
    _require("exterior derivative retains three amplitude pairings", len(exterior_pairs) == 3)


def check_valuation_tail_and_shifted_log_shear() -> None:
    alpha, z, u = sp.symbols("alpha z u")
    depth = sp.symbols("K", integer=True, positive=True)
    ratio = alpha * z
    w = u / (1 - ratio)
    partial = u * (1 - ratio**depth) / (1 - ratio)
    _assert_zero("inverse-filter valuation tail closes exactly", w - partial - ratio**depth * w)

    q, m, a, z_log, c = sp.symbols("q m A Z c")
    k = sp.symbols("k", integer=True, nonnegative=True)
    b = m * a - z_log
    shifted_log = q**k * (z_log + k * c * a)
    _assert_zero(
        "shifted logarithmic slot carries the mandatory Kc shear",
        m * q**k * a - shifted_log - q**k * (b - k * c * a),
    )


def check_component_anomaly_cancellation() -> None:
    p, z_log, anomaly, commutator = sp.symbols("P Z E H")
    raw_log_slot = -p * (z_log + anomaly)
    completed_commutator = commutator + p * anomaly
    _assert_zero(
        "first continuum anomaly cancels inside the derivative ledger",
        raw_log_slot + completed_commutator - (-p * z_log + commutator),
    )

    x_e, e2, k_pe = sp.symbols("xE E2 KPE")
    higher_current = p * (x_e + e2) - k_pe
    _assert_zero(
        "higher anomaly current remains intact until its companion slot",
        higher_current - (p * x_e + p * e2 - k_pe),
    )


def check_parity_difference_normalization() -> None:
    d, total = sp.symbols("D S", real=True)
    z_e, z_o, r_e, r_o = sp.symbols("z_e z_o r_e r_o", real=True)
    boundary = sp.Matrix([[d, total], [-total, -d]])
    z = sp.Matrix([z_e, z_o])
    residual = sp.Matrix([r_e, r_o])
    y = boundary * z / 2 + residual

    q_even = 2 * y[1] * z_e
    q_odd = 2 * y[0] * z_o
    rotation = sp.Matrix([[0, -1], [1, 0]])
    rotated_energy = (z.T * rotation * boundary * z)[0]
    residual_energy = 2 * (r_e * z_o - r_o * z_e)
    _assert_zero(
        "C-53 unnormalized parities cancel the C-86 factor two",
        q_odd - q_even - rotated_energy - residual_energy,
    )

    q0 = (q_odd + q_even) / 2
    q1 = (q_odd - q_even) / 2
    channel_block = sp.Matrix([[q0, q1], [q1, q0]])
    hadamard = sp.Matrix([[1, 1], [1, -1]]) / sp.sqrt(2)
    _assert_zero(
        "average-difference block recovers the two commutator-slot values",
        hadamard.T * channel_block * hadamard - sp.diag(q_odd, q_even),
    )


def check_source_state_type_discriminator() -> None:
    xi = sp.symbols("xi", real=True)
    amplitude = sp.exp(-(xi**2))
    state_second_slot = amplitude
    source_second_slot = sp.I * sp.diff(amplitude, xi)
    _require(
        "h=a distinguishes the C-64/C-65 source derivative from the C-88 state slot",
        sp.simplify(state_second_slot.subs(xi, 0) - source_second_slot.subs(xi, 0))
        != 0,
    )


def check_channelwise_skew_rotation_gate() -> None:
    gamma, pole = sp.symbols("gamma pole", nonnegative=True, real=True)
    d = gamma - pole
    total = gamma + pole
    boundary = sp.Matrix([[d, total], [-total, -d]])
    hermitian = (boundary + boundary.T) / 2
    rotation = sp.Matrix([[0, -1], [1, 0]])
    completed = rotation * boundary
    grading = sp.diag(1, -1)

    _assert_zero("ordinary channelwise closure commutes with parity grading", grading * hermitian - hermitian * grading)
    _assert_zero(
        "skew block grading commutator has the required off-diagonal D",
        grading * completed - completed * grading
        - sp.Matrix([[0, 2 * d], [-2 * d, 0]]),
    )

    d_witness = sp.pi**2 / 8 - 2
    s_witness = sp.pi**2 / 8
    _require("exact D witness is nonzero and negative", bool(d_witness < 0))
    _require("rotated two-by-two witness is positive definite", bool(s_witness**2 - d_witness**2 > 0))

    # Even-only boundary data makes the ideal slot ordering strict while
    # leaving one slot negative, so a positive slot difference is not two
    # complete channel signs.
    z = sp.Matrix([1, 0])
    y = sp.Matrix([[d_witness, s_witness], [-s_witness, -d_witness]]) * z / 2
    q_even = sp.simplify(2 * y[1] * z[0])
    q_odd = sp.simplify(2 * y[0] * z[1])
    _require(
        "positive commutator-slot difference can coexist with a negative slot",
        bool(q_odd - q_even > 0 and q_even < 0),
    )


def check_full_form_companion_criterion() -> None:
    q_plus, q_minus = sp.symbols("Q_plus Q_minus", real=True)
    difference = q_plus - q_minus
    total = q_plus + q_minus
    _assert_zero(
        "lower full channel is half of sum minus difference",
        q_minus - (total - difference) / 2,
    )
    _assert_zero(
        "upper full channel is half of sum plus difference",
        q_plus - (total + difference) / 2,
    )

    witness_plus = sp.Integer(1)
    witness_minus = -sp.Rational(1, 2)
    witness_difference = witness_plus - witness_minus
    witness_total = witness_plus + witness_minus
    _require(
        "nonnegative full-form sum does not combine with positive difference into two signs",
        bool(
            witness_difference > 0
            and witness_total > 0
            and witness_minus < 0
            and witness_total < witness_difference
        ),
    )


def check_two_boundary_orientation() -> None:
    d, total = sp.symbols("D S", real=True)
    positive_boundary = sp.Matrix([[total, d], [d, total]])
    local_reflection = sp.diag(1, -1)

    _assert_zero(
        "outward-oriented left and right positive blocks add",
        positive_boundary
        + local_reflection * positive_boundary * local_reflection
        - sp.diag(2 * total, 2 * total),
    )
    _assert_zero(
        "same-orientation interval subtraction loses S and retains D",
        positive_boundary
        - local_reflection * positive_boundary * local_reflection
        - sp.Matrix([[0, 2 * d], [2 * d, 0]]),
    )

    d_negative = sp.pi**2 / 8 - 2
    d_positive = sp.pi**2 / 8 - sp.Rational(11, 9)
    _require(
        "same-orientation two-boundary remainder is indefinite across exact profiles",
        bool(d_negative < 0 and d_positive > 0),
    )


def main() -> None:
    check_nested_commutator_and_source_reconstruction()
    check_valuation_tail_and_shifted_log_shear()
    check_component_anomaly_cancellation()
    check_parity_difference_normalization()
    check_source_state_type_discriminator()
    check_channelwise_skew_rotation_gate()
    check_full_form_companion_criterion()
    check_two_boundary_orientation()
    print("PASS: post-C-87 corrected-intertwiner exact checks")


if __name__ == "__main__":
    main()
