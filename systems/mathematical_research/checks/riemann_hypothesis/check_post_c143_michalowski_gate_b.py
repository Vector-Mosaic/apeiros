"""Exact finite checks for the post-C-143 Michalowski Gate B audit.

The written proof in the accompanying receipt is the all-r, all-q, all-degree
authority.  This checker independently verifies representative exact instances
of the q-Pascal LDL factorization, auxiliary dilation group, signature
whitening, and the all-degree response recurrence.  It also checks the exact
scalar margins used in the uniform generator estimate.

It does not audit Gate C, extend the response estimate to an infinite series,
prove the reported cubic wedge or any coefficient-minor sign, handle the
zero-padded critical prefix, prove either logarithmic Hankel ladder, cross the
Stieltjes bridge, or prove RH.
"""

from __future__ import annotations

from functools import lru_cache

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


@lru_cache(maxsize=None)
def q_binomial(n: int, k: int, q: sp.Rational) -> sp.Expr:
    """Return the Gaussian binomial coefficient exactly."""

    if k < 0 or k > n:
        return sp.Integer(0)
    if k == 0 or k == n:
        return sp.Integer(1)
    return sp.cancel(
        q_binomial(n - 1, k, q)
        + q ** (n - k) * q_binomial(n - 1, k - 1, q)
    )


def gate_b_matrices(order: int, q: sp.Rational) -> tuple[sp.Matrix, ...]:
    """Build the exact fixed-q Gate B matrices."""

    vandermonde = sp.Matrix(order, order, lambda i, j: q ** (i * j))
    lower = sp.Matrix(
        order,
        order,
        lambda i, j: q_binomial(i, j, q) if i >= j else 0,
    )
    pivots = sp.diag(
        *[sp.prod(q**m - q**h for h in range(m)) for m in range(order)]
    )
    absolute_pivots = sp.diag(*[sp.Abs(pivots[m, m]) for m in range(order)])
    pivot_root = absolute_pivots.applyfunc(sp.sqrt)
    signature = sp.diag(*[(-1) ** m for m in range(order)])
    signature_factor = lower * pivot_root
    return (
        vandermonde,
        lower,
        pivots,
        pivot_root,
        signature,
        signature_factor,
    )


def verify_ldl_group_and_whitening() -> None:
    """Check exact algebra for several rational q and finite orders."""

    for q in (sp.Rational(1, 2), sp.Rational(2, 3), sp.Rational(9, 10)):
        for order in range(2, 8):
            vandermonde, lower, pivots, root, signature, factor = gate_b_matrices(
                order, q
            )
            require(
                vandermonde == lower * pivots * lower.T,
                f"q-Pascal LDL mismatch for q={q}, r={order}",
            )
            require(
                vandermonde == factor * signature * factor.T,
                f"signature factorization mismatch for q={q}, r={order}",
            )
            require(
                factor.inv() * vandermonde * factor.inv().T == signature,
                f"signature whitening mismatch for q={q}, r={order}",
            )

            for m in range(order):
                expected = (
                    (-1) ** m
                    * q ** (m * (m - 1) // 2)
                    * sp.prod(1 - q**t for t in range(1, m + 1))
                )
                require(
                    sp.cancel(pivots[m, m] - expected) == 0,
                    f"pivot normal form mismatch for q={q}, m={m}",
                )

            def dilation(alpha: int) -> sp.Matrix:
                diagonal = sp.diag(*[q ** (alpha * i) for i in range(order)])
                return lower.inv() * diagonal * lower

            step = dilation(1)
            expected_step = sp.zeros(order)
            for m in range(order):
                expected_step[m, m] = q**m
                if m >= 1:
                    expected_step[m, m - 1] = -q ** (m - 1) * (1 - q**m)
            require(
                step == expected_step,
                f"bidiagonal unit step mismatch for q={q}, r={order}",
            )

            for alpha, beta in ((-2, 3), (-1, -2), (0, 2), (2, 3)):
                require(
                    dilation(alpha) * dilation(beta) == dilation(alpha + beta),
                    f"dilation group law mismatch at ({alpha},{beta})",
                )

            whitened_step = root.inv() * step * root
            for m in range(order):
                require(
                    sp.cancel(whitened_step[m, m] - q**m) == 0,
                    f"whitened diagonal mismatch for q={q}, m={m}",
                )
                if m >= 1:
                    expected_sub = -sp.sqrt(q ** (m - 1) * (1 - q**m))
                    require(
                        sp.simplify(whitened_step[m, m - 1] - expected_sub) == 0,
                        f"whitened subdiagonal mismatch for q={q}, m={m}",
                    )

    print("exact q-Pascal LDL, dilation group, and whitening verified")


def verify_all_degree_response_recurrence() -> None:
    """Check the exact monomial-response identity through degree eight."""

    order = 6
    q = sp.Rational(2, 3)
    d = order - 1
    vandermonde, lower, _, root, signature, factor = gate_b_matrices(order, q)
    inverse_factor = factor.inv()

    # G/tau = S^{-1} diag(-i) S.  Factoring tau out makes every remaining
    # equality algebraic over the rationals and square roots.
    reduced_generator = (
        inverse_factor
        * sp.diag(*[-i for i in range(order)])
        * factor
    )

    recurrence = signature
    for degree in range(0, 9):
        source = sp.Matrix(
            order,
            order,
            lambda i, j: vandermonde[i, j] * (d - i - j) ** degree,
        )
        response = inverse_factor * source * inverse_factor.T
        require(
            all(sp.simplify(value) == 0 for value in response - recurrence),
            f"all-degree response identity mismatch at n={degree}",
        )
        recurrence = (
            d * recurrence
            + reduced_generator * recurrence
            + recurrence * reduced_generator.T
        )

    print("exact Gate B response derivatives verified through degree eight")


def verify_uniform_scalar_margins() -> None:
    """Check the sharp endpoint arithmetic behind the written norm proof."""

    u = sp.Rational(1, 8)
    x = u**2
    delta_bound = x + u
    mercator_factor = (1 + u) / (1 - u - u**2)
    affine_factor = sp.Rational(1, 8) + 2 * mercator_factor

    require(delta_bound == sp.Rational(9, 64), "Delta endpoint changed")
    require(delta_bound < 1, "Mercator convergence gate failed")
    require(mercator_factor == sp.Rational(72, 55), "log factor changed")
    require(mercator_factor < sp.Rational(3, 2), "3/2 generator gate failed")
    require(affine_factor == sp.Rational(1207, 440), "affine factor changed")
    require(affine_factor < 4, "response constant gate failed")

    # The actual-theta specialization uses tau_k < 4/k.  Thus k>=256r
    # implies r*tau_k < 1/64.  This arithmetic check does not itself prove the
    # upstream curvature inequality.
    r, k = sp.symbols("r k", positive=True)
    threshold_bound = sp.cancel(4 * r / (256 * r))
    require(threshold_bound == sp.Rational(1, 64), "actual-center threshold changed")

    print("exact Mercator, generator, response, and center-threshold margins verified")


def main() -> None:
    verify_ldl_group_and_whitening()
    verify_all_degree_response_recurrence()
    verify_uniform_scalar_margins()
    print(
        "PASS: corrected Michalowski Gate B fixed-center response algebra. "
        "Gate C, the cubic wedge, coefficient signs, Hankel ladders, "
        "Stieltjes, and RH remain outside this checker's authority."
    )


if __name__ == "__main__":
    main()
