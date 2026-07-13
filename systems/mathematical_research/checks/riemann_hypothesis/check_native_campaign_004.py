"""Exact finite checks retained from RH-NATIVE-004.

The compact-row theorem, Mellin endpoint estimates, Conrey input, Jensen zero
count, Fourier uniqueness, and weak-star compactness remain written proofs in
the closeout receipt. Passing this module proves no operator sign, all-order
intertwining, or instance of the Riemann Hypothesis.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def mellin_rigidity_checks() -> None:
    """Check the differential factor, Mellin multiplier, and last coefficient."""
    z, spectral, exponent, s = sp.symbols(
        "z spectral exponent s", positive=True
    )

    def source_operator(expr: sp.Expr) -> sp.Expr:
        return 2 * z**2 * sp.diff(expr, z, 2) + 3 * z * sp.diff(expr, z)

    atom = sp.exp(-spectral * z)
    _assert_zero(
        "compact-row theta differential atom",
        source_operator(atom)
        - spectral * z * (2 * spectral * z - 3) * atom,
    )
    _assert_zero(
        "compact-row theta differential power",
        source_operator(z**exponent)
        - exponent * (2 * exponent + 1) * z**exponent,
    )
    _assert_zero(
        "Jacobi inverse-square-root mode annihilation",
        source_operator(z ** sp.Rational(-1, 2)),
    )
    _assert_zero("Jacobi constant mode annihilation", source_operator(sp.Integer(1)))

    multiplier = 2 * s * (s + 1) - 3 * s
    _assert_zero("compact-row Mellin multiplier", multiplier - s * (2 * s - 1))

    mu, q = sp.symbols("mu q", positive=True)
    c = (mu + q) / sp.sqrt(mu)
    d = (mu - q) / sp.sqrt(mu)
    _assert_zero("compact-row terminal coefficient", c + d - 2 * sp.sqrt(mu))


def moving_window_checks() -> None:
    """Check the first noncancelling low-degree moving-window determinant."""
    e, q, v, a, b = sp.symbols("e q v a b", positive=True)
    delta_r1 = (
        -2 * v * e**2
        + v * (64 * q**2 * v - 16 * q**2 - 8 * q - 1)
        * e**3
        / (16 * q**2)
    )
    delta_r2 = (
        -4 * v * e**3
        + v * (128 * q**2 * v + 24 * q**2 - 12 * q - 1)
        * e**4
        / (8 * q**2)
    )
    determinant = sp.expand(
        delta_r1.subs(v, a) * delta_r2.subs(v, b)
        - delta_r1.subs(v, b) * delta_r2.subs(v, a)
    )
    _assert_zero(
        "three-atom moving-window determinant lead",
        determinant.coeff(e, 6) - 16 * a * b * (a - b),
    )


def dyadic_source_checks() -> None:
    """Check the exact dyadic theta reindexing and the constant normalization."""
    pi, n, e5, e9, u = sp.symbols("pi n e5 e9 u", positive=True)
    shifted = (
        2 * pi**2 * n**4 * 16 * sp.sqrt(2) * e9
        - 3 * pi * n**2 * 4 * sp.sqrt(2) * e5
    ) * sp.exp(-4 * pi * n**2 * u)
    reindexed = sp.sqrt(2) * (
        2 * pi**2 * (2 * n) ** 4 * e9 - 3 * pi * (2 * n) ** 2 * e5
    ) * sp.exp(-pi * (2 * n) ** 2 * u)
    _assert_zero("dyadic theta-source reindexing", shifted - reindexed)

    m0, m0_plus = sp.symbols("m0 m0_plus", positive=True)
    beta = m0 / m0_plus
    _assert_zero("dyadic future-row constant normalization", -m0 + beta * m0_plus)
    _assert_zero(
        "dyadic future-row scaled linear defect",
        sp.Rational(1, 8) - sp.Rational(1, 2) + sp.Rational(3, 8),
    )


def tv_normalization_checks() -> None:
    """Check the mandatory inverse M0 weight in the fixed-row TV problem."""
    m0_q, m0_u, k = sp.symbols("m0_q m0_u k", positive=True)
    alpha = m0_u / m0_q
    inverse_weight = m0_q / m0_u
    nu = alpha * k
    _assert_zero("fixed-row inverse M0 weight", k - inverse_weight * nu)


def main() -> None:
    mellin_rigidity_checks()
    moving_window_checks()
    dyadic_source_checks()
    tv_normalization_checks()
    print(
        "RH-NATIVE-004 exact finite checks passed; compact-row no-go, "
        "operator signs, Hankel positivity, and RH remain outside this script."
    )


if __name__ == "__main__":
    main()
