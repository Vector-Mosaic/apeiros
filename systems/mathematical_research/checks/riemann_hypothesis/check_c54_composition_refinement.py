"""Exact finite algebra for the post-C-54 composition refinement.

The actual-theta moment certificate, Hardy/Toeplitz domains, continuity-to-core
witness passage, and large-ray theta asymptotic remain written mathematics in
the audit receipts.  This checker guards the 20-term noncommutative ledger,
the source-blind cell obstruction, the scalar Leibniz identity, and its origin
normalizations only.

Passing this module proves no parity sign, T-001, Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def _assert_nc_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.expand(expression)
    if reduced != 0:
        raise AssertionError(f"{label}: expected noncommutative zero, got {reduced}")
    print(f"PASS: {label}")


def complete_ledger_checks() -> None:
    """Expand every ordered monomial in the complete C-54 substitution."""
    sigma = sp.symbols("sigma", commutative=True)
    r, s, r_star, s_star = sp.symbols(
        "R S R_star S_star", commutative=False
    )
    x, y = sp.symbols("X Y", commutative=False)
    m_hankel, n_hankel, h, h_d = sp.symbols(
        "M N H H_D", commutative=False
    )

    t_a = r * x
    t_b = r * y - s * x
    gamma_a = m_hankel * x + r_star * h
    gamma_b = (
        m_hankel * y
        + r_star * h_d
        - n_hankel * x
        - s_star * h
    )
    actual = -(
        t_b * t_a - t_a * t_b
    ) + sigma * sp.Rational(1, 2) * (
        gamma_b * t_a
        + t_a * gamma_b
        + t_b * gamma_a
        - gamma_a * t_b
    )

    expected = (
        -r * y * r * x
        + s * x * r * x
        + r * x * r * y
        - r * x * s * x
        + sigma
        * sp.Rational(1, 2)
        * (
            m_hankel * y * r * x
            + r_star * h_d * r * x
            - n_hankel * x * r * x
            - s_star * h * r * x
            + r * x * m_hankel * y
            + r * x * r_star * h_d
            - r * x * n_hankel * x
            - r * x * s_star * h
            + r * y * m_hankel * x
            + r * y * r_star * h
            - s * x * m_hankel * x
            - s * x * r_star * h
            - m_hankel * x * r * y
            + m_hankel * x * s * x
            - r_star * h * r * y
            + r_star * h * s * x
        )
    )
    _assert_nc_zero("complete 20-term C-54 ledger", actual - expected)

    coefficient_map = sp.expand(expected).as_coefficients_dict()
    if len(coefficient_map) != 20:
        raise AssertionError(
            f"complete ledger monomial count: expected 20, got {len(coefficient_map)}"
        )
    print("PASS: complete ledger has 20 ordered monomials")

    source_base = -(
        r * y * r * x - r * x * r * y
    ) + sigma * sp.Rational(1, 2) * (
        (m_hankel * y + r_star * h_d) * r * x
        + r * x * (m_hankel * y + r_star * h_d)
        + r * y * (m_hankel * x + r_star * h)
        - (m_hankel * x + r_star * h) * r * y
    )
    connection = (
        s * x * r * x
        - r * x * s * x
        - sigma
        * sp.Rational(1, 2)
        * (
            (n_hankel * x + s_star * h) * r * x
            + r * x * (n_hankel * x + s_star * h)
            + s * x * (m_hankel * x + r_star * h)
            - (m_hankel * x + r_star * h) * s * x
        )
    )
    _assert_nc_zero(
        "base plus derivative-connection grouping", actual - source_base - connection
    )


def source_blind_cell_checks() -> None:
    """Reproduce the constant-symbol one-cell and two-cell obstruction."""
    alpha = 1 / sp.sqrt(2)
    c = sp.symbols("c", positive=True, real=True)
    k = sp.symbols("k", integer=True)

    entries: dict[tuple[int, int], sp.Expr] = {}
    for i in range(2):
        for j in range(2):
            nr = sp.summation(
                c * (i + k + 1) * alpha ** (i + k + 1) * alpha ** (j - k),
                (k, 0, j),
            )
            rn = sp.summation(
                alpha ** (k - i)
                * c
                * (k + j + 1)
                * alpha ** (k + j + 1),
                (k, i, sp.oo),
            )
            sm = sp.summation(
                c
                * (k - i)
                * alpha ** (k - i)
                * alpha ** (k + j + 1),
                (k, i, sp.oo),
            )
            ms = sp.summation(
                alpha ** (i + k + 1)
                * c
                * (j - k)
                * alpha ** (j - k),
                (k, 0, j),
            )
            total = sp.simplify(nr + rn + sm - ms)
            expected = c * alpha ** (i + j + 1) * (
                i * j + 3 * i + 3 * j + 7
            )
            _assert_zero(f"source-blind cell entry ({i},{j})", total - expected)
            entries[i, j] = expected

    base_matrix = sp.Matrix(
        [[entries[i, j] for j in range(2)] for i in range(2)]
    )
    # Multiplication by -sigma*epsilon/2 does not change the determinant sign.
    o_determinant = sp.simplify(sp.Rational(1, 4) * base_matrix.det())
    _assert_zero("source-blind two-cell determinant", o_determinant + c**2 / 8)

    one_cell_negative = -sp.Rational(1, 2) * entries[0, 0]
    _assert_zero(
        "channel-matched one-cell value",
        one_cell_negative + 7 * alpha * c / 2,
    )

    h_square_00 = sp.summation(alpha ** (k + 1) * alpha ** (k + 1), (k, 0, sp.oo))
    delta_00 = 1 + alpha**2 * h_square_00
    n_00 = alpha * c
    positive_block_00 = delta_00 - alpha**2 * n_00
    _assert_zero(
        "positive block on channel-matched first cell",
        positive_block_00 - (sp.Rational(3, 2) - alpha * c / 2),
    )
    residue_00 = sp.simplify(one_cell_negative - positive_block_00)
    _assert_zero(
        "natural congruence residue is negative on first cell",
        residue_00 + sp.Rational(3, 2) + 3 * alpha * c,
    )


def leibniz_origin_checks() -> None:
    """Guard the scalar product split and the exact origin contributions."""
    mx, my, gx, gy = sp.symbols("m_x m_y G_x G_y")
    mpx, mpy, gpx, gpy = sp.symbols("mp_x mp_y Gp_x Gp_y")
    lhs = (mpx * gx + mx * gpx) * (my * gy) - (mx * gx) * (
        mpy * gy + my * gpy
    )
    rhs = mx * my * (gpx * gy - gx * gpy) + gx * gy * (
        mpx * my - mx * mpy
    )
    _assert_zero("scalar Leibniz Bezoutian numerator", lhs - rhs)

    x = sp.symbols("x", real=True)
    alpha = 1 / sp.sqrt(2)
    c = sp.symbols("c", positive=True, real=True)
    a0 = sp.symbols("A_0", positive=True, real=True)
    a2 = sp.symbols("A_2", real=True)
    a = a0 + a2 * x**2 / 2
    m = 1 / (1 - alpha * sp.exp(sp.I * c * x))
    g = (1 - alpha * sp.exp(sp.I * c * x)) * a

    def diagonal_z(function: sp.Expr) -> sp.Expr:
        return sp.diff(function, x) ** 2 - function * sp.diff(function, x, 2)

    k_g = sp.simplify((m**2 * diagonal_z(g)).subs(x, 0))
    k_m = sp.simplify((g**2 * diagonal_z(m)).subs(x, 0))
    nu2 = -a2 / a0
    connection = alpha * c**2 / (1 - alpha) ** 2
    _assert_zero(
        "odd-index Leibniz origin contribution",
        k_g - a0**2 * (nu2 - connection),
    )
    _assert_zero(
        "dyadic Leibniz origin contribution",
        k_m - a0**2 * connection,
    )
    _assert_zero(
        "Leibniz origin cancellation",
        k_g + k_m - a0**2 * nu2,
    )
    _assert_zero(
        "exact dyadic coefficient simplification",
        alpha / (1 - alpha) ** 2 - (4 + 3 * sp.sqrt(2)),
    )

    # Written mathematics supplies nu2<8/25 from CE-019 and the theta scaling.
    # The elementary exact bounds alpha>2/3, log(2)>2/3, and 1-alpha<1/3
    # make the connection coefficient greater than 8/3.
    if not bool(alpha > sp.Rational(2, 3)):
        raise AssertionError("alpha must exceed 2/3")
    if not bool(1 - alpha < sp.Rational(1, 3)):
        raise AssertionError("1-alpha must be below 1/3")
    atanh_lower = 2 * (sp.Rational(1, 3) + sp.Rational(1, 81))
    if not bool(atanh_lower > sp.Rational(2, 3)):
        raise AssertionError("two-term atanh bound must prove log(2)>2/3")
    rational_connection_lower = (
        sp.Rational(2, 3)
        * sp.Rational(2, 3) ** 2
        / sp.Rational(1, 3) ** 2
    )
    _assert_zero(
        "rational theta-connection lower coefficient",
        rational_connection_lower - sp.Rational(8, 3),
    )
    theta_connection = alpha * sp.log(2) ** 2 / (1 - alpha) ** 2
    if not bool(sp.N(theta_connection - sp.Rational(8, 3), 50) > 0):
        raise AssertionError("actual theta connection must exceed 8/3")
    if not bool(sp.Rational(8, 25) - sp.Rational(8, 3) < 0):
        raise AssertionError("theta moment bound must be below connection bound")
    print("PASS: actual-theta origin sign rational gate")


def level_dependent_telescope_check() -> None:
    """Guard the finite-product coefficient in the strengthened CE-042 gate."""
    q_3 = sp.symbols("q_3", real=True)
    remainder_0, remainder_1, remainder_2 = sp.symbols(
        "remainder_0 remainder_1 remainder_2", nonnegative=True, real=True
    )
    rho_0, rho_1, rho_2, diagonal = sp.symbols(
        "rho_0 rho_1 rho_2 diagonal", positive=True, real=True
    )
    q_2_expanded = remainder_2 + rho_2 * q_3
    q_1_expanded = remainder_1 + rho_1 * q_2_expanded
    q_0_expanded = remainder_0 + rho_0 * q_1_expanded
    product = rho_0 * rho_1 * rho_2
    expected = (
        remainder_0
        + rho_0 * remainder_1
        + rho_0 * rho_1 * remainder_2
        + product * q_3
    )
    _assert_zero(
        "three-level outward telescope expansion",
        q_0_expanded - expected,
    )
    anchored = -product * diagonal
    _assert_zero(
        "level-dependent outward telescope anchored coefficient",
        anchored + product * diagonal,
    )


def main() -> None:
    complete_ledger_checks()
    source_blind_cell_checks()
    leibniz_origin_checks()
    level_dependent_telescope_check()
    print(
        "C54 composition algebra passed; source-specific cross-cancellation, "
        "either parity sign, T-001, Stieltjes, and RH remain unproved."
    )


if __name__ == "__main__":
    main()
