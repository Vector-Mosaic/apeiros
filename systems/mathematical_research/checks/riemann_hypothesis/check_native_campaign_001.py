"""Exact finite checks retained from RH-NATIVE-001.

The analytic convergence, large-parameter, and operator assertions live in the
audited campaign receipt.  This module reproduces only displayed symbolic and
rational algebra.  Passing it proves neither an all-order positivity theorem
nor the Riemann Hypothesis.
"""

from __future__ import annotations

import math
from fractions import Fraction

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.simplify(sp.factor(expression))
    if reduced != 0:
        raise AssertionError(f"{label}: {reduced}")
    print(f"PASS: {label}")


def _exp_series_upper(x: Fraction, degree: int) -> Fraction:
    """Return a rigorous geometric-tail upper bound for exp(x)."""
    partial = sum((x**k) / math.factorial(k) for k in range(degree + 1))
    first_tail = x ** (degree + 1) / math.factorial(degree + 1)
    ratio_bound = x / (degree + 2)
    assert 0 < ratio_bound < 1
    return partial + first_tail / (1 - ratio_bound)


def jacobi_heat_checks() -> None:
    """Check the Gaussian transform, zero mode, and limiting Q=x algebra."""
    x, a, y, r = sp.symbols("x a y r", positive=True)
    gaussian_hat = x ** sp.Rational(-1, 2) * sp.exp(-a / x)
    transformed = sp.expand(
        2 * x ** sp.Rational(9, 4) * sp.diff(gaussian_hat, x, 2)
        + 3 * x ** sp.Rational(5, 4) * sp.diff(gaussian_hat, x)
    )
    expected = sp.exp(-a / x) * (
        2 * a**2 * x ** sp.Rational(-9, 4)
        - 3 * a * x ** sp.Rational(-5, 4)
    )
    _assert_zero("Jacobi Gaussian-transform orientation", transformed - expected)

    theta_zero = (y + r) ** sp.Rational(-1, 2)
    continuum = sp.simplify(
        y * sp.diff(theta_zero, r, 2)
        + sp.Rational(3, 2) * sp.diff(theta_zero, r)
    )
    expected_continuum = -sp.Rational(3, 4) * r * (y + r) ** sp.Rational(-5, 2)
    _assert_zero("Jacobi zero-mode boundary layer", continuum - expected_continuum)

    expected_derivative = (
        sp.Rational(3, 8)
        * (3 * r - 2 * y)
        * (y + r) ** sp.Rational(-7, 2)
    )
    _assert_zero(
        "Jacobi zero-mode derivative",
        sp.diff(expected_continuum, r) - expected_derivative,
    )

    e0 = sp.Rational(1, 5)
    e2 = sp.Rational(2, 125)
    e4 = sp.Rational(24, 3125)
    m0, m2, m4 = sp.symbols("M0 M2 M4", positive=True)
    limit_bracket = 4 * e2 * m2 - sp.Rational(2, 3) * (e4 * m0 + e0 * m4)
    _assert_zero(
        "minimal heat-package Q=x limiting bracket",
        limit_bracket
        - (
            sp.Rational(8, 125) * m2
            - sp.Rational(16, 3125) * m0
            - sp.Rational(2, 15) * m4
        ),
    )

    pi_lower = Fraction(333, 106)
    pi_upper = Fraction(355, 113)
    exp_upper = _exp_series_upper(pi_upper, 30)
    assert exp_upper < Fraction(23141, 1000)
    increasing_factor_lower = (
        pi_lower / 2 - Fraction(1, 8) - Fraction(1, 8) / pi_lower
    )
    first_theta_mass_lower = increasing_factor_lower / exp_upper
    assert first_theta_mass_lower > Fraction(25, 416)
    print("PASS: exact theta-mass lower certificate A > 25/416")


def theta_radial_checks() -> None:
    """Check the positive radial change of variables and its Q=x defect."""
    n_scale, radial = sp.symbols("N R", positive=True)
    t = sp.log(radial / n_scale) / 4
    theta_summand = (
        n_scale
        * sp.exp(5 * t)
        * (2 * n_scale * sp.exp(4 * t) - 3)
        * sp.exp(-n_scale * sp.exp(4 * t))
    )
    radial_density = (
        sp.Rational(1, 4)
        * n_scale ** (-sp.Rational(1, 4))
        * radial ** sp.Rational(1, 4)
        * (2 * radial - 3)
        * sp.exp(-radial)
    )
    _assert_zero(
        "theta radial Jacobian",
        theta_summand * sp.diff(t, radial) - radial_density,
    )

    mu2, mu4, conditional_second_square = sp.symbols(
        "mu2 mu4 conditional_second_square", real=True
    )
    independent = 4 * mu2**2 - sp.Rational(4, 3) * mu4
    shared_radial = 4 * conditional_second_square - sp.Rational(4, 3) * mu4
    _assert_zero(
        "shared-radial Q=x discrepancy",
        shared_radial
        - independent
        - 4 * (conditional_second_square - mu2**2),
    )


def product_source_gate_checks() -> None:
    """Check the pair scalar and necessary scale/kurtosis gates."""
    t, s = sp.symbols("t s", nonnegative=True)
    pair = sp.Rational(1, 2) * (
        sp.Rational(8, 3) * t**4
        + sp.Rational(8, 3) * s**4
        - 4 * (t**2 - s**2) ** 2
    )
    _assert_zero(
        "Q=x symmetrized product-source scalar",
        pair - (4 * t**2 * s**2 - sp.Rational(2, 3) * (t**4 + s**4)),
    )

    left2, right2, left4, right4 = sp.symbols(
        "left2 right2 left4 right4", positive=True
    )
    scalar = 4 * left2 * right2 - sp.Rational(2, 3) * (left4 + right4)
    _assert_zero(
        "product-source moment normalization",
        sp.Rational(3, 2) * scalar
        - (6 * left2 * right2 - left4 - right4),
    )

    ratio = sp.symbols("ratio", positive=True)
    _assert_zero(
        "product-source scale window",
        (ratio - (3 - 2 * sp.sqrt(2)))
        * (ratio - (3 + 2 * sp.sqrt(2)))
        - (ratio**2 - 6 * ratio + 1),
    )

    kappa_left, kappa_right = sp.symbols(
        "kappa_left kappa_right", positive=True
    )
    polynomial = kappa_left * ratio**2 - 6 * ratio + kappa_right
    _assert_zero(
        "product-source kurtosis discriminant",
        sp.discriminant(polynomial, ratio)
        - (36 - 4 * kappa_left * kappa_right),
    )


def main() -> None:
    jacobi_heat_checks()
    theta_radial_checks()
    product_source_gate_checks()
    print(
        "RH-NATIVE-001 exact finite checks passed; analytic and all-order "
        "claims remain governed by the audited receipt."
    )


if __name__ == "__main__":
    main()
