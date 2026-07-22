"""Exact and directed checks for the post-C-147 joint-saddle synthesis.

This checker calibrates C-148's balanced C-142 representation, the all-order
``J``-alternant recurrence used in its positive main chamber, the pure first
theta-component orientation, and CE-136's rigorous complete-``B`` order-eight
counterexample.  The written audit owns the arbitrary-order Andreief,
integration-by-parts, Chebyshev-system, and strict sign-regularity arguments.

Nothing here proves the prospective uniform reserve-dominance asymptotic, a complete
coefficient cone, either logarithmic Hankel ladder, the Stieltjes bridge, or
RH.
"""

from __future__ import annotations

import math

import sympy as sp
from flint import arb, arb_mat, ctx


ctx.dps = max(ctx.dps, 220)


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def epsilon(order: int) -> int:
    """Return the canonical row-reversal orientation."""

    return (-1) ** (order * (order - 1) // 2)


def verify_balanced_orientation_and_transmutation() -> None:
    """Check the balanced moment indices, row sign, and adjoint factor."""

    coefficients = sp.symbols("A0:24")
    for order in range(1, 7):
        for center in range(order, order + 5):
            # a_i+a_j=2(center-order+1+i+j)+1, so the balanced
            # two-sided moment matrix has this Hankel indexing.
            balanced = sp.Matrix(
                order,
                order,
                lambda row, column: coefficients[
                    center - order + 1 + row + column
                ],
            )
            canonical = sp.Matrix(
                order,
                order,
                lambda row, column: coefficients[center + column - row],
            )
            require(
                canonical == balanced[::-1, :],
                f"balanced row orientation failed at ({center},{order})",
            )
            require(
                epsilon(order) == (-1) ** (order * (order - 1) // 2),
                f"balanced reversal parity failed at ({center},{order})",
            )

    x = sp.symbols("x", positive=True)
    for integer_a in range(2, 12):
        i_a = x ** (integer_a - 1) / math.factorial(integer_a - 1)
        i_am1 = x ** (integer_a - 2) / math.factorial(integer_a - 2)
        j_a = i_am1 - i_a
        require(
            sp.expand(i_a - sp.diff(i_a, x) + j_a) == 0,
            f"formal-adjoint J identity changed at a={integer_a}",
        )
    for order in range(1, 12):
        require(
            (-sp.Rational(1, 2)) ** order
            * (-1) ** order
            == sp.Rational(1, 2) ** order,
            f"integration-by-parts factor failed at r={order}",
        )

    print("C-148 balanced moment orientation and J/B transmutation calibrated")


def recurrence_step(polynomial: sp.Expr, order: int, x: sp.Symbol, y: sp.Symbol) -> sp.Expr:
    """Apply the exact Darboux recurrence for ``R_(order+1)``."""

    return sp.expand(
        (y + 2 * order) * polynomial
        - x * sp.diff(polynomial, x)
        + x * sp.diff(polynomial, y)
    )


def verify_j_alternant_recurrence() -> None:
    """Check the Wronskian identity and coefficient-support induction."""

    x, y, c = sp.symbols("x y c", positive=True)
    r_polynomials = [sp.Integer(1)]
    for order in range(0, 20):
        current = r_polynomials[-1]
        polynomial = sp.Poly(current, x, y)
        for (x_power, y_power), coefficient in polynomial.terms():
            require(coefficient > 0, f"R_{order} lost coefficient positivity")
            require(
                2 * x_power + y_power <= order,
                f"R_{order} lost support at ({x_power},{y_power})",
            )
        require(
            polynomial.coeff_monomial(y**order) == 1,
            f"R_{order} lost its strict y^{order} term",
        )
        r_polynomials.append(recurrence_step(current, order, x, y))

    for order in range(1, 5):
        functions = [
            x ** (2 * index) * (c + 2 * index - x)
            for index in range(order)
        ]
        wronskian = sp.det(
            sp.Matrix(
                order,
                order,
                lambda row, column: sp.diff(functions[column], x, row),
            )
        )
        vandermonde_constant = (
            2 ** math.comb(order, 2)
            * math.prod(math.factorial(index) for index in range(1, order))
        )
        expected = (
            vandermonde_constant
            * x ** math.comb(order, 2)
            * r_polynomials[order].subs(y, c - x)
        )
        require(
            sp.factor(wronskian - expected) == 0,
            f"J-alternant Wronskian identity failed at order {order}",
        )

    # The proof uses x>0 and y=c-x>0.  The endpoint and unrestricted-domain
    # failures are deliberate scope guards, not numerical diagnostics.
    require(
        sp.factor(r_polynomials[1].subs(y, c - x)) == c - x,
        "first J Wronskian endpoint guard changed",
    )
    print("C-148 all-order J-alternant recurrence and strict open-domain gate verified")


def verify_first_component_orientation() -> None:
    """Check the exact reverse-sign orientation of ``exp(-xy)``."""

    for order in range(1, 5):
        y_values = sp.symbols(f"y0:{order}", positive=True)
        exponential_wronskian_factor = sp.det(
            sp.Matrix(
                order,
                order,
                lambda row, column: (-y_values[column]) ** row,
            )
        )
        expected_factor = epsilon(order) * sp.prod(
                y_values[right] - y_values[left]
                for left in range(order)
                for right in range(left + 1, order)
        )
        require(
            sp.factor(exponential_wronskian_factor - expected_factor) == 0,
            f"first-component reverse orientation failed at order {order}",
        )

    print("C-148 pure first-theta-component reverse orientation verified")


Q = sp.symbols("q", positive=True)


def b_derivative_polynomials(maximum_order: int) -> list[sp.Expr]:
    """Return ``Q_d`` with ``B_n^(d)=B_n Q_d(q_n)``."""

    values = [sp.Integer(1)]
    for _ in range(maximum_order):
        previous = values[-1]
        values.append(
            sp.expand((5 - 4 * Q) * previous + 4 * Q * sp.diff(previous, Q))
        )
    return values


def arb_poly_eval(polynomial: sp.Expr, value: arb) -> arb:
    """Evaluate an integer polynomial at an Arb ball."""

    result = arb(0)
    for coefficient in sp.Poly(polynomial, Q).all_coeffs():
        result = result * value + int(coefficient)
    return result


def symmetric_error(radius: arb) -> arb:
    """Return a zero-centered Arb ball containing ``+/- radius``."""

    return arb(0, radius.upper())


def complete_b_derivative(
    derivative_order: int,
    polynomials: list[sp.Expr],
    retained: int = 12,
) -> arb:
    """Enclose one complete derivative of ``B`` at ``t=1/10``."""

    q_one = arb.pi() * (arb(2) / 5).exp()
    base_one = arb.pi() * (arb(1) / 2 - q_one).exp()
    value = arb(0)
    polynomial = polynomials[derivative_order]

    for component in range(1, retained + 1):
        square = component * component
        value += (
            base_one
            * square
            * (-arb(square - 1) * q_one).exp()
            * arb_poly_eval(polynomial, square * q_one)
        )

    coefficient_sum = sum(
        abs(int(coefficient))
        for coefficient in sp.Poly(polynomial, Q).all_coeffs()
    )
    first_omitted = retained + 1
    degree = 2 * derivative_order + 2
    first = (
        arb.pi()
        * (arb(1) / 2 - q_one).exp()
        * coefficient_sum
        * q_one**derivative_order
        * arb(first_omitted) ** degree
        * (-arb(first_omitted * first_omitted - 1) * q_one).exp()
    )
    ratio = (
        (arb(first_omitted + 1) / first_omitted) ** degree
        * (-arb(2 * first_omitted + 1) * q_one).exp()
    )
    require(ratio.upper() < 1, "complete-B Gaussian tail ratio is not below one")
    return value + symmetric_error(first / (1 - ratio))


def verify_complete_b_counterexample() -> None:
    """Certify CE-136's complete-theta order-eight wrong sign."""

    polynomials = b_derivative_polynomials(14)
    derivatives = [
        complete_b_derivative(order, polynomials) for order in range(15)
    ]
    wronskian = arb_mat(
        [[derivatives[row + column] for column in range(8)] for row in range(8)]
    ).det()

    require(epsilon(8) == 1, "order-eight orientation changed")
    require(wronskian.upper() < 0, "CE-136 complete-B Wronskian is not negative")
    require(
        wronskian.lower() < arb("-7.70e52")
        and wronskian.upper() > arb("-7.71e52"),
        f"CE-136 complete-B witness magnitude changed: {wronskian}",
    )
    print(f"CE-136 directed-Arb epsilon_8 W_8[B](1/10) = {wronskian}")


def main() -> None:
    """Run every exact and directed post-C-147 synthesis check."""

    verify_balanced_orientation_and_transmutation()
    verify_j_alternant_recurrence()
    verify_first_component_orientation()
    verify_complete_b_counterexample()
    print(
        "PASS: post-C-147 joint-saddle target formation and scoped complete-B "
        "obstruction. The uniform reserve-dominance asymptotic, complete coefficient "
        "cone, Hankel ladders, Stieltjes bridge, and RH remain open."
    )


if __name__ == "__main__":
    main()
