"""Exact finite checks for C-153's all-center reserve-crowding theorem.

The written receipt owns the arbitrary-order Schur, HCIZ-tail, center-integral,
and probability proofs.  This checker calibrates the generalized-Vandermonde
factorization, collision exponent, explicit constants, and composition with
C-152.  It does not prove the regular-region estimate, either Hankel ladder,
the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import itertools
import math

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Raise a stable verification failure instead of relying on ``assert``."""

    if not condition:
        raise RuntimeError(message)


def verify_generalized_vandermonde() -> None:
    """Check every low-order epsilon alternant has the required Delta factor."""

    for order in range(2, 5):
        nodes = sp.symbols(f"u0:{order}")
        vandermonde = sp.prod(
            nodes[right] - nodes[left]
            for left in range(order)
            for right in range(left + 1, order)
        )
        pairs = order * (order - 1) // 2
        for epsilon in itertools.product((0, 1), repeat=order):
            exponents = tuple(2 * column + epsilon[column] for column in range(order))
            require(
                all(exponents[index] < exponents[index + 1] for index in range(order - 1)),
                f"epsilon exponents stopped increasing at order {order}",
            )
            alternant = sp.Matrix(
                order,
                order,
                lambda row, column: nodes[row] ** exponents[column],
            ).det()
            quotient = sp.cancel(alternant / vandermonde)
            require(
                sp.denom(quotient) == 1,
                f"generalized alternant lost Delta divisibility at order {order}",
            )
            polynomial = sp.Poly(sp.expand(quotient), *nodes)
            require(
                polynomial.total_degree() == pairs + sum(epsilon),
                f"Schur degree changed at order {order}",
            )
            require(
                all(coefficient >= 0 for coefficient in polynomial.coeffs()),
                f"Schur coefficient positivity changed at order {order}",
            )

    print("C-153 generalized-Vandermonde and Schur ledger calibrated")


def verify_polynomial_column_expansion() -> None:
    """Check the 2^r expansion of p_j(u)=u^(2j)(c+2j-u)."""

    c = sp.symbols("c")
    for order in range(2, 5):
        nodes = sp.symbols(f"x0:{order}")
        direct = sp.Matrix(
            order,
            order,
            lambda row, column: (
                nodes[row] ** (2 * column)
                * (c + 2 * column - nodes[row])
            ),
        ).det()
        expanded = sp.Integer(0)
        for epsilon in itertools.product((0, 1), repeat=order):
            coefficient = (-1) ** sum(epsilon)
            coefficient *= sp.prod(
                c + 2 * column
                for column in range(order)
                if epsilon[column] == 0
            )
            expanded += coefficient * sp.Matrix(
                order,
                order,
                lambda row, column: nodes[row] ** (2 * column + epsilon[column]),
            ).det()
        require(
            sp.expand(direct - expanded) == 0,
            f"p_j epsilon expansion changed at order {order}",
        )

    print("C-153 J-alternant column expansion calibrated")


def verify_collision_and_composition_exponents() -> None:
    """Check the retained collision power and the selected radius conclusion."""

    order = sp.symbols("r", integer=True, positive=True)
    pairs = order * (order - 1) / 2
    collision_power = sp.expand(4 * pairs + 2 * order - 2)
    require(
        sp.factor(collision_power - (2 * order**2 - 2)) == 0,
        "all-center collision exponent changed",
    )

    chosen_radius = 50
    probability_budget = 50
    quotient_budget = 30
    probability_exponent = sp.expand(
        probability_budget * order**2 - chosen_radius * collision_power
    )
    require(
        probability_exponent == -50 * order**2 + 100,
        "C-153 probability composition changed",
    )
    weighted_exponent = sp.expand(probability_exponent + quotient_budget * order**2)
    require(
        weighted_exponent == -20 * order**2 + 100,
        "C-152/C-153 weighted exponent changed",
    )
    require(
        weighted_exponent.subs(order, 100) <= -19 * 100**2,
        "selected radius no longer gives the stated r^(-19r^2) bound",
    )

    print("C-153 collision and weighted-composition exponents calibrated")


def verify_constant_ledger() -> None:
    """Check the conservative elementary constant inequalities."""

    for order in (100, 101, 128, 256, 1_000, 10_000):
        pairs = order * (order - 1) // 2
        c_upper = 2 * order + 0.5
        k_j_log = (
            order * math.log(2)
            + order * math.log(5 * order)
            + (pairs + order) * math.log(3 * order**2)
        )
        require(
            k_j_log <= 2 * order**2 * math.log(order),
            f"K_J budget failed at r={order}",
        )

        center_degree = 2 * order * c_upper - order + pairs
        center_rate = center_degree + 5 * order + 4 * pairs
        require(
            center_degree <= 7 * order**2,
            f"center degree budget failed at r={order}",
        )
        require(
            center_rate / 4 <= 2 * order**2,
            f"gamma exponent budget failed at r={order}",
        )

        require(50 >= 6, "selected radius left the C-152 licensed range")

    print("C-153 Schur and center-integral constants calibrated")


def main() -> None:
    """Run all exact finite post-C-152 crowding checks."""

    verify_generalized_vandermonde()
    verify_polynomial_column_expansion()
    verify_collision_and_composition_exponents()
    verify_constant_ledger()
    print("Post-C-152 crowding checks passed; no regular-region or RH conclusion licensed.")


if __name__ == "__main__":
    main()
