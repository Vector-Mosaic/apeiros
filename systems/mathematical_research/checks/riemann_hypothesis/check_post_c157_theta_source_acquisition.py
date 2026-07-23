"""Exact algebra checks for C-158 and its source-acquisition boundary.

The written source-acquisition receipt owns the all-order mathematical proof.
In particular, Hutchinson's theorem, the Pólya--Schur theorem, and the
Aissen--Edrei--Schoenberg--Whitney characterization are primary-literature
inputs and are not proved by this finite checker.

This module calibrates the exact coefficient ratios, multiplier symbol,
discriminant, C-56 normalization, and the smallest bilateral Toeplitz
obstruction.  It proves no C-22 sign, Hankel ladder, Stieltjes bridge, or RH
conclusion.
"""

from __future__ import annotations

import sympy as sp


a, n, x, z = sp.symbols("a n x z", positive=True)


def require(condition: bool, message: str) -> None:
    """Raise a stable verification failure instead of relying on ``assert``."""

    if not condition:
        raise RuntimeError(message)


def touchard_polynomial(order: int) -> sp.Expr:
    """Return e^(-z) sum_(n>=0) n^order z^n/n!."""

    polynomial = sp.Integer(1)
    for _ in range(order):
        polynomial = sp.expand(z * (sp.diff(polynomial, z) + polynomial))
    return polynomial


def verify_hutchinson_ratio() -> None:
    """Calibrate the constant coefficient ratio of exp(-a n^2)."""

    b_prev = sp.exp(-a * (n - 1) ** 2)
    b_here = sp.exp(-a * n**2)
    b_next = sp.exp(-a * (n + 1) ** 2)
    ratio = sp.simplify(b_here**2 / (b_prev * b_next))
    require(ratio == sp.exp(2 * a), "Gaussian coefficient ratio mismatch")


def verify_multiplier_symbol() -> None:
    """Check the Pólya--Schur exponential symbol and its cubic discriminant."""

    gamma_symbol = sp.expand(
        2 * a * touchard_polynomial(4) - 3 * touchard_polynomial(2)
    )
    cubic = (
        2 * a * z**3
        + 12 * a * z**2
        + (14 * a - 3) * z
        + (2 * a - 3)
    )
    require(
        sp.expand(gamma_symbol - z * cubic) == 0,
        "multiplier exponential symbol mismatch",
    )
    expected_discriminant = 4 * a * (
        1028 * a**3 + 828 * a**2 + 297 * a + 54
    )
    require(
        sp.factor(sp.discriminant(cubic, z) - expected_discriminant) == 0,
        "multiplier cubic discriminant mismatch",
    )


def verify_c56_normalization() -> None:
    """Check that the C-56 component is a positive scalar times c_n(a)."""

    physical_index = sp.symbols("physical_index", integer=True, nonnegative=True)
    physical_a = sp.pi * sp.exp(2 * x)
    coefficient = (
        physical_index**2
        * (2 * physical_a * physical_index**2 - 3)
        * sp.exp(-physical_a * physical_index**2)
    )
    c56_component = (
        2
        * sp.pi
        * physical_index**2
        * sp.exp(sp.Rational(5, 2) * x)
        * (2 * sp.pi * physical_index**2 * sp.exp(2 * x) - 3)
        * sp.exp(-sp.pi * physical_index**2 * sp.exp(2 * x))
    )
    require(
        sp.simplify(
            c56_component
            - 2 * sp.pi * sp.exp(sp.Rational(5, 2) * x) * coefficient
        )
        == 0,
        "C-56 positive-index normalization mismatch",
    )


def verify_bilateral_obstruction() -> None:
    """Check the exact order-two obstruction to the naive bilateral extension."""

    c_one = (2 * a - 3) * sp.exp(-a)
    toeplitz_minor = sp.Matrix([[0, c_one], [c_one, 0]]).det()
    require(
        sp.factor(toeplitz_minor + c_one**2) == 0,
        "bilateral Toeplitz obstruction mismatch",
    )


def main() -> None:
    """Run all exact C-158 calibration checks."""

    verify_hutchinson_ratio()
    verify_multiplier_symbol()
    verify_c56_normalization()
    verify_bilateral_obstruction()
    print(
        "Post-C-157 theta-source acquisition checks passed: "
        "Gaussian ratio, multiplier symbol/discriminant, C-56 normalization, "
        "and bilateral PF2 obstruction."
    )
    print(
        "Primary-source theorems and the written proof own the all-order "
        "PF-infinity conclusion; no C-22, Hankel, Stieltjes, or RH sign is certified."
    )


if __name__ == "__main__":
    main()
