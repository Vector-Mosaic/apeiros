"""Finite exact checks for the post-C-116 target-formation audit.

The checks reproduce elementary normalization and finite-series algebra behind
C-117--C-119 and CE-112--CE-116.  They do not prove a uniform compensated
energy bound, analytic H2 domain statements, a prime-continuum large-deviation
estimate, either Hankel sign, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def verify_cayley_and_laguerre_normalizations() -> None:
    theta, x, w = sp.symbols("theta x w", real=True)
    t = sp.cot(theta / 2)
    require(
        sp.simplify(sp.diff(t, theta) + (1 + t**2) / 2) == 0,
        "Cayley boundary Jacobian mismatch",
    )

    # DLMF 18.12.13 at alpha=-1, checked through a finite exact order.
    order = 8
    laguerre_sum = sum(
        sp.assoc_laguerre(n, -1, 2 * x) * w**n for n in range(order)
    )
    generating = sp.exp(-2 * x * w / (1 - w))
    require(
        sp.expand(sp.series(generating - laguerre_sum, w, 0, order).removeO())
        == 0,
        "Laguerre generating coefficients mismatch",
    )


def verify_exponential_recurrence() -> None:
    w = sp.symbols("w")
    b = sp.symbols("b0:7")
    B = sum(b[n] * w**n for n in range(7))
    F = sp.series(sp.exp(B), w, 0, 7).removeO()
    a = [sp.expand(F).coeff(w, n) for n in range(7)]
    require(sp.simplify(a[0] - sp.exp(b[0])) == 0, "a0 mismatch")
    for n in range(1, 7):
        rhs = sum(k * b[k] * a[n - k] for k in range(1, n + 1))
        require(
            sp.simplify(n * a[n] - rhs) == 0,
            f"exponential recurrence mismatch at n={n}",
        )


def verify_continuum_scalar_obstructions() -> None:
    x = sp.symbols("x", nonnegative=True)
    T = sp.Rational(2, 3)
    b1 = sp.simplify(
        -2 * sp.integrate(sp.exp(-x) * sp.assoc_laguerre(1, -1, 2 * x), (x, 0, T))
    )
    b6 = sp.simplify(
        -2 * sp.integrate(sp.exp(-x) * sp.assoc_laguerre(6, -1, 2 * x), (x, 0, T))
    )
    require(
        b1 == 4 - sp.Rational(20, 3) * sp.exp(-sp.Rational(2, 3)),
        "continuum b1 formula mismatch",
    )
    require(
        b6 == -4 + sp.Rational(50668, 6561) * sp.exp(-sp.Rational(2, 3)),
        "continuum b6 formula mismatch",
    )

    # Exact exponential-series lower bounds prove b1>0 and b6<0.
    require(
        sp.Rational(5, 3) == 1 + sp.Rational(2, 3),
        "first exponential lower bound mismatch",
    )
    require(
        sp.Rational(473, 243) > sp.Rational(12667, 6561),
        "fourth-order exponential lower bound is insufficient",
    )

    # The literal even continuum source H=-2 gives eigenvalue 1-2T.
    require(1 - 2 * T == -sp.Rational(1, 3), "accelerant eigenvalue mismatch")


def verify_poisson_and_cauchy_factors() -> None:
    m, c = sp.symbols("m c", real=True)
    # A Poisson(2m) jump has pgf exp(2m(s-1)).
    normalized_jump = sp.exp(-2 * m * c) * sp.exp(2 * m * ((1 + c) - 1))
    require(sp.simplify(normalized_jump) == 1, "Poisson jump martingale mismatch")

    a, b = sp.symbols("a b", positive=True)
    covariance = sp.Rational(1, 2) * (
        sp.exp(-sp.Abs(a - b)) - sp.exp(-(a + b))
    )
    same_point = sp.simplify(covariance.subs({a: 1, b: 1}))
    require(
        sp.simplify(same_point - sp.Rational(1, 2) * (1 - sp.exp(-2))) == 0,
        "Cauchy covariance witness mismatch",
    )
    require(bool(same_point > 0), "Cauchy same-color covariance should be positive")


def verify_bessel_shift_series() -> None:
    x = sp.symbols("x", nonnegative=True)
    order = 9
    bessel_base = -2 * sp.besselj(1, 2 * sp.sqrt(2 * x)) / sp.sqrt(2 * x)
    base_series = sum(
        (-2) ** k * x ** (k - 1) / (sp.factorial(k) * sp.factorial(k - 1))
        for k in range(1, order + 1)
    )
    require(
        sp.expand(sp.series(bessel_base - base_series, x, 0, order).removeO())
        == 0,
        "base Bessel series mismatch",
    )

    for j in range(1, 5):
        phi = (x / 2) ** (sp.Rational(j - 1, 2)) * sp.besselj(
            j - 1, 2 * sp.sqrt(2 * x)
        )
        phi_series = sum(
            (-2) ** k
            * x ** (j + k - 1)
            / (sp.factorial(k) * sp.factorial(j + k - 1))
            for k in range(order - j + 1)
        )
        require(
            sp.expand(sp.series(phi - phi_series, x, 0, order).removeO()) == 0,
            f"shifted Bessel series mismatch for j={j}",
        )
        require(
            sp.factorial(j - 1)
            * sp.limit(
                (2**j / sp.factorial(j)) * phi / x ** (j - 1),
                x,
                0,
                dir="+",
            )
            == 2**j / sp.factorial(j),
            f"Bessel threshold jet mismatch for j={j}",
        )


def verify_singular_inner_autocorrelation() -> None:
    beta, t, u = sp.symbols("beta t u", positive=True, real=True)
    # Plancherel with the repo Fourier convention contributes 1/(2*pi).
    integral = sp.integrate(
        sp.cos(t * u) / (beta**2 + t**2), (t, -sp.oo, sp.oo)
    ) / (2 * sp.pi)
    require(
        sp.simplify(integral - sp.exp(-beta * u) / (2 * beta)) == 0,
        "singular-inner autocorrelation normalization mismatch",
    )


def main() -> None:
    verify_cayley_and_laguerre_normalizations()
    verify_exponential_recurrence()
    verify_continuum_scalar_obstructions()
    verify_poisson_and_cauchy_factors()
    verify_bessel_shift_series()
    verify_singular_inner_autocorrelation()
    print("Post-C-116 target-formation exact checks passed.")


if __name__ == "__main__":
    main()
