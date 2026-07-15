"""Exact finite algebra retained from RH-NATIVE-013.

This checker reproduces selected Haar-deficit, radial, finite surrogate, and
first-collision algebra from the Campaign 013 closeout. It does not prove a
base-exposure lower bound, strict feedback, exponential phase growth, either
Hankel channel, T-001, or RH.
"""

from __future__ import annotations

import sympy as sp


def haar_deficit_checks() -> None:
    b, c2, c3, c6 = sp.symbols("b c2 c3 c6", real=True)
    total = sp.Integer(0)
    for z2 in (-1, 1):
        for z3 in (-1, 1):
            total += b + z2 * c2 + z3 * c3 + z2 * z3 * c6
    if sp.simplify(total / 4 - b) != 0:
        raise AssertionError("campaign-013 finite Haar constant extraction")

    norm, base = sp.symbols("norm base", real=True)
    feedback = norm - base
    average_deficit = sp.expand(norm - total.subs(b, base) / 4)
    if sp.simplify(feedback - average_deficit) != 0:
        raise AssertionError("campaign-013 Haar phase-deficit identity")
    print("PASS: campaign-013 finite Haar phase-deficit algebra")


def radial_and_surrogate_checks() -> None:
    a, c_abs_sq, c_real = sp.symbols(
        "a c_abs_sq c_real", real=True, nonnegative=True
    )
    julia_remainder = sp.expand(
        a * (1 - c_abs_sq) - (1 - 2 * c_real + c_abs_sq)
    )
    expected = sp.expand(2 * c_real - (1 - a + (1 + a) * c_abs_sq))
    if sp.simplify(julia_remainder - expected) != 0:
        raise AssertionError("campaign-013 Julia/base-alignment rearrangement")

    for k_value in range(1, 13):
        k = sp.Integer(k_value)
        norm = k + 1
        base_ratio = sp.Rational(1, norm)
        feedback_ratio = sp.Rational(k, norm)
        alpha = sp.Rational(k, 2)
        if sp.simplify(base_ratio + feedback_ratio - 1) != 0:
            raise AssertionError(f"campaign-013 fixed-point ratio K={k}")
        if sp.simplify(alpha - sum(range(k_value + 1)) / norm) != 0:
            raise AssertionError(f"campaign-013 radial derivative K={k}")
    print("PASS: campaign-013 radial and finite nilpotent-surrogate algebra")


def collision_package_checks() -> None:
    log_q, q = sp.symbols("log_q q", positive=True)
    direct = 2 * log_q / q
    repeated = 4 * log_q**2 / q
    if sp.simplify(direct - 2 * (log_q / q)) != 0:
        raise AssertionError("campaign-013 q-squared direct-letter factor")
    if sp.simplify(repeated - 4 * (log_q / sp.sqrt(q)) ** 2) != 0:
        raise AssertionError("campaign-013 q-squared repeated-letter factor")

    l2, l3, base = sp.symbols("L2 L3 base", commutative=False)
    six = l2 * l3 * base + l3 * l2 * base
    representative = 2 * l3 * l2 * base + (l2 * l3 - l3 * l2) * base
    if sp.expand(six - representative) != 0:
        raise AssertionError("campaign-013 N=6 commutator decomposition")
    print("PASS: campaign-013 N=6 and q-squared collision algebra")


def exposure_profile_checks() -> None:
    base_bound, c, rho, eta, horizon = sp.symbols(
        "base_bound c rho eta horizon", positive=True
    )
    weighted_bound = base_bound * sp.exp(rho * horizon) / c
    unweighted_bound = sp.exp(eta * horizon) * weighted_bound
    expected = base_bound * sp.exp((eta + rho) * horizon) / c
    if sp.simplify(unweighted_bound - expected) != 0:
        raise AssertionError("campaign-013 exposure-profile exponent loss")
    print("PASS: campaign-013 exponential exposure-profile bookkeeping")


def main() -> None:
    haar_deficit_checks()
    radial_and_surrogate_checks()
    collision_package_checks()
    exposure_profile_checks()
    print(
        "RH-NATIVE-013 exact finite checks passed; base exposure, strict "
        "feedback, exponential phase growth, B0, B1, T-001, and RH remain "
        "outside this script."
    )


if __name__ == "__main__":
    main()
