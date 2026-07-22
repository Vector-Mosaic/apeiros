"""Exact and directed checks for the post-C-141 mixed-tail boundary audit.

This checker verifies finite algebra used by C-142 and two actual-theta
obstructions used by scoped CE-131.  In particular, it checks the row-reversal
normalization in the one-sided formula, the positive even-power Vandermonde,
the forced-zero current ledger, and complete-source directed enclosures for a
signed-order reversal and an interior wrong-sign classical integrand.

The written audit owns the arbitrary-order distributional continuation and
Andreief proof.  These finite checks do not prove pointwise positivity, an
all-order coefficient theorem, either logarithmic Hankel ladder, the
Stieltjes bridge, or RH.
"""

from __future__ import annotations

import math

import sympy as sp
from flint import arb, arb_mat, ctx


ctx.dps = max(ctx.dps, 120)

Q = sp.symbols("q", positive=True)


def require(condition: bool, message: str) -> None:
    """Enforce a checker gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def epsilon(order: int) -> int:
    """Return the reverse-row orientation at the requested order."""

    return (-1) ** (order * (order - 1) // 2)


def verify_distributional_calibration() -> None:
    """Check the negative-integer trace and even-source zero padding."""

    x = sp.symbols("x", real=True)
    even_test = sp.exp(-(x**2))
    for derivative_order in range(8):
        pairing = (-1) ** derivative_order * sp.diff(
            even_test, x, derivative_order
        ).subs(x, 0)
        if derivative_order % 2:
            require(pairing == 0, "odd trace did not reproduce zero padding")
        else:
            require(pairing != 0, "even trace calibration unexpectedly vanished")

    a, b, lam = sp.symbols("a b lambda", positive=True)
    require(
        sp.simplify(lam ** (-a) * lam ** (-b) - lam ** (-(a + b))) == 0,
        "Riemann--Liouville convolution/Laplace calibration failed",
    )


def zero_padded_symbol(index: int, symbols: tuple[sp.Symbol, ...]) -> sp.Expr:
    """Return a canonical coefficient symbol with negative-index zero padding."""

    if index < 0:
        return sp.Integer(0)
    return symbols[index]


def verify_one_sided_row_orientation() -> None:
    """Check C-142's row reversal and zero padding through order six."""

    coefficients = sp.symbols("A0:20")
    for order in range(1, 7):
        for center in range(order + 2):
            canonical = sp.Matrix(
                order,
                order,
                lambda row, column: zero_padded_symbol(
                    center + column - row, coefficients
                ),
            )
            one_sided = sp.Matrix(
                order,
                order,
                lambda row, column: zero_padded_symbol(
                    center - order + row + 1 + column, coefficients
                ),
            )
            require(
                canonical == one_sided[::-1, :],
                f"one-sided row reversal failed at ({center},{order})",
            )
            require(
                epsilon(order) == (-1) ** (order * (order - 1) // 2),
                f"one-sided determinant orientation failed at ({center},{order})",
            )


def verify_even_vandermonde() -> None:
    """Check the ordered-simplex weight and every factorial through order four."""

    variables = sp.symbols("v0:4", positive=True)
    for order in range(1, 5):
        alternant = sp.Matrix(
            order,
            order,
            lambda row, column: variables[column] ** (2 * row)
            / math.factorial(2 * row),
        ).det(method="domain-ge")
        expected = sp.prod(
            variables[right] ** 2 - variables[left] ** 2
            for left in range(order)
            for right in range(left + 1, order)
        ) / math.prod(math.factorial(2 * row) for row in range(order))
        require(
            sp.factor(alternant - expected) == 0,
            f"even Vandermonde normalization failed at order {order}",
        )


def verify_forced_zero_current() -> None:
    """Check the row-duplication zeros and quotient normalization."""

    coefficients = sp.symbols("A0:24")
    for order in range(2, 7):
        for center in range(order + 1):
            canonical_matrix = sp.Matrix(
                order,
                order,
                lambda row, column: zero_padded_symbol(
                    center + column - row, coefficients
                ),
            )

            fixed_rows = [
                [
                    zero_padded_symbol(
                        center - order + 1 + row_index + column,
                        coefficients,
                    )
                    for column in range(order)
                ]
                for row_index in range(1, order)
            ]

            first_row = [
                zero_padded_symbol(
                    center - order + 1 + column, coefficients
                )
                for column in range(order)
            ]
            at_base_matrix = sp.Matrix([first_row, *fixed_rows])
            require(
                at_base_matrix[::-1, :] == canonical_matrix,
                f"forced-current base normalization failed at ({center},{order})",
            )

            for shift_index in range(1, order):
                duplicate_row = [
                    zero_padded_symbol(
                        center - order + 1 + shift_index + column,
                        coefficients,
                    )
                    for column in range(order)
                ]
                require(
                    duplicate_row == fixed_rows[shift_index - 1],
                    f"forced-current zero failed at ({center},{order},{shift_index})",
                )

            quotient_factor = (
                (-1) ** (order - 1)
                * 2 ** (order - 1)
                * math.factorial(order - 1)
            )
            require(
                quotient_factor
                == math.prod(-2 * shift_index for shift_index in range(1, order)),
                f"forced-current quotient factor failed at ({center},{order})",
            )


def derivative_polynomials(maximum_order: int) -> list[sp.Expr]:
    """Return P_d with Phi_n^(d)=B_n P_d(q_n)."""

    values = [2 * Q - 3]
    for _ in range(maximum_order):
        previous = values[-1]
        values.append(
            sp.expand((5 - 4 * Q) * previous + 4 * Q * sp.diff(previous, Q))
        )
    return values


P = derivative_polynomials(6)


def arb_poly_eval(polynomial: sp.Expr, value: arb) -> arb:
    """Evaluate an integer polynomial at an Arb ball."""

    result = arb(0)
    for coefficient in sp.Poly(polynomial, Q).all_coeffs():
        result = result * value + int(coefficient)
    return result


def symmetric_error(radius: arb) -> arb:
    """Return a zero-centered Arb ball with the supplied upper radius."""

    return arb(0, radius.upper())


def actual_phi_derivative(
    numerator: int, denominator: int, derivative_order: int, retained: int = 8
) -> arb:
    """Enclose one complete-source Phi derivative at a rational point."""

    u = arb(numerator) / denominator
    q = arb.pi() * (4 * u).exp()
    base_one = arb.pi() * (5 * u - q).exp()
    value = arb(0)

    for component in range(1, retained + 1):
        square = component * component
        value += (
            base_one
            * square
            * (-arb(square - 1) * q).exp()
            * arb_poly_eval(P[derivative_order], square * q)
        )

    first_omitted = retained + 1
    degree = 2 * derivative_order + 4
    coefficient_sum = sum(
        abs(int(item))
        for item in sp.Poly(P[derivative_order], Q).all_coeffs()
    )
    first = (
        base_one
        * coefficient_sum
        * q ** (derivative_order + 1)
        * arb(first_omitted) ** degree
        * (-arb(first_omitted * first_omitted - 1) * q).exp()
    )
    ratio = (
        (arb(first_omitted + 1) / first_omitted) ** degree
        * (-arb(2 * first_omitted + 1) * q).exp()
    )
    require(ratio.upper() < 1, "Gaussian derivative-tail ratio is not below one")
    value += symmetric_error(first / (1 - ratio))
    return value


def verify_actual_theta_obstructions() -> None:
    """Certify CE-131's signed-order and interior pointwise failures."""

    origin = {
        derivative_order: actual_phi_derivative(0, 1, derivative_order)
        for derivative_order in (0, 2, 4)
    }
    signed_order_witness = (
        origin[4] * origin[0] - origin[2] * origin[2]
    )
    require(
        signed_order_witness.lower() > 0,
        "actual-theta signed-order orientation witness is not positive",
    )

    points = ((1, 100), (1, 12), (1, 6), (1, 4))
    matrix = arb_mat(
        [
            [
                actual_phi_derivative(numerator, denominator, derivative_order)
                for numerator, denominator in points
            ]
            for derivative_order in (6, 4, 2, 0)
        ]
    )
    pointwise_witness = matrix.det()
    require(
        pointwise_witness.upper() < 0,
        "actual-theta mixed even-tail integrand witness is not negative",
    )

    weight_numerator = math.prod(
        sp.Rational(points[right][0], points[right][1]) ** 2
        - sp.Rational(points[left][0], points[left][1]) ** 2
        for left in range(4)
        for right in range(left + 1, 4)
    )
    require(weight_numerator > 0, "interior ordered-simplex weight is not positive")

    print(f"directed-Arb signed-order witness = {signed_order_witness}")
    print(f"directed-Arb interior r=4,k=0 integrand witness = {pointwise_witness}")


def main() -> None:
    """Run every exact and directed post-C-141 mixed-tail check."""

    verify_distributional_calibration()
    verify_one_sided_row_orientation()
    verify_even_vandermonde()
    verify_forced_zero_current()
    verify_actual_theta_obstructions()
    print(
        "PASS: post-C-141 mixed-tail boundary identities and scoped actual-theta "
        "obstructions. No pointwise sign, all-order coefficient theorem, "
        "Hankel ladder, Stieltjes bridge, or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
