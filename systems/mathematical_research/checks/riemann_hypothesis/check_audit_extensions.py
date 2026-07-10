"""Additional exact finite checks created during the 2026-07-10 audit."""

from __future__ import annotations

import sympy as sp

from check_symbolic_identities import assert_zero


def repeated_zero_defect() -> None:
    z, u, v, lam, constant = sp.symbols("z u v lam constant", nonzero=True)
    f = constant * z * (1 - z / lam) ** 2
    p = -sp.diff(f, z)
    fu, fv = f.subs(z, u), f.subs(z, v)
    pu, pv = p.subs(z, u), p.subs(z, v)
    b0 = sp.cancel((u * pu * fv - v * pv * fu) / (u - v))
    b1 = sp.cancel((pu * fv - pv * fu) / (u - v))
    zero_u, zero_v = fu / u, fv / v
    defect_u, defect_v = fu / (lam - u), fv / (lam - v)
    assert_zero("repeated-zero B0 multiplicity", b0 - 2 * lam * defect_u * defect_v)
    assert_zero(
        "repeated-zero B1 multiplicity",
        b1 - zero_u * zero_v - 2 * defect_u * defect_v,
    )


def small_score_expansion() -> None:
    u, d = sp.symbols("u d", positive=True)
    p0 = u
    p1 = -u**3 / sp.factorial(3)

    def shifted(poly: sp.Expr, shift: sp.Expr) -> sp.Expr:
        return poly.subs(u, shift)

    def entry(left: sp.Expr, right: sp.Expr) -> sp.Expr:
        integrand = (
            shifted(left, u + d) * shifted(right, u - d)
            + shifted(right, u + d) * shifted(left, u - d)
        ) / 2
        return sp.expand(sp.integrate(integrand, (d, 0, u)))

    assert_zero("small-score J00", entry(p0, p0) - sp.Rational(2, 3) * u**3)
    assert_zero("small-score J01", entry(p0, p1) + sp.Rational(2, 15) * u**5)
    assert_zero("small-score J11", entry(p1, p1) - sp.Rational(4, 315) * u**7)

    rho0, m4, m6, m8, r = sp.symbols("rho0 m4 m6 m8 r", positive=True)
    q00 = sp.Rational(4, 9) * rho0 * m4 * r**3
    q01 = -sp.Rational(4, 45) * rho0 * m6 * r**3
    q11 = sp.Rational(8, 945) * rho0 * m8 * r**3
    determinant = sp.expand(q00 * q11 - q01**2)
    expected = rho0**2 * r**6 * (
        sp.Rational(32, 8505) * m4 * m8 - sp.Rational(16, 2025) * m6**2
    )
    assert_zero("small-score determinant coefficient", determinant - expected)
    boundary = expected.subs(m6**2, sp.Rational(5, 7) * m4 * m8)
    assert_zero(
        "Turan boundary makes determinant negative",
        boundary + sp.Rational(16, 8505) * rho0**2 * m4 * m8 * r**6,
    )


def modular_theta_summand() -> None:
    t, a = sp.symbols("t a", positive=True)
    g = sp.exp(t - a * sp.exp(4 * t))
    phi = (2 * a**2 * sp.exp(9 * t) - 3 * a * sp.exp(5 * t)) * sp.exp(
        -a * sp.exp(4 * t)
    )
    assert_zero("modular summand G''-G=8 Phi", sp.diff(g, t, 2) - g - 8 * phi)


def higher_degree_odd_transmutation() -> None:
    c, d, r, x = sp.symbols("c d r x")
    coefficients = sp.symbols("a0:5")
    polynomial = sum(coefficients[k] * x ** (2 * k + 1) for k in range(5))
    test = sp.expand(
        r * sp.integrate(polynomial.subs(x, c + d) * polynomial.subs(x, c - d), (c, 0, r))
    )

    def plus(expr: sp.Expr) -> sp.Expr:
        return sp.diff(expr, d, 2) + 2 * sp.diff(expr, d, r) + sp.diff(expr, r, 2) - expr

    def minus(expr: sp.Expr) -> sp.Expr:
        return sp.diff(expr, d, 2) - 2 * sp.diff(expr, d, r) + sp.diff(expr, r, 2) - expr

    lhs = sp.expand(plus(minus(test)))
    transformed = 4 * sp.diff(polynomial, x, 2) - polynomial
    rhs = sp.expand(
        r * sp.integrate(transformed.subs(x, c + d) * transformed.subs(x, c - d), (c, 0, r))
        + 16 * sp.diff(polynomial, x).subs(x, d + r) * sp.diff(polynomial, x).subs(x, d - r)
        + 4 * polynomial.subs(x, d + r) * polynomial.subs(x, d - r)
    )
    assert_zero("test-side transmutation, generic odd nonic", lhs - rhs)


def finite_window_perturbation() -> None:
    x, eta = sp.symbols("x eta")
    order = 6
    perturbation = sp.diff(sp.log(1 + eta * x ** (order + 2)), x)
    series = sp.series(perturbation, x, 0, order + 3).removeO()
    for coefficient in range(order + 1):
        assert_zero(f"finite-window coefficient {coefficient}", series.coeff(x, coefficient))
    assert_zero(
        "first changed moment coefficient",
        (-1) ** (order + 1) * series.coeff(x, order + 1)
        - (-1) ** (order + 1) * (order + 2) * eta,
    )


def main() -> None:
    repeated_zero_defect()
    small_score_expansion()
    modular_theta_summand()
    higher_degree_odd_transmutation()
    finite_window_perturbation()
    print("\nAll audit extension checks passed.")
    print("These are exact finite checks, not an all-order theorem or RH proof.")


if __name__ == "__main__":
    main()
