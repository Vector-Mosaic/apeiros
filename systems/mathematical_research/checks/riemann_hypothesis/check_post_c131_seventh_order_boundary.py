"""Rigorous boundary certificate for the post-C-131 order-seven target.

This checker proves only the seven one-sided coefficient-boundary signs

    D(k, 7) = det[A_(k+j-i)]_(i,j=0)^6 > 0,  0 <= k <= 6,

with the canonical convention ``A_n = 0`` for ``n < 0``.  The strict tail
``k >= 7`` comes separately from C-124 and C-131 plus the audited confluent
nontriviality argument.  The coefficient balls below are directed enclosures
of the defining theta moments, including the left endpoint, omitted theta-
component, and superexponential right-tail errors supplied by the canonical
``check_c90_mellin_loewner_obstruction.moment_ball`` implementation.

A passing result closes only the finite seventh-order consecutive-coefficient
boundary.  It proves no order above seven, neither canonical logarithmic
Hankel ladder, no Stieltjes bridge, and no Riemann Hypothesis result.
"""

from __future__ import annotations

from math import factorial

import sympy as sp
from flint import arb, arb_mat, ctx

import check_c90_mellin_loewner_obstruction as moment_source


if ctx.dps < 130:
    ctx.dps = 130

ORDER = 7
MAXIMUM_COEFFICIENT = 12
EXPECTED_TERM_COUNTS = (1, 15, 83, 243, 502, 785, 1016)


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def reverse_sign(order: int) -> int:
    """Return epsilon_r=(-1)^(r(r-1)/2)."""

    return (-1) ** (order * (order - 1) // 2)


def symbolic_boundary_determinants() -> tuple[tuple[sp.Symbol, ...], list[sp.Expr]]:
    """Return the exact zero-padded determinants at centers zero through six."""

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
        "the k=0 boundary determinant is not the expected triangular A_0^7",
    )
    term_counts = tuple(
        len(sp.Poly(determinant, *coefficients).terms())
        for determinant in determinants
    )
    require(
        term_counts == EXPECTED_TERM_COUNTS,
        "the exact p=7 boundary polynomial ledger changed",
    )
    return coefficients, determinants


def verify_source_integrity() -> None:
    """Pin the inherited moment enclosure and the finite p=7 input range."""

    expected_tolerance = arb("1e-52")
    tolerance_lower_ratio = arb("0.999999999999")
    tolerance_upper_ratio = arb("1.000000000001")
    require(
        moment_source.moment_ball.__module__
        == "check_c90_mellin_loewner_obstruction",
        "the canonical moment_ball implementation was replaced",
    )
    require(moment_source.N_THETA == 5, "the theta truncation changed")
    require(moment_source.X_LEFT == 60, "the left integration cutoff changed")
    require(moment_source.Y_RIGHT == 1, "the right integration cutoff changed")
    relative_tolerance_ratio = moment_source.REL_TOL / expected_tolerance
    require(
        relative_tolerance_ratio.lower() > tolerance_lower_ratio
        and relative_tolerance_ratio.upper() < tolerance_upper_ratio,
        "the relative integration tolerance changed",
    )
    absolute_tolerance_ratio = moment_source.ABS_TOL / expected_tolerance
    require(
        absolute_tolerance_ratio.lower() > tolerance_lower_ratio
        and absolute_tolerance_ratio.upper() < tolerance_upper_ratio,
        "the absolute integration tolerance changed",
    )
    require(
        MAXIMUM_COEFFICIENT == 2 * (ORDER - 1),
        "the p=7 boundary input range must be exactly A_0 through A_12",
    )
    print(
        "canonical moment source verified: theta indices 1..5, "
        "x in [-60,1], complete left/theta/right tails, A_0..A_12"
    )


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
    print("exact zero-padded A-to-h determinant scaling verified for k=0,...,6")


def reciprocal_series_symbolic(
    coefficients: tuple[sp.Symbol, ...],
) -> list[sp.Expr]:
    """Return coefficients of E(z)=1/H(-z) through degree twelve."""

    normalized = [sp.Integer(1)]
    normalized.extend(
        coefficients[index] / coefficients[0]
        for index in range(1, MAXIMUM_COEFFICIENT + 1)
    )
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
    return reciprocal


def verify_dual_jacobi_trudi_boundary() -> None:
    """Verify the exact reciprocal-series reduction of every boundary minor."""

    coefficients, paper_determinants = symbolic_boundary_determinants()
    reciprocal = reciprocal_series_symbolic(coefficients)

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
            sp.cancel(
                paper_determinants[center] / coefficients[0] ** ORDER - dual
            )
            == 0,
            f"dual Jacobi-Trudi identity failed at k={center}",
        )
    print("exact dual Jacobi-Trudi boundary reduction verified for k=0,...,6")


def verify_tail_composition_indices() -> None:
    """Check the exact C-124 r=7,m=1 threshold and orientation data."""

    require(reverse_sign(ORDER) == -1, "epsilon_7 must equal -1")
    # C-124 has mu=k-r-(m+1)/2=k-8 and s_j=t_j=mu+2j.
    threshold_parameters = [7 - 8 + 2 * index for index in range(1, ORDER + 1)]
    require(
        threshold_parameters == [1, 3, 5, 7, 9, 11, 13],
        "the r=7,m=1 threshold parameters are misindexed",
    )
    require(
        all(parameter > 0 for parameter in threshold_parameters),
        "the k=7 gamma-compound parameters are not strictly positive",
    )
    require(
        ORDER * (ORDER - 1) == 42,
        "the two-sided p=7 confluent exponent changed",
    )
    print(
        "exact C-124 r=7,m=1 tail interface verified: k>=7, "
        "epsilon_7=-1, threshold parameters=(1,3,5,7,9,11,13), "
        "confluent exponent=42; the k=6 endpoint is nonnegative only"
    )


def theta_coefficient_balls() -> tuple[list[arb], list[dict[str, arb]]]:
    """Enclose A_n=lambda(2n+1) for zero through twelve."""

    coefficients: list[arb] = []
    error_ledgers: list[dict[str, arb]] = []
    for index in range(MAXIMUM_COEFFICIENT + 1):
        moment, errors = moment_source.moment_ball(2 * index, 0)
        coefficient = moment / arb(factorial(2 * index))
        require(coefficient.lower() > 0, f"A_{index} is not certified positive")
        coefficients.append(coefficient)
        error_ledgers.append(errors)
        print(f"A_{index} = {coefficient}")
    return coefficients, error_ledgers


def verify_error_ledgers(error_ledgers: list[dict[str, arb]]) -> None:
    """Ensure every coefficient carries all three explicit truncation errors."""

    expected = {"left", "theta", "right"}
    require(
        len(error_ledgers) == MAXIMUM_COEFFICIENT + 1,
        "the coefficient error-ledger count is incomplete",
    )
    for index, errors in enumerate(error_ledgers):
        require(set(errors) == expected, f"A_{index} error ledger is incomplete")
        require(
            all(error.lower() >= 0 for error in errors.values()),
            f"A_{index} has a negative error bound",
        )
    print("all coefficient enclosures include left, theta-index, and right tails")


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


def reciprocal_series_directed(coefficients: list[arb]) -> list[arb]:
    """Return the directed reciprocal-series coefficients through degree twelve."""

    normalized = [arb(1)]
    normalized.extend(
        coefficients[index] / coefficients[0]
        for index in range(1, MAXIMUM_COEFFICIENT + 1)
    )
    reciprocal = [arb(1)]
    for degree in range(1, MAXIMUM_COEFFICIENT + 1):
        reciprocal.append(
            sum(
                (-1) ** (index - 1)
                * normalized[index]
                * reciprocal[degree - index]
                for index in range(1, degree + 1)
            )
        )
    return reciprocal


def certify_boundary_determinants(coefficients: list[arb]) -> list[arb]:
    """Certify every boundary determinant by three independent interval routes."""

    symbols, symbolic_determinants = symbolic_boundary_determinants()
    reciprocal = reciprocal_series_directed(coefficients)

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
        require(direct.lower() > 0, f"D({center},7) is not certified positive")
        require(
            expanded.lower() > 0,
            f"expanded D({center},7) is not certified positive",
        )
        require(dual.lower() > 0, f"dual D({center},7) is not certified positive")
        normalized = direct / coefficients[center] ** ORDER
        require(
            normalized.lower() > 0,
            f"normalized D({center},7) is not certified positive",
        )
        determinants.append(direct)
        print(f"D({center},7) = {direct}")
        print(f"dual D({center},7) = {dual}")
        print(f"D({center},7) / A_{center}^7 = {normalized}")
    return determinants


def main() -> None:
    verify_source_integrity()
    verify_canonical_scaling()
    verify_dual_jacobi_trudi_boundary()
    verify_tail_composition_indices()
    coefficients, error_ledgers = theta_coefficient_balls()
    verify_error_ledgers(error_ledgers)
    certify_boundary_determinants(coefficients)
    print(
        "RIGOROUS FINITE RESULT: D(k,7)>0 for 0<=k<=6. The separately "
        "audited strict C-124/C-131 composition gives D(k,7)>0 for k>=7. "
        "No order above seven, all-order coefficient, Hankel, Stieltjes, or "
        "RH theorem follows."
    )


if __name__ == "__main__":
    main()
