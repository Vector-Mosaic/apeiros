"""Exact finite checks retained from RH-NATIVE-002.

The campaign's analytic tail estimates, convergence and domain arguments,
completed-space trace statements, and operator no-go theorems remain written
proofs in the audited campaign record.  This module reproduces only exact
finite symbolic algebra.  Passing it proves neither operator positivity, an
all-order theorem, nor the Riemann Hypothesis.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def tail_palm_checks() -> None:
    """Check the Tail-Palm monomial normal form and finite calibrations."""
    q, mu = sp.symbols("q mu", positive=True)
    moments = sp.symbols("R0:8", positive=True)

    for degree in range(6):
        f_n = 2 ** (degree + 1) * moments[degree]
        jf_n = (
            2 ** (degree + 1)
            * moments[degree + 1]
            / sp.Integer(degree + 1)
        )
        residual_size_bias = 2 ** (degree + 1) * moments[degree + 1]
        t_n = q * f_n + residual_size_bias
        m_n = sp.sqrt(mu) * f_n + t_n / sp.sqrt(mu)
        d_n = sp.sqrt(mu) * f_n - t_n / sp.sqrt(mu)

        _assert_zero(
            f"Tail-Palm degree {degree} residual raising",
            residual_size_bias - (degree + 1) * jf_n,
        )
        _assert_zero(
            f"Tail-Palm degree {degree} M+D",
            m_n + d_n - 2 * sp.sqrt(mu) * f_n,
        )
        _assert_zero(
            f"Tail-Palm degree {degree} M-D",
            m_n - d_n - 2 * t_n / sp.sqrt(mu),
        )
        _assert_zero(
            f"Tail-Palm degree {degree} norm difference",
            m_n**2 - d_n**2 - 4 * f_n * t_n,
        )

    alpha = sp.symbols("alpha")
    alpha_from_constant = sp.solve(sp.Eq(alpha, 1), alpha)[0]
    alpha_from_linear = sp.solve(sp.Eq(alpha, 2), alpha)[0]
    if alpha_from_constant == alpha_from_linear:
        raise AssertionError("constant and linear Volterra gates unexpectedly agree")
    print(
        "PASS: fixed Volterra coefficient obstruction "
        f"(Q=1 forces {alpha_from_constant}, Q=x forces {alpha_from_linear})"
    )

    a, b = sp.symbols("a b")
    r0, r1, r2, r3 = sp.symbols("R0 R1 R2 R3", positive=True)
    solution = sp.solve(
        (
            sp.Eq(a * r0 + b * r1, r1),
            sp.Eq(2 * a * r1 + b * r2, 2 * r2),
        ),
        (a, b),
        dict=True,
    )[0]
    expected_a = -r1 * r2 / (r0 * r2 - 2 * r1**2)
    expected_b = 2 * (r0 * r2 - r1**2) / (r0 * r2 - 2 * r1**2)
    _assert_zero("affine first-tail coefficient a", solution[a] - expected_a)
    _assert_zero("affine first-tail coefficient b", solution[b] - expected_b)

    quadratic_residual = sp.factor(
        8 * (solution[a] * r2 + (solution[b] / 3 - 1) * r3)
    )
    expected_residual = sp.factor(
        8
        * (-3 * r1 * r2**2 + (4 * r1**2 - r0 * r2) * r3)
        / (3 * (r0 * r2 - 2 * r1**2))
    )
    _assert_zero(
        "affine first-tail quadratic residual",
        quadratic_residual - expected_residual,
    )

    singular_r2 = 2 * r1**2 / r0
    row_ratio = 2 * r1 / r0
    singular_incompatibility = sp.simplify(2 * singular_r2 - row_ratio * r1)
    _assert_zero(
        "affine first-tail singular branch mismatch",
        singular_incompatibility - 2 * r1**2 / r0,
    )

    kappa = sp.symbols("kappa", positive=True)
    f_one, f_x = sp.symbols("F_one F_x", positive=True)
    score_one, score_x = sp.symbols("ScoreR_one ScoreR_x", real=True)
    correction = -score_one / (kappa * f_one)
    _assert_zero(
        "score-local constant normalization",
        score_one / kappa + correction * f_one,
    )
    _assert_zero(
        "score-local linear covariance form",
        score_x / kappa
        + correction * f_x
        - (score_x - f_x * score_one / f_one) / kappa,
    )


def radial_and_heat_checks() -> None:
    """Check the scaled radial Palm flow and heat-gauge algebra."""
    q, qp, z, n_scale, normalizer, x = sp.symbols(
        "q qp z N A x", positive=True
    )

    radial = sp.exp(4 * q) * z
    radial_density = (
        n_scale ** (-sp.Rational(1, 4))
        * radial ** sp.Rational(1, 4)
        * (2 * radial - 3)
        * sp.exp(-radial)
        / (4 * normalizer)
    )
    transformed = sp.simplify(radial_density * sp.diff(radial, z))
    w_q = (
        sp.exp(5 * q)
        * z ** sp.Rational(1, 4)
        * (2 * sp.exp(4 * q) * z - 3)
        * sp.exp(-sp.exp(4 * q) * z)
        / (4 * normalizer)
    )
    _assert_zero(
        "scaled radial Jacobian",
        transformed - n_scale ** (-sp.Rational(1, 4)) * w_q,
    )

    z_of_x = n_scale * sp.exp(2 * x)
    gamma_pushforward = sp.simplify(
        (n_scale ** (-sp.Rational(1, 4)) * w_q).subs(z, z_of_x)
        * sp.diff(z_of_x, x)
    )
    t = q + x / 2
    phi_n = (
        2 * n_scale**2 * sp.exp(9 * t)
        - 3 * n_scale * sp.exp(5 * t)
    ) * sp.exp(-n_scale * sp.exp(4 * t))
    _assert_zero(
        "scaled radial Palm pushforward",
        gamma_pushforward - phi_n / (2 * normalizer),
    )

    w_qp = w_q.subs(q, qp)
    likelihood = (
        sp.exp(5 * (qp - q))
        * (2 * sp.exp(4 * qp) * z - 3)
        / (2 * sp.exp(4 * q) * z - 3)
        * sp.exp(-(sp.exp(4 * qp) - sp.exp(4 * q)) * z)
    )
    _assert_zero("scaled radial likelihood ratio", w_qp / w_q - likelihood)

    score = (
        5
        + 8 * sp.exp(4 * q) * z / (2 * sp.exp(4 * q) * z - 3)
        - 4 * sp.exp(4 * q) * z
    )
    _assert_zero("scaled radial q-score", sp.diff(sp.log(w_q), q) - score)

    s0, s1, s2 = sp.symbols("s0 s1 s2", positive=True)
    m_one = 2 * (
        sp.sqrt(s1 / s0) * s0 + sp.sqrt(s0 / s1) * s1
    )
    d_one = 2 * (
        sp.sqrt(s1 / s0) * s0 - sp.sqrt(s0 / s1) * s1
    )
    _assert_zero("Palm M(1)", m_one - 4 * sp.sqrt(s0 * s1))
    _assert_zero("Palm D(1)", d_one)

    f0x = 2 * (s1 - q * s0)
    f1x = 2 * (s2 - q * s1)
    m_x = 2 * (
        sp.sqrt(s1 / s0) * f0x + sp.sqrt(s0 / s1) * f1x
    )
    d_x = 2 * (
        sp.sqrt(s1 / s0) * f0x - sp.sqrt(s0 / s1) * f1x
    )
    expected_m_x = 4 * sp.sqrt(s0 * s1) * (
        s1 / s0 + s2 / s1 - 2 * q
    )
    expected_d_x = 4 * sp.sqrt(s0 * s1) * (s1 / s0 - s2 / s1)
    _assert_zero("Palm M(x)", m_x - expected_m_x)
    _assert_zero("Palm D(x)", d_x - expected_d_x)

    mean = s1 / s0
    variance = s2 / s0 - mean**2
    _assert_zero(
        "Palm D(x) variance form",
        d_x + 4 * sp.sqrt(s0 * s1) * variance / mean,
    )

    scale = sp.symbols("a", positive=True)
    gauge = sp.Function("chi")(scale)
    primitive = sp.Function("C")(scale)
    gauge_increment = sp.diff((gauge - 1) * primitive, scale)
    _assert_zero(
        "heat-to-Palm gauge product rule",
        gauge_increment
        - (
            sp.diff(gauge, scale) * primitive
            + (gauge - 1) * sp.diff(primitive, scale)
        ),
    )


_X, _C, _R = sp.symbols("x c r", real=True)


def _transformed(polynomial: sp.Expr) -> sp.Expr:
    return sp.expand(4 * sp.diff(polynomial, _X, 2) - polynomial)


def _trace_from_definition(polynomial: sp.Expr) -> sp.Expr:
    kernel = sp.integrate(
        polynomial.subs(_X, _C + _R) * polynomial.subs(_X, _C - _R),
        (_C, 0, _R),
    )
    image = _transformed(polynomial)
    image_kernel = sp.integrate(
        image.subs(_X, _C + _R) * image.subs(_X, _C - _R),
        (_C, 0, _R),
    )
    return sp.expand(
        sp.diff(kernel, _R, 4)
        - 2 * sp.diff(kernel, _R, 2)
        + kernel
        - image_kernel
    )


def _trace_endpoint(polynomial: sp.Expr) -> sp.Expr:
    polynomial = sp.sympify(polynomial)
    image = _transformed(polynomial)
    return sp.expand(
        4
        * (
            polynomial.subs(_X, 0) * sp.diff(image, _X).subs(_X, 2 * _R)
            - sp.diff(polynomial, _X).subs(_X, 0) * image.subs(_X, 2 * _R)
        )
    )


def _trace_bilinear(left: sp.Expr, right: sp.Expr) -> sp.Expr:
    return sp.expand(
        (
            _trace_endpoint(left + right)
            - _trace_endpoint(left)
            - _trace_endpoint(right)
        )
        / 2
    )


def endpoint_trace_checks() -> None:
    """Check finite same-parity endpoint traces and signed trace matrices."""
    dx, dy = sp.symbols("dx dy")
    radial_operator = ((dx - dy) ** 2 - 1) ** 2
    product_operator = (4 * dx**2 - 1) * (4 * dy**2 - 1)
    total_derivative = (dx + dy) ** 2 * (
        dx**2 - 6 * dx * dy + dy**2 + 2
    )
    _assert_zero(
        "endpoint-trace interior factorization",
        radial_operator - product_operator - total_derivative,
    )

    even_coefficients = sp.symbols("e0:4")
    odd_coefficients = sp.symbols("o0:4")
    even = sum(even_coefficients[k] * _X ** (2 * k) for k in range(4))
    odd = sum(odd_coefficients[k] * _X ** (2 * k + 1) for k in range(4))
    _assert_zero(
        "generic even sextic endpoint trace",
        _trace_from_definition(even) - _trace_endpoint(even),
    )
    _assert_zero(
        "generic odd septic endpoint trace",
        _trace_from_definition(odd) - _trace_endpoint(odd),
    )

    _assert_zero("base even endpoint trace", _trace_endpoint(sp.Integer(1)))
    _assert_zero("base odd endpoint trace", _trace_endpoint(_X) - 8 * _R)
    _assert_zero(
        "odd endpoint witness",
        _trace_endpoint(_X + _X**3) - 8 * _R * (4 * _R**2 - 23),
    )
    _assert_zero(
        "even endpoint witness",
        _trace_endpoint(1 + 2 * _X**2 + 3 * _X**4)
        - 32 * _R * (71 - 12 * _R**2),
    )

    even_matrix = sp.Matrix(
        [
            [_trace_bilinear(1, 1), _trace_bilinear(1, _X**2)],
            [_trace_bilinear(_X**2, 1), _trace_bilinear(_X**2, _X**2)],
        ]
    )
    _assert_zero("even endpoint matrix 00", even_matrix[0, 0])
    _assert_zero("even endpoint matrix 01", even_matrix[0, 1] + 8 * _R)
    _assert_zero("even endpoint matrix 11", even_matrix[1, 1])
    _assert_zero("even endpoint matrix determinant", even_matrix.det() + 64 * _R**2)

    odd_matrix = sp.Matrix(
        [
            [_trace_bilinear(_X, _X), _trace_bilinear(_X, _X**3)],
            [_trace_bilinear(_X**3, _X), _trace_bilinear(_X**3, _X**3)],
        ]
    )
    _assert_zero("odd endpoint matrix 00", odd_matrix[0, 0] - 8 * _R)
    _assert_zero(
        "odd endpoint matrix 01",
        odd_matrix[0, 1] - 16 * _R * (_R**2 - 6),
    )
    _assert_zero("odd endpoint matrix 11", odd_matrix[1, 1])
    _assert_zero(
        "odd endpoint matrix determinant",
        odd_matrix.det() + 256 * _R**2 * (_R**2 - 6) ** 2,
    )

    q, s, z = sp.symbols("q s z", positive=True)
    even_b_pair = 16 * q * (q + s)
    even_h_pair = 16 * s * (s - q)
    _assert_zero(
        "even base ordered-pair normalization",
        even_b_pair + even_h_pair - 16 * (q**2 + s**2),
    )

    odd_b_pair = 64 * sp.integrate(
        (q - z) * s * (s - z) + (s - z) * q * (q - z),
        (z, 0, q),
    )
    total = s + q
    radial = s - q
    u_x = radial**4 / 3 - total**2 * radial**2 - sp.Rational(2, 3) * total * radial**3
    odd_h_pair = -8 * u_x
    expected_r1_pair = -sp.Rational(32, 3) * (
        q**4 - 6 * q**2 * s**2 + s**4
    )
    _assert_zero(
        "odd base ordered-pair normalization",
        odd_b_pair - odd_h_pair - expected_r1_pair,
    )

    second_moment, fourth_moment = sp.symbols("mu2 mu4")
    integrated_r1 = -sp.Rational(32, 3) * (
        fourth_moment - 3 * second_moment**2
    )
    _assert_zero(
        "odd base moment normalization",
        integrated_r1
        - (32 * second_moment**2 - sp.Rational(32, 3) * fourth_moment),
    )

    left, right = sp.symbols("left right")
    _assert_zero(
        "endpoint rank-two difference of squares",
        (left + right) ** 2 - (left - right) ** 2 - 4 * left * right,
    )


def main() -> None:
    tail_palm_checks()
    radial_and_heat_checks()
    endpoint_trace_checks()
    print(
        "RH-NATIVE-002 exact finite checks passed; analytic, completed-space, "
        "operator-positivity, all-order, and RH conclusions remain unproved."
    )


if __name__ == "__main__":
    main()
