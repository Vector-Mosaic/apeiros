"""Rigorous boundary certificate for the post-C-127 order-five target.

This checker proves only the five one-sided coefficient-boundary signs

    D(k, 5) = det[A_(k+j-i)]_(i,j=0)^4 > 0,  0 <= k <= 4,

with the canonical convention ``A_n = 0`` for ``n < 0``.  The strict tail
``k >= 5`` comes separately from C-124 and C-127 plus the audited confluent
nontriviality argument.  The coefficient balls below are directed enclosures
of the defining theta moments, including the left endpoint, omitted theta-
component, and superexponential right-tail errors supplied by
``check_c90_mellin_loewner_obstruction.moment_ball``.

A passing result closes the finite fifth-order consecutive-coefficient
boundary and certifies CE-124's scoped order-six allocation witness.  It
proves no order above five, neither canonical logarithmic Hankel ladder, no
Stieltjes bridge, and no RH result.
"""

from __future__ import annotations

from math import factorial

import sympy as sp
from flint import arb, arb_mat, ctx

from check_c90_mellin_loewner_obstruction import moment_ball
from check_post_c126_jp_certificate import (
    P_COEFFICIENTS,
    arb_polynomial_evaluate,
    scalar_determinant,
    sigma_derivative,
)


if ctx.dps < 90:
    ctx.dps = 90

ORDER = 5
MAXIMUM_COEFFICIENT = 8


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def reverse_sign(order: int) -> int:
    """Return epsilon_p=(-1)^(p(p-1)/2)."""

    return (-1) ** (order * (order - 1) // 2)


def symbolic_boundary_determinants() -> tuple[tuple[sp.Symbol, ...], list[sp.Expr]]:
    """Return the exact one-sided Toeplitz determinants at centers 0 through 4."""

    coefficients = sp.symbols(f"A0:{MAXIMUM_COEFFICIENT + 1}")

    def coefficient(index: int) -> sp.Expr:
        return coefficients[index] if index >= 0 else sp.Integer(0)

    determinants = []
    for center in range(ORDER):
        matrix = sp.Matrix(
            ORDER,
            ORDER,
            lambda row, column: coefficient(center + column - row),
        )
        determinants.append(sp.expand(matrix.det()))

    require(
        determinants[0] == coefficients[0] ** ORDER,
        "the k=0 boundary determinant is not the expected triangular A_0^5",
    )
    return coefficients, determinants


def verify_canonical_scaling() -> None:
    """Check the A-to-h scaling even when zero padding is present."""

    coefficients, paper_determinants = symbolic_boundary_determinants()
    a0 = sp.symbols("a0", positive=True)

    def paper(index: int) -> sp.Expr:
        return coefficients[index] if index >= 0 else sp.Integer(0)

    def canonical(index: int) -> sp.Expr:
        return (
            4**index * coefficients[index] / a0
            if index >= 0
            else sp.Integer(0)
        )

    for center in range(ORDER):
        canonical_matrix = sp.Matrix(
            ORDER,
            ORDER,
            lambda row, column: canonical(center + column - row),
        )
        expected = a0 ** (-ORDER) * 4 ** (ORDER * center) * paper_determinants[center]
        require(
            sp.expand(canonical_matrix.det() - expected) == 0,
            f"canonical coefficient scaling failed at k={center}",
        )
    print("exact zero-padded A-to-h determinant scaling verified for k=0,...,4")


def verify_dual_jacobi_trudi_boundary() -> None:
    """Verify the exact reciprocal-series reduction of every boundary minor."""

    coefficients, paper_determinants = symbolic_boundary_determinants()
    normalized = [sp.Integer(1)]
    normalized.extend(
        coefficients[index] / coefficients[0]
        for index in range(1, MAXIMUM_COEFFICIENT + 1)
    )

    # E(z)=1/H(-z), H(z)=sum h_n z^n.  The recurrence is the exact
    # coefficient identity E(z)H(-z)=1.
    reciprocal = [sp.Integer(1)]
    for degree in range(1, MAXIMUM_COEFFICIENT + 1):
        reciprocal.append(
            sp.cancel(
                -sum(
                    (-1) ** index
                    * normalized[index]
                    * reciprocal[degree - index]
                    for index in range(1, degree + 1)
                )
            )
        )

    for center in range(ORDER):
        if center == 0:
            dual = sp.Integer(1)
        else:
            dual = sp.Matrix(
                center,
                center,
                lambda row, column: reciprocal[ORDER + column - row],
            ).det(method="domain-ge")
        require(
            sp.cancel(paper_determinants[center] / coefficients[0] ** ORDER - dual)
            == 0,
            f"dual Jacobi-Trudi identity failed at k={center}",
        )
    print("exact dual Jacobi-Trudi boundary reduction verified for k=0,...,4")


def theta_coefficient_balls() -> tuple[list[arb], list[dict[str, arb]]]:
    """Enclose A_n = lambda(2n+1) for 0 <= n <= 8."""

    coefficients: list[arb] = []
    error_ledgers: list[dict[str, arb]] = []
    for index in range(MAXIMUM_COEFFICIENT + 1):
        moment, errors = moment_ball(2 * index, 0)
        coefficient = moment / arb(factorial(2 * index))
        require(coefficient.lower() > 0, f"A_{index} is not certified positive")
        coefficients.append(coefficient)
        error_ledgers.append(errors)
        print(f"A_{index} = {coefficient}")
    return coefficients, error_ledgers


def evaluate_symbolic_polynomial(
    expression: sp.Expr,
    symbols: tuple[sp.Symbol, ...],
    values: list[arb],
) -> arb:
    """Evaluate an exact multivariate polynomial using directed Arb arithmetic."""

    polynomial = sp.Poly(expression, *symbols)
    total = arb(0)
    for exponents, integer_coefficient in polynomial.terms():
        term = arb(int(integer_coefficient))
        for value, exponent in zip(values, exponents):
            if exponent:
                term *= value**exponent
        total += term
    return total


def certify_boundary_determinants(coefficients: list[arb]) -> list[arb]:
    """Certify every boundary determinant by two agreeing interval routes."""

    symbols, symbolic_determinants = symbolic_boundary_determinants()

    def coefficient(index: int) -> arb:
        return coefficients[index] if index >= 0 else arb(0)

    determinants: list[arb] = []
    for center, symbolic in enumerate(symbolic_determinants):
        matrix = arb_mat(
            ORDER,
            ORDER,
            [
                coefficient(center + column - row)
                for row in range(ORDER)
                for column in range(ORDER)
            ],
        )
        direct = matrix.det()
        expanded = evaluate_symbolic_polynomial(symbolic, symbols, coefficients)
        require(
            (direct - expanded).contains(0),
            f"direct and expanded determinant enclosures disagree at k={center}",
        )
        require(direct.lower() > 0, f"D({center},5) is not certified positive")
        require(expanded.lower() > 0, f"expanded D({center},5) is not positive")
        normalized = direct / coefficients[center] ** ORDER
        require(
            normalized.lower() > 0,
            f"normalized D({center},5) is not certified positive",
        )
        determinants.append(direct)
        print(f"D({center},5) = {direct}")
        print(f"D({center},5) / A_{center}^5 = {normalized}")
    return determinants


def certify_p6_mixed_allocation_obstruction(a0: arb) -> None:
    """Refute only the literal uniform p=6 extension of C-127's J_p sign."""

    order = 6
    q = arb.pi()
    # The actual n=2 remote column in C-126 has Z=n^2 Q=4*pi.
    z = 4 * q
    scaled_gamma = z.exp() * z.gamma_upper(arb(5) / 4) / z ** (arb(5) / 4)
    remote = [arb(1) / 2 - scaled_gamma / 8]
    remote.extend(
        -arb_polynomial_evaluate(P_COEFFICIENTS[row - 1], z)
        for row in range(1, order)
    )
    normalized_matrix = [
        [sigma_derivative(q, row + column, 0) for column in range(order - 1)]
        + [remote[row]]
        for row in range(order)
    ]
    signed_mixed = reverse_sign(order) * scalar_determinant(normalized_matrix)
    require(
        signed_mixed.upper() < 0,
        "the actual n=2 normalized J_6 package is not certified negative",
    )

    # The negative package does not refute the aggregate sixth Wronskian.
    # At x=0, Psi_1(0)=A_0 and Psi_1^(d)=-Phi^(d-1) for d>=1.
    base_factor = q * (-q).exp()

    def tail_derivative(order_: int) -> arb:
        if order_ == 0:
            return a0
        return -base_factor * sigma_derivative(q, order_ - 1, 0)

    wronskian = arb_mat(
        order,
        order,
        [
            tail_derivative(row + column)
            for row in range(order)
            for column in range(order)
        ],
    ).det()
    signed_wronskian = reverse_sign(order) * wronskian
    require(
        signed_wronskian.lower() > 0,
        "the aggregate origin W_6 discriminator is not certified positive",
    )
    print(f"CE-124 actual n=2 signed normalized J_6 witness = {signed_mixed}")
    print(f"aggregate signed W_6[Psi_1](0) discriminator = {signed_wronskian}")


def verify_error_ledgers(error_ledgers: list[dict[str, arb]]) -> None:
    """Ensure every coefficient carries all three explicit truncation errors."""

    expected = {"left", "theta", "right"}
    for index, errors in enumerate(error_ledgers):
        require(set(errors) == expected, f"A_{index} error ledger is incomplete")
        require(
            all(error.lower() >= 0 for error in errors.values()),
            f"A_{index} has a negative error bound",
        )
    print("all coefficient enclosures include left, theta-index, and right tails")


def main() -> None:
    verify_canonical_scaling()
    verify_dual_jacobi_trudi_boundary()
    coefficients, error_ledgers = theta_coefficient_balls()
    verify_error_ledgers(error_ledgers)
    certify_boundary_determinants(coefficients)
    certify_p6_mixed_allocation_obstruction(coefficients[0])
    print(
        "RIGOROUS FINITE RESULT: D(k,5)>0 for 0<=k<=4. The separately "
        "audited strict C-124/C-127 composition gives D(k,5)>0 for k>=5. "
        "CE-124 excludes only uniform mixed-column positivity at p=6; no "
        "all-order coefficient, Hankel, Stieltjes, or RH theorem follows."
    )


if __name__ == "__main__":
    main()
