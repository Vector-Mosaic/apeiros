"""Rigorous boundary certificate for the post-C-129 order-six target.

This checker proves only the six one-sided coefficient-boundary signs

    D(k, 6) = det[A_(k+j-i)]_(i,j=0)^5 > 0,  0 <= k <= 5,

with the canonical convention ``A_n = 0`` for ``n < 0``.  The strict tail
``k >= 6`` comes separately from C-124 and C-129 plus the audited confluent
nontriviality argument.  The coefficient balls below are directed enclosures
of the defining theta moments, including the left endpoint, omitted theta-
component, and superexponential right-tail errors supplied by
``check_c90_mellin_loewner_obstruction.moment_ball``.

A passing result closes the finite sixth-order consecutive-coefficient
boundary.  It proves no order above six, neither canonical logarithmic Hankel
ladder, no Stieltjes bridge, and no RH result.
"""

from __future__ import annotations

from math import factorial

import sympy as sp
from flint import arb, arb_mat, ctx

from check_c90_mellin_loewner_obstruction import moment_ball


if ctx.dps < 110:
    ctx.dps = 110

ORDER = 6
MAXIMUM_COEFFICIENT = 10


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def reverse_sign(order: int) -> int:
    """Return epsilon_r=(-1)^(r(r-1)/2)."""

    return (-1) ** (order * (order - 1) // 2)


def symbolic_boundary_determinants() -> tuple[tuple[sp.Symbol, ...], list[sp.Expr]]:
    """Return the exact one-sided Toeplitz determinants at centers 0 through 5."""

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
        determinants.append(sp.expand(matrix.det(method="domain-ge")))

    require(
        determinants[0] == coefficients[0] ** ORDER,
        "the k=0 boundary determinant is not the expected triangular A_0^6",
    )
    return coefficients, determinants


def verify_canonical_scaling() -> None:
    """Check the A-to-h scaling even when zero padding is present."""

    coefficients, paper_determinants = symbolic_boundary_determinants()
    a0 = sp.symbols("a0", positive=True)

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
        expected = (
            a0 ** (-ORDER)
            * 4 ** (ORDER * center)
            * paper_determinants[center]
        )
        require(
            sp.expand(canonical_matrix.det(method="domain-ge") - expected) == 0,
            f"canonical coefficient scaling failed at k={center}",
        )
    print("exact zero-padded A-to-h determinant scaling verified for k=0,...,5")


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
    print("exact dual Jacobi-Trudi boundary reduction verified for k=0,...,5")


def verify_tail_composition_indices() -> None:
    """Check the exact C-124 r=6,m=1 threshold and orientation data."""

    require(reverse_sign(ORDER) == -1, "epsilon_6 must equal -1")
    # C-124 has mu=k-r-(m+1)/2=k-7 and s_j=t_j=mu+2j.
    threshold_parameters = [6 - 7 + 2 * index for index in range(1, ORDER + 1)]
    require(
        threshold_parameters == [1, 3, 5, 7, 9, 11],
        "the r=6,m=1 threshold parameters are misindexed",
    )
    require(
        all(parameter > 0 for parameter in threshold_parameters),
        "the k=6 gamma-compound parameters are not strictly positive",
    )
    print(
        "exact C-124 r=6,m=1 threshold verified: k>=6, "
        "epsilon_6=-1, threshold parameters=(1,3,5,7,9,11)"
    )


def theta_coefficient_balls() -> tuple[list[arb], list[dict[str, arb]]]:
    """Enclose A_n = lambda(2n+1) for 0 <= n <= 10."""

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
    """Certify every boundary determinant by three agreeing interval routes."""

    symbols, symbolic_determinants = symbolic_boundary_determinants()

    normalized_coefficients = [arb(1)]
    normalized_coefficients.extend(
        coefficients[index] / coefficients[0]
        for index in range(1, MAXIMUM_COEFFICIENT + 1)
    )
    reciprocal = [arb(1)]
    for degree in range(1, MAXIMUM_COEFFICIENT + 1):
        reciprocal.append(
            sum(
                (-1) ** (index - 1)
                * normalized_coefficients[index]
                * reciprocal[degree - index]
                for index in range(1, degree + 1)
            )
        )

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
        if center == 0:
            dual = coefficients[0] ** ORDER
        else:
            dual = coefficients[0] ** ORDER * arb_mat(
                center,
                center,
                [
                    reciprocal[ORDER + column - row]
                    for row in range(center)
                    for column in range(center)
                ],
            ).det()
        require(
            (direct - expanded).contains(0),
            f"direct and expanded determinant enclosures disagree at k={center}",
        )
        require(
            (direct - dual).contains(0),
            f"direct and dual determinant enclosures disagree at k={center}",
        )
        require(direct.lower() > 0, f"D({center},6) is not certified positive")
        require(expanded.lower() > 0, f"expanded D({center},6) is not positive")
        require(dual.lower() > 0, f"dual D({center},6) is not positive")
        normalized_determinant = direct / coefficients[center] ** ORDER
        require(
            normalized_determinant.lower() > 0,
            f"normalized D({center},6) is not certified positive",
        )
        determinants.append(direct)
        print(f"D({center},6) = {direct}")
        print(f"dual D({center},6) = {dual}")
        print(f"D({center},6) / A_{center}^6 = {normalized_determinant}")
    return determinants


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
    verify_tail_composition_indices()
    coefficients, error_ledgers = theta_coefficient_balls()
    verify_error_ledgers(error_ledgers)
    certify_boundary_determinants(coefficients)
    print(
        "RIGOROUS FINITE RESULT: D(k,6)>0 for 0<=k<=5. The separately "
        "audited strict C-124/C-129 composition gives D(k,6)>0 for k>=6. "
        "No order above six, all-order coefficient, Hankel, Stieltjes, or RH "
        "theorem follows."
    )


if __name__ == "__main__":
    main()
