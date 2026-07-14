"""Exact finite normalizations retained from RH-NATIVE-008.

This module checks only bounded algebraic factors in the Campaign 008
closeout. Distributional continuity, Hahn--Banach/Riesz representation,
theta-tail domination, transform continuation, prime-scale estimates, global
total variation, B0, B1, T-001, and RH remain written mathematics outside
this script.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def source_grouping_checks() -> None:
    s_p, s_alpha, s_b = sp.symbols("s_p s_alpha s_b", real=True)
    grouped_definition = s_b - (s_p - sp.Rational(1, 2) * s_alpha)
    _assert_zero(
        "campaign-008 combined source definition",
        grouped_definition.subs(s_b, s_p - sp.Rational(1, 2) * s_alpha),
    )
    _assert_zero(
        "campaign-008 combined fixed-point coefficient",
        (-4 * s_p + 2 * s_alpha + 4 * s_b).subs(
            s_b, s_p - sp.Rational(1, 2) * s_alpha
        ),
    )


def prime_deletion_checks() -> None:
    log_p, sqrt_p = sp.symbols("log_p sqrt_p", nonzero=True, real=True)
    lambda_p = log_p / sqrt_p
    _assert_zero(
        "campaign-008 deleted-prime forcing coefficient",
        2 * lambda_p - 2 * log_p / sqrt_p,
    )

    p, rate = sp.symbols("p rate", positive=True)
    a_p = sp.log(p) / 2
    weighted_atom = sp.exp(-rate * a_p) / sp.sqrt(p)
    euler_weight = p ** (-(rate + 1) / 2)
    _assert_zero(
        "campaign-008 prime Euler exponent normalization",
        weighted_atom - euler_weight,
    )


def signed_balance_checks() -> None:
    f, g, r_term, b_term = sp.symbols("f g r_term b_term", real=True)
    fixed_point_residual = f - (g - 4 * r_term - 4 * b_term)
    unweighted_balance_residual = f + 4 * r_term + 4 * b_term - g
    _assert_zero(
        "campaign-008 unweighted signed-balance coefficients",
        fixed_point_residual - unweighted_balance_residual,
    )


def theta_change_of_variables_checks() -> None:
    n_scale, z = sp.symbols("N z", positive=True)
    exp_t = (z / n_scale) ** sp.Rational(1, 4)
    jacobian = sp.Rational(1, 4) / z
    phi_density = (
        2 * n_scale**2 * exp_t**9 - 3 * n_scale * exp_t**5
    ) * sp.exp(-z) * jacobian
    expected = (
        n_scale ** (-sp.Rational(1, 4))
        * sp.Rational(1, 4)
        * z ** sp.Rational(1, 4)
        * (2 * z - 3)
        * sp.exp(-z)
    )
    _assert_zero(
        "campaign-008 theta z=N exp(4t) density factor",
        phi_density - expected,
    )


def main() -> None:
    source_grouping_checks()
    prime_deletion_checks()
    signed_balance_checks()
    theta_change_of_variables_checks()
    print(
        "RH-NATIVE-008 exact finite checks passed; analytic legality, dual "
        "representation, tail estimates, total variation, B0, B1, T-001, "
        "and RH remain outside this script."
    )


if __name__ == "__main__":
    main()
