"""Exact checks for the augmented half-line dyadic-state refinement.

The checks guard the one-cell Pascal ledger, the theta-specific filtered
transfer obstruction, the actual odd-source scale diagnostic, the deep-tail
first-pivot asymptotic algebra, and the mod-eight character reflection factors.

Analytic convergence, incomplete-gamma tail bounds, Poisson summation, and the
deep-tail dominated-convergence proof remain written mathematics in the audit
receipt.  Nothing here proves either logarithmic Hankel ladder, T-001, the
source-to-Stieltjes bridge, or the Riemann Hypothesis.
"""

from __future__ import annotations

import mpmath as mp
import sympy as sp


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"PASS: {message}")


def assert_zero(message: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.together(expression)))
    require(reduced == 0, message)


def pascal_matrix(size: int, shift: sp.Expr) -> sp.Matrix:
    return sp.Matrix(
        size,
        size,
        lambda row, column: (
            sp.binomial(row, column) * shift ** (row - column)
            if row >= column
            else 0
        ),
    )


def check_one_cell_ledger() -> None:
    x, c, d = sp.symbols("x c d", positive=True)
    for degree in range(8):
        expansion = sum(
            sp.binomial(degree, lower)
            * c ** (degree - lower)
            * x**lower
            for lower in range(degree + 1)
        )
        assert_zero(
            f"degree-{degree} tail translation retains every lower moment",
            (x + c) ** degree - expansion,
        )

    p_c = pascal_matrix(7, c)
    p_d = pascal_matrix(7, d)
    require(
        (p_c * p_d - pascal_matrix(7, c + d)).applyfunc(sp.expand)
        == sp.zeros(7),
        "Pascal tail transfers have the exact translation semigroup law",
    )

    alpha = sp.sqrt(2) / 2
    source_link = p_c - alpha * sp.eye(7)
    require(
        source_link[0, 0] == 1 - alpha
        and source_link[5, 0] == c**5,
        "the odd-source link is P(c)-2^(-1/2)I with no shifted sign error",
    )


def check_filtered_transfer_obstruction() -> None:
    c, alpha = sp.symbols("c alpha", positive=True)
    matrix = sp.Matrix(
        [
            [c**2, 2 * c, 1 - alpha, 0],
            [c**3, 3 * c**2, 3 * c, 1 - alpha],
            [c**4, 4 * c**3, 6 * c**2, 4 * c],
            [c**5, 5 * c**4, 10 * c**3, 10 * c**2],
        ]
    )
    determinant = sp.factor(matrix.det())
    assert_zero(
        "the degree-five source-link minor has its exact closed form",
        determinant - c**8 * (alpha**2 - 6 * alpha + 1),
    )
    theta_value = sp.simplify(
        (alpha**2 - 6 * alpha + 1).subs(alpha, sp.sqrt(2) / 2)
    )
    require(
        theta_value == sp.Rational(3, 2) - 3 * sp.sqrt(2)
        and theta_value.is_negative,
        "the actual theta source-link minor is strictly negative",
    )

    factorial_factor = (
        sp.factorial(0)
        * sp.factorial(1)
        * sp.factorial(2)
        * sp.factorial(3)
        / (
            sp.factorial(2)
            * sp.factorial(3)
            * sp.factorial(4)
            * sp.factorial(5)
        )
    )
    require(
        factorial_factor == sp.Rational(1, 2880),
        "factorial scaling preserves the negative minor with factor 1/2880",
    )

    z = sp.symbols("z", real=True, nonnegative=True)
    c_theta = sp.log(2)
    alpha_theta = sp.sqrt(2) / 2
    hyperbolic = sp.Matrix(
        [
            [sp.cosh(c_theta * z), sp.sinh(c_theta * z)],
            [sp.sinh(c_theta * z), sp.cosh(c_theta * z)],
        ]
    )
    require(
        sp.simplify(
            (hyperbolic - alpha_theta * sp.eye(2)).subs(z, sp.Rational(1, 2)).det()
        )
        == 0,
        "the filtered hyperbolic transfer has the exact z=1/2 threshold",
    )
    smaller_eigenvalue_at_one = sp.Rational(1, 2) - alpha_theta
    require(
        smaller_eigenvalue_at_one.is_negative,
        "the filtered hyperbolic transfer is indefinite beyond the threshold",
    )


def odd_tail_mass(level: int) -> mp.mpf:
    """High-precision reproduction of the exact incomplete-gamma series."""

    total = mp.mpf("0")
    odd = 1
    while True:
        lower = mp.pi * (4**level) * odd * odd
        integral = 2 * mp.gammainc(mp.mpf(9) / 4, lower, mp.inf) - 3 * mp.gammainc(
            mp.mpf(5) / 4, lower, mp.inf
        )
        term = mp.pi ** (-mp.mpf(1) / 4) * odd ** (-mp.mpf(1) / 2) * integral
        total += term
        if odd >= 9 and abs(term) < mp.mpf("1e-90"):
            break
        odd += 2
        if odd > 101:
            raise AssertionError("odd theta tail did not converge at diagnostic precision")
    return total


def check_scale_hankel_obstruction() -> None:
    mp.mp.dps = 90
    masses = [odd_tail_mass(level) for level in range(3)]
    require(
        masses[0] < 1
        and masses[1] > mp.mpf("2e-5")
        and masses[2] < mp.mpf("1e-18"),
        "incomplete-gamma evaluation reproduces the conservative scale bounds",
    )
    determinant = masses[0] * masses[2] - masses[1] ** 2
    require(
        determinant < mp.mpf("-1e-9"),
        "the actual odd-source dyadic mass sequence has a negative 2x2 Hankel minor",
    )
    alpha = 1 / mp.sqrt(2)
    require(
        alpha**2 * determinant < 0,
        "physical valuation weights preserve the negative scale-Hankel sign",
    )

    cell_masses = [masses[index] - odd_tail_mass(index + 1) for index in range(3)]
    cell_determinant = cell_masses[0] * cell_masses[2] - cell_masses[1] ** 2
    require(
        cell_determinant < mp.mpf("-1e-9"),
        "the corresponding positive boundary-cell masses fail the same scalar scale test",
    )


def check_deep_tail_first_pivot() -> None:
    lam = sp.symbols("lambda", positive=True)
    second_moment = sp.factorial(2) / (2 * lam) ** 2
    fourth_moment = sp.factorial(4) / (2 * lam) ** 4
    first_logarithmic_moment = sp.factor(
        4 * second_moment**2 - sp.Rational(4, 3) * fourth_moment
    )
    require(
        first_logarithmic_moment == -lam**-4,
        "the exponential deep-tail limit has m_1=-lambda^(-4)",
    )


def chi8(residue: int) -> int:
    reduced = residue % 8
    if reduced in (1, 7):
        return 1
    if reduced in (3, 5):
        return -1
    return 0


def check_mod_eight_reflection() -> None:
    root = (1 + sp.I) / sp.sqrt(2)
    gauss_sum = sp.expand_complex(
        sum(chi8(residue) * root**residue for residue in range(8))
    ).simplify()
    require(
        gauss_sum == 2 * sp.sqrt(2),
        "the primitive chi_8 Gauss sum is +sqrt(8)",
    )
    require(
        sum(chi8(residue) for residue in range(8)) == 0,
        "the chi_8 dual zero mode vanishes before the source differential",
    )

    n = sp.symbols("n", positive=True, integer=True)
    dual_pair_coefficient = (
        2 * (sp.sqrt(8) / 8) * (sp.pi * n**2 / 64)
    )
    reflected_source_coefficient = 2 * sp.pi * n**2 * 8 ** sp.Rational(-5, 2)
    assert_zero(
        "the conductor-eight transform has no missing source scalar",
        dual_pair_coefficient - reflected_source_coefficient,
    )

    p1, p3, p5, p7 = sp.symbols("p1 p3 p5 p7", positive=True)
    g = p1 + p3 + p5 + p7
    psi = p1 - p3 - p5 + p7
    color_matrix = sp.Matrix([[g, psi], [psi, g]])
    require(
        color_matrix.eigenvals()
        == {2 * p1 + 2 * p7: 1, 2 * p3 + 2 * p5: 1},
        "the positive-half-line colored source matrix has the two positive residue sums",
    )
    require(
        sp.sqrt(2) / 2 * sp.cos(3 * sp.pi / 4) == -sp.Rational(1, 2),
        "the minus color has an exact negative first dual coefficient",
    )


def check_colored_companion_blaschke_hook() -> None:
    u, v = sp.symbols("u v", nonzero=True)
    alpha = sp.sqrt(2) / 2
    blaschke_u = u**2 * (u - alpha) / (1 - alpha * u)
    blaschke_v = v**2 * (v - alpha) / (1 - alpha * v)
    pick_kernel = sp.factor((1 - blaschke_u * blaschke_v) / (1 - u * v))
    gram_kernel = (
        1
        + u * v
        + (1 - alpha**2)
        * u**2
        * v**2
        / ((1 - alpha * u) * (1 - alpha * v))
    )
    assert_zero(
        "the auxiliary degree-three Blaschke defect has an explicit rank-three Gram form",
        pick_kernel - gram_kernel,
    )
    assert_zero(
        "the physical Pick feature coefficient is positive one half",
        1 - alpha**2 - sp.Rational(1, 2),
    )


def main() -> None:
    check_one_cell_ledger()
    check_filtered_transfer_obstruction()
    check_scale_hankel_obstruction()
    check_deep_tail_first_pivot()
    check_mod_eight_reflection()
    check_colored_companion_blaschke_hook()
    print(
        "BOUNDARY: augmented-state algebra, scoped obstructions, and the "
        "auxiliary chi_8 hook certify no B0/B1, T-001, Stieltjes bridge, or RH"
    )


if __name__ == "__main__":
    main()
