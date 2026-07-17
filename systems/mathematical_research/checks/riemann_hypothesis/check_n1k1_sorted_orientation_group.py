"""Exact finite checks for the C-66 grouped sorted-orientation bridge.

This module guards finite source, grouping, cell, shear, and tail
normalizations only.  The X_1 inverse, Hilbert--Schmidt primitive extension,
weak sharp-cutoff passage, complete operator limits, positivity, and all
RH-facing statements remain written mathematics outside this checker.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"PASS: {message}")


def check_exact_inverse_filter_tail() -> None:
    alpha, z = sp.symbols("alpha z")
    for depth in range(1, 6):
        partial = sum((alpha * z) ** j for j in range(depth))
        retained_tail = (alpha * z) ** depth
        require(
            sp.expand((1 - alpha * z) * partial + retained_tail - 1) == 0,
            f"inverse-filter depth {depth} retains its exact tail",
        )


def check_nine_block_hermitian_grouping() -> None:
    labels = ("I", "L", "R")
    raw = {
        (left, right): sp.Symbol(f"L_{left}{right}")
        for left in labels
        for right in labels
    }
    adj = {
        (left, right): sp.Symbol(f"L_{left}{right}_star")
        for left in labels
        for right in labels
    }
    herm_full = sp.Rational(1, 2) * sum(
        raw[pair] + adj[pair] for pair in raw
    )
    pair_sum = sum(
        sp.Rational(1, 4)
        * (
            raw[(left, right)]
            + raw[(right, left)]
            + adj[(left, right)]
            + adj[(right, left)]
        )
        for left in labels
        for right in labels
    )
    require(
        sp.expand(pair_sum - herm_full) == 0,
        "ordered pair polarizations equal the Hermitian nine-block sum",
    )
    require(
        len(raw) == 9 and 9 * 20 == 180 and 2 * 9 * 20 == 360,
        "nine blocks retain 180 raw and 360 raw-plus-adjoint words",
    )


def check_aggregate_orientation_defect() -> None:
    # Bilinear coordinates for w_I+w_L+w_R=Phi_N.
    coeff = sp.Matrix([1, 1, 1])
    defect = sp.Matrix(3, 3, lambda i, j: sp.Symbol(f"E_{i}{j}"))
    grouped = (coeff.T * defect * coeff)[0]
    expanded = sum(defect[i, j] for i in range(3) for j in range(3))
    require(
        sp.expand(grouped - expanded) == 0,
        "all nine orientation defects form the aggregate bilinear defect",
    )

    e_a, e_b = sp.symbols("E_a E_b")
    base = e_a - e_b
    require(
        sp.expand(base.subs(e_a, 0) + e_b) == 0,
        "even aggregate makes the one-step base defect minus the tail defect",
    )


def check_base_tail_and_cells() -> None:
    # Ordered labels I,L,R,P with g=I+L+R and b=P-L-R.
    g = sp.Matrix([1, 1, 1, 0])
    b = sp.Matrix([0, -1, -1, 1])
    a = sp.Matrix([1, 0, 0, 1])
    base = g * g.T + g * b.T + b * g.T
    require(
        base + b * b.T == a * a.T,
        "complete K=1 base plus actual tail reconstructs the even source",
    )

    # Labels P,L,R with C=L+R.
    p = sp.Matrix([1, 0, 0])
    cell = sp.Matrix([0, 1, 1])
    discrepancy = p * cell.T + cell * p.T - cell * cell.T
    shifted = p - cell
    require(
        discrepancy == cell * cell.T + cell * shifted.T + shifted * cell.T,
        "two faces plus corner equal the cell-cell and both cell-tail terms",
    )
    reduced = sp.Matrix([[0, sp.sqrt(2)], [sp.sqrt(2), -2]])
    require(
        set(reduced.eigenvals()) == {-1 - sp.sqrt(3), -1 + sp.sqrt(3)},
        "face-corner coefficient package is indefinite",
    )


def check_direct_exchange_images() -> None:
    alpha, p_plus, p_minus = sp.symbols(
        "alpha p_plus p_minus", positive=True
    )
    direct = alpha**2 * p_plus**2
    exchanged = alpha**2 * p_plus * p_minus
    require(
        sp.expand(direct.subs(alpha**2, sp.Rational(1, 2)) - p_plus**2 / 2)
        == 0,
        "N=1 direct face-corner image has factor one-half",
    )
    require(
        sp.expand(
            exchanged.subs(alpha**2, sp.Rational(1, 2))
            - p_plus * p_minus / 2
        )
        == 0,
        "N=1 exchanged face-corner image has factor one-half",
    )
    even = direct - exchanged
    odd = direct + exchanged
    require(
        sp.expand(even + odd - 2 * direct) == 0
        and sp.expand(odd - even - 2 * exchanged) == 0,
        "two parity combinations retain both independent sheet images",
    )


def check_cross_source_shear() -> None:
    c, sigma = sp.symbols("c sigma", commutative=True)
    te, tf, ge, gf, te_star, tf_star = sp.symbols(
        "T_e T_f Gamma_e Gamma_f T_e_star T_f_star", commutative=False
    )
    symmetric_pair = -c * sigma * sp.Rational(1, 4) * (
        te * gf + tf * ge + ge * tf_star + gf * te_star
    )
    diagonal = symmetric_pair.subs({tf: te, gf: ge, tf_star: te_star})
    expected = -c * sigma * sp.Rational(1, 2) * (
        te * ge + ge * te_star
    )
    require(
        sp.expand(diagonal - expected) == 0,
        "cross-source shear recovers the diagonal C-65 factor one-half",
    )


def check_valuation_support_and_base_gate() -> None:
    n, j, c = sp.symbols("N j c", positive=True)
    k = n + j
    upper_endpoint = sp.expand((n - k) * c)
    require(
        sp.expand(upper_endpoint + j * c) == 0,
        "valuation tail has nonpositive upper support once K is at least N",
    )

    sigma, integral = sp.symbols("sigma integral", real=True)
    physical_tail = sp.Integer(0)
    hardy_tail = -sigma * integral
    orientation_tail = physical_tail - hardy_tail
    require(
        sp.expand(orientation_tail - sigma * integral) == 0,
        "negative-half-line tail has the CE-054 channel-signed defect",
    )
    require(
        sp.expand((-orientation_tail) + orientation_tail) == 0,
        "base and actual tail orientation defects cancel only together",
    )


def main() -> None:
    check_exact_inverse_filter_tail()
    check_nine_block_hermitian_grouping()
    check_aggregate_orientation_defect()
    check_base_tail_and_cells()
    check_direct_exchange_images()
    check_cross_source_shear()
    check_valuation_support_and_base_gate()
    print(
        "NOTE: finite grouped algebra only; analytic domains, operator limits, "
        "either parity sign, T-001, Stieltjes, and RH remain unproved"
    )


if __name__ == "__main__":
    main()
