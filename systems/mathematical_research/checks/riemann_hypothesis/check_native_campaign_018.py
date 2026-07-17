"""Exact finite algebra promoted from RH-NATIVE-018.

This checker guards the regulated source polarization, shifted moment state,
ordered connection, finite-horizon boundary-strip identity, and valuation-tail
factor.  The analytic topology, any mixed-source physical-form bridge, either
parity sign, T-001, the Stieltjes bridge, and RH remain written mathematics
outside this finite symbolic check.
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
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def operator_polarization_checks() -> None:
    """Guard the direct tensor split and the ordered moment connection."""
    sigma, c = sp.symbols("sigma c", commutative=True)
    a0, a1, b0, b1 = sp.symbols("A0 A1 B0 B1", commutative=False)
    ga0, ga1, gb0, gb1 = sp.symbols(
        "Gamma_A0 Gamma_A1 Gamma_B0 Gamma_B1", commutative=False
    )

    def ordered(left: tuple[sp.Expr, ...], right: tuple[sp.Expr, ...]) -> sp.Expr:
        ai, bi, gai, gbi = left
        aj, bj, gaj, gbj = right
        return (
            -bi * aj
            + ai * bj
            + sigma
            * sp.Rational(1, 2)
            * (gbi * aj + ai * gbj + bi * gaj - gai * bj)
        )

    states = ((a0, b0, ga0, gb0), (a1, b1, ga1, gb1))
    a = a0 + a1
    b = b0 + b1
    ga = ga0 + ga1
    gb = gb0 + gb1
    aggregate = -b * a + a * b + sigma * sp.Rational(1, 2) * (
        gb * a + a * gb + b * ga - ga * b
    )
    blocks = sum(
        (ordered(left, right) for left in states for right in states), sp.S.Zero
    )
    _assert_nc_zero("four ordered source-polarization blocks", aggregate - blocks)

    aq, bq, gaq, gbq = sp.symbols("Aq Bq Gamma_Aq Gamma_Bq", commutative=False)
    shifted_actual = ordered((aq, bq - c * aq, gaq, gbq - c * gaq),
                             (aq, bq - c * aq, gaq, gbq - c * gaq))
    shifted_formal = ordered((aq, bq, gaq, gbq), (aq, bq, gaq, gbq))
    _assert_nc_zero(
        "ordered unweighted connection",
        shifted_actual - shifted_formal + c * sigma * aq * gaq,
    )


def c55_regulated_block_checks() -> None:
    """Guard the nine ordered interior/left/right C-55 blocks."""
    sigma = sp.symbols("sigma", commutative=True)
    r, s, r_star, s_star, m_h, n_h = sp.symbols(
        "R S R_star S_star M N", commutative=False
    )
    labels = ("I", "L", "R")
    x = {e: sp.Symbol(f"X_{e}", commutative=False) for e in labels}
    y = {e: sp.Symbol(f"Y_{e}", commutative=False) for e in labels}
    h = {e: sp.Symbol(f"H_{e}", commutative=False) for e in labels}
    hd = {e: sp.Symbol(f"HD_{e}", commutative=False) for e in labels}

    def block(e: str, f: str) -> sp.Expr:
        return (
            -r * y[e] * r * x[f]
            + s * x[e] * r * x[f]
            + r * x[e] * r * y[f]
            - r * x[e] * s * x[f]
            + sigma
            * sp.Rational(1, 2)
            * (
                m_h * y[e] * r * x[f]
                + r_star * hd[e] * r * x[f]
                - n_h * x[e] * r * x[f]
                - s_star * h[e] * r * x[f]
                + r * x[e] * m_h * y[f]
                + r * x[e] * r_star * hd[f]
                - r * x[e] * n_h * x[f]
                - r * x[e] * s_star * h[f]
                + r * y[e] * m_h * x[f]
                + r * y[e] * r_star * h[f]
                - s * x[e] * m_h * x[f]
                - s * x[e] * r_star * h[f]
                - m_h * x[e] * r * y[f]
                + m_h * x[e] * s * x[f]
                - r_star * h[e] * r * y[f]
                + r_star * h[e] * s * x[f]
            )
        )

    xt = sum(x.values(), sp.S.Zero)
    yt = sum(y.values(), sp.S.Zero)
    ht = sum(h.values(), sp.S.Zero)
    hdt = sum(hd.values(), sp.S.Zero)
    aggregate = (
        -r * yt * r * xt
        + s * xt * r * xt
        + r * xt * r * yt
        - r * xt * s * xt
        + sigma
        * sp.Rational(1, 2)
        * (
            m_h * yt * r * xt
            + r_star * hdt * r * xt
            - n_h * xt * r * xt
            - s_star * ht * r * xt
            + r * xt * m_h * yt
            + r * xt * r_star * hdt
            - r * xt * n_h * xt
            - r * xt * s_star * ht
            + r * yt * m_h * xt
            + r * yt * r_star * ht
            - s * xt * m_h * xt
            - s * xt * r_star * ht
            - m_h * xt * r * yt
            + m_h * xt * s * xt
            - r_star * ht * r * yt
            + r_star * ht * s * xt
        )
    )
    blocks = sum((block(e, f) for e in labels for f in labels), sp.S.Zero)
    _assert_nc_zero("nine regulated C-55 blocks", aggregate - blocks)
    if any(len(sp.expand(block(e, f)).as_coefficients_dict()) != 20
           for e in labels for f in labels):
        raise AssertionError("every ordered regulated block must retain 20 monomials")
    print("PASS: every regulated block retains twenty ordered monomials")


def moment_and_filter_checks() -> None:
    """Guard the true shifted first moment and C-55 coordinate factors."""
    xi = sp.symbols("xi", real=True)
    alpha, c = sp.symbols("alpha c", positive=True, real=True)
    a = sp.Function("A")(xi)
    u = sp.exp(sp.I * c * xi)
    b = sp.I * sp.diff(a, xi)
    q = alpha * u
    _assert_zero(
        "shifted first moment q(B-cA)",
        sp.I * sp.diff(q * a, xi) - q * (b - c * a),
    )

    q_scalar, d, g = sp.symbols("q D G")
    m = 1 / (1 - q_scalar)
    s = c * q_scalar * m**2
    a_filter = m * g
    b_filter = m * d - s * g
    _assert_zero("qA=(m-1)G", q_scalar * a_filter - (m - 1) * g)
    _assert_zero(
        "q(B-cA)=(m-1)D-sG",
        q_scalar * (b_filter - c * a_filter) - ((m - 1) * d - s * g),
    )


def component_and_horizon_checks() -> None:
    """Guard the finite-horizon strip/corner and valuation factors."""
    h, h_shift, u_shift, u_zero = sp.symbols("h h_shift U_shift U_zero")
    u = u_zero + sp.Rational(1, 2) * u_shift
    correction = sp.Rational(1, 2) * (h - h_shift) * u_shift
    _assert_zero(
        "finite-horizon boundary strip",
        h * u - (h * u_zero + sp.Rational(1, 2) * h_shift * u_shift + correction),
    )

    chi_x, chi_y, d_x, d_y = sp.symbols("chi_x chi_y d_x d_y")
    h_shift_expanded = (chi_x + d_x) * (chi_y + d_y)
    expected_difference = -chi_x * d_y - d_x * chi_y - d_x * d_y
    _assert_zero(
        "two faces plus corner indicator identity",
        chi_x * chi_y - h_shift_expanded - expected_difference,
    )

    m_shift, n_shift, c = sp.symbols("M_shift N_shift c")
    _assert_zero(
        "unweighted one-step tail connection",
        sp.Rational(1, 2) * (m_shift - 2 * c * n_shift)
        - (sp.Rational(1, 2) * m_shift - c * n_shift),
    )

    k = sp.symbols("K", integer=True, nonnegative=True)
    alpha = 1 / sp.sqrt(2)
    _assert_zero("common valuation weight", alpha ** (2 * k) - 2 ** (-k))


def main() -> None:
    operator_polarization_checks()
    c55_regulated_block_checks()
    moment_and_filter_checks()
    component_and_horizon_checks()
    print(
        "Campaign 018 exact finite algebra passed; analytic topology, any "
        "mixed-source physical-form identification, either parity sign, "
        "T-001, Stieltjes, and RH remain unproved."
    )


if __name__ == "__main__":
    main()
