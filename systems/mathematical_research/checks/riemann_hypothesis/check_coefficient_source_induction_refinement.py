"""Exact checks for the coefficient-source induction refinement.

The checks guard the formal coefficient transform between ``h`` and
``L = h'/h``, its theta-source moment specialization, the two Hankel/S-fraction
pivot ladders, the Kummer-family discriminator, and the quadratic-tilt heat
hierarchy.  The Kummer continued-fraction pattern is checked only through a
fixed symbolic depth; that finite diagnostic is not an all-order theorem.

These checks certify no all-order pivot sign, either complete Hankel ladder,
T-001, the source-to-Stieltjes bridge, or Riemann Hypothesis conclusion.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"PASS: {message}")


def assert_zero(message: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.together(expression)))
    require(reduced == 0, message)


def logarithmic_moments(coefficients: list[sp.Expr], order: int) -> list[sp.Expr]:
    """Return m_n from h'=Lh for a_0=1 through the requested order."""

    if coefficients[0] != 1:
        raise ValueError("the formal coefficient transform requires a_0=1")
    moments: list[sp.Expr] = []
    for n in range(order + 1):
        convolution = sum(
            (-1) ** k * moments[k] * coefficients[n - k]
            for k in range(n)
        )
        moments.append(
            sp.factor(
                (-1) ** n * ((n + 1) * coefficients[n + 1] - convolution)
            )
        )
    return moments


def hankel_determinant(
    sequence: list[sp.Expr], *, shift: int, size: int
) -> sp.Expr:
    if size == 0:
        return sp.Integer(1)
    matrix = sp.Matrix(size, size, lambda i, j: sequence[i + j + shift])
    return sp.factor(matrix.det())


def truncated_s_fraction(
    z: sp.Symbol, leading: sp.Expr, pivots: list[sp.Expr]
) -> sp.Expr:
    denominator = sp.Integer(1)
    for pivot in reversed(pivots):
        denominator = 1 - pivot * z / denominator
    return leading / denominator


def check_coefficient_transform() -> None:
    x = sp.symbols("x")
    order = 5
    coefficients = [sp.Integer(1), *sp.symbols(f"a1:{order + 2}")]
    moments = logarithmic_moments(coefficients, order)
    h = sum(coefficients[n] * x**n for n in range(order + 2))
    ell = sum((-1) ** n * moments[n] * x**n for n in range(order + 1))
    discrepancy = sp.expand(sp.diff(h, x) - ell * h)
    require(
        all(sp.expand(discrepancy).coeff(x, n) == 0 for n in range(order + 1)),
        "h'=Lh gives the exact all-order triangular coefficient recurrence",
    )

    for n in range(order + 1):
        recovered = sum(
            (-1) ** k * moments[k] * coefficients[n - k]
            for k in range(n + 1)
        ) / (n + 1)
        assert_zero(
            f"inverse coefficient recurrence recovers a_{n + 1}",
            recovered - coefficients[n + 1],
        )

    a1, a2, a3, a4 = coefficients[1:5]
    expected = [
        a1,
        a1**2 - 2 * a2,
        a1**3 - 3 * a1 * a2 + 3 * a3,
        a1**4 - 4 * a1**2 * a2 + 2 * a2**2 + 4 * a1 * a3 - 4 * a4,
    ]
    require(
        all(sp.expand(moments[n] - expected[n]) == 0 for n in range(4)),
        "the first four logarithmic moments have the exact signs and factors",
    )


def check_source_moment_specialization() -> None:
    order = 5
    source = [sp.Integer(1), *sp.symbols(f"u1:{order + 2}")]
    coefficients = [
        sp.Rational(4) ** n * source[n] / sp.factorial(2 * n)
        for n in range(order + 2)
    ]
    moments = logarithmic_moments(coefficients, order)

    for n in range(order + 1):
        claimed = (-1) ** n * (
            sp.Integer(2) ** (2 * n + 1)
            * source[n + 1]
            / sp.factorial(2 * n + 1)
            - sum(
                (-1) ** k
                * moments[k]
                * sp.Integer(4) ** (n - k)
                * source[n - k]
                / sp.factorial(2 * n - 2 * k)
                for k in range(n)
            )
        )
        assert_zero(
            f"theta-source moment recurrence agrees at order {n}",
            moments[n] - claimed,
        )

    u1, u2, u3 = source[1:4]
    expected = [
        2 * u1,
        4 * u1**2 - sp.Rational(4, 3) * u2,
        8 * u1**3 - 4 * u1 * u2 + sp.Rational(4, 15) * u3,
    ]
    require(
        all(sp.expand(moments[n] - expected[n]) == 0 for n in range(3)),
        "the first three source-moment formulas have the exact normalization",
    )

    for n in range(order + 1):
        ratio = (n + 1) * coefficients[n + 1] / coefficients[n]
        claimed_ratio = 2 * source[n + 1] / ((2 * n + 1) * source[n])
        assert_zero(
            f"source coefficient ratio d_{n} has the exact moment quotient",
            ratio - claimed_ratio,
        )


def check_hankel_and_s_fraction_pivots() -> None:
    m0, m1, m2, m3, m4 = sp.symbols("m0:5", nonzero=True)
    moments = [m0, m1, m2, m3, m4]
    d1 = hankel_determinant(moments, shift=0, size=1)
    d2 = hankel_determinant(moments, shift=0, size=2)
    e1 = hankel_determinant(moments, shift=1, size=1)
    e2 = hankel_determinant(moments, shift=1, size=2)
    assert_zero("first S-pivot quotient is m1/m0", e1 / d1 - m1 / m0)
    assert_zero(
        "second S-pivot quotient uses the unshifted two-by-two minor",
        d2 / (e1 * d1) - (m0 * m2 - m1**2) / (m0 * m1),
    )
    assert_zero(
        "third S-pivot quotient uses the shifted two-by-two minor",
        e2 * d1 / (d2 * e1)
        - m0 * (m1 * m3 - m2**2) / (m1 * (m0 * m2 - m1**2)),
    )

    z = sp.symbols("z")
    leading = sp.symbols("M", nonzero=True)
    pivots = list(sp.symbols("alpha1:5", nonzero=True))
    fraction = truncated_s_fraction(z, leading, pivots)
    series = sp.series(fraction, z, 0, 5).removeO().expand()
    generated = [sp.factor(series.coeff(z, n)) for n in range(5)]
    d = [
        sp.Integer(1),
        *[
            hankel_determinant(generated, shift=0, size=size)
            for size in range(1, 4)
        ],
    ]
    e = [
        sp.Integer(1),
        *[
            hankel_determinant(generated, shift=1, size=size)
            for size in range(1, 3)
        ],
    ]
    recovered = [
        e[1] * d[0] / (d[1] * e[0]),
        d[2] * e[0] / (e[1] * d[1]),
        e[2] * d[1] / (d[2] * e[1]),
        d[3] * e[1] / (e[2] * d[2]),
    ]
    require(
        all(sp.factor(recovered[n] - pivots[n]) == 0 for n in range(4)),
        "alternating D/E determinant quotients recover four S-fraction pivots",
    )


def kummer_coefficients(a_parameter: sp.Expr, count: int) -> list[sp.Expr]:
    return [
        sp.rf(a_parameter, n)
        / (sp.rf(sp.Rational(1, 2), n) * sp.factorial(n))
        for n in range(count)
    ]


def kummer_pivot(a_parameter: sp.Expr, index: int) -> sp.Expr:
    """The Kummer-ratio S-fraction pattern, indexed from one."""

    if index % 2:
        r = (index + 1) // 2
        return sp.Rational(2) * (2 * a_parameter - (2 * r - 1)) / (
            (4 * r - 3) * (4 * r - 1)
        )
    r = index // 2
    return sp.Rational(4) * (a_parameter + r) / (
        (4 * r - 1) * (4 * r + 1)
    )


def check_kummer_family() -> None:
    a_parameter, x, z = sp.symbols("A x z")
    n_symbol = sp.symbols("n", integer=True, nonnegative=True)
    depth = 6
    coefficients = kummer_coefficients(a_parameter, depth + 2)
    moments = logarithmic_moments(coefficients, depth)

    h = sum(coefficients[n] * x**n for n in range(depth + 2))
    ode = sp.expand(
        x * sp.diff(h, x, 2)
        + (sp.Rational(1, 2) - x) * sp.diff(h, x)
        - a_parameter * h
    )
    require(
        all(ode.coeff(x, n) == 0 for n in range(depth + 1)),
        "Kummer coefficients satisfy the source ODE through the checked order",
    )

    riccati_moments = [2 * a_parameter]
    for n in range(1, depth + 1):
        next_moment = (
            sum(
                riccati_moments[k] * riccati_moments[n - 1 - k]
                for k in range(n)
            )
            - riccati_moments[n - 1]
        ) / (n + sp.Rational(1, 2))
        riccati_moments.append(sp.factor(next_moment))
    require(
        all(sp.factor(moments[n] - riccati_moments[n]) == 0 for n in range(depth + 1)),
        "the Kummer ODE induces the exact closed scalar Riccati recurrence",
    )

    d = [
        sp.Integer(1),
        *[
            hankel_determinant(moments, shift=0, size=size)
            for size in range(1, 4)
        ],
    ]
    e = [
        sp.Integer(1),
        *[
            hankel_determinant(moments, shift=1, size=size)
            for size in range(1, 3)
        ],
    ]
    low_pivots = [
        e[1] * d[0] / (d[1] * e[0]),
        d[2] * e[0] / (e[1] * d[1]),
        e[2] * d[1] / (d[2] * e[1]),
        d[3] * e[1] / (e[2] * d[2]),
    ]
    require(
        all(
            sp.factor(low_pivots[index - 1] - kummer_pivot(a_parameter, index))
            == 0
            for index in range(1, 5)
        ),
        "the first four symbolic Kummer pivots match the D/E quotients",
    )

    # This bounded comparison guards transcription of the reported all-order
    # Kummer-ratio pattern.  It deliberately does not prove that pattern.
    proposed = [kummer_pivot(a_parameter, index) for index in range(1, depth + 1)]
    fraction = truncated_s_fraction(z, moments[0], proposed)
    fraction_series = sp.series(fraction, z, 0, depth + 1).removeO().expand()
    require(
        all(
            sp.factor(fraction_series.coeff(z, n) - moments[n]) == 0
            for n in range(depth + 1)
        ),
        "DLMF Kummer S-fraction pattern matches six pivots at bounded symbolic depth",
    )

    coefficient_ratio = (a_parameter + n_symbol) / (
        (n_symbol + 1) * (n_symbol + sp.Rational(1, 2))
    )
    ratio_difference = sp.factor(
        coefficient_ratio - coefficient_ratio.subs(n_symbol, n_symbol + 1)
    )
    claimed_difference = 2 * (
        4 * a_parameter * n_symbol
        + 5 * a_parameter
        + 2 * n_symbol**2
        + 2 * n_symbol
        - 1
    ) / (
        (n_symbol + 1)
        * (n_symbol + 2)
        * (2 * n_symbol + 1)
        * (2 * n_symbol + 3)
    )
    assert_zero(
        "Kummer coefficient ratios have the exact all-A PF2 difference",
        ratio_difference - claimed_difference,
    )


def check_kummer_a_one_counterexample() -> None:
    order = 8
    n = sp.symbols("n", integer=True, nonnegative=True)
    t = sp.symbols("t", positive=True)
    source_integral = sp.integrate(
        2 * t ** (2 * n + 1) * sp.exp(-t**2), (t, 0, sp.oo)
    )
    assert_zero(
        "rho(t)=2t exp(-t^2) has factorial even moments",
        sp.simplify(source_integral - sp.factorial(n)),
    )
    source = [sp.factorial(n) for n in range(order + 2)]
    coefficients = [
        sp.Integer(4) ** n * source[n] / sp.factorial(2 * n)
        for n in range(order + 2)
    ]
    moments = logarithmic_moments(coefficients, order)
    expected = [
        sp.Integer(2),
        sp.Rational(4, 3),
        sp.Rational(8, 5),
        sp.Rational(592, 315),
    ]
    require(
        moments[:4] == expected,
        "A=1 Kummer witness has the exact first four logarithmic moments",
    )

    d2 = hankel_determinant(moments, shift=0, size=2)
    e2 = hankel_determinant(moments, shift=1, size=2)
    require(
        d2 == sp.Rational(64, 45) and e2 == -sp.Rational(256, 4725),
        "A=1 has positive unshifted but negative shifted two-by-two determinant",
    )
    pivots = [
        moments[1] / moments[0],
        d2 / (moments[1] * moments[0]),
        moments[0] * e2 / (moments[1] * d2),
    ]
    require(
        pivots == [sp.Rational(2, 3), sp.Rational(8, 15), -sp.Rational(2, 35)],
        "A=1 S-fraction pivots expose the first shifted-channel failure",
    )

    for size in range(1, 6):
        raw = source[: 2 * size]
        raw_d = hankel_determinant(raw, shift=0, size=size)
        raw_e = hankel_determinant(raw, shift=1, size=size)
        require(
            raw_d > 0 and raw_e > 0,
            f"factorial source has two strict raw Hankel minors at size {size}",
        )

    d_n = 2 * (n + 1) / (2 * n + 1)
    hausdorff_moment = 1 + sp.Rational(1, 2) / (n + sp.Rational(1, 2))
    assert_zero(
        "A=1 source ratio is the moment of delta_1 plus ds/(2 sqrt(s))",
        d_n - hausdorff_moment,
    )
    require(
        sp.simplify(2 / (2 * n + 1) - 2 / (2 * n + 3)) > 0,
        "A=1 coefficient ratios are strictly decreasing",
    )
    require(
        all(moment > 0 for moment in moments),
        "A=1 closed Riccati recurrence has positive moments through the diagnostic depth",
    )


def check_quadratic_tilt_hierarchy() -> None:
    x, t = sp.symbols("x t", positive=True)
    basis = sp.cosh(2 * t * sp.sqrt(x))
    heat_operator = x * sp.diff(basis, x, 2) + sp.Rational(1, 2) * sp.diff(
        basis, x
    )
    assert_zero(
        "quadratic source tilt is generated by x d_x^2 + (1/2) d_x",
        heat_operator - t**2 * basis,
    )

    ell = sp.Function("L")(x)
    logarithmic_rhs = sp.diff(
        x * (sp.diff(ell, x) + ell**2) + sp.Rational(1, 2) * ell,
        x,
    )
    claimed_rhs = (
        x * sp.diff(ell, x, 2)
        + sp.Rational(3, 2) * sp.diff(ell, x)
        + ell**2
        + 2 * x * ell * sp.diff(ell, x)
    )
    assert_zero(
        "logarithmic differentiation gives the exact quadratic-tilt PDE",
        logarithmic_rhs - claimed_rhs,
    )

    order = 5
    moment_symbols = list(sp.symbols(f"m0:{order + 2}"))
    ell_series = sum(
        (-1) ** n * moment_symbols[n] * x**n for n in range(order + 2)
    )
    hierarchy_rhs = sp.expand(
        x * sp.diff(ell_series, x, 2)
        + sp.Rational(3, 2) * sp.diff(ell_series, x)
        + ell_series**2
        + 2 * x * ell_series * sp.diff(ell_series, x)
    )
    for n in range(order + 1):
        extracted = (-1) ** n * hierarchy_rhs.coeff(x, n)
        claimed = (n + 1) * (
            sum(moment_symbols[k] * moment_symbols[n - k] for k in range(n + 1))
            - (n + sp.Rational(3, 2)) * moment_symbols[n + 1]
        )
        assert_zero(
            f"quadratic-tilt moment hierarchy agrees at order {n}",
            extracted - claimed,
        )


def check_dyadic_and_shifted_interfaces() -> None:
    alpha, c = sp.symbols("alpha c", positive=True)
    s0, s2, s4 = sp.symbols("S0 S2 S4", positive=True)
    full_line_even_moments = [s0, s2, s4]
    for n in range(1, 3):
        projected = (1 - alpha) * full_line_even_moments[n] - alpha * sum(
            sp.binomial(2 * n, 2 * j)
            * c ** (2 * n - 2 * j)
            * full_line_even_moments[j]
            for j in range(n)
        )
        direct = full_line_even_moments[n] - alpha * sum(
            sp.binomial(2 * n, 2 * j)
            * c ** (2 * n - 2 * j)
            * full_line_even_moments[j]
            for j in range(n + 1)
        )
        assert_zero(
            f"full-line dyadic projection has the signed triangular form at order {2*n}",
            projected - direct,
        )

    u = sp.symbols("u")
    boundary_expansion = sp.Poly(sp.expand((u - c) ** 4), u)
    require(
        boundary_expansion.coeff_monomial(u**3) == -4 * c
        and boundary_expansion.coeff_monomial(u) == -4 * c**3,
        "positive half-line dyadic shift imports incomplete odd boundary moments",
    )

    moment_symbols = list(sp.symbols("m0:6", nonzero=True))
    tau_derivatives = {
        moment_symbols[n]: -(n + 1) * moment_symbols[n + 1]
        for n in range(5)
    }

    def shift_derivative(expression: sp.Expr) -> sp.Expr:
        return sp.factor(
            sum(
                sp.diff(expression, moment_symbols[n]) * tau_derivatives[moment_symbols[n]]
                for n in range(5)
            )
        )

    m0, m1, m2, m3, m4, _m5 = moment_symbols
    pivot_expressions = [
        m0,
        m1 / m0,
        (m0 * m2 - m1**2) / (m0 * m1),
        m0 * (m1 * m3 - m2**2) / (m1 * (m0 * m2 - m1**2)),
    ]
    a0, a1, a2, a3, a4 = sp.symbols("alpha0:5", nonzero=True)
    z = sp.symbols("z")
    series = sp.series(
        truncated_s_fraction(z, a0, [a1, a2, a3, a4]), z, 0, 5
    ).removeO().expand()
    moment_substitution = {
        moment_symbols[n]: sp.factor(series.coeff(z, n)) for n in range(5)
    }
    expected = [
        -a0 * a1,
        -a1 * (a1 + 2 * a2),
        -a2 * (a2 + 3 * a3),
        a3 * (a2 - a3 - 4 * a4),
    ]
    require(
        all(
            sp.factor(
                shift_derivative(pivot_expressions[index]).subs(moment_substitution)
                - expected[index]
            )
            == 0
            for index in range(4)
        ),
        "shifted qd flow imports the next Stieltjes pivot with exact factors",
    )


def check_backward_tilt_counterexample() -> None:
    x = sp.symbols("x")
    require(
        sp.trigsimp(
            1 + sp.cosh(2 * sp.sqrt(x)) - 2 * sp.cosh(sp.sqrt(x)) ** 2
        )
        == 0,
        "the two-atom transform at zero tilt is 2 cosh(sqrt(x))^2",
    )

    a = sp.acosh(2)
    root_parameter = a + sp.I * sp.pi
    tilted_value = sp.simplify(1 + sp.Rational(1, 2) * sp.cosh(root_parameter))
    require(
        tilted_value == 0,
        "the negative log-two tilt has the reported nonreal zero parameter",
    )
    nonreal_root = sp.expand(root_parameter**2 / 4)
    require(
        sp.im(nonreal_root).simplify() == sp.pi * a / 2 and a.is_positive,
        "the backward-tilt zero is genuinely nonreal",
    )


def main() -> None:
    check_coefficient_transform()
    check_source_moment_specialization()
    check_hankel_and_s_fraction_pivots()
    check_kummer_family()
    check_kummer_a_one_counterexample()
    check_quadratic_tilt_hierarchy()
    check_dyadic_and_shifted_interfaces()
    check_backward_tilt_counterexample()
    print(
        "BOUNDARY: bounded exact algebra and finite diagnostics certify no "
        "all-order pivot positivity, B0/B1, T-001, Stieltjes bridge, or RH"
    )


if __name__ == "__main__":
    main()
