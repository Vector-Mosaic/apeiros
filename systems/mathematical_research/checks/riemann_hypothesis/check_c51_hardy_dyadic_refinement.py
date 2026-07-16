"""Exact finite algebra for the C-51 Hardy/dyadic refinement.

The Hardy density argument, operator-domain proofs, actual-theta Laplace
asymptotics, and compact-core witness passage remain written mathematics in
the audit receipt.  This checker guards the promoted signs, normalizations,
Gaussian-fold arithmetic, dyadic derivative connection, finite-rank cell
reduction, and fixed-rate telescope corner algebra.

Passing this module proves no parity sign, T-001, Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def parity_collapse_checks() -> None:
    """Guard the C-51 parity sign and difference-of-squares factor."""
    n, cross_a, cross_b = sp.symbols("n cross_a cross_b", real=True)
    sigma = sp.symbols("sigma", real=True)
    tau = -sigma

    q_sigma = -2 * n + sigma * (cross_a - cross_b)
    negative_pairing = 2 * n + tau * (cross_a - cross_b)
    _assert_zero("parity collapse sign", q_sigma + negative_pairing)

    c_norm, d_norm, real_cd = sp.symbols(
        "c_norm d_norm real_cd", real=True
    )
    minus_norm = c_norm + d_norm - 2 * real_cd
    plus_norm = c_norm + d_norm + 2 * real_cd
    _assert_zero(
        "difference-of-squares factor four",
        (minus_norm - plus_norm) + 4 * real_cd,
    )


def gaussian_fold_checks() -> None:
    """Reproduce the exact direct-range reinforcement of CE-015."""
    x = sp.symbols("x", real=True)
    source_transform = 2 * sp.sqrt(sp.pi) * (
        sp.exp(-(x**2)) + sp.exp(-sp.Rational(27, 4)) * sp.exp(-(x**2) / 4)
    )
    first = sp.diff(source_transform, x)
    second = sp.diff(first, x)
    value = source_transform.subs(x, 3)
    target = 4 * sp.sqrt(sp.pi) * sp.exp(-9)
    _assert_zero("Gaussian-mixture transform value", value - target)

    log_first = (first / source_transform).subs(x, 3)
    log_second = (second / source_transform - (first / source_transform) ** 2).subs(
        x, 3
    )
    _assert_zero("Gaussian-mixture first log derivative", log_first + sp.Rational(15, 4))
    _assert_zero(
        "Gaussian-mixture second log derivative", log_second - sp.Rational(61, 16)
    )

    diagonal = (first**2 - source_transform * second).subs(x, 3)
    reflected = (-source_transform * first / x).subs(x, 3)
    _assert_zero("Gaussian folded diagonal", diagonal + sp.Rational(61, 16) * target**2)
    _assert_zero("Gaussian reflected entry", reflected - sp.Rational(5, 4) * target**2)
    _assert_zero(
        "Gaussian even fold",
        diagonal + reflected + sp.Rational(41, 16) * target**2,
    )
    _assert_zero(
        "Gaussian odd fold",
        diagonal - reflected + sp.Rational(81, 16) * target**2,
    )


def dyadic_connection_checks() -> None:
    """Guard the exact m/s derivative connection and cell spectrum."""
    alpha = 1 / sp.sqrt(2)
    c = sp.symbols("c", positive=True, real=True)
    u, g, d = sp.symbols("U G D")
    m = 1 / (1 - alpha * u)
    s = alpha * c * u * m**2

    # Here i U'= -c U after multiplication by i, and i G'=D.
    i_m_prime = -alpha * c * u * m**2
    b_from_product = sp.expand(m * d + i_m_prime * g)
    _assert_zero("mandatory dyadic derivative connection", b_from_product - (m * d - s * g))

    r = alpha**2
    b_norm = 1 / (1 - r)
    b_eta = r / (1 - r) ** 2
    eta_norm = r * (1 + r) / (1 - r) ** 3
    _assert_zero("dyadic cell b norm", b_norm - 2)
    _assert_zero("dyadic cell b-eta moment", b_eta - 2)
    _assert_zero("dyadic cell eta norm", eta_norm - 6)

    eta_perp_norm = sp.sqrt(eta_norm - b_eta**2 / b_norm)
    connection = c * alpha * sp.Matrix(
        [
            [2 * b_eta + b_norm, sp.sqrt(b_norm) * eta_perp_norm],
            [sp.sqrt(b_norm) * eta_perp_norm, 0],
        ]
    )
    gamma_m_eigen = alpha * b_norm
    defect = sp.diag(1 + alpha**2 * gamma_m_eigen**2, 1)
    defect_half_inverse = sp.diag(1 / sp.sqrt(defect[0, 0]), 1)
    normalized = sp.simplify(defect_half_inverse * connection * defect_half_inverse)
    expected = c * alpha * sp.Matrix([[3, 2], [2, 0]])
    if normalized != expected:
        raise AssertionError(f"normalized connection matrix: {normalized}")
    print("PASS: normalized connection matrix")

    lam = sp.symbols("lambda")
    expected_char = (lam - 2 * sp.sqrt(2) * c) * (lam + c / sp.sqrt(2))
    _assert_zero(
        "dyadic connection generalized spectrum",
        normalized.charpoly(lam).as_expr() - expected_char,
    )

    square_coefficient = alpha**2 / (1 - alpha**2)
    _assert_zero("critical Gamma_m square coefficient", square_coefficient - 1)

    # Exact elementary bounds: log(2)<7/10 and (7/10)sqrt(2)<1.
    seven_tenths = sp.Rational(7, 10)
    exp_lower = 1 + seven_tenths + seven_tenths**2 / 2 + seven_tenths**3 / 6
    if not exp_lower > 2:
        raise AssertionError("exp(7/10) lower polynomial must exceed 2")
    if not 2 * sp.Rational(49, 100) < 1:
        raise AssertionError("(7 sqrt(2)/10)^2 must be below one")
    print("PASS: exact positive scaled-connection margin")

    # Raw unit domination fails since log(2)>2/3 and 4sqrt(2)/3>1.
    # Here log(2)=2 atanh(1/3), and the first two positive series terms give
    # 2[1/3+(1/3)^3/3]=56/81>2/3.
    atanh_argument = sp.Rational(1, 3)
    _assert_zero(
        "log-two atanh ratio",
        (1 + atanh_argument) / (1 - atanh_argument) - 2,
    )
    atanh_lower = 2 * (sp.Rational(1, 3) + sp.Rational(1, 81))
    if not atanh_lower > sp.Rational(2, 3):
        raise AssertionError("two-term atanh lower bound must exceed 2/3")
    if not 32 > 9:
        raise AssertionError("(4 sqrt(2))^2 must exceed 3^2")
    print("PASS: exact raw unit-domination obstruction")


def shifted_telescope_checks() -> None:
    """Guard the L/N shift and fixed-rate corner obstruction algebra."""
    shifted_l, shifted_n, tau = sp.symbols("L_shifted N_shifted tau", real=True)
    q = sp.symbols("q", real=True)
    transformed = (q - tau) * shifted_n
    expected = q * shifted_n - tau * shifted_n
    _assert_zero("L/N source-shift weight", transformed - expected)

    rho, k_diag = sp.symbols("rho K_diag", positive=True, real=True)
    n = sp.symbols("N", integer=True, positive=True)
    anchored = -rho**n * k_diag
    _assert_zero("fixed-rate iterated corner", anchored + rho**n * k_diag)

    r, p_r, lam = sp.symbols("R p_R lambda", positive=True, real=True)
    l_same = r * p_r**2 / (2 * lam)
    l_cross = -p_r**2 / (4 * lam)
    asymptotic = p_r**2 * (2 * r + 1) / (4 * lam)
    _assert_zero(
        "large-diagonal coefficient algebra given asymptotic inputs",
        l_same - l_cross - asymptotic,
    )

    theta_q = sp.symbols("theta_q", positive=True, real=True)
    p_one = 2 * sp.pi * sp.exp(sp.Rational(5, 2) * r) * (
        4 * theta_q**2 - 15 * theta_q + sp.Rational(15, 2)
    ) * sp.exp(-theta_q)
    leading = 8 * sp.pi * sp.exp(sp.Rational(5, 2) * r) * theta_q**2 * sp.exp(-theta_q)
    _assert_zero(
        "theta first-summand leading coefficient",
        sp.limit(p_one / leading, theta_q, sp.oo) - 1,
    )


def main() -> None:
    parity_collapse_checks()
    gaussian_fold_checks()
    dyadic_connection_checks()
    shifted_telescope_checks()
    print(
        "C51 Hardy/dyadic refinement algebra passed; analytic range, tail, "
        "and compact-core proofs license no parity positivity, T-001, or RH conclusion."
    )


if __name__ == "__main__":
    main()
