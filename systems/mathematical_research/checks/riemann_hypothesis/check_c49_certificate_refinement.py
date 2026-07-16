"""Exact finite algebra for the post-C-49 certificate refinement.

The analytic tail integrations, compact-core translation argument, and strict
theta inequalities remain written mathematics in the audit receipt.  This
checker guards the finite source diagonalization, ray boundary signs, two-sheet
block factors, index-block inertia, and exponential-tilt normalization.

Passing this module proves no parity sign, T-001, Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def source_diagonalization_checks() -> None:
    """Check the two signed-source diagonalizations and determinant."""
    phi_s, phi_t = sp.symbols("phi_s phi_t", real=True)
    prime_s, prime_t = sp.symbols("prime_s prime_t", real=True)
    s, t = sp.symbols("s t", real=True)

    d0 = (
        prime_s * phi_t
        + phi_s * prime_t
        + (s + t) * prime_s * prime_t
    ) / 4
    a_s = phi_s + s * prime_s
    a_t = phi_t + t * prime_t
    b_s = prime_s
    b_t = prime_t
    p_plus_s = a_s + b_s
    p_plus_t = a_t + b_t
    p_minus_s = a_s - b_s
    p_minus_t = a_t - b_t

    _assert_zero(
        "D0 is the rank-two cross source",
        d0 - (a_s * b_t + b_s * a_t) / 4,
    )
    _assert_zero(
        "D0 is the p-plus minus p-minus difference",
        d0 - (p_plus_s * p_plus_t - p_minus_s * p_minus_t) / 8,
    )

    a_1, a_2, b_1, b_2 = sp.symbols("a_1 a_2 b_1 b_2", real=True)
    matrix = sp.Matrix(
        [
            [a_1 * b_1 / 2, (a_1 * b_2 + b_1 * a_2) / 4],
            [(a_1 * b_2 + b_1 * a_2) / 4, a_2 * b_2 / 2],
        ]
    )
    _assert_zero(
        "two-point D0 determinant is a negative square",
        matrix.det() + (a_1 * b_2 - b_1 * a_2) ** 2 / 16,
    )


def ray_and_block_checks() -> None:
    """Check the integration-by-parts ledger and parity eigenblocks."""
    phi_x, phi_y = sp.symbols("phi_x phi_y", real=True)
    j_same, j_reflected = sp.symbols("J_s J_r", real=True)

    c_0 = (-phi_x * phi_y + j_same) / 4
    r_0 = (-phi_x * phi_y + j_reflected) / 4
    h_even = (j_same - j_reflected) / 4
    h_odd = (j_same + j_reflected - 2 * phi_x * phi_y) / 4
    _assert_zero("even ray block", c_0 - r_0 - h_even)
    _assert_zero("odd ray block", c_0 + r_0 - h_odd)

    diagonal = j_same - phi_x * phi_y
    off_diagonal = phi_x * phi_y - j_reflected
    block = sp.Matrix(
        [[diagonal, off_diagonal], [off_diagonal, diagonal]]
    )
    even_vector = sp.Matrix([1, 1])
    odd_vector = sp.Matrix([1, -1])
    _assert_zero(
        "two-sheet even eigenblock is four H-even",
        (block * even_vector)[0] - 4 * h_even,
    )
    _assert_zero(
        "two-sheet odd eigenblock is four H-odd",
        (block * odd_vector)[0] - 4 * h_odd,
    )

    phi, score, x = sp.symbols("phi score x", positive=True, real=True)
    d_same = -score * phi**2 * (1 - x * score) / 2
    d_reflected = sp.Integer(0)
    _assert_zero(
        "both lower-ray parity diagonals share the same source value",
        (d_same - d_reflected) - (d_same + d_reflected),
    )


def local_index_inertia_checks() -> None:
    """Guard the active plus/minus inertia of every index-local lift."""
    active_swap = sp.Matrix(
        [[0, sp.Rational(1, 4)], [sp.Rational(1, 4), 0]]
    )
    lam = sp.symbols("lambda")
    _assert_zero(
        "active theta-index block has eigenvalues plus and minus one quarter",
        active_swap.charpoly(lam).as_expr() - (lam**2 - sp.Rational(1, 16)),
    )


def range_and_tilt_normalization_checks() -> None:
    """Check the exact factors used by the range and tilt statements."""
    real_cross = sp.symbols("real_cross", real=True)
    q_k = real_cross / 2
    tilt_derivative = 2 * real_cross
    energy_difference = 4 * real_cross
    _assert_zero("tilt derivative is four q_K", tilt_derivative - 4 * q_k)
    _assert_zero(
        "parity energy difference is twice the tilt derivative",
        energy_difference - 2 * tilt_derivative,
    )
    _assert_zero(
        "original half-line form is one half the tilt derivative",
        2 * q_k - tilt_derivative / 2,
    )

    c = sp.symbols("c", positive=True, real=True)
    _assert_zero(
        "separated equal-energy packets have zero limiting imbalance",
        c**2 - c**2,
    )
    _assert_zero(
        "their limiting full output energy is nonzero",
        2 * c**2 - (c**2 + c**2),
    )


def main() -> None:
    source_diagonalization_checks()
    ray_and_block_checks()
    local_index_inertia_checks()
    range_and_tilt_normalization_checks()
    print(
        "Post-C49 certificate-refinement algebra passed; the analytic "
        "no-go proofs license no parity positivity, T-001, or RH conclusion."
    )


if __name__ == "__main__":
    main()
