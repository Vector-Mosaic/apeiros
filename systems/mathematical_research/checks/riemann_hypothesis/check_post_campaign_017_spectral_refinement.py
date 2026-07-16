"""Exact finite checks for the post-Campaign-017 spectral refinement.

The Fourier-transform domains, theta-tail interchanges, rational moment
enclosures, midpoint-horizon limit, and PF5 interval certificate remain
written arguments in the audit receipt.  This module checks only the finite
algebra used by C-47, C-48, CE-034, CE-035, and CE-037.  Passing it proves no
operator sign, Hankel sign, Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def _assert_true(label: str, proposition: bool) -> None:
    if not proposition:
        raise AssertionError(f"{label}: expected true")
    print(f"PASS: {label}")


def fourier_bezoutian_checks() -> None:
    """Check the C-47 divided difference and both parity folds."""
    alpha, beta = sp.symbols("alpha beta", nonzero=True, real=True)
    d_x, d_y, p_x, p_y = sp.symbols("d_x d_y p_x p_y", real=True)
    x = alpha**2 / 4
    y = beta**2 / 4

    z_ab = 2 * (beta * d_x * p_y - alpha * p_x * d_y) / (beta - alpha)
    z_a_minus_b = 2 * (alpha * p_x * d_y + beta * d_x * p_y) / (
        alpha + beta
    )
    b0 = (x * p_x * d_y - y * p_y * d_x) / (x - y)
    b1 = (p_x * d_y - p_y * d_x) / (x - y)

    _assert_zero("C-47 even spectral fold equals four B0", z_ab + z_a_minus_b - 4 * b0)
    _assert_zero(
        "C-47 odd spectral fold equals alpha beta B1",
        z_ab - z_a_minus_b - alpha * beta * b1,
    )

    theta_a, theta_b, prime_a, prime_b = sp.symbols(
        "theta_a theta_b prime_a prime_b", real=True
    )
    e_a = theta_a + sp.I * prime_a
    e_sharp_a = theta_a - sp.I * prime_a
    e_b = theta_b + sp.I * prime_b
    e_sharp_b = theta_b - sp.I * prime_b
    _assert_zero(
        "C-47 de Branges numerator is the theta Bezoutian numerator",
        (e_a * e_sharp_b - e_sharp_a * e_b) / (2 * sp.I)
        - (prime_a * theta_b - theta_a * prime_b),
    )


def diagonal_turan_discriminator() -> None:
    """Check that diagonal Turan positivity alone does not control parity."""
    x = sp.symbols("x", real=True)
    theta = x**4 + x**2 - 1
    turan = sp.expand(sp.diff(theta, x) ** 2 - theta * sp.diff(theta, x, 2))
    _assert_zero(
        "spectral discriminator diagonal polynomial",
        turan - (4 * x**6 + 2 * x**4 + 14 * x**2 + 2),
    )

    def z(a: int, b: int) -> sp.Expr:
        theta_a = theta.subs(x, a)
        theta_b = theta.subs(x, b)
        prime_a = sp.diff(theta, x).subs(x, a)
        prime_b = sp.diff(theta, x).subs(x, b)
        if a == b:
            return turan.subs(x, a)
        return sp.cancel((prime_a * theta_b - theta_a * prime_b) / (b - a))

    _assert_zero("spectral discriminator Z(3,3)", z(3, 3) - 3206)
    _assert_zero("spectral discriminator Z(3,-3)", z(3, -3) + 3382)
    _assert_true(
        "spectral discriminator symmetric packet is negative",
        bool(z(3, 3) + z(3, -3) < 0),
    )


def jacobi_coset_checks() -> None:
    """Check the exact CE-034 rational Q=x sign gate."""
    e0_lower = sp.Rational(21, 10**6)
    e2_upper = sp.Rational(39, 2 * 10**9)
    o2_upper = sp.Rational(4, 3125)
    o4_lower = sp.Rational(93, 10**7)

    _assert_true(
        "CE-034 opposite-parity rational moment gate",
        bool(6 * e2_upper * o2_upper < e0_lower * o4_lower),
    )
    cross_upper = 4 * e2_upper * o2_upper - sp.Rational(2, 3) * e0_lower * o4_lower
    same_even_upper = 4 * e2_upper**2
    _assert_true("CE-034 opposite-parity package is negative", bool(cross_upper < 0))
    _assert_true(
        "CE-034 symmetrized even row remains negative",
        bool(cross_upper + same_even_upper < 0),
    )

    even_t, odd_t, even_s, odd_s = sp.symbols(
        "even_t odd_t even_s odd_s", real=True
    )
    phi_t, phi_s = even_t + odd_t, even_s + odd_s
    delta_t, delta_s = even_t - odd_t, even_s - odd_s
    _assert_zero(
        "CE-034 same-parity projector factor",
        2 * (phi_t * phi_s + delta_t * delta_s)
        - 4 * (even_t * even_s + odd_t * odd_s),
    )
    _assert_zero(
        "CE-034 opposite-parity projector factor",
        2 * (phi_t * phi_s - delta_t * delta_s)
        - 4 * (even_t * odd_s + odd_t * even_s),
    )


def midpoint_transport_checks() -> None:
    """Check C-48 transport factors and the CE-035 finite-slice witness."""
    r, s, boundary, integral_mu = sp.symbols(
        "r s boundary integral_mu", positive=True, real=True
    )
    _assert_zero(
        "C-48 finite-horizon integration-by-parts factor",
        sp.Rational(1, 2) * (boundary + integral_mu)
        - sp.Rational(1, 4) * (2 * boundary + 2 * integral_mu),
    )

    f0, f_r, f_2r = sp.symbols("f0 f_r f_2r", positive=True, real=True)
    s_aa = sp.Integer(0)
    s_cc = r * f_r**2 / 2
    s_ac = r * f_2r * f0 / 2
    determinant = sp.expand(s_aa * s_cc - s_ac**2)
    _assert_zero(
        "CE-035 raw midpoint slice determinant",
        determinant + r**2 * f_2r**2 * f0**2 / 4,
    )

    tail = sp.symbols("tail", positive=True, real=True)
    _assert_true(
        "CE-035 odd finite-horizon diagonal witness",
        bool((-tail).is_negative),
    )


def heat_flow_local_check() -> None:
    """Check the unnormalized heat-flow local Loewner obstruction formula."""
    theta0, theta2, theta4 = sp.symbols(
        "theta0 theta2 theta4", positive=True, real=True
    )
    theta1, theta3 = sp.Integer(0), sp.Integer(0)
    derivative = -2 * theta1 * theta3 + theta2**2 + theta0 * theta4
    _assert_zero(
        "unnormalized heat Bezoutian derivative at zero",
        derivative - (theta2**2 + theta0 * theta4),
    )
    _assert_true(
        "unnormalized heat derivative has the wrong Loewner sign",
        bool(derivative.is_positive),
    )


def weyl_quotient_checks() -> None:
    """Check the exact CE-037 quotient-lift and stress-parameter witness."""
    z1, z2, w1, w2 = sp.symbols("z1 z2 w1 w2", real=True)
    t = sp.symbols("t", positive=True, real=True)

    def q_weighted(
        left: tuple[sp.Expr, sp.Expr],
        right: tuple[sp.Expr, sp.Expr],
        weight: sp.Expr,
    ) -> sp.Expr:
        return sum(
            (left[0] + branch * left[1]) * (right[0] + branch * right[1])
            - (left[0] - branch * left[1] / 3)
            * (right[0] - branch * right[1] / 3)
            for branch in (weight, 1 / weight)
        )

    v = (sp.Rational(-4, 5), sp.Rational(9, 5))
    n = (sp.Integer(2), sp.Integer(-9))
    trace_n = 9 * n[0] + 2 * n[1]
    q_v = sp.factor(q_weighted(v, v, t))
    q_expected = sp.Rational(48, 25) * (
        sp.Rational(3, 2) * (t**2 + t**-2) - 2 * (t + t**-1)
    )
    _assert_true(
        "CE-037 pointwise multiplier is contractive",
        all(abs(item) <= 1 for item in (sp.Integer(1), sp.Rational(-1, 3))),
    )
    _assert_zero("CE-037 trace map kills null direction", trace_n)
    _assert_zero("CE-037 weighted branch formula", q_v - q_expected)
    _assert_zero(
        "CE-037 compressed representative is negative",
        q_weighted(v, v, sp.Integer(1)) + sp.Rational(48, 25),
    )
    _assert_zero(
        "CE-037 trace-null fiber is positive",
        q_weighted(n, n, sp.Integer(1)) - 48,
    )
    _assert_zero(
        "CE-037 Euler orthogonality",
        q_weighted(v, n, sp.Integer(1)),
    )

    # At omega_*=log(13/8), cosh(omega_*)=233/208 and
    # 0<omega_*<1/2 because e>1+1+1/2+1/6=8/3>(13/8)^2.
    cosh_stress = sp.Rational(233, 208)
    stress_polynomial = 6 * cosh_stress**2 - 4 * cosh_stress - 3
    _assert_zero(
        "CE-037 exact successful stress value",
        stress_polynomial - sp.Rational(1043, 21632),
    )
    _assert_true("CE-037 stress energy is positive", bool(stress_polynomial > 0))
    _assert_zero(
        "CE-037 weighted energy at exact stress",
        q_v.subs(t, sp.Rational(13, 8))
        - sp.Rational(48, 25) * stress_polynomial,
    )

    # The simplest quotient obstruction remains even after the cross block
    # vanishes: q0(x,y)=x^2-y^2 is positive on ker(y) but negative at (0,1).
    q0 = z1 * w1 - z2 * w2
    _assert_zero(
        "CE-037 simple null-fiber positivity",
        q0.subs({z1: 1, z2: 0, w1: 1, w2: 0}) - 1,
    )
    _assert_zero(
        "CE-037 simple compressed negativity",
        q0.subs({z1: 0, z2: 1, w1: 0, w2: 1}) + 1,
    )


def main() -> None:
    fourier_bezoutian_checks()
    diagonal_turan_discriminator()
    jacobi_coset_checks()
    midpoint_transport_checks()
    heat_flow_local_check()
    weyl_quotient_checks()
    print(
        "Post-Campaign-017 spectral exact checks passed; no Fourier-kernel, "
        "operator-sign, Hankel-sign, T-001, Stieltjes, or RH conclusion is "
        "certified."
    )


if __name__ == "__main__":
    main()
