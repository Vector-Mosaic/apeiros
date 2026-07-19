"""Exact finite checks for the corrected C-76/C-77 orientation-current audit.

The checker guards finite character, matrix, current, horizon, and obstruction
algebra only.  It does not identify the completed Gram with either C-55/C-70
channel, prove an infinite-dimensional sign, or prove RH.
"""

from __future__ import annotations

import sympy as sp

from check_boundary_cocycle_tensor_refinement import (
    chi8,
    eta,
    orientation_count,
)


RESIDUES = (1, 3, 5, 7)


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


def _imaginary_matrix(distance: int, *, correlation: bool) -> sp.Matrix:
    def phase(left: int, right: int) -> sp.Expr:
        if correlation:
            return sp.conjugate(eta(left)) * eta(right)
        return sp.conjugate(eta(left)) * sp.conjugate(eta(right))

    return sp.Matrix(
        [
            [
                orientation_count(distance, left, right)
                * sp.expand_complex(phase(left, right)).as_real_imag()[1]
                for right in RESIDUES
            ]
            for left in RESIDUES
        ]
    )


def _signed_fiber_combination(*, correlation: bool) -> sp.Matrix:
    return (
        _imaginary_matrix(2, correlation=correlation)
        - _imaginary_matrix(6, correlation=correlation)
        - _imaginary_matrix(10, correlation=correlation)
        + _imaginary_matrix(14, correlation=correlation)
    ) / 2


def check_orientation_taxonomy() -> tuple[sp.Matrix, sp.Matrix]:
    ones = sp.ones(4, 1)
    chi = sp.Matrix([chi8(item) for item in RESIDUES])
    diagonal_chi = sp.diag(*chi)
    same = (ones * ones.T + chi * chi.T) / 2
    opposite = (ones * ones.T - chi * chi.T) / 2

    correlation = _signed_fiber_combination(correlation=True)
    convolution = _signed_fiber_combination(correlation=False)

    _assert_zero("correlation-imaginary combination is skew", correlation + correlation.T)
    _assert_zero("same-conjugate-imaginary combination is symmetric", convolution - convolution.T)
    _assert_zero("same-conjugate-imaginary combination equals O", convolution - opposite)
    _assert_zero("correlation-imaginary combination equals -diag(chi) O", correlation + diagonal_chi * opposite)
    _assert_zero("skew allocation Hadamard-square equals O", correlation.multiply_elementwise(correlation) - opposite)

    for distance in range(16):
        _assert_zero(
            f"correlation imaginary fiber is even under d reversal {distance}",
            _imaginary_matrix(distance, correlation=True)
            - _imaginary_matrix((-distance) % 16, correlation=True),
        )
        _assert_zero(
            f"same-conjugate imaginary fiber is even under d reversal {distance}",
            _imaginary_matrix(distance, correlation=False)
            - _imaginary_matrix((-distance) % 16, correlation=False),
        )

    q_two = _imaginary_matrix(2, correlation=False)
    p_two = _imaginary_matrix(2, correlation=True)
    _require("symmetric d=2 witness adds the (1,3) orientations", q_two[0, 1] == q_two[1, 0] == 1)
    _require("skew d=2 witness cancels the (1,3) orientations", p_two[0, 1] == -p_two[1, 0] == -1)
    return correlation, same


def check_complex_structure_gram(allocation: sp.Matrix, same: sp.Matrix) -> None:
    projection = same / 2
    complex_structure = allocation / 2
    _assert_zero("same-color half-selector is an orthogonal projection", projection**2 - projection)
    _assert_zero("normalized skew allocation squares to minus the projection", complex_structure**2 + projection)
    _assert_zero("normalized skew allocation is norm-saturated", complex_structure.T * complex_structure - projection)
    _assert_zero("projection retains the skew allocation", projection * complex_structure - complex_structure)

    ux = sp.Matrix(sp.symbols("ux0:4"))
    uy = sp.Matrix(sp.symbols("uy0:4"))
    vx = sp.Matrix(sp.symbols("vx0:4"))
    vy = sp.Matrix(sp.symbols("vy0:4"))
    diagonal = (ux.T * projection * uy)[0] + (vx.T * projection * vy)[0]
    cross = (ux.T * complex_structure * vy)[0] - (vx.T * complex_structure * uy)[0]
    plus = ((ux + complex_structure * vx).T * projection * (uy + complex_structure * vy))[0]
    minus = ((ux - complex_structure * vx).T * projection * (uy - complex_structure * vy))[0]
    _assert_zero("completed plus current is an exact Gram kernel", diagonal + cross - plus)
    _assert_zero("completed minus current is an exact Gram kernel", diagonal - cross - minus)


def check_shift_wronskian(allocation: sp.Matrix) -> None:
    alpha = sp.symbols("alpha", positive=True)
    a_o, a_p, phi_o, phi_p = sp.symbols("a_o a_p phi_o phi_p")
    ta_o = (a_o - phi_o) / alpha
    ta_p = (a_p - phi_p) / alpha
    wronskian = a_o * ta_p - a_p * ta_o
    _assert_zero("tower shift Wronskian source reduction", wronskian - (a_p * phi_o - a_o * phi_p) / alpha)

    k, z = sp.symbols("k z", positive=True)
    ratio = k**2 * (2 * k**2 * z - 3) / (2 * z - 3) * sp.exp(-(k**2 - 1) * z)
    expected_log_derivative = -(k**2 - 1) * (
        1 + 6 / ((2 * k**2 * z - 3) * (2 * z - 3))
    )
    _assert_zero("component-ratio logarithmic derivative", sp.diff(sp.log(ratio), z) - expected_log_derivative)

    a = sp.Matrix(sp.symbols("a0:4"))
    ta = sp.Matrix(sp.symbols("ta0:4"))
    contracted = sum(
        allocation[i, j] * (a[i] * ta[j] - a[j] * ta[i]) / 4
        for i in range(4)
        for j in range(4)
    )
    plus = a[0] + a[3]
    minus = a[1] + a[2]
    t_plus = ta[0] + ta[3]
    t_minus = ta[1] + ta[2]
    _assert_zero(
        "physical skew contraction is the color-ratio Wronskian",
        contracted - (minus * t_plus - plus * t_minus) / 2,
    )

    j_13 = sp.symbols("J_13", nonzero=True)
    two_by_two = sp.Matrix([[0, -j_13], [-j_13, 0]])
    _assert_zero("bare actual Wronskian block has negative determinant", two_by_two.det() + j_13**2)


def check_cross_sheet_and_horizon(allocation: sp.Matrix) -> None:
    u_m, u_p, u_n, v_m, v_p, v_n = sp.symbols("u_M u_m u_neg v_M v_m v_neg")
    omega_uv = (u_m * (v_p - v_n) - v_m * (u_p - u_n)) / 2
    omega_vu = (v_m * (u_p - u_n) - u_m * (v_p - v_n)) / 2
    _assert_zero("sorted cross-sheet wedge is label antisymmetric", omega_uv + omega_vu)
    _assert_zero("value-only cross-sheet wedge vanishes at the origin", omega_uv.subs({u_p: u_n, v_p: v_n}))

    chi_x, chi_y, d_x, d_y = sp.symbols("chi_X chi_Y d_X d_Y")
    horizon = chi_x * chi_y
    shifted_horizon = (chi_x + d_x) * (chi_y + d_y)
    faces_corner = -chi_x * d_y - d_x * chi_y - d_x * d_y
    _assert_zero("finite horizon keeps both faces and the corner", horizon - shifted_horizon - faces_corner)

    # A symmetric label coefficient kills every label-antisymmetric current.
    j01, j02, j03, j12, j13, j23 = sp.symbols("j01 j02 j03 j12 j13 j23")
    skew_current = sp.Matrix(
        [
            [0, j01, j02, j03],
            [-j01, 0, j12, j13],
            [-j02, -j12, 0, j23],
            [-j03, -j13, -j23, 0],
        ]
    )
    ones = sp.ones(4, 1)
    chi = sp.Matrix([chi8(item) for item in RESIDUES])
    opposite = (ones * ones.T - chi * chi.T) / 2
    _assert_zero("symmetric O cancels every label-skew current", sum(opposite[i, j] * skew_current[i, j] for i in range(4) for j in range(4)))

    sheet_skew = sp.Matrix([[0, 1], [-1, 0]])
    even = sp.Matrix([1, 1])
    odd = sp.Matrix([1, -1])
    _assert_zero("sheet-skew current has zero even-parity compression", (even.T * sheet_skew * even)[0])
    _assert_zero("sheet-skew current has zero odd-parity compression", (odd.T * sheet_skew * odd)[0])

    c = sp.symbols("C", nonzero=True)
    off_diagonal = sp.Matrix([[0, c], [c, 0]])
    _assert_zero("bare symmetric off-diagonal completion is indefinite", off_diagonal.det() + c**2)

    # The leading and audited collision odd-part pairs are invisible to A.
    residue_index = {residue: index for index, residue in enumerate(RESIDUES)}
    odd_part = lambda value: value // (value & -value)
    for left, right in ((1, 1), (1, 8), (4, 7), (4, 1), (8, 7)):
        i = residue_index[odd_part(left) % 8]
        j = residue_index[odd_part(right) % 8]
        _require(f"skew allocation vanishes on collision pair ({left},{right})", allocation[i, j] == 0)


def main() -> None:
    allocation, same = check_orientation_taxonomy()
    check_complex_structure_gram(allocation, same)
    check_shift_wronskian(allocation)
    check_cross_sheet_and_horizon(allocation)
    print(
        "Orientation-current finite algebra passed; no C-55/C-70 composition, "
        "Hankel sign, T-001, Stieltjes bridge, or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
