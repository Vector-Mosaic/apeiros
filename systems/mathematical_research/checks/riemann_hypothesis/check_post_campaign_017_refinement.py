"""Exact finite checks for the post-Campaign-017 certificate refinement.

The completed-space domain arguments, theta-tail estimates, total-positivity
disposition, and campaign gate remain written proofs in the audited receipt.
This module checks only finite half-step and reverse-multiplier algebra.
Passing it proves no operator sign, Hankel sign, Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.trigsimp(sp.simplify(expression)))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def half_step_checks() -> None:
    """Check the C-45 difference-of-squares factors."""
    f_a, f_c, g_a, g_c = sp.symbols("f_a f_c g_a g_c", real=True)
    hpa, hpc = f_a + g_a, f_c + g_c
    hma, hmc = f_a - g_a, f_c - g_c
    cross = g_a * f_c + f_a * g_c

    _assert_zero(
        "post-017 half-step pointwise diagonalization",
        hpa * hpc - hma * hmc - 2 * cross,
    )
    _assert_zero(
        "post-017 kernel one-eighth factor",
        sp.Rational(1, 8) * (hpa * hpc - hma * hmc)
        - sp.Rational(1, 4) * cross,
    )
    _assert_zero(
        "post-017 residual one-quarter factor",
        2 * sp.Rational(1, 8) - sp.Rational(1, 4),
    )


def reverse_domain_checks() -> None:
    """Check the x^2 reverse-multiplier witness from the C-21 core."""
    alpha, t, s = sp.symbols("alpha t s", nonzero=True, real=True)
    x = sp.symbols("x", real=True)
    c_t = 2 * (1 - sp.cos(2 * t * alpha)) / alpha**2
    c_s = 2 * (1 - sp.cos(2 * s * alpha)) / alpha**2
    alpha_z0 = 4 * (t**2 - s**2) - (c_t - c_s)

    _assert_zero(
        "post-017 C_alpha formula for r prime equals 2x",
        sp.integrate(2 * x * sp.cos(alpha * (2 * t - x)), (x, 0, 2 * t))
        - c_t,
    )
    _assert_zero(
        "post-017 integration-by-parts formula for S_alpha x squared",
        alpha
        * sp.integrate(x**2 * sp.sin(alpha * (2 * t - x)), (x, 0, 2 * t))
        - (4 * t**2 - c_t),
    )

    theta = sp.symbols("theta", real=True)
    k = sp.symbols("k", integer=True)
    _assert_zero(
        "post-017 plus-tag cosine equality",
        sp.cos(2 * sp.pi * k - theta) - sp.cos(theta),
    )
    _assert_zero(
        "post-017 minus-tag cosine equality",
        sp.cos(theta + 2 * sp.pi * k) - sp.cos(theta),
    )

    tagged_alpha_z0 = alpha_z0.subs(
        sp.cos(2 * t * alpha), sp.cos(2 * s * alpha)
    )
    _assert_zero(
        "post-017 tagged alpha Z0 x squared",
        tagged_alpha_z0 - 4 * (t**2 - s**2),
    )
    v0_domain_summand = sp.expand(tagged_alpha_z0**2 / 2)
    _assert_zero(
        "post-017 constant reverse-domain summand",
        v0_domain_summand - 8 * (t**2 - s**2) ** 2,
    )


def main() -> None:
    half_step_checks()
    reverse_domain_checks()
    print(
        "Post-Campaign-017 exact finite checks passed; no total-positivity, "
        "operator-sign, Hankel-sign, T-001, Stieltjes, or RH conclusion is "
        "certified."
    )


if __name__ == "__main__":
    main()
