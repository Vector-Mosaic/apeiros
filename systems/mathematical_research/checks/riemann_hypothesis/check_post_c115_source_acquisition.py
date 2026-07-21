"""Exact finite checks for the post-C-115 source-acquisition audit.

The checks reproduce only the elementary algebra behind C-116 and the scoped
mechanism obstructions CE-109--CE-111: the half-line Cauchy Gram identity,
scalar resolvent/Hardy normalization ingredients, the full-space
multiplicative-Toeplitz block lower
bound, the positive-horizon signed convolution-exponential density at the
origin, and the
generic H^{-1}-input counterexample scaling.  They do not prove UCHE, any
theta-source uniform estimate, either Hankel sign, ST2, or RH.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def verify_half_line_cauchy_gram() -> None:
    x, y, u = sp.symbols("x y u", nonnegative=True)
    # Work on the chamber x >= y; symmetry supplies the other chamber.
    rhs = sp.exp(-x - y) + 2 * sp.integrate(
        sp.exp(-(x - u)) * sp.exp(-(y - u)), (u, 0, y)
    )
    require(
        sp.simplify(rhs - sp.exp(-(x - y))) == 0,
        "half-line Cauchy Gram identity mismatch",
    )


def verify_scalar_resolvent_hardy_normalizations() -> None:
    t, a = sp.symbols("t a", real=True, positive=True)
    require(
        sp.integrate(1 / (1 + t**2), (t, -sp.oo, sp.oo)) == sp.pi,
        "Cauchy Fourier normalization mismatch",
    )
    require(
        sp.integrate(sp.exp(-2 * a * t), (t, 0, sp.oo)) == 1 / (2 * a),
        "Hardy evaluation Cauchy-Schwarz constant mismatch",
    )


def verify_multiplicative_toeplitz_block() -> None:
    length = sp.symbols("length", integer=True, positive=True)
    # On an integer block [N+1,2N], min(m,n)/max(m,n) >= 1/2.
    # A normalized constant vector therefore has quadratic form >= length/2.
    lower_bound = sp.simplify(length**2 * sp.Rational(1, 2) / length)
    require(
        lower_bound == length / 2,
        "multiplicative-Toeplitz block lower bound mismatch",
    )


def verify_signed_convolution_exponential_origin() -> None:
    x = sp.symbols("x", nonnegative=True)
    k = sp.symbols("k", integer=True, positive=True)
    density_series = sp.summation(
        (-2) ** k * x ** (k - 1) / (sp.factorial(k) * sp.factorial(k - 1)),
        (k, 1, sp.oo),
    )
    require(
        sp.limit(density_series, x, 0, dir="+") == -2,
        "signed convolution-exponential origin coefficient mismatch",
    )


def verify_generic_hminus_one_obstruction() -> None:
    A = sp.symbols("A", positive=True)
    epsilon = A ** -2
    # For nu_A=A(delta_0-delta_epsilon), the normalized Cauchy/H^{-1}
    # energy is A^2(1-exp(-epsilon)) <= A^2 epsilon = 1.
    require(
        sp.simplify(A**2 * epsilon) == 1,
        "bounded input-energy scaling mismatch",
    )
    peak_t = sp.pi / epsilon
    peak_exponent = sp.simplify(
        2 * A * (1 - sp.cos(epsilon * peak_t))
    )
    require(peak_exponent == 4 * A, "output peak exponent mismatch")

    # On epsilon*t in [2pi/3,4pi/3], 1-cos(epsilon*t) >= 3/2.
    # The displayed lower surrogate is therefore enough to show divergence.
    lower_surrogate = (
        sp.Rational(2, 3)
        * sp.pi
        * A**2
        * sp.exp(3 * A)
        / (1 + sp.Rational(16, 9) * sp.pi**2 * A**4)
    )
    require(
        sp.limit(lower_surrogate, A, sp.oo) == sp.oo,
        "output-energy lower surrogate should diverge",
    )


def main() -> None:
    verify_half_line_cauchy_gram()
    verify_scalar_resolvent_hardy_normalizations()
    verify_multiplicative_toeplitz_block()
    verify_signed_convolution_exponential_origin()
    verify_generic_hminus_one_obstruction()
    print("Post-C-115 source-acquisition exact checks passed.")


if __name__ == "__main__":
    main()
