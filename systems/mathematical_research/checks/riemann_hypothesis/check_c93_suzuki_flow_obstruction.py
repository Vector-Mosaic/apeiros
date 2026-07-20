"""Exact finite algebra for C-93 and scoped gate CE-084.

The written proof supplies Suzuki's theorem inputs, bounded-perturbation and
domain arguments, logarithmic-symbol asymptotics, and the analytic packet
constructions. This checker verifies only removable-value, threshold,
phase-flip, and elementary asymptotic algebra. It does not prove a ground-state
flow, global Weil positivity, either Hankel sign, T-001, Stieltjes, or RH.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce a check even when Python assertions are disabled."""

    if not condition:
        raise RuntimeError(message)


def main() -> None:
    t = sp.symbols("t", positive=True)

    # Suzuki's explicit r'' formula has a removable value -7/4 at the origin.
    rho_positive = (
        -sp.exp(t / 2)
        - sp.exp(-t / 2)
        + sp.exp(-t / 2) / (1 - sp.exp(-2 * t))
        - 1 / (2 * t)
    )
    require(
        sp.limit(rho_positive, t, 0, dir="+") == -sp.Rational(7, 4),
        "rho(0) removable value failed",
    )

    # A newly activated prime-power strip has derivative-jump coefficient
    # -8 Lambda(n)/(sqrt(n) log(n)).
    jump_2 = sp.simplify(-8 * sp.log(2) / (sp.sqrt(2) * sp.log(2)))
    jump_3 = sp.simplify(-8 * sp.log(3) / (sp.sqrt(3) * sp.log(3)))
    jump_4 = sp.simplify(-8 * sp.log(2) / (sp.sqrt(4) * sp.log(4)))
    require(jump_2 == -4 * sp.sqrt(2), "log(2) threshold coefficient failed")
    require(jump_3 == -8 / sp.sqrt(3), "log(3) threshold coefficient failed")
    require(jump_4 == -2, "log(4) threshold coefficient failed")

    # Compute the prime-power convention rather than hard-coding Lambda(6).
    # Six has two distinct prime factors, so its source coefficient is zero;
    # its 2*3=3*2 occurrence is a path collision instead of a source atom.
    factors_six = sp.factorint(6)
    von_mangoldt_six = (
        sp.log(next(iter(factors_six))) if len(factors_six) == 1 else sp.Integer(0)
    )
    require(len(factors_six) == 2, "factorization of six failed")
    require(von_mangoldt_six == 0, "Lambda(6) source-atom gate failed")

    # Derive the correlations from normalized two-packet coefficient vectors.
    # A translation from the left packet to the right packet reads c_R*c_L.
    alpha = sp.log(2) / sp.sqrt(2)
    coefficients_before = sp.Matrix([1, -1]) / sp.sqrt(2)
    coefficients_after = sp.Matrix([1, 1]) / sp.sqrt(2)
    require(
        sp.simplify(coefficients_before.dot(coefficients_before) - 1) == 0,
        "negative-phase packet normalization failed",
    )
    require(
        sp.simplify(coefficients_after.dot(coefficients_after) - 1) == 0,
        "positive-phase packet normalization failed",
    )
    correlation_before = sp.simplify(
        coefficients_before[1] * coefficients_before[0]
    )
    correlation_after = sp.simplify(
        coefficients_after[1] * coefficients_after[0]
    )
    require(correlation_before == -sp.Rational(1, 2), "negative phase failed")
    require(correlation_after == sp.Rational(1, 2), "positive phase failed")
    prime_before = -2 * alpha * correlation_before
    prime_after = -2 * alpha * correlation_after
    require(
        sp.simplify(prime_after - prime_before) == -2 * alpha,
        "two-packet phase-flip loss failed",
    )

    # Elementary scales behind the differential and finite-difference
    # contradictions. The shell loss is 1/log(1/h), which still dominates h.
    n = sp.symbols("n", positive=True)
    h = sp.symbols("h", positive=True)
    require(
        sp.limit(n / sp.log(n), n, sp.oo) == sp.oo,
        "N/log(N) divergence failed",
    )
    require(
        sp.limit(h * sp.log(1 / h), h, 0, dir="+") == 0,
        "h log(1/h) limit failed",
    )
    require(
        sp.limit(1 / (h * sp.log(1 / h)), h, 0, dir="+") == sp.oo,
        "shell compensation comparison failed",
    )

    print("C-93 Suzuki flow-obstruction finite algebra: PASS")
    print(f"threshold jumps = {jump_2}, {jump_3}, {jump_4}")
    print(f"prime-2 phase-flip loss = {sp.simplify(-2 * alpha)}")
    print(
        "No domain, ground-state-flow, global Weil, Hankel, Stieltjes, "
        "T-001, or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
