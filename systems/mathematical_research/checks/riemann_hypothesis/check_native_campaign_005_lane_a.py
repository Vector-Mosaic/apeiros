"""Exact finite checks retained from RH-NATIVE-005 Lane A.

The distribution-space continuity, convolution theorem, transform injectivity,
and all-order series convergence remain written proofs in the Wave 1 receipt.
Passing this module proves no row existence, variation theorem, operator sign,
Hankel positivity, or instance of the Riemann Hypothesis.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def logarithmic_derivative_checks() -> None:
    w = sp.symbols("w")
    s = (w + 1) / 4
    _assert_zero("campaign-005 rational factor s", sp.diff(sp.log(s), w) - 1 / (w + 1))
    _assert_zero(
        "campaign-005 rational factor 2s-1",
        sp.diff(sp.log(2 * s - 1), w) - 1 / (w - 1),
    )

    t = sp.symbols("t", positive=True)
    g = sp.exp(-t) / (1 - sp.exp(-4 * t))
    expected = (
        1 / (4 * t)
        + sp.Rational(1, 4)
        - sp.Rational(1, 24) * t
        - sp.Rational(1, 8) * t**2
    )
    _assert_zero(
        "campaign-005 gamma finite-part local series",
        sp.series(g, t, 0, 3).removeO() - expected,
    )


def finite_part_normalization_checks() -> None:
    epsilon = sp.symbols("epsilon", positive=True)
    finite_part_at_three = sp.limit(
        -sp.log(1 - sp.exp(-4 * epsilon)) / 4 + sp.log(epsilon) / 4,
        epsilon,
        0,
        dir="+",
    )
    _assert_zero(
        "campaign-005 cutoff-one finite-part normalization",
        finite_part_at_three + sp.log(4) / 4,
    )

    gamma = sp.symbols("gamma")
    gamma_origin = -(gamma + sp.log(4)) / 4
    pi_origin = -sp.log(sp.pi) / 4
    _assert_zero(
        "campaign-005 total origin mass",
        gamma_origin + pi_origin + (gamma + sp.log(4 * sp.pi)) / 4,
    )


def arithmetic_atom_checks() -> None:
    w, n, von_mangoldt = sp.symbols("w n Lambda", positive=True)
    location = sp.log(n) / 2
    weight = -von_mangoldt / (2 * sp.sqrt(n))
    _assert_zero(
        "campaign-005 prime-power atom normalization",
        weight * sp.exp(-w * location)
        + von_mangoldt * n ** (-(w + 1) / 2) / 2,
    )


def main() -> None:
    logarithmic_derivative_checks()
    finite_part_normalization_checks()
    arithmetic_atom_checks()
    print(
        "RH-NATIVE-005 Lane A exact finite checks passed; source-distribution "
        "legality, solution existence, variation, positivity, and RH remain "
        "outside this script."
    )


if __name__ == "__main__":
    main()
