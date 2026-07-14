"""Exact finite normalizations retained from RH-NATIVE-007.

This module checks only algebraic factors in the promoted all-horizon package.
Gamma-kernel integrability, causal-distribution legality, Banach fixed points,
measure regularization, full-line unboundedness, B0, B1, T-001, and RH remain
written mathematics outside this script.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def fixed_point_factor_checks() -> None:
    source_r, source_p, source_alpha = sp.symbols(
        "source_r source_p source_alpha", real=True
    )
    fundamental_scale = sp.Integer(4)

    _assert_zero(
        "campaign-007 r_A fixed-point coefficient",
        -fundamental_scale * source_r + 4 * source_r,
    )
    _assert_zero(
        "campaign-007 p fixed-point coefficient",
        -fundamental_scale * source_p + 4 * source_p,
    )
    _assert_zero(
        "campaign-007 alpha fixed-point coefficient",
        fundamental_scale * sp.Rational(1, 2) * source_alpha
        - 2 * source_alpha,
    )


def first_shift_checks() -> None:
    log_2 = sp.log(2)
    lambda_2 = log_2 / sp.sqrt(2)
    _assert_zero(
        "campaign-007 original n=2 coefficient",
        -lambda_2 / 2 + log_2 / (2 * sp.sqrt(2)),
    )
    _assert_zero(
        "campaign-007 Gamma n=2 coefficient",
        2 * lambda_2 - sp.sqrt(2) * log_2,
    )
    _assert_zero(
        "campaign-007 reverse n=2 coefficient",
        sp.sqrt(2) * log_2 / 4 - log_2 / (2 * sp.sqrt(2)),
    )


def arithmetic_weight_checks() -> None:
    lam = sp.symbols("lambda", real=True)
    n = sp.symbols("n", positive=True)
    a_n = sp.log(n) / 2
    weighted_atom = sp.exp(-lam * a_n) / sp.sqrt(n)
    euler_weight = sp.exp(-(lam + 1) * sp.log(n) / 2)
    _assert_zero(
        "campaign-007 Euler exponent normalization",
        weighted_atom - euler_weight,
    )

    epsilon = sp.symbols("epsilon", positive=True)
    sigma = 1 + epsilon / 2
    _assert_zero(
        "campaign-007 zeta-pole rate conversion",
        1 / (sigma - 1) - 2 / epsilon,
    )


def signed_balance_checks() -> None:
    f, g, a_term, p_term, alpha_term = sp.symbols(
        "f g a_term p_term alpha_term", real=True
    )
    fixed_point_residual = f - (g - 4 * a_term - 4 * p_term + 2 * alpha_term)
    signed_balance_residual = (
        f + 4 * a_term + 4 * p_term - 2 * alpha_term - g
    )
    _assert_zero(
        "campaign-007 signed-balance coefficients",
        fixed_point_residual - signed_balance_residual,
    )


def main() -> None:
    fixed_point_factor_checks()
    first_shift_checks()
    arithmetic_weight_checks()
    signed_balance_checks()
    print(
        "RH-NATIVE-007 exact finite checks passed; all-horizon analysis, "
        "distributional legality, operator-domain arguments, B0, B1, T-001, "
        "and RH remain outside this script."
    )


if __name__ == "__main__":
    main()
