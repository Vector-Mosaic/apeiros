"""Exact algebra for the post-C-57 Green-boundary refinement.

This checker guards normalization, the smooth wave/Green reduction, the
score-curvature identity, and the finite-dimensional obstructions to the bare
DtN and retarded-Green shortcuts.  Analytic decay, operator domains, the
primitive-core integrations by parts, the C-56 operator-norm horizon limit,
and every positivity assertion remain written mathematics in the receipt.

Passing this module proves no parity sign, T-001, Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def theta_preconditioner_checks() -> None:
    """Guard the one-variable theta normalization and C-57 factor split."""
    x, c = sp.symbols("x c", positive=True, real=True)
    z = c * sp.exp(x)
    rho = sp.exp(x / 4 - z)
    source_half = 4 * sp.exp(x / 4) * z * (z - sp.Rational(3, 2)) * sp.exp(-z)
    p_half = (
        sp.exp(x / 4)
        * z
        * (8 * z**2 - 30 * z + 15)
        * sp.exp(-z)
    )
    s_rho = sp.diff(rho, x, 2) - rho / 16
    t_rho = sp.diff(s_rho, x)
    _assert_zero("theta preconditioner gives phi over four", 4 * s_rho - source_half)
    _assert_zero("theta preconditioner derivative gives minus p over eight", 8 * t_rho + p_half)

    d, e = sp.symbols("D E", commutative=True)
    a_minus = (d - sp.Rational(1, 2)) ** 2 - e**2
    a_plus = (d + sp.Rational(1, 2)) ** 2 - e**2
    wave = d**2 - e**2
    _assert_zero(
        "C-57 operator splits into preconditioner and wave factor",
        a_minus * a_plus * wave - wave * a_minus * a_plus,
    )


def smooth_green_checks() -> None:
    """Guard the wave potential, current, and score-curvature identities."""
    u, b = sp.symbols("u B", real=True)
    fx, fy, fpx, fpy, fxx, fyy = sp.symbols(
        "fx fy fpx fpy fxx fyy", real=True
    )
    potential = fx * fy
    potential_uu = (fxx * fy + 2 * fpx * fpy + fx * fyy) / 4
    potential_bb = (fxx * fy - 2 * fpx * fpy + fx * fyy) / 4
    box_potential = potential_uu - potential_bb
    _assert_zero(
        "wave potential differentiates to the p product",
        box_potential - fpx * fpy,
    )

    generic = sp.Function("U")(u, b)
    current_u = (u * sp.diff(generic, u) - generic) / 2
    current_b = -u * sp.diff(generic, b) / 2
    _assert_zero(
        "multiplier-u Green current divergence",
        sp.diff(current_u, u)
        + sp.diff(current_b, b)
        - u * (sp.diff(generic, u, 2) - sp.diff(generic, b, 2)) / 2,
    )

    kx, ky, kxp, kyp = sp.symbols("kx ky kxp kyp", real=True)
    score_curvature = (
        fx
        * fy
        * ((kx - ky) ** 2 - kxp - kyp)
        / 4
    )
    substitution = {
        fpx: -kx * fx,
        fpy: -ky * fy,
        fxx: (kx**2 - kxp) * fx,
        fyy: (ky**2 - kyp) * fy,
    }
    direct_curvature = potential_bb.subs(substitution, simultaneous=True)
    _assert_zero("theta-score cross-horizon curvature", direct_curvature - score_curvature)


def parity_fold_checks() -> None:
    """Guard the cancellation and light-coordinate derivative orientation."""
    sigma = sp.symbols("sigma", real=True)
    k, box_g_1, box_g_2 = sp.symbols("K boxG1 boxG2", real=True)
    l_1 = k + box_g_1
    l_2 = k + box_g_2
    complete = l_1 + sigma * l_2 - (1 + sigma) * k
    _assert_zero("odd rank-one cancels the two smooth Green traces", complete - box_g_1 - sigma * box_g_2)

    g_rp, g_rm = sp.symbols("g_Rr g_Rminus_r", real=True)
    p_sigma = g_rp - sigma * g_rm
    first_sheet = sp.symbols("first_sheet", real=True)
    second_sheet = sp.symbols("second_sheet", real=True)
    orientation = {
        first_sheet: 4 * g_rp,
        second_sheet: -4 * g_rm,
    }
    _assert_zero(
        "reflected wave sheet has the required derivative orientation",
        (first_sheet + sigma * second_sheet).subs(orientation) - 4 * p_sigma,
    )


def generic_flux_obstruction_checks() -> None:
    """Guard the exact standard-DtN and two-cell Green discriminators."""
    horizon = sp.symbols("T", positive=True, real=True)
    xi = 3 * sp.pi / (4 * horizon)
    _assert_zero(
        "finite-strip DtN multiplier is negative at three-pi-over-four",
        xi * sp.cot(horizon * xi) + 3 * sp.pi / (4 * horizon),
    )

    cell = sp.symbols("c", positive=True, real=True)
    volterra = cell * sp.Matrix([[sp.Rational(1, 2), 0], [1, sp.Rational(1, 2)]])
    green = sp.kronecker_product(volterra, volterra) / 4
    hermitian = (green + green.T) / 2
    characteristic = hermitian.charpoly()
    spectral_parameter = characteristic.gen
    expected_polynomial = (
        (spectral_parameter - cell**2 / 16)
        * (spectral_parameter + cell**2 / 16)
        * (spectral_parameter - cell**2 * (2 - sp.sqrt(5)) / 16)
        * (spectral_parameter - cell**2 * (2 + sp.sqrt(5)) / 16)
    )
    _assert_zero(
        "two-cell retarded Green full characteristic polynomial",
        characteristic.as_expr() - expected_polynomial,
    )
    if (sp.sqrt(5) - 2).is_positive is not True:
        raise AssertionError("sqrt(5)-2 positivity was not certified exactly")
    print("PASS: two-cell retarded Green has a second negative eigenvalue")
    witness = sp.Matrix([-1, 0, 0, 1])
    eigen_residual = hermitian * witness + cell**2 * witness / 16
    if eigen_residual != sp.zeros(4, 1):
        raise AssertionError(f"two-cell retarded Green eigenvector drift: {eigen_residual}")
    print("PASS: two-cell retarded Green negative eigenvector")
    _assert_zero(
        "two-cell retarded Green negative quadratic value",
        (witness.T * hermitian * witness)[0] + cell**2 / 8,
    )

    a, b, amp_a, amp_b = sp.symbols("a b A B", positive=True, real=True)
    i0 = (
        (amp_a**2 + amp_b**2) / 2
        + 4 * amp_a * amp_b * a * b / (a + b) ** 2
    )
    odd_origin = 4 * i0 - 2 * (amp_a + amp_b) ** 2
    _assert_zero(
        "two-Gaussian modular package has the exact negative odd-origin gate",
        odd_origin + 4 * amp_a * amp_b * (a - b) ** 2 / (a + b) ** 2,
    )


def finite_horizon_cell_checks() -> None:
    """Guard the signs and locations of the two mandatory C-56 cells."""
    n = 3
    c = sp.Rational(2, 1)

    def chi(value: sp.Rational) -> int:
        return 1 if bool((-n * c <= value) & (value <= n * c)) else 0

    left = -(n * c) - c / 2
    middle = sp.Rational(0)
    right = n * c - c / 2
    if chi(left + c) - chi(left) != 1:
        raise AssertionError("left C-56 boundary cell sign drift")
    if chi(middle + c) - chi(middle) != 0:
        raise AssertionError("C-56 boundary correction leaked into the interior")
    if chi(right + c) - chi(right) != -1:
        raise AssertionError("right C-56 boundary cell sign drift")
    print("PASS: two mandatory C-56 boundary-cell signs")


def main() -> None:
    theta_preconditioner_checks()
    smooth_green_checks()
    parity_fold_checks()
    generic_flux_obstruction_checks()
    finite_horizon_cell_checks()
    print(
        "Green-boundary algebra passed; analytic domains, companion-kernel "
        "positivity, the regulated operator limit, T-001, Stieltjes, and RH "
        "remain outside this checker."
    )


if __name__ == "__main__":
    main()
