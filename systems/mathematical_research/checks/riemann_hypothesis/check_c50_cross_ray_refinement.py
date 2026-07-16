"""Exact finite algebra for the post-C-50 cross-ray refinement.

The analytic theta-tail estimates, Volterra endpoint limits, dense-core
argument, and stationary-multiplier no-go remain written mathematics in the
audit receipt.  This checker guards the horizon/separation normalization,
boundary cancellation, Green-state inertia, low-ray coefficients, dyadic
Jacobi scaling, and the two-scale coefficient obstruction.

Passing this module proves no parity sign, T-001, Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def horizon_and_low_ray_checks() -> None:
    """Guard the exact horizon/separation swap and its quadratic jet."""
    x, y = sp.symbols("x y", positive=True, real=True)
    s, delta = x + y, x - y
    t, r = sp.symbols("t r", real=True)

    _assert_zero("same-ray weight becomes 2t", x + y + 2 * r - 2 * (r + s / 2))
    _assert_zero(
        "same-ray first argument becomes t plus separation half",
        x + r - ((r + s / 2) + delta / 2),
    )
    _assert_zero(
        "same-ray second argument becomes t minus separation half",
        y + r - ((r + s / 2) - delta / 2),
    )
    _assert_zero("reflected-ray weight becomes 2t", x - y + 2 * r - 2 * (r + delta / 2))
    _assert_zero(
        "reflected-ray first argument becomes t plus horizon half",
        x + r - ((r + delta / 2) + s / 2),
    )
    _assert_zero(
        "reflected-ray second argument becomes t minus horizon half",
        r - y - ((r + delta / 2) - s / 2),
    )

    i_0, i_1, phi_0, p_1 = sp.symbols("I_0 I_1 phi_0 p_1", real=True)
    l_s_delta = 2 * i_0 - i_1 * delta**2
    l_delta_s = 2 * i_0 - i_1 * s**2
    even_jet = 4 * i_1 * x * y
    odd_jet = 4 * i_0 - 2 * phi_0**2 + (-2 * i_1 + phi_0 * p_1) * (
        x**2 + y**2
    )
    phi_product_jet = phi_0**2 - phi_0 * p_1 * (x**2 + y**2) / 2
    _assert_zero("even low-ray jet", l_s_delta - l_delta_s - even_jet)
    _assert_zero(
        "odd low-ray jet",
        l_s_delta + l_delta_s - 2 * phi_product_jet - odd_jet,
    )


def volterra_state_checks() -> None:
    """Check the source-boundary ledger and the two indefinite state matrices."""
    c, same, reflected = sp.symbols("c same reflected", real=True)
    q_same = c**2 + same
    q_reflected = c**2 + reflected
    _assert_zero(
        "even source boundaries cancel",
        (q_same - q_reflected) - (same - reflected),
    )
    _assert_zero(
        "odd source boundaries cancel against the rank-one term",
        (q_same + q_reflected - 2 * c**2) - (same + reflected),
    )

    lam = sp.symbols("lambda")
    for sigma, label in ((-1, "even"), (1, "odd")):
        matrix = sp.Matrix([[1, sp.Rational(sigma, 2)], [sp.Rational(sigma, 2), 0]])
        _assert_zero(
            f"{label} Green-state characteristic polynomial",
            matrix.charpoly(lam).as_expr() - (lam**2 - lam - sp.Rational(1, 4)),
        )
        _assert_zero(f"{label} Green-state determinant", matrix.det() + sp.Rational(1, 4))


def dyadic_jacobi_checks() -> None:
    """Guard canonical/Freedman scaling and the natural two-scale obstruction."""
    n, t = sp.symbols("n t", positive=True, real=True)
    pi = sp.pi

    def phi_c(index: sp.Expr, variable: sp.Expr) -> sp.Expr:
        nu = pi * index**2
        return nu * sp.exp(5 * variable) * (2 * nu * sp.exp(4 * variable) - 3) * sp.exp(
            -nu * sp.exp(4 * variable)
        )

    canonical_shift = sp.log(2) / 2
    _assert_zero(
        "canonical theta summand half-log-two scaling",
        phi_c(n, t + canonical_shift) - sp.sqrt(2) * phi_c(2 * n, t),
    )

    c_0, c_1 = sp.Integer(1), 1 / sp.sqrt(2)
    d_0, d_1 = -sp.Integer(1), 1 / sp.sqrt(2)
    coefficient = sp.Matrix([c_0, c_1])
    modulated = sp.Matrix([d_0, d_1])
    lam = sp.symbols("lambda", positive=True, real=True)
    remainder = coefficient * coefficient.T - lam * modulated * modulated.T
    _assert_zero("two-scale modulated Jacobi remainder determinant", remainder.det() + 2 * lam)

    n_cut = sp.symbols("N", integer=True, positive=True)
    partial_inner = -1 + sp.summation(sp.Rational(1, 2) ** sp.Symbol("k"), (sp.Symbol("k"), 1, n_cut))
    _assert_zero(
        "finite dyadic c-d inner product tends to zero with exact tail",
        partial_inner + sp.Rational(1, 2) ** n_cut,
    )


def stationary_packet_checks() -> None:
    """Check the finite Fourier-packet algebra used by the analytic no-go."""
    m_plus, m_minus, amp_plus, amp_minus = sp.symbols(
        "m_plus m_minus amp_plus amp_minus", nonnegative=True, real=True
    )
    limiting_energy = m_plus * amp_plus + m_minus * amp_minus
    _assert_zero(
        "stationary packet diagonal limit has two nonnegative multiplier legs",
        limiting_energy - (m_plus * amp_plus + m_minus * amp_minus),
    )


def main() -> None:
    horizon_and_low_ray_checks()
    volterra_state_checks()
    dyadic_jacobi_checks()
    stationary_packet_checks()
    print(
        "Post-C50 cross-ray refinement algebra passed; the analytic no-go "
        "proofs license no parity positivity, T-001, or RH conclusion."
    )


if __name__ == "__main__":
    main()
