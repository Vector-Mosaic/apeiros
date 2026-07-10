"""Exact finite algebra checks promoted from the independent RH audit.

Passing these checks does not prove convergence, positivity at all orders, or
the Riemann Hypothesis.
"""

from __future__ import annotations

import sympy as sp


def assert_zero(name: str, expr: sp.Expr) -> None:
    value = sp.factor(sp.cancel(sp.expand(expr)))
    if value != 0:
        raise AssertionError(f"{name} failed: {value}")
    print(f"PASS: {name}")


def cumulant_low_orders() -> None:
    x = sp.symbols("x")
    mu2, mu4, mu6, mu8 = sp.symbols("mu2 mu4 mu6 mu8")
    h = 1 + mu2 * x / sp.factorial(2) + mu4 * x**2 / sp.factorial(4)
    h += mu6 * x**3 / sp.factorial(6) + mu8 * x**4 / sp.factorial(8)
    logarithmic_derivative = sp.series(sp.diff(sp.log(h), x), x, 0, 4).removeO().expand()
    got = [(-1) ** n * logarithmic_derivative.coeff(x, n) for n in range(4)]
    want = [
        mu2 / 2,
        (3 * mu2**2 - mu4) / 12,
        (mu6 - 15 * mu4 * mu2 + 30 * mu2**3) / 240,
        (-mu8 + 28 * mu6 * mu2 + 35 * mu4**2 - 420 * mu4 * mu2**2 + 630 * mu2**4)
        / 10080,
    ]
    for n, (actual, expected) in enumerate(zip(got, want)):
        assert_zero(f"m_{n} source-moment formula", actual - expected)


def divided_differences() -> None:
    u, v = sp.symbols("u v")
    moments = sp.symbols("m0:8")
    fu = sum(moments[n] * u**n for n in range(8))
    fv = sum(moments[n] * v**n for n in range(8))
    h0 = sp.expand(sp.cancel((u * fu - v * fv) / (u - v)))
    h1 = sp.expand(sp.cancel((fu - fv) / (u - v)))
    for i in range(4):
        for j in range(4):
            assert_zero(f"H0[{i},{j}]", h0.coeff(u, i).coeff(v, j) - moments[i + j])
            assert_zero(f"H1[{i},{j}]", h1.coeff(u, i).coeff(v, j) - moments[i + j + 1])


def coefficient_matrix(expr: sp.Expr, u: sp.Symbol, v: sp.Symbol, size: int) -> sp.Matrix:
    expanded = sp.expand(expr)
    return sp.Matrix(
        [[expanded.coeff(u, i).coeff(v, j) for j in range(size)] for i in range(size)]
    )


def toeplitz_congruence() -> None:
    z, u, v = sp.symbols("z u v")
    coefficients = sp.symbols("d1:8")
    denominator = 1 + sum(coefficients[k - 1] * z**k for k in range(1, 8))
    numerator = -sp.diff(denominator, z)
    size = 3
    series = sp.series(numerator / denominator, z, 0, 2 * size + 1).removeO().expand()
    moments = [series.coeff(z, k) for k in range(2 * size + 1)]
    h0 = sp.Matrix([[moments[i + j] for j in range(size)] for i in range(size)])
    h1 = sp.Matrix([[moments[i + j + 1] for j in range(size)] for i in range(size)])
    du, dv = denominator.subs(z, u), denominator.subs(z, v)
    pu, pv = numerator.subs(z, u), numerator.subs(z, v)
    b0 = coefficient_matrix(sp.cancel((u * pu * dv - v * pv * du) / (u - v)), u, v, size)
    b1 = coefficient_matrix(sp.cancel((pu * dv - pv * du) / (u - v)), u, v, size)
    reciprocal = sp.series(1 / denominator, z, 0, size).removeO().expand()
    reciprocal_coefficients = [reciprocal.coeff(z, k) for k in range(size)]
    toeplitz = sp.Matrix(
        [
            [reciprocal_coefficients[i - j] if i >= j else 0 for j in range(size)]
            for i in range(size)
        ]
    )
    for name, actual, expected in (
        ("H0", h0, toeplitz * b0 * toeplitz.T),
        ("H1", h1, toeplitz * b1 * toeplitz.T),
    ):
        for i in range(size):
            for j in range(size):
                assert_zero(f"Toeplitz {name}[{i},{j}]", actual[i, j] - expected[i, j])


def atomic_gram() -> None:
    r, s, t = sp.symbols("r s t", nonzero=True)
    angle = 2 * t
    cr, cs = sp.cos(angle * r), sp.cos(angle * s)
    pr, ps = t * sp.sin(angle * r) / r, t * sp.sin(angle * s) / s
    b0 = sp.cancel((r**2 * pr * cs - s**2 * ps * cr) / (r**2 - s**2))
    i0 = sp.cancel(
        t * (r * sp.sin(angle * r) * sp.cos(angle * s) - s * sp.cos(angle * r) * sp.sin(angle * s))
        / (r**2 - s**2)
    )
    b1 = sp.cancel((pr * cs - ps * cr) / (r**2 - s**2))
    i1 = sp.cancel(
        t * (sp.sin(angle * r) * sp.cos(angle * s) / r - sp.cos(angle * r) * sp.sin(angle * s) / s)
        / (r**2 - s**2)
    )
    assert_zero("atomic B0 Gram identity", b0 - i0)
    assert_zero("atomic B1 Gram identity", b1 - i1)


def finite_defect_product() -> None:
    z, u, v, l1, l2, constant = sp.symbols("z u v l1 l2 constant", nonzero=True)
    f = constant * z * (1 - z / l1) * (1 - z / l2)
    p = -sp.diff(f, z)
    fu, fv = f.subs(z, u), f.subs(z, v)
    pu, pv = p.subs(z, u), p.subs(z, v)
    b0 = sp.cancel((u * pu * fv - v * pv * fu) / (u - v))
    b1 = sp.cancel((pu * fv - pv * fu) / (u - v))

    def feature(lam: sp.Symbol, arg: sp.Symbol) -> sp.Expr:
        return sp.cancel(f.subs(z, arg) / (lam - arg))

    rhs0 = l1 * feature(l1, u) * feature(l1, v) + l2 * feature(l2, u) * feature(l2, v)
    rhs1 = fu / u * fv / v + feature(l1, u) * feature(l1, v) + feature(l2, u) * feature(l2, v)
    assert_zero("finite defect B0 canonical-product identity", b0 - rhs0)
    assert_zero("finite defect B1 canonical-product identity", b1 - rhs1)


def wave_and_transmutation() -> None:
    c, d, r, x = sp.symbols("c d r x")
    a0, a1, a2 = sp.symbols("a0 a1 a2")
    polynomial = a0 * x + a1 * x**3 + a2 * x**5
    symmetric = sp.expand(polynomial.subs(x, c + d) + polynomial.subs(x, c - d))
    swapped = sp.expand(symmetric.subs({c: d, d: c}, simultaneous=True))
    antisymmetric = sp.expand(polynomial.subs(x, c + d) - polynomial.subs(x, c - d))
    assert_zero("wave coordinate swap", swapped - antisymmetric)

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
    assert_zero("test-side transmutation, generic odd quintic", lhs - rhs)


def generating_algebra() -> None:
    u, v = sp.symbols("u v")
    gu, gv, gpu, gpv = sp.symbols("gu gv gpu gpv")
    au, av = 1 + 4 * u, 1 + 4 * v
    eu, ev = au * gu, av * gv
    epu, epv = 4 * gu + au * gpu, 4 * gv + av * gpv
    beta = sp.cancel((-epu * ev + epv * eu) / (u - v))
    bg = sp.cancel((-gpu * gv + gpv * gu) / (u - v))
    assert_zero("B1[(1+4z)g] algebra", beta - (au * av * bg + 16 * gu * gv))
    scaled = sp.cancel((epu * (sp.Rational(1, 2) - ev) - epv * (sp.Rational(1, 2) - eu)) / (u - v))
    assert_zero("scaled D Bezoutian algebra", scaled - (beta + sp.Rational(1, 2) * (epu - epv) / (u - v)))


def elementary_counterexamples() -> None:
    x = sp.symbols("x")
    h = 1 + x * sp.exp(x)
    logarithmic_derivative = sp.series(sp.diff(h, x) / h, x, 0, 2).removeO().expand()
    assert_zero("1+x e^x gives m1=-1", -logarithmic_derivative.coeff(x, 1) + 1)

    mixture = sp.Rational(9, 10) * sp.cosh(sp.sqrt(x)) + sp.Rational(1, 10) * sp.cosh(4 * sp.sqrt(x))
    mixture_log_derivative = sp.series(sp.diff(mixture, x) / mixture, x, 0, 2).removeO().expand()
    assert_zero("positive cosh mixture gives m1=-31/48", -mixture_log_derivative.coeff(x, 1) + sp.Rational(31, 48))

    u, v = sp.symbols("u v")
    residual = sp.Rational(4, 3) * (6 * u**2 * v**2 - u**4 - v**4)
    assert_zero("reported Volterra residual value", residual.subs({u: 1, v: sp.Rational(1, 3)}) + sp.Rational(112, 243))


def main() -> None:
    cumulant_low_orders()
    divided_differences()
    toeplitz_congruence()
    atomic_gram()
    finite_defect_product()
    wave_and_transmutation()
    generating_algebra()
    elementary_counterexamples()
    print("\nAll promoted exact finite symbolic checks passed.")
    print("This is not an all-order positivity proof or an RH proof.")


if __name__ == "__main__":
    main()
