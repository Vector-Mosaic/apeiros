"""Exact finite checks for the post-C-114 shell synthesis.

The checks reproduce the algebraic composition in C-115: gamma-shell weights,
subquadratic and summable envelopes, the automatic moving-tail sum, the Rankin
exponent, and the BMO block-growth arithmetic. They do not verify digamma
asymptotics, the PNT, Kronecker recurrence, the Montgomery--Vaughan theorem,
BMOA theory, UCHE, either Hankel sign, ST2, or RH.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def verify_shell_composition() -> None:
    j, delta = sp.symbols("j delta", integer=True, positive=True)
    require(
        sp.simplify(4 ** (-j) * 2 ** ((2 - delta) * j) - 2 ** (-delta * j))
        == 0,
        "subquadratic shell composition mismatch",
    )
    require(
        sp.summation(sp.Rational(1, 2) ** j, (j, 1, sp.oo)) == 1,
        "linear-shell geometric sum mismatch",
    )


def verify_automatic_tail() -> None:
    a, h = sp.symbols("a h", positive=True)
    shell_mass = 2 * h * sp.exp(4 * a + 4)
    weighted = sp.simplify(shell_mass / h**2)
    require(
        weighted == 2 * sp.exp(4 * a + 4) / h,
        "automatic weighted-tail factor mismatch",
    )
    # At a dyadic cutoff H0 >= exp(4a), the complete tail is uniformly bounded
    # by the remaining absolute constant.
    require(
        sp.simplify(4 * sp.exp(4 * a + 4) / sp.exp(4 * a))
        == 4 * sp.exp(4),
        "automatic tail cutoff cancellation mismatch",
    )


def verify_rankin_exponent() -> None:
    delta, log_h, a_shift = sp.symbols("delta log_h a_shift", positive=True)
    tail = sp.exp(2 * a_shift - delta * log_h)
    require(
        sp.simplify(tail**2 - sp.exp(4 * a_shift - 2 * delta * log_h))
        == 0,
        "Rankin squared-tail exponent mismatch",
    )


def verify_bmo_block_growth() -> None:
    count = sp.symbols("count", integer=True, positive=True)
    k = sp.symbols("k", integer=True)
    # Unit block masses at sigma=1 make the KQSS square sum grow linearly.
    require(
        sp.summation(1, (k, 1, count)) == count,
        "BMO unit-block square sum mismatch",
    )
    r = sp.symbols("r", positive=True)
    geometric_sum = sp.summation(r ** (2 * k), (k, 1, count))
    require(
        sp.simplify(
            (r**2 - 1) * geometric_sum
            - r**2 * (r ** (2 * count) - 1)
        )
        == 0,
        "BMO geometric block sum mismatch",
    )


def main() -> None:
    verify_shell_composition()
    verify_automatic_tail()
    verify_rankin_exponent()
    verify_bmo_block_growth()
    print("Post-C-114 strategic synthesis exact checks passed.")


if __name__ == "__main__":
    main()
