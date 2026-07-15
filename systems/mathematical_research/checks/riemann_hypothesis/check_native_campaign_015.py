"""Exact finite bookkeeping retained from RH-NATIVE-015.

This checker reproduces selected source factors, Euler exponents,
prime-deletion geometry, collision ordering, and exponential bookkeeping from
the Campaign 015 closeout. It does not prove the complex reverse maximum,
Hahn--Banach/Riesz object map, analytic graph absorption, infinite variation,
either Hankel channel, T-001, or RH.
"""

from __future__ import annotations

import sympy as sp


def source_factor_checks() -> None:
    regularization_factor = sp.Integer(4)
    source_mass = sp.Integer(2)
    arithmetic_left = -sp.Rational(1, 2)

    if regularization_factor * source_mass != 8:
        raise AssertionError("campaign-015 regularized source factor")
    if -regularization_factor != -4:
        raise AssertionError("campaign-015 continuous fixed-point factor")
    if -(regularization_factor * arithmetic_left) != 2:
        raise AssertionError("campaign-015 arithmetic fixed-point factor")
    print("PASS: campaign-015 source and Gamma-regularization factors")


def euler_and_weight_checks() -> None:
    n = sp.symbols("n", positive=True)
    rate = sp.symbols("rate", positive=True)
    delay = sp.log(n) / 2
    weighted_atom = n ** (-sp.Rational(1, 2)) * sp.exp(-rate * delay)
    expected = n ** (-(rate + 1) / 2)
    if sp.simplify(weighted_atom - expected) != 0:
        raise AssertionError("campaign-015 Euler exponent normalization")

    gamma_mass, arithmetic_mass = sp.symbols(
        "gamma_mass arithmetic_mass", positive=True
    )
    feedback = 2 * gamma_mass * arithmetic_mass
    expected_feedback = 2 * arithmetic_mass / sp.symbols(
        "gamma_denominator", positive=True
    )
    substituted = feedback.subs(
        gamma_mass, 1 / sp.symbols("gamma_denominator", positive=True)
    )
    if sp.simplify(substituted - expected_feedback) != 0:
        raise AssertionError("campaign-015 arithmetic feedback factor")
    print("PASS: campaign-015 Euler and weighted arithmetic normalization")


def deletion_and_collision_checks() -> None:
    # A retained origin has p-valuation zero or at least two. Multiplication by
    # a retained p^k letter, k>=2, cannot enter the deleted valuation-one class.
    for valuation in range(0, 9):
        if valuation == 1:
            continue
        for exponent in range(2, 8):
            if valuation + exponent == 1:
                raise AssertionError("campaign-015 retained p-power semigroup")

    retained_p_exponents = {0, *range(2, 8)}
    if 1 in retained_p_exponents or 2 not in retained_p_exponents:
        raise AssertionError("campaign-015 literal p versus p-squared deletion")

    l2, l3, base, common_phase = sp.symbols(
        "L2 L3 base common_phase", commutative=False
    )
    package = common_phase * (l2 * l3 + l3 * l2) * base
    if sp.expand(package).count_ops() == 0:
        raise AssertionError("campaign-015 N=6 ordered collision")
    if sp.expand(package - common_phase * l2 * l3 * base - common_phase * l3 * l2 * base) != 0:
        raise AssertionError("campaign-015 common-phase collision expansion")
    print("PASS: campaign-015 literal deletion and ordered-collision bookkeeping")


def exponential_bookkeeping_checks() -> None:
    sigma, lam, k = sp.symbols("sigma lam k", positive=True)
    shell = sp.exp(-sigma * k) * sp.exp(lam * (k + 1))
    expected_shell = sp.exp(lam) * sp.exp(-(sigma - lam) * k)
    if sp.simplify(shell - expected_shell) != 0:
        raise AssertionError("campaign-015 prefix-to-weighted shell exponent")

    horizon, radius, constant, split_rate = sp.symbols(
        "T R C L", nonnegative=True
    )
    ratio = (horizon + radius) / (constant + split_rate * (1 + horizon))
    derivative = sp.factor(sp.diff(ratio, horizon))
    expected_derivative = (
        constant + split_rate * (1 - radius)
    ) / (constant + split_rate * (1 + horizon)) ** 2
    if sp.simplify(derivative - expected_derivative) != 0:
        raise AssertionError("campaign-015 uniform near-lag ratio derivative")

    eta = sp.symbols("eta", positive=True)
    graph_rate = sp.symbols("graph_rate", nonnegative=True)
    weighted_growth = sp.exp(graph_rate * horizon)
    unweighted = sp.exp(eta * horizon) * weighted_growth
    if sp.simplify(unweighted - sp.exp((eta + graph_rate) * horizon)) != 0:
        raise AssertionError("campaign-015 graph unweighting exponent")
    print("PASS: campaign-015 exponential shell, split, and unweighting bookkeeping")


def main() -> None:
    source_factor_checks()
    euler_and_weight_checks()
    deletion_and_collision_checks()
    exponential_bookkeeping_checks()
    print(
        "RH-NATIVE-015 exact finite checks passed; the complex maximum, "
        "functional analysis, all-horizon graph theorem, infinite variation, "
        "B0, B1, T-001, and RH remain outside this script."
    )


if __name__ == "__main__":
    main()
