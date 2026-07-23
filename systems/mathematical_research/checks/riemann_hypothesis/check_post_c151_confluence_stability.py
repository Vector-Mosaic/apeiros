"""Exact finite checks for C-152's all-center confluence theorem.

The written receipt owns the arbitrary-order divided-difference, theta-tail,
HCIZ, and quotient-growth proof.  This checker calibrates the exact derivative
polynomials, confluent Hankel determinant, total-collision quotient, and final
power ledger.  It does not prove the all-center crowding estimate, the regular
region, either Hankel ladder, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import math

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Raise a stable verification failure instead of relying on ``assert``."""

    if not condition:
        raise RuntimeError(message)


def derivative_polynomials(max_degree: int) -> list[sp.Expr]:
    """Return Q_d from Q_(d+1)=(5-4x)Q_d+4xQ_d'."""

    x = sp.symbols("x")
    polynomials = [sp.Integer(1)]
    for _ in range(max_degree):
        previous = polynomials[-1]
        polynomials.append(
            sp.expand((5 - 4 * x) * previous + 4 * x * sp.diff(previous, x))
        )
    return polynomials


def verify_stirling_formula() -> None:
    """Check the exact all-degree coefficient formula in finite degrees."""

    x = sp.symbols("x")
    polynomials = derivative_polynomials(10)
    for degree, polynomial in enumerate(polynomials):
        closed = sp.Integer(0)
        for index in range(degree + 1):
            touchard = sum(
                sp.functions.combinatorial.numbers.stirling(index, power, kind=2)
                * (-x) ** power
                for power in range(index + 1)
            )
            closed += (
                sp.binomial(degree, index)
                * 5 ** (degree - index)
                * 4**index
                * touchard
            )
        require(
            sp.expand(polynomial - closed) == 0,
            f"Q_d Stirling formula changed at degree {degree}",
        )

    print("C-152 derivative-polynomial formula calibrated")


def verify_confluent_hankel_determinant() -> None:
    """Check det[Q_(i+j)(q)]=(-16q)^N product(j!)."""

    q = sp.symbols("q")
    polynomials = derivative_polynomials(12)
    for order in range(1, 7):
        pairs = order * (order - 1) // 2
        factorial_product = math.prod(math.factorial(index) for index in range(order))
        matrix = sp.Matrix(
            order,
            order,
            lambda row, column: polynomials[row + column].subs({sp.symbols("x"): q}),
        )
        expected = (-16 * q) ** pairs * factorial_product
        require(
            sp.factor(matrix.det() - expected) == 0,
            f"confluent B_1 Hankel determinant changed at order {order}",
        )

    print("C-152 confluent B_1 determinant calibrated")


def verify_total_collision_quotient() -> None:
    """Check the finite-label form of the normalized collision quotient."""

    x = sp.symbols("x")
    polynomials = derivative_polynomials(8)
    q_value = sp.Rational(7, 5)
    for order in range(2, 6):
        labels = (1, 2, 3)
        weights = {
            label: sp.Rational(label, label + 1)
            for label in labels
        }
        complete = sp.Matrix(
            order,
            order,
            lambda row, column: sum(
                weights[label]
                * polynomials[row + column].subs(x, label**2 * q_value)
                for label in labels
            ),
        )
        constant_sum = sum(
            weights[label] ** order
            * sp.Matrix(
                order,
                order,
                lambda row, column: polynomials[row + column].subs(
                    x, label**2 * q_value
                ),
            ).det()
            for label in labels
        )
        numerator = sp.expand(complete.det() - constant_sum)

        # Re-expand det(sum of colored columns).  Removing constant label
        # vectors must give exactly the same heterogeneous numerator.
        expanded = sp.Integer(0)
        import itertools

        for color_vector in itertools.product(labels, repeat=order):
            if len(set(color_vector)) == 1:
                continue
            colored = sp.Matrix(
                order,
                order,
                lambda row, column: (
                    weights[color_vector[column]]
                    * polynomials[row + column].subs(
                        x, color_vector[column] ** 2 * q_value
                    )
                ),
            )
            expanded += colored.det()
        require(
            sp.expand(numerator - expanded) == 0,
            f"heterogeneous total-collision expansion changed at order {order}",
        )

    print("C-152 total-collision color ledger calibrated")


def verify_tail_and_power_ledger() -> None:
    """Check the conservative constants used in the all-order conclusion."""

    for order in range(2, 10_001):
        pairs = order * (order - 1) // 2

        # The receipt uses these elementary weakenings uniformly for r>=2.
        require(20 * order <= order**6, f"20r<=r^6 failed at r={order}")
        require(30 * order <= order**6, f"30r<=r^6 failed at r={order}")
        require(
            16 / order**5 <= 0.5,
            f"collision-radius exponent loss failed at r={order}",
        )

        # After discarding favorable pi, 4, and factorial denominators, the
        # final base-r exponent is at most this value.
        exponent = 12 * order**2 + 12 * pairs + 4 * pairs
        exponent += sp.Rational(3, 2) * order + 2
        require(
            exponent <= 30 * order**2,
            f"r^(30r^2) ledger failed at r={order}",
        )

    # The Gaussian-moment constant reduction is worst at r=2:
    # exp(2*pi/r)*4/(pi*e) < 30.  A directed float is diagnostic only; the
    # written proof uses exp(pi)<24 and 4/(pi*e)<1/2.
    require(math.exp(math.pi) * 4 / (math.pi * math.e) < 30, "tail constant failed")

    print("C-152 theta-tail and r^(30r^2) constants calibrated")


def main() -> None:
    """Run all exact finite post-C-151 confluence checks."""

    verify_stirling_formula()
    verify_confluent_hankel_determinant()
    verify_total_collision_quotient()
    verify_tail_and_power_ledger()
    print("Post-C-151 confluence checks passed; no crowding or RH conclusion licensed.")


if __name__ == "__main__":
    main()
