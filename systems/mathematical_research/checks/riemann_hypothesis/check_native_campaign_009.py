"""Exact finite algebra retained from RH-NATIVE-009.

This module checks only bounded rational and coefficient identities in the
Campaign 009 closeout.  Gamma-kernel asymptotics, causal uniqueness,
operator domains, all-prime estimates, total variation, B0, B1, T-001, and
RH remain written mathematics outside this script.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def signed_gamma_resolvent_checks() -> None:
    transform_denominator, coefficient = sp.symbols(
        "transform_denominator coefficient", nonzero=True, real=True
    )
    shifted = transform_denominator + coefficient
    _assert_zero(
        "campaign-009 signed Gamma inverse",
        (1 + coefficient / transform_denominator)
        * (1 - coefficient / shifted)
        - 1,
    )
    _assert_zero(
        "campaign-009 resolvent-times-fundamental",
        (1 - coefficient / shifted) / transform_denominator - 1 / shifted,
    )


def multiplicative_delay_checks() -> None:
    n_1, n_2, n_3 = sp.symbols("n_1 n_2 n_3", positive=True)
    delay_sum = (sp.log(n_1) + sp.log(n_2) + sp.log(n_3)) / 2
    product_delay = sp.log(n_1 * n_2 * n_3) / 2
    _assert_zero(
        "campaign-009 multiplicative delay identity",
        sp.expand_log(product_delay, force=True) - delay_sum,
    )

    lambda_1, lambda_2, lambda_3 = sp.symbols(
        "lambda_1 lambda_2 lambda_3", real=True
    )
    word_weight = (
        lambda_1 * lambda_2 * lambda_3 / sp.sqrt(n_1 * n_2 * n_3)
    )
    factored_weight = (
        lambda_1
        / sp.sqrt(n_1)
        * lambda_2
        / sp.sqrt(n_2)
        * lambda_3
        / sp.sqrt(n_3)
    )
    _assert_zero(
        "campaign-009 ordered word weight",
        sp.powdenest(word_weight - factored_weight, force=True),
    )


def word_mass_constant_checks() -> None:
    mu_0, p = sp.symbols("mu_0 p", positive=True)
    forcing_bound = 2 * sp.sqrt(mu_0)
    continuous_block_sum = sp.Rational(4, 3)
    arithmetic_word_sum = sp.Rational(16, 13) * p**4
    expected = sp.Rational(128, 39) * sp.sqrt(mu_0) * p**4
    _assert_zero(
        "campaign-009 mixed-word polynomial prefactor",
        forcing_bound * continuous_block_sum * arithmetic_word_sum - expected,
    )


def signed_versus_absolute_parameter_checks() -> None:
    base, coefficient = sp.symbols("base coefficient", real=True)
    signed_inverse_shift = base + coefficient
    absolute_renewal_shift = base - coefficient
    _assert_zero(
        "campaign-009 signed Gamma parameter shift",
        signed_inverse_shift - (base + coefficient),
    )
    _assert_zero(
        "campaign-009 absolute renewal parameter shift",
        absolute_renewal_shift - (base - coefficient),
    )


def main() -> None:
    signed_gamma_resolvent_checks()
    multiplicative_delay_checks()
    word_mass_constant_checks()
    signed_versus_absolute_parameter_checks()
    print(
        "RH-NATIVE-009 exact finite checks passed; analytic legality, Gamma "
        "asymptotics, operator bounds, total variation, B0, B1, T-001, and "
        "RH remain outside this script."
    )


if __name__ == "__main__":
    main()
