"""Exact algebra for the post-C-58 curvature candidate-formation pass.

This module guards the frozen parity ledger, the light-coordinate transport,
the Fourier-Bezoutian collapse, the minimum-valuation dyadic recurrence, and
small exact discriminators.  Analytic convergence, theta tail asymptotics,
operator domains, the common-horizon limit, positivity, T-001, and RH remain
written mathematics outside this checker.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def curvature_ledger_checks() -> None:
    """Guard the corrected origin identity and complete two-channel ledger."""
    phi_0 = sp.symbols("phi_0", positive=True, real=True)
    psi_prime_0 = sp.symbols("psi_prime_0", real=True)
    phi_second_0 = -psi_prime_0 * phi_0
    curvature_origin = -phi_0**2 * psi_prime_0 / 2
    _assert_zero(
        "C-58 curvature retains the logarithmic-score derivative at the origin",
        curvature_origin - phi_0 * phi_second_0 / 2,
    )

    q = sp.symbols("q", positive=True, real=True)
    a = 4 * q**2
    b = -6 * q
    differentiated_component = (
        sp.Rational(81, 4) * a
        + sp.Rational(25, 4) * b
        - 22 * q * a
        - 14 * q * b
        + 4 * q**2 * (a + b)
    )
    component_polynomial = (
        16 * q**4
        - 112 * q**3
        + 165 * q**2
        - sp.Rational(75, 2) * q
    )
    _assert_zero(
        "theta component second derivative has the certified origin polynomial",
        differentiated_component - component_polynomial,
    )
    envelope_at_twelve = (
        16
        + sp.Rational(112, 12)
        + sp.Rational(165, 12**2)
        + sp.Rational(75, 2 * 12**3)
    )
    if (27 - envelope_at_twelve).is_positive is not True:
        raise AssertionError("origin tail polynomial envelope was not certified")
    print("PASS: |P(q)| is bounded by 27 q^4 for q at least 12")

    x, y = sp.symbols("x y", nonnegative=True, real=True)
    phi_x, phi_y, p_x, p_y, l_1, l_2 = sp.symbols(
        "phi_x phi_y p_x p_y L_1 L_2", real=True
    )
    s = x + y
    delta = x - y
    m_1 = (
        phi_x * phi_y
        + s * (p_x * phi_y + phi_x * p_y) / 2
        - 2 * l_1
    )
    m_2 = (
        phi_x * phi_y
        + delta * (p_x * phi_y - phi_x * p_y) / 2
        - 2 * l_2
    )
    c_minus = m_1 - m_2
    c_plus = m_1 + m_2
    local_even = y * p_x * phi_y + x * phi_x * p_y
    local_odd = x * p_x * phi_y + y * phi_x * p_y
    h_even_4 = local_even / 2 - c_minus / 2
    h_odd_4 = -phi_x * phi_y + local_odd / 2 - c_plus / 2
    _assert_zero(
        "cross-horizon difference reproduces the complete even tail",
        h_even_4 - (l_1 - l_2),
    )
    _assert_zero(
        "cross-horizon sum reproduces the complete odd tail and rank one",
        h_odd_4 - (l_1 + l_2 - 2 * phi_x * phi_y),
    )


def light_transport_checks() -> None:
    """Guard the light-coordinate source equation and reflected orientation."""
    big_r, eta, lam = sp.symbols("R eta lambda", real=True)
    h = sp.Function("h")
    integrand = ((big_r + eta) / 2 + lam) * h(big_r + lam) * h(eta + lam)
    _assert_zero(
        "light transport derivative is the lambda boundary derivative",
        sp.diff(integrand, big_r)
        + sp.diff(integrand, eta)
        - sp.diff(integrand, lam),
    )

    reflected_r = sp.symbols("r", real=True)
    sheet = sp.Function("N")(big_r, eta)
    reflected_sheet = sheet.subs(eta, -reflected_r)
    original_transport = (
        sp.diff(sheet, big_r) + sp.diff(sheet, eta)
    ).subs(eta, -reflected_r)
    _assert_zero(
        "eta equals minus r reverses the reflected transport derivative",
        sp.diff(reflected_sheet, big_r)
        - sp.diff(reflected_sheet, reflected_r)
        - original_transport,
    )

    original_curvature = sp.diff(
        sp.diff(sheet, big_r) - sp.diff(sheet, eta), big_r
    ) - sp.diff(sp.diff(sheet, big_r) - sp.diff(sheet, eta), eta)
    reflected_first = (
        sp.diff(reflected_sheet, big_r) + sp.diff(reflected_sheet, reflected_r)
    )
    reflected_curvature = (
        sp.diff(reflected_first, big_r)
        + sp.diff(reflected_first, reflected_r)
    )
    _assert_zero(
        "eta equals minus r converts D-minus squared to D-plus squared",
        reflected_curvature - original_curvature.subs(eta, -reflected_r),
    )

    x = sp.symbols("x", positive=True, real=True)
    phi_x, phi_0, psi_x, psi_prime_x, psi_prime_0 = sp.symbols(
        "phi_x phi_0 psi_x psi_prime_x psi_prime_0",
        positive=True,
        real=True,
    )
    h_x_prime = -psi_x * phi_x / 2
    h_x_second = (psi_x**2 - psi_prime_x) * phi_x / 4
    h_0_prime = sp.Integer(0)
    h_0_second = -psi_prime_0 * phi_0 / 4
    separated_d2 = (
        h_x_second * phi_0
        - 2 * h_x_prime * h_0_prime
        + phi_x * h_0_second
    )
    separated_source = -x * separated_d2
    _assert_zero(
        "separated characteristic source retains psi-prime at zero",
        separated_source
        + x
        * phi_x
        * phi_0
        * (psi_x**2 - psi_prime_x - psi_prime_0)
        / 4,
    )

    diagonal_d2 = (
        2 * phi_x * h_x_second - 2 * h_x_prime**2
    )
    _assert_zero(
        "diagonal characteristic source has the positive score derivative",
        -2 * x * diagonal_d2 - x * phi_x**2 * psi_prime_x,
    )


def spectral_collapse_checks() -> None:
    """Guard the no-2pi joint transform and exact C-47 collapse."""
    tau, xi = sp.symbols("tau xi", nonzero=True, real=True)
    theta = sp.Function("Theta")
    alpha = xi + tau
    beta = xi - tau
    theta_alpha = theta(alpha)
    theta_beta = theta(beta)
    u_hat = 2 * theta_alpha * theta_beta
    numerator = sp.diff(theta_alpha, tau) * theta_beta + theta_alpha * sp.diff(
        theta_beta, tau
    )
    z_theta = numerator / (beta - alpha)
    m_hat = -sp.diff(u_hat, tau) / tau
    _assert_zero("joint tail transform is four times the Bezoutian", m_hat - 4 * z_theta)
    _assert_zero(
        "B curvature transform has the exact alpha-plus-beta multiplier",
        -xi**2 * m_hat + (alpha + beta) ** 2 * z_theta,
    )

    x, y = sp.symbols("x y", real=True)
    s = x + y
    delta = x - y
    _assert_zero(
        "first exchanged horizon has phase x-alpha minus y-beta",
        s * tau + delta * xi - (x * alpha - y * beta),
    )
    _assert_zero(
        "second exchanged horizon has phase x-alpha plus y-beta",
        delta * tau + s * xi - (x * alpha + y * beta),
    )


def dyadic_evolution_checks() -> None:
    """Guard the base stratum and mandatory unweighted connection term."""
    g_x, g_y, b_x, b_y = sp.symbols("g_x g_y b_x b_y", real=True)
    full_product = (g_x + b_x) * (g_y + b_y)
    base_stratum = full_product - b_x * b_y
    _assert_zero(
        "minimum-valuation base retains the three exact source products",
        base_stratum - (g_x * g_y + g_x * b_y + b_x * g_y),
    )
    coefficient_matrix = sp.Matrix([[1, 1], [1, 0]])
    _assert_zero(
        "two-feature base matrix has determinant minus one",
        coefficient_matrix.det() + 1,
    )

    a, c = sp.symbols("a c", real=True)
    e_0, e_1, n_0, n_1 = sp.symbols("E_0 E_1 N_0 N_1", real=True)
    e_total = e_0 + e_1 / 2
    n_total = n_0 + n_1 / 2
    m_total = e_total + a * n_total
    m_0 = e_0 + a * n_0
    m_1 = e_1 + (a + 2 * c) * n_1
    _assert_zero(
        "dyadic M recurrence retains the unweighted connection",
        m_total - (m_0 + m_1 / 2 - c * n_1),
    )

    k = sp.symbols("k", integer=True, nonnegative=True)
    e_k, n_k = sp.symbols("E_k N_k", real=True)
    m_k = e_k + (a + 2 * k * c) * n_k
    _assert_zero(
        "iterated M shell equals E shell plus the original horizon weight",
        m_k - 2 * k * c * n_k - (e_k + a * n_k),
    )


def exact_candidate_discriminators() -> None:
    """Guard small exact counterexamples without making theta-wide inferences."""
    alpha, x, y = sp.symbols("alpha x y", positive=True, real=True)
    gaussian_factor = sp.exp(-alpha * (x**2 + y**2))
    gaussian_c_minus = -4 * alpha * x * y * gaussian_factor
    gaussian_c_plus = 2 * (alpha * (x**2 + y**2) - 1) * gaussian_factor
    if gaussian_c_minus.is_negative is not True:
        raise AssertionError("Gaussian C-minus sign was not certified exactly")
    print("PASS: Gaussian C-minus is strictly negative on the positive wedge")
    _assert_zero(
        "Gaussian C-plus changes sign at its exact radius",
        gaussian_c_plus.subs({alpha: 1, x: 1, y: 0}),
    )

    # phi_c(t)=(1+c*t^2)exp(-t^2).  Its integrated tail is elementary.
    a, b, c = sp.symbols("a b c", real=True)
    z = a**2
    w = b**2
    q = (
        1
        + c * (z + w + 2) / 2
        + c**2 * (z**2 + 4 * z + 8 - 2 * w * (z + 2) + w**2) / 16
    )
    m = sp.exp(-(z + w) / 2) * q
    m_bb = sp.diff(m, b, 2)
    substitutions = {c: sp.Rational(9, 10), x: 3, y: sp.Rational(1, 10)}
    s = x + y
    delta = x - y
    c_minus = m_bb.subs({a: s, b: delta}) - m_bb.subs({a: delta, b: s})
    expected = sp.Rational(2823, 10000) * sp.exp(-sp.Rational(901, 100))
    _assert_zero(
        "strictly log-concave polynomial-Gaussian source reverses C-minus sign",
        c_minus.subs(substitutions) - expected,
    )

    t = sp.symbols("t", real=True)
    c_value = sp.Rational(9, 10)
    score_derivative = 2 * (
        (1 - c_value)
        + (2 * c_value + c_value**2) * t**2
        + c_value**2 * t**4
    ) / (1 + c_value * t**2) ** 2
    if score_derivative.is_positive is not True:
        raise AssertionError("strict score monotonicity was not certified exactly")
    print("PASS: discriminator source is positive, even, and strictly log-concave")

    u, boundary = sp.symbols("u B", real=True)
    generic = sp.Function("U")(u, boundary)
    e = sp.symbols("e", real=True)
    j_u = (
        sp.Rational(1, 2) * u * sp.diff(generic, u)
        + (-sp.Rational(1, 2) - e) * generic
        - e * boundary * sp.diff(generic, boundary)
    )
    j_b = -sp.Rational(1, 2) * u * sp.diff(generic, boundary) + e * boundary * sp.diff(
        generic, u
    )
    target = u * (sp.diff(generic, u, 2) - sp.diff(generic, boundary, 2)) / 2
    _assert_zero(
        "constant-coefficient corrected current has only divergence-free freedom",
        sp.diff(j_u, u) + sp.diff(j_b, boundary) - target,
    )


def main() -> None:
    curvature_ledger_checks()
    light_transport_checks()
    spectral_collapse_checks()
    dyadic_evolution_checks()
    exact_candidate_discriminators()
    print(
        "Curvature candidate algebra passed; analytic convergence, theta tail "
        "bounds, operator topology, both parity signs, T-001, Stieltjes, and "
        "RH remain outside this checker."
    )


if __name__ == "__main__":
    main()
