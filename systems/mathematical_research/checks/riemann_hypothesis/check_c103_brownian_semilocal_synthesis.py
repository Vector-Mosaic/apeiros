"""Exact checks for the post-C-102 strategic synthesis.

This checker verifies three deliberately limited facts:

* the algebra of the BPY half-power tilt that identifies the logarithmic
  Brownian-range law with the canonical C-02 moment-generating function;
* the rigorous negative fourth cumulant used by CE-094; and
* the three exact centered Mellin-zero constraints of the proposed minimal
  four-bump Q=3 semilocal Sonin discriminator.

The BPY Mellin identity and every semilocal trace/domain assertion remain
written primary-source obligations.  A passing run proves no semilocal trace
domination, Weil positivity, Hankel sign, Stieltjes theorem, or RH.
"""

from __future__ import annotations

import sympy as sp
from flint import arb

from check_c90_mellin_loewner_obstruction import moment_ball


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def verify_critical_tilt_algebra() -> None:
    """Check the normalization implied by E[R^s]=2*xi(s)."""

    xi_half, xi_shift = sp.symbols("xi_half xi_shift", nonzero=True)
    tilted_mgf = (2 * xi_shift) / (2 * xi_half)
    require(
        sp.cancel(tilted_mgf - xi_shift / xi_half) == 0,
        "BPY critical-tilt normalization mismatch",
    )
    print("exact BPY half-power tilt normalization verified")


def verify_negative_fourth_cumulant() -> None:
    """Certify CE-094 from the existing rigorous theta-moment balls."""

    u0, _ = moment_ball(0, 0)
    u2, _ = moment_ball(2, 0)
    u4, _ = moment_ball(4, 0)
    require(u0.lower() > 0, "U(0) is not certified positive")

    kappa4 = 16 * (u4 / u0 - 3 * (u2 / u0) ** 2)
    print(f"U(0) = {u0}")
    print(f"U(2) = {u2}")
    print(f"U(4) = {u4}")
    print(f"kappa_4(C-02 law) = {kappa4}")
    require(
        kappa4.upper() < arb(0),
        "canonical C-02 fourth cumulant is not certified negative",
    )
    print("RIGOROUS RESULT: the canonical C-02 fourth cumulant is negative.")


def verify_four_bump_constraints() -> None:
    """Check the Q=3 discriminator's three exact transform zeros."""

    # Put x=exp(a/2).  Then B=sinh(a/2) and A=sinh(3a/2)
    # become Laurent polynomials in x, while the four centers are
    # -3a,-a,a,3a.  This keeps all three cancellations exact.
    x = sp.symbols("x", positive=True, nonzero=True)
    b = (x - 1 / x) / 2
    a_cap = (x**3 - x ** (-3)) / 2
    coefficients = (b, -a_cap, a_cap, -b)
    plus_weights = (x ** (-3), x ** (-1), x, x**3)
    minus_weights = tuple(1 / weight for weight in plus_weights)

    mass = sp.cancel(sum(coefficients))
    plus_half = sp.cancel(
        sum(c * weight for c, weight in zip(coefficients, plus_weights))
    )
    minus_half = sp.cancel(
        sum(c * weight for c, weight in zip(coefficients, minus_weights))
    )
    require(mass == 0, "four-bump zero-frequency constraint mismatch")
    require(plus_half == 0, "four-bump positive half-Mellin mismatch")
    require(minus_half == 0, "four-bump negative half-Mellin mismatch")
    print("exact Q=3 four-bump triple-zero constraints verified")


def main() -> None:
    verify_critical_tilt_algebra()
    verify_negative_fourth_cumulant()
    verify_four_bump_constraints()
    print(
        "No semilocal domination, Weil positivity, Hankel sign, Stieltjes, "
        "or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
