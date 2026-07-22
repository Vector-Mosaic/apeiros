"""Exact algebra for the post-C-140 order-raising synthesis.

This checker verifies only finite symbolic consequences of the written audit:

* the theta-component derivative/difference normal form;
* the first two terms of the fixed-depth tail asymptotic;
* representative shifted-Touchard Hankel identities and the C-135/C-139
  leading constants recovered from the general formula;
* exact counterexamples to generic fractional smoothing and determinant-order
  propagation; and
* the boundary-half-wedge and Riemann--Liouville calibration algebra.

The arbitrary-order asymptotic and its dominated-remainder proof remain a
written theorem.  These exact spot checks do not prove an order-ten sign, an
all-order tail-depth law, a boundary theorem, either Hankel ladder, the
Stieltjes bridge, or RH.
"""

from __future__ import annotations

import math

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce a checker gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def epsilon(order: int) -> int:
    """Return the reverse-rule orientation at ``order``."""

    return (-1) ** (order * (order - 1) // 2)


def touchard(order: int, parameter: sp.Expr) -> sp.Expr:
    """Return the ordinary Touchard polynomial of the requested order."""

    return sp.expand(
        sum(sp.functions.combinatorial.numbers.stirling(order, index, kind=2)
            * parameter**index for index in range(order + 1))
    )


def shifted_touchard(order: int, parameter: sp.Expr, shift: sp.Expr) -> sp.Expr:
    """Return the formal moment of a Poisson variable plus ``shift``."""

    return sp.expand(
        sum(
            sp.binomial(order, index)
            * shift ** (order - index)
            * touchard(index, parameter)
            for index in range(order + 1)
        )
    )


def far_constant(order: int, tail_depth: int) -> sp.Integer:
    """Return the exact leading constant C_(r,m) from C-141."""

    return sp.Integer(4) ** (order * (order - 1)) * (
        sp.Rational(2, 4**tail_depth) ** order
    ) * math.prod(math.factorial(index) for index in range(order))


def verify_component_normal_form() -> None:
    """Verify Phi_n=-(g_n'+g_n)/2 in the canonical q coordinate."""

    q = sp.symbols("q", positive=True)
    base = q ** sp.Rational(5, 4) * sp.exp(-q)
    dilation = lambda value: 4 * q * sp.diff(value, q)
    source = base * (2 * q - 3)
    require(
        sp.simplify(source + (dilation(base) + base) / 2) == 0,
        "theta-component derivative/difference identity failed",
    )

    # If c_n=(log n)/2, then q_1(u+c_n)=n^2 q_1(u), while the
    # prefactor pi*n^2*exp(5u) differs from the shifted n=1 prefactor by
    # exactly n^(-1/2).  The same factor persists under every tail integral.
    n = sp.symbols("n", positive=True)
    require(
        sp.simplify(n**2 / n ** sp.Rational(5, 2) - n ** sp.Rational(-1, 2))
        == 0,
        "theta-component half-log shift factor failed",
    )


def verify_tail_asymptotic_recurrence() -> None:
    """Verify the first two formal tail coefficients for arbitrary m."""

    m = sp.symbols("m", integer=True, nonnegative=True)
    coefficient = -sp.Rational(1, 4) * (2 * m - 3) * (m - 2)
    previous = coefficient.subs(m, m - 1)
    require(
        sp.simplify(coefficient - previous - (sp.Rational(9, 4) - m)) == 0,
        "tail 1/q coefficient recurrence failed",
    )
    require(coefficient.subs(m, 0) == -sp.Rational(3, 2), "T0 coefficient failed")
    require(coefficient.subs(m, 2) == 0, "T2 coefficient failed")
    require(coefficient.subs(m, 4) == -sp.Rational(5, 2), "T4 coefficient failed")


def verify_shifted_touchard_determinants() -> None:
    """Check the exact Poisson/Charlier determinant through order six."""

    parameter, shift = sp.symbols("lambda beta")
    for order in range(1, 7):
        matrix = sp.Matrix(
            order,
            order,
            lambda row, column: shifted_touchard(
                row + column, parameter, shift
            ),
        )
        determinant = sp.factor(matrix.det(method="domain-ge"))
        exponent = order * (order - 1) // 2
        expected = parameter**exponent * math.prod(
            math.factorial(index) for index in range(order)
        )
        require(
            sp.expand(determinant - expected) == 0,
            f"shifted-Touchard determinant failed at order {order}",
        )

    require(
        sp.factor(far_constant(8, 2))
        == 2**104 * 3**7 * 5**3 * 7,
        "C-135 leading constant mismatch",
    )
    require(
        sp.factor(far_constant(9, 4))
        == 2**104 * 3**9 * 5**4 * 7**2,
        "C-139 leading constant mismatch",
    )
    require(
        sp.factor(far_constant(10, 4))
        == 2**140 * 3**13 * 5**5 * 7**3,
        "order-ten prospective leading constant mismatch",
    )
    require(epsilon(10) == -1, "order-ten reverse-rule sign mismatch")


def verify_fractional_smoothing_obstructions() -> None:
    """Verify the exact CE-129 generic semigroup obstructions."""

    # For 0<beta<1 the displayed 2-by-2 truncated-power determinant is
    # negative.  beta=1/2 is a fully exact algebraic witness.
    determinant = sp.Rational(1, 2) - 1 / sp.sqrt(3)
    require(determinant < 0, "fractional Volterra TP2 witness is not negative")

    x, a, b, c, alpha = sp.symbols(
        "x a b c alpha", positive=True
    )
    tail = a ** (-alpha) * sp.exp(-a * x) + c * b ** (-alpha) * sp.exp(-b * x)
    wronskian_two = sp.factor(tail * sp.diff(tail, x, 2) - sp.diff(tail, x) ** 2)
    expected = c * (a - b) ** 2 * sp.exp(-(a + b) * x) / (a * b) ** alpha
    require(
        sp.simplify(wronskian_two - expected) == 0,
        "two-exponential all-depth W2 obstruction failed",
    )


def toeplitz_minor(coefficients: list[sp.Rational], center: int, order: int) -> sp.Expr:
    """Return a zero-padded consecutive Toeplitz minor."""

    def entry(index: int) -> sp.Expr:
        if index < 0 or index >= len(coefficients):
            return sp.Integer(0)
        return coefficients[index]

    return sp.factor(
        sp.Matrix(
            order,
            order,
            lambda row, column: entry(center + column - row),
        ).det(method="domain-ge")
    )


def verify_boundary_and_order_obstructions() -> None:
    """Verify CE-130 and the boundary-half-wedge calibration."""

    coefficients = [sp.Integer(1), sp.Integer(1), sp.Rational(4, 5), sp.Rational(1, 10)]
    require(toeplitz_minor(coefficients, 0, 2) == 1, "D(0,2) mismatch")
    require(toeplitz_minor(coefficients, 1, 2) == sp.Rational(1, 5), "D(1,2) mismatch")
    require(toeplitz_minor(coefficients, 2, 2) == sp.Rational(27, 50), "D(2,2) mismatch")
    require(toeplitz_minor(coefficients, 1, 3) == -sp.Rational(1, 2), "D(1,3) mismatch")

    z = sp.symbols("z")
    h_series = sp.series(sp.exp(z) / (1 - z * sp.exp(z)), z, 0, 4).removeO()
    h = [sp.expand(h_series).coeff(z, index) for index in range(4)]
    require(h == [1, 2, sp.Rational(7, 2), sp.Rational(37, 6)], "boundary-germ coefficients changed")
    require(toeplitz_minor(h, 2, 2) == -sp.Rational(1, 12), "boundary-germ interior witness failed")

    for order in range(2, 8):
        for center in range(order):
            if center == 0:
                determinant = sp.Integer(1)
            else:
                determinant = sp.Matrix(
                    center,
                    center,
                    lambda row, column: sp.Rational(
                        1, math.factorial(order + column - row)
                    ),
                ).det(method="domain-ge")
            expected = sp.prod(
                sp.Rational(math.factorial(index), math.factorial(order + index))
                for index in range(center)
            )
            require(
                sp.simplify(determinant - expected) == 0,
                f"boundary factorial determinant failed at ({center},{order})",
            )

    # Normalized Mellin continuation of exp(-u)(1+3u) equals 1+3s.
    s = sp.symbols("s")
    pairing = sp.simplify((sp.gamma(s) + 3 * sp.gamma(s + 1)) / sp.gamma(s))
    require(pairing == 1 + 3 * s, "Riemann-Liouville pairing formula failed")
    require(pairing.subs(s, -sp.Rational(1, 2)) == -sp.Rational(1, 2), "signed boundary witness failed")


def main() -> None:
    """Run every exact post-C-140 synthesis check."""

    verify_component_normal_form()
    verify_tail_asymptotic_recurrence()
    verify_shifted_touchard_determinants()
    verify_fractional_smoothing_obstructions()
    verify_boundary_and_order_obstructions()
    print(
        "PASS: post-C-140 exact order-raising synthesis algebra. "
        "No order-ten, all-order, boundary, Hankel, Stieltjes, or RH "
        "conclusion is licensed."
    )


if __name__ == "__main__":
    main()
