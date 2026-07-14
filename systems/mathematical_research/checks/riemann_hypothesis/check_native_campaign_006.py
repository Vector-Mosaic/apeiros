"""Exact finite checks retained from RH-NATIVE-006.

This module checks only finite symbolic normalizations from the promoted local
candidate package.  Distributional legality, the fixed-point and Riesz
existence arguments, the infinite-type/total-variation obstruction, B0, B1,
T-001, and the Riemann Hypothesis remain written mathematics outside this
script.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def logarithmic_coefficient_checks() -> None:
    z = sp.symbols("z")
    d = sp.symbols("d", real=True)
    c = sp.EulerGamma + 4 * d

    forced_egf = z * sp.exp(-c * z) / sp.gamma(1 + z)
    finite_series = sp.series(forced_egf, z, 0, 4).removeO().expand()
    c_2 = finite_series.coeff(z, 1)
    c_3 = sp.factorial(2) * finite_series.coeff(z, 2)
    c_4 = sp.factorial(3) * finite_series.coeff(z, 3)

    _assert_zero("campaign-006 forced c2", c_2 - 1)
    _assert_zero("campaign-006 forced c3", c_3 + 8 * d)
    _assert_zero(
        "campaign-006 forced c4",
        c_4 - (48 * d**2 - sp.pi**2 / 2),
    )

    b_3_residual = sp.pi**2 / 12 - 8 * d**2
    _assert_zero(
        "campaign-006 b3 cancellation",
        b_3_residual + c_4 / sp.factorial(3),
    )


def source_normalization_checks() -> None:
    mu_0, d = sp.symbols("mu_0 d", real=True)
    gamma = sp.EulerGamma
    c_0 = (gamma + sp.log(4 * sp.pi)) / 4
    d_from_mu = mu_0 - c_0
    c_from_d = gamma + 4 * d_from_mu
    c_from_mu = 4 * mu_0 - sp.log(4 * sp.pi)
    _assert_zero("campaign-006 C normalization", c_from_d - c_from_mu)

    w = sp.symbols("w", positive=True)
    tau_transform = -gamma - sp.log(w)
    a_0_transform = -tau_transform / 4 + d
    c = gamma + 4 * d
    _assert_zero(
        "campaign-006 A0 transform normalization",
        a_0_transform - (sp.log(w) + c) / 4,
    )
    fundamental_transform = 4 / (sp.log(w) + c)
    _assert_zero(
        "campaign-006 Gamma fundamental transform",
        a_0_transform * fundamental_transform - 1,
    )


def regular_source_checks() -> None:
    t = sp.symbols("t", positive=True)
    p = (
        sp.exp(-t)
        + sp.exp(t)
        - sp.exp(-t) / (1 - sp.exp(-4 * t))
        + 1 / (4 * t)
    )
    p_series = sp.series(p, t, 0, 1).removeO()
    _assert_zero("campaign-006 p(0) series value", p_series - sp.Rational(7, 4))


def literal_zero_prime_transform_checks() -> None:
    w = sp.symbols("w", positive=True)
    digamma_value = sp.symbols("psi_s", real=True)
    gamma = sp.EulerGamma
    c_0 = (gamma + sp.log(4 * sp.pi)) / 4

    exponential_components = 1 / (w + 1) + 1 / (w - 1)
    finite_part_g_transform = -(digamma_value + gamma + sp.log(4)) / 4
    gamma_block = -finite_part_g_transform - c_0
    _assert_zero(
        "campaign-006 literal gamma-block normalization",
        gamma_block - (digamma_value - sp.log(sp.pi)) / 4,
    )

    assembled_l_0 = exponential_components + gamma_block
    literal_l_0 = (
        1 / (w + 1)
        + 1 / (w - 1)
        - sp.log(sp.pi) / 4
        + digamma_value / 4
    )
    _assert_zero(
        "campaign-006 literal L0 component assembly",
        assembled_l_0 - literal_l_0,
    )


def maximum_constant_checks() -> None:
    a = sp.log(2) / 2
    _assert_zero(
        "campaign-006 maximum endpoint factor",
        sp.exp(16 * a) - 256,
    )
    _assert_zero(
        "campaign-006 rational lower-bound chain",
        sp.Rational(1, 2) - sp.Rational(3, 8) - sp.Rational(1, 8),
    )
    _assert_zero("campaign-006 maximum estimate constant", 8 * 256 - 2048)
    _assert_zero("campaign-006 Riesz norm constant", 2 * 2048 - 4096)


def main() -> None:
    logarithmic_coefficient_checks()
    source_normalization_checks()
    regular_source_checks()
    literal_zero_prime_transform_checks()
    maximum_constant_checks()
    print(
        "RH-NATIVE-006 exact finite checks passed; distributional legality, "
        "fixed-point/Riesz existence, the infinite-type/TV theorem, B0, B1, "
        "T-001, and RH remain outside this script."
    )


if __name__ == "__main__":
    main()
