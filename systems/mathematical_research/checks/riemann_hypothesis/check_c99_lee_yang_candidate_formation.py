"""Exact finite Lee--Yang candidate-formation discriminators.

This checker verifies algebra used in the post-C-98 finite Lee--Yang
candidate pass:

* positive addition of finite Lee--Yang partition polynomials is not a
  Lee--Yang closure operation; and
* sampled finite midpoint polynomials have the top-coefficient gap used by the
  written general Newton--Viete argument; and
* the source-fixed uniform-dyadic midpoint quadrature satisfies the elementary
  all-N logarithmic inequality used in the obstruction for every N >= 2.

The locally uniform convergence of that quadrature to the canonical theta
transform is a written dominated-convergence proof, not a finite computation.
Nothing here classifies a different theta-to-Ising map, proves either Hankel
channel, or proves RH.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce an exact certificate gate even under ``python -O``."""

    if not condition:
        raise RuntimeError(message)


def verify_positive_addition_failure() -> None:
    """Check an exact sum of two Lee--Yang partition polynomials."""

    z, y = sp.symbols("z y")
    a = sp.Rational(1, 2)
    independent = (1 + z) ** 4
    paired = (1 + 2 * a * z + z**2) ** 2
    mixture = sp.expand((independent + paired) / 2)
    expected = z**4 + 3 * z**3 + sp.Rational(9, 2) * z**2 + 3 * z + 1
    require(sp.expand(mixture - expected) == 0, "partition-polynomial sum mismatch")

    # For a reciprocal quartic, division by z^2 and y=z+z^{-1} gives
    # y^2+2(1+a)y+2+2a^2.  Its negative discriminant forbids unit-circle
    # roots even though both summands have only unit-circle roots.
    reduced = y**2 + 2 * (1 + a) * y + 2 + 2 * a**2
    discriminant = sp.discriminant(reduced, y)
    require(discriminant == -1, "Lee--Yang positive-sum discriminant mismatch")
    print("exact Lee--Yang positive-sum discriminant =", discriminant)


def verify_midpoint_polynomial_ledger() -> None:
    """Sample the finite top-gap normalization for two through six cells."""

    y = sp.symbols("y")
    for m in range(2, 7):
        weights = sp.symbols(f"p0:{m}", positive=True)
        laurent = sum(
            weights[j] * (y ** (2 * j + 1) + y ** (-(2 * j + 1)))
            for j in range(m)
        )
        polynomial = sp.Poly(sp.expand(y ** (2 * m - 1) * laurent), y)
        degree = 4 * m - 2
        require(polynomial.degree() == degree, "midpoint polynomial degree mismatch")
        require(polynomial.nth(degree) == weights[m - 1], "top coefficient mismatch")
        require(polynomial.nth(degree - 1) == 0, "mandatory top coefficient gap lost")
        require(
            polynomial.nth(degree - 2) == weights[m - 2],
            "penultimate-cell coefficient mismatch",
        )
        require(polynomial.nth(0) == weights[m - 1], "palindromic constant mismatch")
    print("sampled finite midpoint polynomial top-gap normalization verified")


def verify_all_n_inequality() -> None:
    """Verify the elementary all-N lower bound used in the obstruction."""

    n = sp.symbols("n", integer=True, positive=True)

    # For q >= 12, 5+8q/(2q-3)-4q <= -3q.  The numerator below is the
    # exact difference after multiplying the desired q-bound by 2q-3.
    q = sp.symbols("q", real=True)
    derivative_numerator = sp.expand((q - 5) * (2 * q - 3) - 8 * q)
    require(derivative_numerator == 2 * q**2 - 21 * q + 15, "score bound mismatch")
    require(derivative_numerator.subs(q, 12) == 51, "score base bound mismatch")
    require(sp.diff(derivative_numerator, q).subs(q, 12) > 0, "score bound not increasing")

    # Pairing the penultimate cell with the last cell gives
    #
    #   log(w_prev/w_last) >= 3*pi*c*4^N/(N*16^(1/N)).
    #
    # Here c=log(2)/2.  Since pi>3, c>1/3, and 16^(1/N)<=4 for N>=2,
    # the logarithmic lower bound is strictly larger than
    # 3*4^(N-1)/N.  Verify exactly that this exceeds 2N for all N>=2.
    # Then exp(x)>x^2/2 gives w_prev/w_last>2N^2>D/2.
    log_gap = sp.expand(3 * 4 ** (n - 1) - 2 * n**2)
    require(log_gap.subs(n, 2) == 4, "all-N logarithmic base case failed")
    forward_difference = sp.expand(log_gap.subs(n, n + 1) - log_gap)
    require(
        sp.simplify(forward_difference - (9 * 4 ** (n - 1) - 4 * n - 2)) == 0,
        "log-gap forward difference mismatch",
    )
    require(forward_difference.subs(n, 2) > 0, "log gap not increasing from N=2")
    second_difference = sp.expand(
        forward_difference.subs(n, n + 1) - forward_difference
    )
    require(
        sp.simplify(second_difference - (27 * 4 ** (n - 1) - 4)) == 0,
        "log-gap second difference mismatch",
    )
    require(second_difference.subs(n, 2) > 0, "log-gap increment not increasing")
    print("exact all-N midpoint logarithmic cell-ratio inequality verified")


def main() -> None:
    verify_positive_addition_failure()
    verify_midpoint_polynomial_ledger()
    verify_all_n_inequality()
    print(
        "SCOPED RESULT: the uniform-dyadic midpoint theta quadrature is not "
        "Lee--Yang for any N>=2; no other theta-to-Ising family is classified."
    )


if __name__ == "__main__":
    main()
