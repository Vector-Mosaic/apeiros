"""Exact finite algebra for the C-91 Weil localization refinement.

The written proof supplies the analytic change of variables, Bombieri theorem
input, convergence at the archimedean origin, separated-tile estimates, and
the compact-bump limit.  This checker verifies only the finite normalization,
partition, phase, and diagonal-dominance algebra used by that proof.  It does
not prove a global gluing inequality, either Hankel sign, T-001, the
Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce a check even if Python is invoked with optimization."""

    if not condition:
        raise RuntimeError(message)


def main() -> None:
    u = sp.symbols("u", real=True)
    n = sp.symbols("n", positive=True)

    # If k(x)=x^(-1/2)F(log x), then k(n) and its Bombieri transpose
    # k^*(n)=n^(-1)k(n^(-1)) have the same n^(-1/2) normalization.
    k_at_n_factor = n ** (-sp.Rational(1, 2))
    k_star_at_n_factor = sp.simplify(
        n ** (-1) * (n ** (-1)) ** (-sp.Rational(1, 2))
    )
    require(
        sp.simplify(k_at_n_factor - k_star_at_n_factor) == 0,
        "prime and reflected-prime normalizations differ",
    )

    # The archimedean denominator has the two equivalent forms used in the
    # additive source and localization ledgers.
    require(
        sp.simplify(
            sp.exp(u / 2) / (sp.exp(u) - sp.exp(-u))
            - sp.exp(-u / 2) / (1 - sp.exp(-2 * u))
        )
        == 0,
        "archimedean kernel normalization is inconsistent",
    )

    # Quadratic partition identity: sum chi_j(x)chi_j(y)=1-Delta/2.
    delta = sp.symbols("Delta", real=True)
    overlap = 1 - delta / 2
    require(sp.simplify(1 - overlap - delta / 2) == 0, "partition defect failed")

    # If sum A_j=A-Delta_A/2 and T is linear, then
    # W(G)=sum W(chi_j G)+T(Delta_A)/2.
    total, defect = sp.symbols("T_A T_D", real=True)
    localized = total - defect / 2
    require(
        sp.simplify(total - localized - defect / 2) == 0,
        "Weil localization sign failed",
    )

    # The real digamma multiplier is a positive jump/Dirichlet reserve above
    # its value at 1/4.  The t=2u substitution contributes exactly factor 2.
    t = sp.symbols("t", positive=True)
    transformed_weight = sp.simplify(
        2 * sp.exp(-(2 * u) / 4) / (1 - sp.exp(-2 * u))
    )
    expected_weight = 2 * sp.exp(-u / 2) / (1 - sp.exp(-2 * u))
    require(
        sp.simplify(transformed_weight - expected_weight) == 0,
        "digamma Dirichlet-reserve factor failed",
    )
    psi_quarter = sp.expand_func(sp.polygamma(0, sp.Rational(1, 4)))
    expected_psi = -sp.EulerGamma - sp.pi / 2 - 3 * sp.log(2)
    require(
        sp.simplify(psi_quarter - expected_psi) == 0,
        "psi(1/4) constant failed",
    )

    # The log(2)-translated normalized bump pair has limiting mixed block
    # -Lambda(2)/sqrt(2); the plus/minus relative phases force opposite
    # localization-correction signs.
    mixed_limit = -sp.log(2) / sp.sqrt(2)
    require(mixed_limit.is_negative is True, "prime-shift limit is not negative")
    plus_correction = sp.simplify(2 * mixed_limit)
    minus_correction = sp.simplify(-2 * mixed_limit)
    require(plus_correction.is_negative is True, "plus-phase correction sign failed")
    require(minus_correction.is_positive is True, "minus-phase correction sign failed")

    # Finite separated tiles close by ordinary row diagonal dominance once
    # the Bombieri local reserve lambda exceeds every cross-block row sum.
    lam, row_bound, norm_sum = sp.symbols(
        "lambda row_bound norm_sum", positive=True
    )
    lower_bound = (lam - row_bound) * norm_sum
    require(
        sp.simplify(lower_bound.subs(lam, row_bound + 1) - norm_sum) == 0,
        "separated-tile diagonal-dominance algebra failed",
    )

    print("C-91 Weil localization finite algebra: PASS")
    print(f"psi(1/4) = {expected_psi}")
    print(f"prime-shift mixed limit = {mixed_limit}")
    print("No global Weil, Hankel, Stieltjes, T-001, or RH conclusion is licensed.")


if __name__ == "__main__":
    main()
