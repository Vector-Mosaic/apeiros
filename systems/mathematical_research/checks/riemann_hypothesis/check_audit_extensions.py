"""Additional exact finite checks from the RH audit and target refinement."""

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


def fourier_interval_features() -> None:
    z, x = sp.symbols("z x")
    q = sp.symbols("q0:3")
    endpoint_a = sp.Integer(4)
    endpoint_b = sp.Integer(2)
    polynomial = sum(
        q[index] * (-1) ** index * x ** (2 * index + 1) / sp.factorial(2 * index + 1)
        for index in range(3)
    )
    defect_coefficients = [
        (-1) ** order
        * (endpoint_a ** (2 * order) - endpoint_b ** (2 * order))
        / sp.factorial(2 * order)
        for order in range(4)
    ]

    def contracted_quotient(alpha: sp.Expr) -> sp.Expr:
        lam = alpha**2
        quotient_coefficients = [
            sum(
                defect_coefficients[source_order] / lam ** (order - source_order + 1)
                for source_order in range(order + 1)
            )
            for order in range(3)
        ]
        return sp.expand(sum(q[index] * quotient_coefficients[index] for index in range(3)))

    for label, alpha in (
        ("plus", sp.pi / 3),
        ("minus", sp.pi),
    ):
        contracted = contracted_quotient(alpha)
        cosine_form = sp.integrate(
            sp.cos(alpha * (endpoint_a - x)) * polynomial,
            (x, 0, endpoint_a),
        ) - sp.integrate(
            sp.cos(alpha * (endpoint_b - x)) * polynomial,
            (x, 0, endpoint_b),
        )
        sine_form = sp.integrate(
            sp.sin(alpha * (endpoint_a - x)) * sp.diff(polynomial, x),
            (x, 0, endpoint_a),
        ) - sp.integrate(
            sp.sin(alpha * (endpoint_b - x)) * sp.diff(polynomial, x),
            (x, 0, endpoint_b),
        )
        assert_zero(
            f"{label} defect Fourier coefficient",
            sp.simplify(sp.expand_trig(contracted - cosine_form)),
        )
        assert_zero(
            f"{label} derivative/spectral intertwining",
            sp.simplify(sp.expand_trig(alpha * contracted - sine_form)),
        )

    plus_contracted = contracted_quotient(sp.pi / 3)
    plus_glued = sp.integrate(
        polynomial * sp.cos(sp.pi * (x + endpoint_b) / 3),
        (x, -endpoint_b, endpoint_a),
    )
    assert_zero(
        "plus glued-interval orientation",
        sp.simplify(sp.expand_trig(plus_contracted - plus_glued)),
    )

    minus_contracted = contracted_quotient(sp.pi)
    minus_glued = sp.integrate(
        polynomial * sp.cos(sp.pi * (x - endpoint_b)),
        (x, endpoint_b, endpoint_a),
    )
    assert_zero(
        "minus glued-interval orientation",
        sp.simplify(sp.expand_trig(minus_contracted - minus_glued)),
    )

    zero_contracted = sum(q[index] * defect_coefficients[index + 1] for index in range(3))
    assert_zero(
        "defect zero-mode orientation",
        sp.simplify(zero_contracted + sp.integrate(polynomial, (x, endpoint_b, endpoint_a))),
    )

    symmetric_plus = sp.integrate(
        polynomial * sp.cos(sp.pi * (x + 2) / 2),
        (x, -2, 2),
    )
    assert_zero("t=s plus feature vanishes", sp.simplify(sp.expand_trig(symmetric_plus)))


def pairwise_half_bessel_counterexamples() -> None:
    x, z, u, v = sp.symbols("x z u v")
    defect = sum(
        (-1) ** order * 2 ** (2 * order) * z**order / sp.factorial(2 * order)
        for order in range(6)
    ) - 1
    shifted_test = x
    shifted_atom = sp.integrate(shifted_test**2, (x, 0, 2))
    shifted_defect = defect.coeff(z, 1) ** 2
    assert_zero("pairwise B1 ratio 3/2", shifted_defect - sp.Rational(3, 2) * shifted_atom)

    unshifted_test = 2 * x - x**3 / 2
    unshifted_atom = sp.integrate(sp.diff(unshifted_test, x) ** 2, (x, 0, 2))
    numerator = -sp.diff(defect, z)
    defect_u, defect_v = defect.subs(z, u), defect.subs(z, v)
    numerator_u, numerator_v = numerator.subs(z, u), numerator.subs(z, v)
    kernel = sp.cancel(
        (u * numerator_u * defect_v - v * numerator_v * defect_u) / (u - v)
    )
    coefficient_matrix = sp.Matrix(
        [
            [sp.expand(kernel).coeff(u, i).coeff(v, j) for j in range(2)]
            for i in range(2)
        ]
    )
    vector = sp.Matrix([2, 3])
    unshifted_defect = sp.expand((vector.T * coefficient_matrix * vector)[0])
    assert_zero("pairwise B0 defect value", unshifted_defect - 12)
    assert_zero(
        "pairwise B0 ratio 15/8",
        unshifted_defect - sp.Rational(15, 8) * unshifted_atom,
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


def averaged_operator_reduction() -> None:
    a, b, c = sp.symbols("A B C", nonnegative=True)
    j0 = (a + b + c) / 8
    j1 = (b - a - c) / 8
    assert_zero("averaged kernels sum", j0 + j1 - b / 4)
    assert_zero("averaged kernels difference", j0 - j1 - (a + c) / 4)

    epsilon = sp.symbols("epsilon", positive=True)
    markov = sp.Matrix([[epsilon, 1 - epsilon], [1 - epsilon, epsilon]])
    constant = sp.Matrix([1, 1])
    alternating = sp.Matrix([1, -1])
    for row in range(2):
        assert_zero(f"two-state Markov constant mode {row}", (markov * constant - constant)[row])
        assert_zero(
            f"two-state Markov negative mode {row}",
            (markov * alternating - (2 * epsilon - 1) * alternating)[row],
        )

    region_matrix = sp.Matrix([[0, 1], [1, 1]])
    assert_zero("score-region determinant", region_matrix.det() + 1)

    x, y, p, q = sp.symbols("x y p q", positive=True)
    midpoint = (x + y) / 2
    difference = (x - y) / 2
    shifted_p = midpoint + 2 * q
    assert_zero("B cross-kernel first theta argument", (shifted_p + difference) / 2 - (q + x / 2))
    assert_zero("B cross-kernel second theta argument", (shifted_p - difference) / 2 - (q + y / 2))
    assert_zero("B cross-kernel scalar weight", 2 * shifted_p - 2 * (2 * q + midpoint))
    exponential_a = sp.integrate(p * sp.exp(-p), (p, midpoint, sp.oo))
    exponential_b = exponential_a
    exponential_c = (midpoint**2 - difference**2) * sp.exp(-midpoint) / 2
    exponential_j1 = sp.simplify((exponential_b - exponential_a - exponential_c) / 8)
    assert_zero(
        "exponential-law B1 residual kernel",
        exponential_j1 + x * y * sp.exp(-midpoint) / 16,
    )
    exponential_residual = sp.integrate(
        sp.integrate(x * y * exponential_j1, (y, 0, sp.oo)),
        (x, 0, sp.oo),
    )
    assert_zero("exponential-law B1 witness", exponential_residual + 16)

    derivative_test = 2 - sp.Rational(3, 2) * x**2
    derivative_atom = sp.integrate(derivative_test**2, (x, 0, 2))
    assert_zero("two-point-law B0 atom", derivative_atom - sp.Rational(32, 5))
    derivative_residual = q * derivative_atom - 12 * q * (1 - q)
    assert_zero(
        "two-point-law B0 residual",
        derivative_residual - q * (12 * q - sp.Rational(28, 5)),
    )


def block_kernel_shift_and_modular_obstructions() -> None:
    a, b, q = sp.symbols("a b q", positive=True)
    total = a + b
    difference = a - b
    shifted_p = total + 2 * q
    assert_zero("block B first shifted argument", (shifted_p + difference) / 2 - (q + a))
    assert_zero("block B second shifted argument", (shifted_p - difference) / 2 - (q + b))
    assert_zero("block A first shifted argument", (shifted_p + total) / 2 - (q + total))
    assert_zero("block A second shifted argument", (shifted_p - total) / 2 - q)

    shifted_u = total - 2 * q
    assert_zero("block C first shifted argument", (total + shifted_u) / 2 - (total - q))
    assert_zero("block C second shifted argument", (total - shifted_u) / 2 - q)

    expected_ab = (total + 1) * sp.exp(-total)
    shifted_b = 2 * sp.integrate(
        (2 * q + total) * sp.exp(-(q + a)) * sp.exp(-(q + b)),
        (q, 0, sp.oo),
    )
    shifted_a = 2 * sp.integrate(
        (2 * q + total) * sp.exp(-(q + total)) * sp.exp(-q),
        (q, 0, sp.oo),
    )
    shifted_c = 2 * sp.integrate(
        (total - 2 * q) * sp.exp(-(total - q)) * sp.exp(-q),
        (q, 0, b),
    )
    assert_zero("block B exponential surrogate", shifted_b - expected_ab)
    assert_zero("block A exponential surrogate", shifted_a - expected_ab)
    assert_zero("block C exponential surrogate", shifted_c - 2 * a * b * sp.exp(-total))

    z1, z2, rho1, rho2 = sp.symbols("z1 z2 rho1 rho2", positive=True)
    fixed_shift = sp.Matrix(
        [
            [2 * z1 * rho1**2, (z1 + z2) * rho1 * rho2],
            [(z1 + z2) * rho1 * rho2, 2 * z2 * rho2**2],
        ]
    )
    assert_zero(
        "fixed-shift slice determinant",
        fixed_shift.det() + rho1**2 * rho2**2 * (z1 - z2) ** 2,
    )

    c, d, r, x = sp.symbols("c d r x")

    def apply_l(expr: sp.Expr) -> sp.Expr:
        minus = sp.diff(expr, d, 2) - 2 * sp.diff(expr, d, r) + sp.diff(expr, r, 2) - expr
        return sp.diff(minus, d, 2) + 2 * sp.diff(minus, d, r) + sp.diff(minus, r, 2) - minus

    even_coefficients = sp.symbols("e0:4")
    even_polynomial = sum(even_coefficients[k] * x ** (2 * k) for k in range(4))
    even_test = sp.expand(
        r
        * sp.integrate(
            even_polynomial.subs(x, c + d) * even_polynomial.subs(x, c - d),
            (c, 0, r),
        )
    )
    even_transformed = 4 * sp.diff(even_polynomial, x, 2) - even_polynomial
    even_transformed_test = sp.expand(
        r
        * sp.integrate(
            even_transformed.subs(x, c + d) * even_transformed.subs(x, c - d),
            (c, 0, r),
        )
    )
    even_boundary = 16 * sp.diff(even_polynomial, x).subs(x, d + r) * sp.diff(
        even_polynomial, x
    ).subs(x, d - r) + 4 * even_polynomial.subs(x, d + r) * even_polynomial.subs(x, d - r)
    assert_zero(
        "even test-side transmutation sign",
        apply_l(even_test) - (even_transformed_test - even_boundary),
    )

    def trace_remainder(polynomial: sp.Expr) -> sp.Expr:
        transformed = 4 * sp.diff(polynomial, x, 2) - polynomial

        def diagonal_trace(item: sp.Expr) -> sp.Expr:
            return sp.cancel(
                sp.integrate(item.subs(x, c + r) * item.subs(x, c - r), (c, 0, r))
            )

        kernel = diagonal_trace(polynomial)
        transformed_kernel = diagonal_trace(transformed)
        return sp.expand(
            sp.diff(kernel, r, 4)
            - 2 * sp.diff(kernel, r, 2)
            + kernel
            - transformed_kernel
        )

    assert_zero(
        "odd H trace remainder",
        trace_remainder(x + x**3) - 8 * r * (4 * r**2 - 23),
    )
    assert_zero(
        "even H trace remainder",
        trace_remainder(1 + 2 * x**2 + 3 * x**4) - 32 * r * (71 - 12 * r**2),
    )


def score_shape_property_class_obstruction() -> None:
    y = sp.symbols("y", nonnegative=True)
    polynomial = 1 + y / 20 + 3 * y**2 / 3200
    log_concavity_numerator = sp.diff(polynomial, y, 2) * polynomial - sp.diff(
        polynomial, y
    ) ** 2
    assert_zero(
        "score surrogate strict log-concavity numerator",
        log_concavity_numerator + (9 * y**2 + 480 * y + 3200) / 5120000,
    )
    assert_zero(
        "score surrogate kappa positivity polynomial",
        polynomial - sp.diff(polynomial, y) - (sp.Rational(19, 20) + sp.Rational(77, 1600) * y + sp.Rational(3, 3200) * y**2),
    )

    mass_over_sqrt_pi = sp.Rational(1, 2) + sp.Rational(1, 20) * sp.Rational(
        1, 4
    ) + sp.Rational(3, 3200) * sp.Rational(3, 8)
    assert_zero(
        "score surrogate probability normalization",
        sp.Rational(25600, 13129) * mass_over_sqrt_pi - 1,
    )

    alpha = sp.Rational(676, 13129)
    beta = sp.Rational(12, 13129)
    transform_constant = 1 + sp.Rational(1, 20) * sp.Rational(1, 2) + sp.Rational(
        3, 3200
    ) * sp.Rational(3, 4)
    assert_zero(
        "score surrogate transform alpha",
        (sp.Rational(1, 20) + 3 * sp.Rational(3, 3200)) / transform_constant - alpha,
    )
    assert_zero(
        "score surrogate transform beta",
        sp.Rational(3, 3200) / transform_constant - beta,
    )

    m2 = alpha**3 - 3 * alpha * beta
    m3 = alpha**4 - 4 * alpha**2 * beta + 2 * beta**2
    assert_zero(
        "score surrogate negative B0 diagonal",
        m2 + sp.Rational(10591568, 2263054145689),
    )
    assert_zero(
        "score surrogate negative B1 diagonal",
        m3 + sp.Rational(29512810208, 29711637878750881),
    )
    assert_zero(
        "score surrogate common Toeplitz witness",
        -(1 + alpha) + sp.Rational(13805, 13129),
    )


def theta_row_package_obstruction() -> None:
    t, s = sp.symbols("t s", nonnegative=True)
    atomic_t = sp.Rational(8, 3) * t**4
    atomic_s = sp.Rational(8, 3) * s**4
    zero_mode_defect = 4 * (t**2 - s**2) ** 2
    symmetrized_pair = sp.expand(
        sp.Rational(1, 2) * (atomic_t + atomic_s - zero_mode_defect)
    )
    assert_zero(
        "theta row Q=x pair residual",
        symmetrized_pair
        - (4 * t**2 * s**2 - sp.Rational(2, 3) * (t**4 + s**4)),
    )

    alpha = (
        (sp.Rational(1, 3), sp.Integer(1)),
        (sp.Rational(2, 3), sp.Integer(2)),
    )
    beta = (
        (sp.Rational(3, 5), sp.Rational(1, 2)),
        (sp.Rational(2, 5), sp.Integer(3)),
    )
    direct = sum(
        left_weight
        * right_weight
        * symmetrized_pair.subs({t: left_value, s: right_value})
        for left_weight, left_value in alpha
        for right_weight, right_value in beta
    )
    mu2_alpha = sum(weight * value**2 for weight, value in alpha)
    mu4_alpha = sum(weight * value**4 for weight, value in alpha)
    mu2_beta = sum(weight * value**2 for weight, value in beta)
    mu4_beta = sum(weight * value**4 for weight, value in beta)
    assert_zero(
        "theta row cross-law moment formula",
        direct
        - (
            4 * mu2_alpha * mu2_beta
            - sp.Rational(2, 3) * (mu4_alpha + mu4_beta)
        ),
    )

    mu2_n, mu4_n, mu2, mu4, package_weight = sp.symbols(
        "mu2_n mu4_n mu2 mu4 package_weight", positive=True
    )
    row_bracket = 4 * mu2_n * mu2 - sp.Rational(2, 3) * (mu4_n + mu4)
    assert_zero(
        "theta row large-index limiting bracket",
        row_bracket.subs({mu2_n: 0, mu4_n: 0}) + sp.Rational(2, 3) * mu4,
    )
    assert_zero(
        "escaping-index package limiting quadratic",
        (package_weight * row_bracket).subs({mu2_n: 0, mu4_n: 0})
        + sp.Rational(2, 3) * package_weight * mu4,
    )


def main() -> None:
    repeated_zero_defect()
    fourier_interval_features()
    pairwise_half_bessel_counterexamples()
    small_score_expansion()
    modular_theta_summand()
    higher_degree_odd_transmutation()
    finite_window_perturbation()
    averaged_operator_reduction()
    block_kernel_shift_and_modular_obstructions()
    score_shape_property_class_obstruction()
    theta_row_package_obstruction()
    print("\nAll audit extension checks passed.")
    print("These are exact finite checks, not an all-order theorem or RH proof.")


if __name__ == "__main__":
    main()
