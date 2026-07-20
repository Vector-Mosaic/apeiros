"""Exact finite algebra for the C-104 Q=3 semilocal reconstruction.

This checker deliberately verifies only algebra that can be represented
exactly in finite dimensions:

* the Euler-factor weight and its coercive bounds;
* the convergent inverse-compression coefficient;
* the closed-range orthogonal-projection and trace-difference identities in
  a noncommuting exact matrix model using the positive square root of the
  Euler weight (the primary-source bridge, not this model, identifies the
  actual complex multiplier ``d``); and
* the prime-2 autocorrelation of the legal four-translate triple-zero probe.

The primary-source Sonin isomorphism, the infinite-dimensional trace theorem,
the sign of the Q=3 defect, global Weil positivity, either Hankel ladder, the
Stieltjes bridge, and RH remain outside this checker.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def verify_euler_weight_and_inverse() -> None:
    """Check the p=2 multiplier, coercive interval, and Neumann ratio."""

    r = sp.sqrt(2) / 2
    c = sp.symbols("c", real=True)
    weight = sp.expand(1 + r**2 - 2 * r * c)
    require(
        sp.simplify(weight - (sp.Rational(3, 2) - sp.sqrt(2) * c)) == 0,
        "p=2 Euler-factor weight mismatch",
    )

    lower = sp.simplify(weight.subs(c, 1))
    upper = sp.simplify(weight.subs(c, -1))
    require(
        sp.simplify(lower - (1 - r) ** 2) == 0,
        "Euler-factor lower bound mismatch",
    )
    require(
        sp.simplify(upper - (1 + r) ** 2) == 0,
        "Euler-factor upper bound mismatch",
    )
    require(lower.is_positive is True, "Euler factor is not certified coercive")

    neumann_ratio = sp.simplify(sp.sqrt(2) / sp.Rational(3, 2))
    require(
        neumann_ratio == 2 * sp.sqrt(2) / 3,
        "inverse-compression Neumann coefficient mismatch",
    )
    require(
        bool(neumann_ratio < 1),
        "inverse-compression Neumann series is not norm-convergent",
    )
    print("exact p=2 Euler weight, coercivity, and Neumann ratio verified")


def verify_projection_and_trace_orientation() -> None:
    """Catch projection, adjoint, and trace-difference orientation errors."""

    sqrt2 = sp.sqrt(2)
    identity = sp.eye(3)
    cosine = sp.diag(-1, 0, 1)
    weight = sp.Rational(3, 2) * identity - sqrt2 * cosine
    root_weight = sp.diag(*[sp.sqrt(weight[j, j]) for j in range(3)])

    # Q has orthonormal columns, while P=QQ* does not commute with weight.
    q = sp.Matrix(
        [
            [1 / sqrt2, 0],
            [1 / sqrt2, 0],
            [0, 1],
        ]
    )
    projection = sp.simplify(q * q.T)
    compressed = sp.simplify(q.T * weight * q)
    compressed_inverse = sp.simplify(compressed.inv())

    range_projection = sp.simplify(
        root_weight * q * compressed_inverse * q.T * root_weight
    )
    require(
        sp.simplify(range_projection**2 - range_projection) == sp.zeros(3),
        "closed-range projection is not idempotent",
    )
    require(
        sp.simplify(range_projection.T - range_projection) == sp.zeros(3),
        "closed-range projection is not orthogonal",
    )

    multiplier_sq = sp.diag(2, 5, 7)
    tau_semilocal = sp.simplify(sp.trace(multiplier_sq * range_projection))
    tau_arch = sp.simplify(sp.trace(multiplier_sq * projection))

    # The common-space version of B^{-1} P A(I-P) F P.
    cross = sp.simplify(
        sp.trace(
            compressed_inverse
            * q.T
            * weight
            * (identity - projection)
            * multiplier_sq
            * q
        )
    )
    require(
        sp.simplify(tau_semilocal - tau_arch - cross) == 0,
        "semilocal-minus-archimedean trace orientation mismatch",
    )

    cosine_cross = sp.simplify(
        -sqrt2
        * sp.trace(
            compressed_inverse
            * q.T
            * cosine
            * (identity - projection)
            * multiplier_sq
            * q
        )
    )
    require(
        sp.simplify(cross - cosine_cross) == 0,
        "cosine cross-trace factor or sign mismatch",
    )
    print("exact noncommuting range-projection and trace orientation verified")


def verify_four_translate_prime_sample() -> None:
    """Check the triple zeros and the unique log(2) correlation exactly."""

    # Put x=exp(a/2), so B=sinh(a/2) and A=sinh(3a/2).
    x = sp.symbols("x", positive=True, nonzero=True)
    b = (x - 1 / x) / 2
    a_cap = (x**3 - x ** (-3)) / 2
    coefficients = (b, -a_cap, a_cap, -b)
    half_weights = (x ** (-3), x ** (-1), x, x**3)

    require(sp.cancel(sum(coefficients)) == 0, "zero-frequency constraint mismatch")
    require(
        sp.cancel(sum(c * w for c, w in zip(coefficients, half_weights))) == 0,
        "positive half-frequency constraint mismatch",
    )
    require(
        sp.cancel(sum(c / w for c, w in zip(coefficients, half_weights))) == 0,
        "negative half-frequency constraint mismatch",
    )

    # At the maximal center gap 6a=log(2), disjoint equal bumps leave only
    # the ordered extreme pair: coefficient(+3a)*coefficient(-3a)=-B^2.
    maximal_gap_coefficient = sp.expand(coefficients[3] * coefficients[0])
    require(
        sp.simplify(maximal_gap_coefficient + b**2) == 0,
        "prime-2 autocorrelation coefficient mismatch",
    )
    prime_correction = sp.simplify(-sp.sqrt(2) * maximal_gap_coefficient)
    require(
        sp.simplify(prime_correction - sp.sqrt(2) * b**2) == 0,
        "prime-2 positive correction factor mismatch",
    )
    print("exact four-translate triple zeros and prime-2 sample verified")


def main() -> None:
    verify_euler_weight_and_inverse()
    verify_projection_and_trace_orientation()
    verify_four_translate_prime_sample()
    print(
        "No Q=3 domination, Weil positivity, Hankel sign, Stieltjes, or RH "
        "conclusion is licensed."
    )


if __name__ == "__main__":
    main()
