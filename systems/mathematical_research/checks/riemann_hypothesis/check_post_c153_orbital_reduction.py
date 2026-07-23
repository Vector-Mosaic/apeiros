"""Exact finite checks for C-154's orbital one-defect reduction.

The written receipt owns the arbitrary-order absolutely convergent theta-color
expansion and the integrated composition.  This checker calibrates the
permutation ledger, the single-B_2 column factor, the elementary theta-tail
constants, and CE-138's rank-two conditioning formula.  It does not prove the
orbital free-energy estimate, the regular-region limit, either Hankel ladder,
the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import itertools
from fractions import Fraction

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Raise a stable verification failure instead of relying on ``assert``."""

    if not condition:
        raise RuntimeError(message)


def permanent(matrix: sp.Matrix) -> sp.Expr:
    """Return the finite permanent by its defining permutation sum."""

    order = matrix.rows
    return sp.expand(
        sum(
            sp.prod(matrix[row, permutation[row]] for row in range(order))
            for permutation in itertools.permutations(range(order))
        )
    )


def verify_color_permutation_ledger() -> None:
    """Check det B minus every constant color equals the H_sigma ledger."""

    for order in (2, 3):
        colors = 3
        base = sp.Matrix(
            order,
            order,
            lambda row, column: sp.Symbol(f"a{row}{column}", positive=True),
        )
        relative = [
            sp.Matrix(
                order,
                order,
                lambda row, column, color=color: (
                    sp.Integer(1)
                    if color == 0
                    else sp.Symbol(
                        f"w{color + 1}_{row}{column}",
                        positive=True,
                    )
                ),
            )
            for color in range(colors)
        ]
        complete = sp.Matrix(
            order,
            order,
            lambda row, column: base[row, column]
            * sum(relative[color][row, column] for color in range(colors)),
        )
        constant = sum(
            sp.Matrix(
                order,
                order,
                lambda row, column, color=color: (
                    base[row, column] * relative[color][row, column]
                ),
            ).det()
            for color in range(colors)
        )
        direct = sp.expand(complete.det() - constant)

        ledger = sp.Integer(0)
        for permutation in itertools.permutations(range(order)):
            sign = sp.Integer(sp.combinatorics.Permutation(permutation).signature())
            base_weight = sp.prod(
                base[row, permutation[row]] for row in range(order)
            )
            all_colors = sp.prod(
                sum(
                    relative[color][row, permutation[row]]
                    for color in range(colors)
                )
                for row in range(order)
            )
            constant_colors = sum(
                sp.prod(
                    relative[color][row, permutation[row]]
                    for row in range(order)
                )
                for color in range(colors)
            )
            ledger += sign * base_weight * (all_colors - constant_colors)

        require(
            sp.expand(direct - ledger) == 0,
            f"heterogeneous permutation ledger changed at order {order}",
        )

    print("C-154 heterogeneous permutation ledger calibrated")


def verify_single_defect_permanent_identity() -> None:
    """Check that the orbital edge statistic is one quarter of a B_2 sum."""

    for order in (2, 3):
        base = sp.Matrix(
            order,
            order,
            lambda row, column: sp.Symbol(f"b{row}{column}", positive=True),
        )
        defect = sp.Matrix(
            order,
            order,
            lambda row, column: sp.Symbol(f"s{row}{column}", positive=True),
        )
        orbital = sp.Integer(0)
        for permutation in itertools.permutations(range(order)):
            weight = sp.prod(base[row, permutation[row]] for row in range(order))
            orbital += weight * sum(
                defect[row, permutation[row]] for row in range(order)
            )

        column_sum = sp.Integer(0)
        for selected_column in range(order):
            replaced = base.copy()
            for row in range(order):
                replaced[row, selected_column] = (
                    4 * base[row, selected_column] * defect[row, selected_column]
                )
            column_sum += permanent(replaced)

        require(
            sp.expand(column_sum / 4 - orbital) == 0,
            f"single-B_2 permanent factor changed at order {order}",
        )

    print("C-154 single-defect permanent identity calibrated")


def verify_theta_tail_constants() -> None:
    """Check exact rational budgets implied by exp(pi)>23."""

    # For n>=3, consecutive terms in both relevant tails have ratio < 1/2.
    # Hence tau(pi) < 4/23^3 + 2*9/23^8 and
    # C_theta < 4 + 2*9/23^5.
    tau_upper = Fraction(4, 23**3) + Fraction(18, 23**8)
    c_theta_upper = Fraction(4, 1) + Fraction(18, 23**5)
    require(tau_upper < Fraction(1, 3000), "tau(pi) budget changed")
    require(c_theta_upper < 5, "C_theta budget changed")

    order = sp.symbols("r", integer=True, positive=True)
    gamma = sp.symbols("gamma", positive=True)
    composed_rate = sp.expand(-gamma * order + order / 3000)
    require(
        composed_rate.subs(gamma, sp.Rational(1, 1000)) < 0,
        "orbital composition no longer decays above the threshold",
    )

    print("C-154 theta-tail and exponential-threshold constants calibrated")


def verify_shifted_i_insertion_ratio() -> None:
    """Check the closed-form determinant ratio for one shifted I coordinate."""

    c = sp.symbols("c", positive=True)
    d = sp.symbols("d", positive=True)
    for order in (2, 3, 4):
        nodes = sp.symbols(f"v0:{order}", positive=True)
        base = sp.prod(node**c for node in nodes) * sp.prod(
            nodes[right] ** 2 - nodes[left] ** 2
            for left in range(order)
            for right in range(left + 1, order)
        )
        for selected in range(order):
            shifted = list(nodes)
            shifted[selected] = nodes[selected] - d
            shifted_det = sp.prod(node**c for node in shifted) * sp.prod(
                shifted[right] ** 2 - shifted[left] ** 2
                for left in range(order)
                for right in range(left + 1, order)
            )
            expected = (1 - d / nodes[selected]) ** c * sp.prod(
                (
                    (nodes[selected] - d) ** 2 - nodes[index] ** 2
                )
                / (
                    nodes[selected] ** 2 - nodes[index] ** 2
                )
                for index in range(order)
                if index != selected
            )
            require(
                sp.simplify(shifted_det / base - expected) == 0,
                f"shifted I insertion ratio changed at order {order}",
            )

    print("C-154 shifted-I insertion ratio calibrated")


def verify_rank_two_conditioning_obstruction() -> None:
    """Check CE-138's exact coth conditioning and collision divergence."""

    d = sp.symbols("d", positive=True)
    ratio = (sp.exp(d) + 1) / (sp.exp(d) - 1)
    require(
        sp.simplify(ratio - sp.coth(d / 2).rewrite(sp.exp)) == 0,
        "rank-two permanent/determinant condition number changed",
    )
    require(
        sp.limit(d * ratio, d, 0, dir="+") == 2,
        "rank-two collision asymptotic changed",
    )

    print("CE-138 rank-two pointwise conditioning obstruction calibrated")


def main() -> None:
    """Run all exact finite post-C-153 orbital checks."""

    verify_color_permutation_ledger()
    verify_single_defect_permanent_identity()
    verify_theta_tail_constants()
    verify_shifted_i_insertion_ratio()
    verify_rank_two_conditioning_obstruction()
    print(
        "Post-C-153 orbital checks passed; "
        "no orbital free-energy, regular-region, or RH conclusion licensed."
    )


if __name__ == "__main__":
    main()
