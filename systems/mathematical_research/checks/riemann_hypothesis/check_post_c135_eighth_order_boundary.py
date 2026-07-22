"""Rigorous boundary certificate for the post-C-135 order-eight target.

This checker proves only the eight one-sided coefficient-boundary signs

    D(k, 8) = det[A_(k+j-i)]_(i,j=0)^7 > 0,  0 <= k <= 7,

with the canonical convention ``A_n = 0`` for ``n < 0``.  The strict tail
``k >= 8`` comes separately from C-124 and C-135 plus the audited confluent
nontriviality argument.  The coefficient balls below are directed enclosures
of the defining theta moments, including the left endpoint, omitted theta-
component, and superexponential right-tail errors supplied by the canonical
``check_c90_mellin_loewner_obstruction.moment_ball`` implementation.

A passing result closes only the finite eighth-order consecutive-coefficient
boundary.  It proves no order above eight, neither canonical logarithmic
Hankel ladder, no Stieltjes bridge, and no Riemann Hypothesis result.
"""

from __future__ import annotations

import hashlib
import os
from functools import cache
from math import factorial
from pathlib import Path

import sympy as sp
from flint import arb, arb_mat, ctx

import check_c90_mellin_loewner_obstruction as moment_source


MINIMUM_DPS = max(180, int(os.environ.get("RH_C136_ARB_DPS", "180")))
ctx.dps = max(ctx.dps, MINIMUM_DPS)

ORDER = 8
MAXIMUM_COEFFICIENT = 14
EXPECTED_TERM_COUNTS = (1, 22, 149, 542, 1337, 2516, 3766, 4782)
EXPECTED_SIGN_COUNTS = (
    (1, 0),
    (12, 10),
    (77, 72),
    (270, 272),
    (672, 665),
    (1239, 1277),
    (1863, 1903),
    (2369, 2413),
)
EXPECTED_MAX_ABSOLUTE_COEFFICIENT = (1, 20, 33, 36, 72, 72, 72, 72)
EXPECTED_MOMENT_SOURCE_SHA256 = (
    "f10cf0723aa04c770c4b3c63ce1fca99d7db80738831587d8fea50ec301287f2"
)


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def reverse_sign(order: int) -> int:
    """Return epsilon_r=(-1)^(r(r-1)/2)."""

    return (-1) ** (order * (order - 1) // 2)


@cache
def symbolic_boundary_determinants() -> tuple[tuple[sp.Symbol, ...], tuple[sp.Expr, ...]]:
    """Return the exact zero-padded determinants at centers zero through seven."""

    coefficients = sp.symbols(f"A0:{MAXIMUM_COEFFICIENT + 1}")

    def coefficient(index: int) -> sp.Expr:
        return coefficients[index] if index >= 0 else sp.Integer(0)

    determinants: list[sp.Expr] = []
    for center in range(ORDER):
        matrix = sp.Matrix(
            ORDER,
            ORDER,
            lambda row, column: coefficient(center + column - row),
        )
        determinants.append(sp.expand(matrix.det(method="domain-ge")))

    require(
        determinants[0] == coefficients[0] ** ORDER,
        "the k=0 boundary determinant is not the expected triangular A_0^8",
    )
    polynomials = tuple(
        sp.Poly(determinant, *coefficients) for determinant in determinants
    )
    term_counts = tuple(len(polynomial.terms()) for polynomial in polynomials)
    require(
        term_counts == EXPECTED_TERM_COUNTS,
        "the exact p=8 boundary polynomial ledger changed",
    )
    sign_counts = tuple(
        (
            sum(int(integer_coefficient) > 0 for _, integer_coefficient in polynomial.terms()),
            sum(int(integer_coefficient) < 0 for _, integer_coefficient in polynomial.terms()),
        )
        for polynomial in polynomials
    )
    require(
        sign_counts == EXPECTED_SIGN_COUNTS,
        "the signed p=8 boundary polynomial ledger changed",
    )
    maximum_coefficients = tuple(
        max(abs(int(integer_coefficient)) for _, integer_coefficient in polynomial.terms())
        for polynomial in polynomials
    )
    require(
        maximum_coefficients == EXPECTED_MAX_ABSOLUTE_COEFFICIENT,
        "the p=8 boundary coefficient magnitudes changed",
    )
    require(
        all(polynomial.content() == 1 for polynomial in polynomials),
        "a p=8 boundary polynomial lost integer content one",
    )
    for center, polynomial in enumerate(polynomials):
        for exponents, _integer_coefficient in polynomial.terms():
            require(
                all(
                    exponent == 0
                    for index, exponent in enumerate(exponents)
                    if index > center + ORDER - 1
                ),
                f"D({center},8) uses a coefficient beyond A_{center + ORDER - 1}",
            )
    return coefficients, tuple(determinants)


def verify_source_integrity() -> None:
    """Pin the inherited moment enclosure and the finite p=8 input range."""

    expected_tolerance = arb("1e-52")
    tolerance_lower_ratio = arb("0.999999999999")
    tolerance_upper_ratio = arb("1.000000000001")
    source_path = Path(moment_source.__file__).resolve()
    source_sha256 = hashlib.sha256(source_path.read_bytes()).hexdigest()
    require(
        moment_source.moment_ball.__module__
        == "check_c90_mellin_loewner_obstruction",
        "the canonical moment_ball implementation was replaced",
    )
    require(
        source_sha256 == EXPECTED_MOMENT_SOURCE_SHA256,
        "the audited canonical moment source bytes changed",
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
        "the p=8 boundary input range must be exactly A_0 through A_14",
    )
    print(
        "canonical moment source verified: theta indices 1..5, "
        "x in [-60,1], complete left/theta/right tails, A_0..A_14, "
        f"sha256={source_sha256}"
    )


def verify_canonical_scaling() -> None:
    """Check the A-to-h scaling monomial by monomial with zero padding."""

    coefficients, paper_determinants = symbolic_boundary_determinants()
    for center, determinant in enumerate(paper_determinants):
        polynomial = sp.Poly(determinant, *coefficients)
        for exponents, _integer_coefficient in polynomial.terms():
            require(
                sum(exponents) == ORDER,
                f"determinant degree changed at k={center}",
            )
            require(
                sum(index * exponent for index, exponent in enumerate(exponents))
                == ORDER * center,
                f"coefficient-index weight changed at k={center}",
            )
    print(
        "exact zero-padded A-to-h scaling verified termwise for k=0,...,7: "
        "det[b_(k+j-i)]=A_0^(-8) 4^(8k) D(k,8)"
    )


def verify_dual_jacobi_trudi_indices() -> None:
    """Check every index used by the reciprocal-series boundary reduction."""

    for center in range(1, ORDER):
        indices = [
            ORDER + column - row
            for row in range(center)
            for column in range(center)
        ]
        require(
            min(indices) == ORDER - center + 1,
            f"dual minimum index is wrong at k={center}",
        )
        require(
            max(indices) == ORDER + center - 1,
            f"dual maximum index is wrong at k={center}",
        )
        require(
            max(indices) <= MAXIMUM_COEFFICIENT,
            f"dual boundary at k={center} exceeds A_14",
        )
    print(
        "dual Jacobi-Trudi boundary indices verified for k=0,...,7; "
        "the largest reciprocal index is fourteen"
    )


def verify_reciprocal_sign_convention() -> None:
    """Fail-close on E(z)=1/H(-z), whose sign is subtle at even order."""

    h1, h2, h3 = sp.symbols("h1 h2 h3")
    normalized = [sp.Integer(1), h1, h2, h3]
    reciprocal = [sp.Integer(1)]
    for degree in range(1, 4):
        reciprocal.append(
            sp.expand(
                sum(
                    (-1) ** (index - 1)
                    * normalized[index]
                    * reciprocal[degree - index]
                    for index in range(1, degree + 1)
                )
            )
        )
    require(reciprocal[1] == h1, "the E(z)=1/H(-z) linear sign changed")
    require(
        reciprocal[2] == h1**2 - h2,
        "the E(z)=1/H(-z) quadratic recurrence changed",
    )
    require(
        reciprocal[3] == h1**3 - 2 * h1 * h2 + h3,
        "the E(z)=1/H(-z) cubic recurrence changed",
    )
    for degree in range(1, 4):
        coefficient = sp.expand(
            sum(
                (-1) ** index
                * normalized[index]
                * reciprocal[degree - index]
                for index in range(degree + 1)
            )
        )
        require(coefficient == 0, f"H(-z)E(z)=1 failed at degree {degree}")
    print("exact E(z)=1/H(-z) reciprocal sign convention verified")


def verify_tail_composition_indices() -> None:
    """Check the exact C-124 r=8,m=2 threshold and orientation data."""

    require(reverse_sign(ORDER) == 1, "epsilon_8 must equal +1")
    # C-124 has mu=k-r-(m+1)/2=k-19/2 and s_j=t_j=mu+2j.
    threshold_parameters = [
        sp.Rational(-3, 2) + 2 * index for index in range(1, ORDER + 1)
    ]
    require(
        threshold_parameters
        == [
            sp.Rational(1, 2),
            sp.Rational(5, 2),
            sp.Rational(9, 2),
            sp.Rational(13, 2),
            sp.Rational(17, 2),
            sp.Rational(21, 2),
            sp.Rational(25, 2),
            sp.Rational(29, 2),
        ],
        "the r=8,m=2 threshold parameters are misindexed",
    )
    require(
        all(parameter > 0 for parameter in threshold_parameters),
        "the k=8 gamma-compound parameters are not strictly positive",
    )
    require(
        ORDER * (ORDER - 1) == 56,
        "the two-sided p=8 confluent exponent changed",
    )
    print(
        "exact C-124 r=8,m=2 tail interface verified: k>=8, "
        "epsilon_8=+1, threshold parameters=(1/2,5/2,...,29/2), "
        "confluent exponent=56; k=0,...,7 remain separate"
    )


def theta_coefficient_balls() -> tuple[list[arb], list[dict[str, arb]]]:
    """Enclose A_n=lambda(2n+1) for zero through fourteen."""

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
    """Return coefficients of E(z)=1/H(-z) through degree fourteen."""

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


def subset_determinant(matrix: list[list[arb]]) -> arb:
    """Evaluate a determinant by row/subset dynamic programming."""

    size = len(matrix)
    states: dict[int, arb] = {0: arb(1)}
    for row in range(size):
        next_states: dict[int, arb] = {}
        for mask, value in states.items():
            for column in range(size):
                bit = 1 << column
                if mask & bit:
                    continue
                term = value * matrix[row][column]
                if ((mask >> (column + 1)).bit_count() & 1) == 1:
                    term = -term
                new_mask = mask | bit
                next_states[new_mask] = next_states.get(new_mask, arb(0)) + term
        states = next_states
    return states[(1 << size) - 1]


def certify_boundary_determinants(coefficients: list[arb]) -> list[arb]:
    """Certify every boundary determinant by three algebraic interval routes."""

    symbols, symbolic_determinants = symbolic_boundary_determinants()
    reciprocal = reciprocal_series_directed(coefficients)

    def coefficient(index: int) -> arb:
        return coefficients[index] if index >= 0 else arb(0)

    determinants: list[arb] = []
    for center, symbolic in enumerate(symbolic_determinants):
        entries = [
            [
                coefficient(center + column - row)
                for column in range(ORDER)
            ]
            for row in range(ORDER)
        ]
        direct = arb_mat(ORDER, ORDER, [value for row in entries for value in row]).det()
        transposed = arb_mat(
            ORDER,
            ORDER,
            [
                coefficient(center + row - column)
                for row in range(ORDER)
                for column in range(ORDER)
            ],
        ).det()
        subset = subset_determinant(entries)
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
            (direct - transposed).contains(0),
            f"direct and transposed determinant enclosures disagree at k={center}",
        )
        require(
            (direct - subset).contains(0),
            f"direct and subset-DP determinant enclosures disagree at k={center}",
        )
        require(
            (direct - dual).contains(0),
            f"direct and dual determinant enclosures disagree at k={center}",
        )
        require(direct.lower() > 0, f"D({center},8) is not certified positive")
        require(
            transposed.lower() > 0,
            f"transposed D({center},8) is not certified positive",
        )
        require(
            subset.lower() > 0,
            f"subset-DP D({center},8) is not certified positive",
        )
        require(
            expanded.lower() > 0,
            f"expanded D({center},8) is not certified positive",
        )
        require(dual.lower() > 0, f"dual D({center},8) is not certified positive")
        normalized = direct / coefficients[center] ** ORDER
        require(
            normalized.lower() > 0,
            f"normalized D({center},8) is not certified positive",
        )
        determinants.append(direct)
        print(f"D({center},8) = {direct}")
        print(f"transposed D({center},8) = {transposed}")
        print(f"subset-DP D({center},8) = {subset}")
        print(f"expanded D({center},8) = {expanded}")
        print(f"dual D({center},8) = {dual}")
        print(f"D({center},8) / A_{center}^8 = {normalized}")
    return determinants


def main() -> None:
    # Other exact-check modules share python-flint's global context.  Reassert
    # the proof-specific floor when this checker runs inside the aggregate suite.
    ctx.dps = max(ctx.dps, MINIMUM_DPS)
    verify_source_integrity()
    verify_canonical_scaling()
    verify_dual_jacobi_trudi_indices()
    verify_reciprocal_sign_convention()
    verify_tail_composition_indices()
    coefficients, error_ledgers = theta_coefficient_balls()
    verify_error_ledgers(error_ledgers)
    certify_boundary_determinants(coefficients)
    print(
        "RIGOROUS FINITE RESULT: D(k,8)>0 for 0<=k<=7. The separately "
        "audited strict C-124/C-135 composition gives D(k,8)>0 for k>=8. "
        "No order above eight, all-order coefficient, Hankel, Stieltjes, or "
        "RH theorem follows."
    )


if __name__ == "__main__":
    main()
