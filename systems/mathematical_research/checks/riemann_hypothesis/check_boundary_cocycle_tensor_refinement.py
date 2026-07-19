"""Exact finite checks for the C-75/C-76 boundary and tensor audit.

The analytic theta tail estimates, convergence proofs, operator domains, both
logarithmic Hankel signs, T-001, the Stieltjes bridge, and RH are outside this
finite checker.
"""

from __future__ import annotations

import sympy as sp


SQRT2 = sp.sqrt(2)
ALPHA = 1 / SQRT2


def _assert_zero(label: str, value: sp.Expr | sp.MatrixBase) -> None:
    if isinstance(value, sp.MatrixBase):
        reduced = value.applyfunc(sp.simplify)
        if reduced != sp.zeros(*value.shape):
            raise AssertionError(f"{label}: {reduced}")
    elif sp.simplify(value) != 0:
        raise AssertionError(f"{label}: {sp.simplify(value)}")
    print(f"PASS: {label}")


def _require(label: str, condition: bool) -> None:
    if not condition:
        raise AssertionError(label)
    print(f"PASS: {label}")


def check_cocycle_shift_ledger() -> None:
    z = sp.symbols("z")
    p = 1 - ALPHA * z + ALPHA * z**2 - z**3
    q = 1 + (1 - ALPHA) * z + z**2
    _assert_zero("cocycle shift polynomial factorization", p - (1 - z) * q)

    # In physical valuation coordinates, T^j zeta_v=alpha^(-j)zeta_(v+j).
    infinite_coefficients = []
    for level in range(8):
        coefficient = sp.Integer(1)
        if level >= 1:
            coefficient -= 1
        if level >= 2:
            coefficient += SQRT2
        if level >= 3:
            coefficient -= 2 * SQRT2
        infinite_coefficients.append(sp.simplify(coefficient))
    expected = [1, 0, SQRT2] + [-SQRT2] * 5
    _require(
        "physical valuation coefficients are 1,0,+sqrt2,-sqrt2,...",
        infinite_coefficients == expected,
    )

    # A finite valuation prefix carries three mandatory terminal levels.
    prefix_length = 6
    truncated = [sp.Integer(0)] * (prefix_length + 3)
    kernel = [1, -1, SQRT2, -2 * SQRT2]
    for source_level in range(prefix_length):
        for offset, coefficient in enumerate(kernel):
            truncated[source_level + offset] += coefficient
    _require(
        "finite cocycle prefix retains the infinite interior coefficients",
        [sp.simplify(item) for item in truncated[:prefix_length]]
        == [1, 0, SQRT2] + [-SQRT2] * (prefix_length - 3),
    )
    _require(
        "finite cocycle prefix has all three terminal coefficients",
        [sp.simplify(item) for item in truncated[prefix_length:]]
        == [-(1 + SQRT2), -SQRT2, -2 * SQRT2],
    )

    gamma = [1, 0, SQRT2, -SQRT2]
    _assert_zero(
        "valuation coefficient sequence fails the first shifted Hankel test",
        sp.det(sp.Matrix([[gamma[1], gamma[2]], [gamma[2], gamma[3]]])) + 2,
    )

    scalar_margin = sp.Rational(1) - sp.Rational(2048, 4095)
    tower_margin = sp.Rational(1) - sp.Rational(4, 3 * 2**175)
    _require("written scalar theta-tail bound is strictly positive", scalar_margin > 0)
    _require("written tower theta-tail bound is strictly positive", tower_margin > 0)


def check_pascal_and_cell_current() -> None:
    x, c = sp.symbols("x c")
    for degree in range(8):
        translated = sum(
            sp.binomial(degree, lower)
            * c ** (degree - lower)
            * x**lower
            for lower in range(degree + 1)
        )
        _assert_zero(
            f"cell Pascal translation degree {degree}",
            translated - (x + c) ** degree,
        )

    # Finite current summation, with the terminal cell retained.
    p = sp.symbols("p0:5")
    y = sp.symbols("y0:6")
    left = sum(p[j] * (y[j] - y[j + 1]) for j in range(5))
    right = p[0] * y[0] + sum(
        (p[j] - p[j - 1]) * y[j] for j in range(1, 5)
    ) - p[4] * y[5]
    _assert_zero("finite cell current keeps the terminal boundary", left - right)


def check_color_basis_and_current() -> None:
    r_plus, r_minus = sp.symbols("R_plus R_minus", positive=True)
    hadamard = sp.Matrix([[1, 1], [1, -1]]) / sp.sqrt(2)
    p_sum_physical = sp.Matrix([[1, 1], [1, 1]]) / 2
    p_diff_physical = sp.Matrix([[1, -1], [-1, 1]]) / 2
    p_sum_sector = sp.diag(1, 0)
    p_diff_sector = sp.diag(0, 1)

    _assert_zero(
        "Hadamard sends the physical sum projector to the sector axis",
        hadamard * p_sum_physical * hadamard - p_sum_sector,
    )
    _assert_zero(
        "Hadamard sends the physical difference projector to the sector axis",
        hadamard * p_diff_physical * hadamard - p_diff_sector,
    )

    physical_diagonal = sp.diag(r_plus, r_minus)
    sector_innovation = sp.simplify(hadamard * physical_diagonal * hadamard)
    r_zero = r_plus + r_minus
    r_chi = r_plus - r_minus
    expected_sector = sp.Matrix([[r_zero, r_chi], [r_chi, r_zero]]) / 2
    _assert_zero(
        "actual unequal-color innovation has the sector off-diagonal",
        sector_innovation - expected_sector,
    )

    commutator = p_diff_sector * sector_innovation - sector_innovation * p_diff_sector
    _assert_zero(
        "noncommuting color current transfers a principal square",
        commutator.T * p_diff_sector * commutator
        - (r_chi**2 / 4) * p_sum_sector,
    )

    covariance = 2 * r_plus * p_sum_physical + 2 * r_minus * p_diff_physical
    _assert_zero(
        "sector covariance is a distinct commuting package",
        p_sum_physical * covariance - covariance * p_sum_physical,
    )
    _assert_zero(
        "sector covariance has the advertised entries",
        covariance - sp.Matrix([[r_zero, r_chi], [r_chi, r_zero]]),
    )


def check_pick_and_fisher_currents() -> None:
    b_u, b_v, a_u, a_v = sp.symbols("B_U B_V A_U A_V")
    d_u = (1 - b_u) * a_u
    d_v = (1 - b_v) * a_v
    left = (1 - b_u * b_v) * a_u * a_v
    right = b_u * a_u * d_v + d_u * b_v * a_v + d_u * d_v
    _assert_zero("Pick defect is exhausted by boundary cross terms", left - right)

    u = sp.symbols("U")
    blaschke = u**2 * (u - ALPHA) / (1 - ALPHA * u)
    _assert_zero("Blaschke origin value", blaschke.subs(u, 1) - 1)
    _assert_zero(
        "Blaschke disk derivative boundary trace",
        sp.diff(blaschke, u).subs(u, 1) - (5 + 2 * SQRT2),
    )

    r, r_prime = sp.symbols("r r_prime", real=True)
    sigma_x = sp.Matrix([[0, 1], [1, 0]])
    rho = (sp.eye(2) + r * sigma_x) / 2
    rho_prime = r_prime * sigma_x / 2
    p_zero = sp.diag(1, 0)
    p_chi = sp.diag(0, 1)
    current = p_chi * rho_prime - rho_prime * p_chi
    energy = r_prime**2 / (1 - r**2)
    _assert_zero(
        "Fisher commutator produces the principal energy",
        2 * p_zero * current.T * rho.inv() * current * p_zero - energy * p_zero,
    )

    q_plus, q_minus, delta = sp.symbols("q_plus q_minus delta")
    substitutions = {r: q_plus - q_minus, r_prime: 4 * q_plus * q_minus * delta / 2}
    origin_energy = sp.simplify(energy.subs(substitutions).subs(q_minus, 1 - q_plus))
    _assert_zero(
        "Fisher origin energy has no missing factor",
        origin_energy - q_plus * (1 - q_plus) * delta**2,
    )


def eta(value: int) -> sp.Expr:
    values = {
        1: sp.Integer(1),
        3: -sp.I,
        5: sp.I,
        7: -sp.Integer(1),
        9: -sp.Integer(1),
        11: sp.I,
        13: -sp.I,
        15: sp.Integer(1),
    }
    return values.get(value % 16, sp.Integer(0))


def chi8(value: int) -> int:
    residue = value % 8
    return 1 if residue in (1, 7) else (-1 if residue in (3, 5) else 0)


def orientation_count(distance: int, left: int, right: int) -> int:
    return sum(
        1
        for sign_left in (-1, 1)
        for sign_right in (-1, 1)
        if (sign_left * left + sign_right * right - distance) % 16 == 0
    )


def _real(value: sp.Expr) -> sp.Expr:
    return sp.expand_complex(value).as_real_imag()[0]


def _imag(value: sp.Expr) -> sp.Expr:
    return sp.expand_complex(value).as_real_imag()[1]


def check_mod16_tensor_allocation() -> None:
    for residue in range(16):
        _assert_zero(
            f"eta squared is chi8 at residue {residue}",
            eta(residue) ** 2 - chi8(residue),
        )

    residues = (1, 3, 5, 7)

    def p_matrix(distance: int) -> sp.Matrix:
        return sp.Matrix(
            [
                [
                    orientation_count(distance, left, right)
                    * _real(sp.conjugate(eta(left)) * eta(right))
                    for right in residues
                ]
                for left in residues
            ]
        )

    def q_matrix(distance: int, imaginary: bool = False) -> sp.Matrix:
        part = _imag if imaginary else _real
        return sp.Matrix(
            [
                [
                    orientation_count(distance, left, right)
                    * part(sp.conjugate(eta(left)) * sp.conjugate(eta(right)))
                    for right in residues
                ]
                for left in residues
            ]
        )

    ones = sp.ones(4)
    chi = sp.Matrix([chi8(item) for item in residues])
    same_raw = ones + chi * chi.T
    _assert_zero("real correlation allocation is the raw same-color matrix", p_matrix(0) - p_matrix(8) - same_raw)
    _assert_zero(
        "real convolution allocation is the raw same-color matrix",
        q_matrix(2) - q_matrix(6) - q_matrix(10) + q_matrix(14) - same_raw,
    )

    same_selector = same_raw / 2
    opposite_selector = (ones - chi * chi.T) / 2
    _require(
        "same-color selector has spectrum 2,2,0,0",
        sorted(same_selector.eigenvals().keys(), key=sp.default_sort_key)
        == [0, 2],
    )
    _require(
        "same-color selector multiplicities are exact",
        same_selector.eigenvals() == {2: 2, 0: 2},
    )
    _require(
        "opposite-color selector is indefinite",
        opposite_selector.eigenvals() == {2: 1, -2: 1, 0: 2},
    )
    _assert_zero(
        "imaginary same-conjugate allocation reaches the opposite-color matrix",
        (
            q_matrix(2, True)
            - q_matrix(6, True)
            - q_matrix(10, True)
            + q_matrix(14, True)
        )
        / 2
        - opposite_selector,
    )
    q_imaginary = (
        q_matrix(2, True)
        - q_matrix(6, True)
        - q_matrix(10, True)
        + q_matrix(14, True)
    ) / 2
    _assert_zero(
        "imaginary same-conjugate allocation is label-swap symmetric",
        q_imaginary - q_imaginary.T,
    )
    _require(
        "imaginary same-conjugate d=2 pair does not cancel under label swap",
        q_matrix(2, True)[0, 1] == q_matrix(2, True)[1, 0] == 1,
    )

    p_imaginary = (
        sp.Matrix(
            [
                [
                    orientation_count(2, left, right)
                    * _imag(sp.conjugate(eta(left)) * eta(right))
                    for right in residues
                ]
                for left in residues
            ]
        )
        - sp.Matrix(
            [
                [
                    orientation_count(6, left, right)
                    * _imag(sp.conjugate(eta(left)) * eta(right))
                    for right in residues
                ]
                for left in residues
            ]
        )
        - sp.Matrix(
            [
                [
                    orientation_count(10, left, right)
                    * _imag(sp.conjugate(eta(left)) * eta(right))
                    for right in residues
                ]
                for left in residues
            ]
        )
        + sp.Matrix(
            [
                [
                    orientation_count(14, left, right)
                    * _imag(sp.conjugate(eta(left)) * eta(right))
                    for right in residues
                ]
                for left in residues
            ]
        )
    ) / 2
    color_sign = sp.diag(*[chi8(item) for item in residues])
    _assert_zero(
        "imaginary correlation allocation is label-swap skew",
        p_imaginary + p_imaginary.T,
    )
    _assert_zero(
        "imaginary correlation allocation is the distinct skew opposite-color hook",
        p_imaginary + color_sign * opposite_selector,
    )

    _require(
        "physical orientation normalization gives the leading one-one coefficient",
        orientation_count(2, 1, 1) == 1,
    )
    _require(
        "the leading weighted residue fiber has physical coefficient one quarter",
        sp.Rational(orientation_count(2, 1, 1), 4) == sp.Rational(1, 4),
    )

    # Exact collision labels for the cocycle valuation coefficients.
    gamma = {0: 1, 1: 0, 2: SQRT2, 3: -SQRT2}
    _require("square-sum collision 65 is exact", 1**2 + 8**2 == 4**2 + 7**2)
    _assert_zero(
        "square-sum collision has opposite valuation-product signs",
        gamma[0] * gamma[3] + gamma[2] * gamma[0],
    )
    _require("square-difference collision 15 is exact", 4**2 - 1**2 == 8**2 - 7**2)
    _assert_zero(
        "square-difference collision has opposite valuation-product signs",
        gamma[2] * gamma[0] + gamma[3] * gamma[0],
    )


def main() -> None:
    check_cocycle_shift_ledger()
    check_pascal_and_cell_current()
    check_color_basis_and_current()
    check_pick_and_fisher_currents()
    check_mod16_tensor_allocation()
    print(
        "Boundary/cocycle/tensor finite algebra passed; analytic theta bounds, "
        "either Hankel ladder, T-001, Stieltjes, and RH remain outside this checker."
    )


if __name__ == "__main__":
    main()
