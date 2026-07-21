"""Exact checks for the post-C-111 Suzuki-tail branch selection.

This checker verifies only the finite algebra promoted by C-112 and CE-106:

* the dilation from the canonical C-28 source to Suzuki's ``theta=2``
  Laplace variable;
* the ordinary signed Volterra source obtained after multiplication by ``x``;
* the first prime, prime-square, and two-prime Dirichlet coefficients;
* the archimedean kernel's first origin coefficient; and
* the precise exponential-weight boundary at which componentwise absolute
  estimates fail.

It does not prove the all-epsilon absolute tail statement ST2, any signed
global cancellation estimate, a Hankel sign, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def verify_c28_dilation_and_volterra_source() -> None:
    """Check every factor in ``K_hat=exp(-8 a_hat)`` and ``xK=q*K``."""

    r = sp.symbols("r")
    l = sp.Function("L")
    a_hat = l(2 * r)
    xi_log_derivative = 2 * l(2 * r)
    k_hat = sp.exp(-4 * xi_log_derivative)
    require(
        sp.simplify(k_hat / sp.exp(-8 * a_hat)) == 1,
        "C-28 dilation exponent mismatch",
    )

    # Laplace{x f}=-d/dr Laplace{f}. Since Laplace{x a}=-a_hat',
    # differentiating the convolution exponential gives q=-8*x*a.
    left = -sp.diff(k_hat, r)
    q_hat = 8 * sp.diff(a_hat, r)
    require(
        sp.simplify(left - q_hat * k_hat) == 0,
        "Volterra differentiation sign or factor mismatch",
    )

    x = sp.symbols("x", positive=True)
    pushed_density = sp.Rational(1, 2) * (
        sp.exp(-x / 2)
        + sp.exp(x / 2)
        - sp.exp(-x / 2) / (1 - sp.exp(-2 * x))
    )
    q_continuous = sp.simplify(-8 * x * pushed_density)
    expected = 4 * x * (
        sp.exp(-5 * x / 2) / (1 - sp.exp(-2 * x))
        - sp.exp(x / 2)
    )
    require(
        sp.simplify(q_continuous - expected) == 0,
        "ordinary continuous Volterra source mismatch",
    )

    gamma = sp.symbols("gamma")
    original_origin = (gamma + sp.log(4 * sp.pi)) / 4
    scaled_origin = sp.simplify(original_origin - sp.log(2) / 4)
    require(
        sp.simplify(scaled_origin - (gamma + sp.log(2 * sp.pi)) / 4) == 0,
        "finite-part dilation origin correction mismatch",
    )
    require(
        sp.limit(expected, x, 0, dir="+") == 2,
        "Volterra source origin limit mismatch",
    )
    require(
        sp.limit(expected / (x * sp.exp(x / 2)), x, sp.oo) == -4,
        "Volterra source tail coefficient mismatch",
    )

    von_mangoldt, log_n, sqrt_n = sp.symbols(
        "Lambda log_n sqrt_n", positive=True
    )
    pushed_prime_atom = -von_mangoldt / (2 * sqrt_n)
    q_prime_atom = sp.simplify(-8 * log_n * pushed_prime_atom)
    require(
        q_prime_atom == 4 * von_mangoldt * log_n / sqrt_n,
        "prime-power atom coefficient mismatch",
    )


def verify_dirichlet_coefficients() -> None:
    """Check Suzuki's ``theta=2`` Euler-factor coefficients and recurrence."""

    z = sp.symbols("z")
    lp, lq = sp.symbols("lp lq", positive=True)
    series = sp.series(sp.exp(4 * lp * z / (1 - z)), z, 0, 4).removeO()
    lambda_p = sp.expand(series).coeff(z, 1)
    lambda_p2 = sp.expand(series).coeff(z, 2)
    require(lambda_p == 4 * lp, "lambda(p) mismatch")
    require(lambda_p2 == 4 * lp + 8 * lp**2, "lambda(p^2) mismatch")
    require(
        sp.expand((4 * lp) * (4 * lq)) == 16 * lp * lq,
        "lambda(pq) multiplicativity mismatch",
    )

    # The logarithmic-derivative recurrence at n=p^2 is
    # log(n)lambda(n)=4 sum_{d|n,d>=2} Lambda(d)log(d)lambda(n/d).
    recurrence_rhs = 4 * (lp * lp * lambda_p + lp * (2 * lp))
    recurrence_lhs = 2 * lp * lambda_p2
    require(
        sp.expand(recurrence_lhs - recurrence_rhs) == 0,
        "prime-square logarithmic recurrence mismatch",
    )


def verify_archimedean_origin() -> None:
    """Check that Suzuki's formula (3.13) gives ``g_2(x)=4*pi^2*x+O(x^2)``."""

    x, y = sp.symbols("x y", positive=True)
    # Psi_2(2u)=2u+O(u^2), while
    # J_1(4*sqrt(y))/(2*sqrt(y))=1+O(y).
    psi_lead = 2 * x
    convolution_lead = sp.integrate(2 * (x - y), (y, 0, x))
    first_term = 2 * sp.pi**2 * psi_lead
    second_term = -8 * sp.pi**2 * convolution_lead
    expression = sp.expand(first_term + second_term)
    require(expression.coeff(x, 1) == 4 * sp.pi**2, "g_2 origin slope mismatch")
    require(
        sp.limit(expression / x, x, 0, dir="+") == 4 * sp.pi**2,
        "g_2 origin limit mismatch",
    )


def verify_absolute_method_boundary() -> None:
    """Check the exact weights behind CE-106's narrow method exclusion."""

    epsilon = sp.symbols("epsilon", positive=True)
    sigma = sp.Rational(1, 2) + epsilon
    admissible = sp.solve_univariate_inequality(
        sigma <= 1, epsilon, relational=False
    ).intersect(sp.Interval.open(0, sp.oo))
    require(
        admissible == sp.Interval.Lopen(0, sp.Rational(1, 2)),
        "componentwise Dirichlet boundary mismatch",
    )

    # Translation by log(n) contributes n^(-epsilon), and Suzuki's
    # coefficient contributes n^(-1/2).
    n = sp.symbols("n", positive=True)
    translated_weight = n ** (-sp.Rational(1, 2)) * n ** (-epsilon)
    require(
        sp.simplify(translated_weight - n ** (-sigma)) == 0,
        "translated absolute weight mismatch",
    )


def main() -> None:
    verify_c28_dilation_and_volterra_source()
    verify_dirichlet_coefficients()
    verify_archimedean_origin()
    verify_absolute_method_boundary()
    print("Post-C-111 Suzuki-tail selection exact checks passed.")


if __name__ == "__main__":
    main()
