"""Rigorous canonical-moment certificate for the C-139 order-nine boundary.

This checker proves only

    D(k, 9) = det[A_(k+j-i)]_(i,j=0)^8 > 0,  0 <= k <= 9,

with ``A_n = 0`` for ``n < 0``.  C-139 separately proves the strict tail
``k >= 10``.  The coefficient balls below are directed enclosures of the
defining complete theta moments and include the canonical left-endpoint,
omitted-theta-index, and right-tail errors.

A passing result closes one finite coefficient order.  It proves no order
above nine, neither logarithmic Hankel ladder, no Stieltjes bridge, and no
Riemann Hypothesis result.
"""

from __future__ import annotations

import hashlib
import os
from functools import cache
from itertools import permutations
from math import factorial
from pathlib import Path

import sympy as sp
from flint import arb, arb_mat, ctx

import check_c90_mellin_loewner_obstruction as moment_source


MINIMUM_DPS = max(240, int(os.environ.get("RH_C140_ARB_DPS", "240")))
ctx.dps = max(ctx.dps, MINIMUM_DPS)

ORDER = 9
BOUNDARY_CENTERS = 10
MAXIMUM_COEFFICIENT = 17
CERTIFICATE_THETA_COMPONENTS = 6
EXPECTED_TERM_COUNTS = (1, 30, 260, 1124, 3356, 7345, 12955, 18871, 23653, 23653)
EXPECTED_SIGN_COUNTS = (
    (1, 0),
    (16, 14),
    (135, 125),
    (564, 560),
    (1666, 1690),
    (3625, 3720),
    (6387, 6568),
    (9342, 9529),
    (11711, 11942),
    (11711, 11942),
)
EXPECTED_NONZERO_PERMUTATIONS = (
    1,
    256,
    4374,
    24576,
    75000,
    155520,
    246960,
    322560,
    362880,
    362880,
)
EXPECTED_MAX_ABSOLUTE_COEFFICIENT = (1, 30, 64, 84, 116, 116, 116, 116, 116, 116)
EXPECTED_POLYNOMIAL_SHA256 = (
    "6e91011ed0f22082b7c8cfdec8d70ecf9e7d37d1276f3a28a9a32a8e66fd43a1",
    "3f6c5e19b705f5a24f74047ddf54137055949f99fb1e03b76fdccc9a99476967",
    "85aa7332bd3ada9c3f26fca4a30acd7097ecfa8314d19da62d1a79d4058b4509",
    "3de1a06445b0e477e20613abc7f073f3e2bd9cc5b4959f1fba7f70e52266a767",
    "c6e9b71be957f42ef0445c45d7da21630d652e3db988ce3e4897f8a6c0422bcc",
    "11c6e337d6d46988f72ad78ca0b782b679c5133fd361f27eb11240ff8988d2da",
    "fc2387cda829d07a00db7f695b45c90e7de83555def11e9e77b3cb567580b20f",
    "ddff0bdaeee97dd8c4c890b95058c97bd01c623d0b2998bdb45528ae3328f02a",
    "1efe4d763f7513fa5f8c4567779558f566ee6c8a1602c2dc02be1a3fc00cd8a5",
    "623cb6fc745d869058335f0b37a5e80b8a01eb8432c94aa3f0d4ec57afcec849",
)
EXPECTED_COMBINED_SHA256 = (
    "1dfdf7ef8fb7943c32bf50f9b54b68e862f5417fa55bc7b0a174f8817461dba7"
)
EXPECTED_COMBINED_BYTES = 3_540_010
EXPECTED_MOMENT_SOURCE_SHA256 = (
    "f10cf0723aa04c770c4b3c63ce1fca99d7db80738831587d8fea50ec301287f2"
)

ExponentVector = tuple[int, ...]
CollectedPolynomial = dict[ExponentVector, int]


def require(condition: bool, message: str) -> None:
    """Enforce a proof gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def reverse_sign(order: int) -> int:
    """Return epsilon_r=(-1)^(r(r-1)/2)."""

    return (-1) ** (order * (order - 1) // 2)


def permutation_sign(permutation: tuple[int, ...]) -> int:
    inversions = sum(
        permutation[left] > permutation[right]
        for left in range(len(permutation))
        for right in range(left + 1, len(permutation))
    )
    return -1 if inversions & 1 else 1


@cache
def signed_permutations() -> tuple[tuple[tuple[int, ...], int], ...]:
    return tuple(
        (permutation, permutation_sign(permutation))
        for permutation in permutations(range(ORDER))
    )


def serialize_polynomial(polynomial: CollectedPolynomial) -> str:
    terms = sorted(polynomial.items(), reverse=True)
    return ";".join(
        ",".join(map(str, exponents)) + ":" + str(coefficient)
        for exponents, coefficient in terms
    )


@cache
def exact_boundary_polynomials() -> tuple[CollectedPolynomial, ...]:
    """Collect all ten zero-padded determinants from their signed permutations."""

    collected: list[CollectedPolynomial] = []
    serializations: list[str] = []
    for center in range(BOUNDARY_CENTERS):
        polynomial: CollectedPolynomial = {}
        nonzero_permutations = 0
        for permutation, sign in signed_permutations():
            indices = tuple(center + permutation[row] - row for row in range(ORDER))
            if any(index < 0 for index in indices):
                continue
            nonzero_permutations += 1
            exponents = [0] * (MAXIMUM_COEFFICIENT + 1)
            for index in indices:
                exponents[index] += 1
            key = tuple(exponents)
            polynomial[key] = polynomial.get(key, 0) + sign
        polynomial = {
            exponents: coefficient
            for exponents, coefficient in polynomial.items()
            if coefficient
        }
        require(
            nonzero_permutations == EXPECTED_NONZERO_PERMUTATIONS[center],
            f"the nonzero permutation count changed at k={center}",
        )
        require(
            len(polynomial) == EXPECTED_TERM_COUNTS[center],
            f"the exact p=9 term count changed at k={center}",
        )
        signs = (
            sum(coefficient > 0 for coefficient in polynomial.values()),
            sum(coefficient < 0 for coefficient in polynomial.values()),
        )
        require(
            signs == EXPECTED_SIGN_COUNTS[center],
            f"the exact p=9 signed ledger changed at k={center}",
        )
        require(
            max(abs(coefficient) for coefficient in polynomial.values())
            == EXPECTED_MAX_ABSOLUTE_COEFFICIENT[center],
            f"the p=9 coefficient magnitudes changed at k={center}",
        )
        require(
            sp.gcd_list(tuple(polynomial.values())) == 1,
            f"D({center},9) lost integer content one",
        )
        for exponents in polynomial:
            require(sum(exponents) == ORDER, f"ordinary degree changed at k={center}")
            require(
                sum(index * exponent for index, exponent in enumerate(exponents))
                == ORDER * center,
                f"coefficient-index weight changed at k={center}",
            )
            require(
                all(
                    exponent == 0
                    for index, exponent in enumerate(exponents)
                    if index > center + ORDER - 1
                ),
                f"D({center},9) uses a coefficient beyond A_{center + ORDER - 1}",
            )
        serial = serialize_polynomial(polynomial)
        require(
            hashlib.sha256(serial.encode("utf-8")).hexdigest()
            == EXPECTED_POLYNOMIAL_SHA256[center],
            f"the exact p=9 polynomial hash changed at k={center}",
        )
        collected.append(polynomial)
        serializations.append(f"{center}|{serial}")

    combined = "\n".join(serializations).encode("utf-8")
    require(len(combined) == EXPECTED_COMBINED_BYTES, "the combined p=9 ledger size changed")
    require(
        hashlib.sha256(combined).hexdigest() == EXPECTED_COMBINED_SHA256,
        "the combined p=9 polynomial ledger hash changed",
    )
    shifted_eight = {
        (0,) + exponents[:-1]: coefficient
        for exponents, coefficient in collected[8].items()
    }
    require(shifted_eight == collected[9], "the k=8 to k=9 index shift changed")
    print(
        "exact order-nine boundary polynomial ledger verified: "
        f"sha256={EXPECTED_COMBINED_SHA256}"
    )
    return tuple(collected)


def evaluate_collected_polynomial(
    polynomial: CollectedPolynomial,
    values: list[arb],
) -> arb:
    total = arb(0)
    for exponents, integer_coefficient in polynomial.items():
        term = arb(integer_coefficient)
        for value, exponent in zip(values, exponents):
            if exponent:
                term *= value**exponent
        total += term
    return total


def exact_polynomial_value(polynomial: CollectedPolynomial, values: list[sp.Rational]) -> sp.Expr:
    total = sp.Integer(0)
    for exponents, integer_coefficient in polynomial.items():
        term = sp.Integer(integer_coefficient)
        for value, exponent in zip(values, exponents):
            if exponent:
                term *= value**exponent
        total += term
    return sp.expand(total)


def exact_reciprocal(values: list[sp.Rational]) -> list[sp.Expr]:
    normalized = [sp.Integer(1)] + [value / values[0] for value in values[1:]]
    reciprocal = [sp.Integer(1)]
    for degree in range(1, MAXIMUM_COEFFICIENT + 1):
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
    return reciprocal


def verify_exact_specializations() -> None:
    """Cross-check aggregation, direct determinants, dual signs, and wrong reciprocal."""

    polynomials = exact_boundary_polynomials()
    profiles = (
        [sp.Rational((index + 1) ** 2 + 1) for index in range(MAXIMUM_COEFFICIENT + 1)],
        [sp.Rational(2**index + 3) for index in range(MAXIMUM_COEFFICIENT + 1)],
        [sp.Rational(index**3 + 2 * index + 5) for index in range(MAXIMUM_COEFFICIENT + 1)],
    )
    for profile_index, values in enumerate(profiles):
        reciprocal = exact_reciprocal(values)
        wrong_reciprocal = [
            (-1) ** degree * value
            for degree, value in enumerate(reciprocal)
        ]

        def coefficient(index: int) -> sp.Expr:
            return values[index] if index >= 0 else sp.Integer(0)

        for center, polynomial in enumerate(polynomials):
            direct = sp.Matrix(
                ORDER,
                ORDER,
                lambda row, column: coefficient(center + column - row),
            ).det(method="domain-ge")
            aggregated = exact_polynomial_value(polynomial, values)
            if center == 0:
                dual = values[0] ** ORDER
            else:
                dual = values[0] ** ORDER * sp.Matrix(
                    center,
                    center,
                    lambda row, column: reciprocal[ORDER + column - row],
                ).det(method="domain-ge")
            if center == 0:
                wrong_dual = values[0] ** ORDER
            else:
                wrong_dual = values[0] ** ORDER * sp.Matrix(
                    center,
                    center,
                    lambda row, column: wrong_reciprocal[ORDER + column - row],
                ).det(method="domain-ge")
            require(direct == aggregated, f"exact aggregation failed at profile={profile_index}, k={center}")
            require(direct == dual, f"exact dual identity failed at profile={profile_index}, k={center}")
            require(
                wrong_dual == (-1) ** center * direct,
                f"wrong-reciprocal sign gate failed at profile={profile_index}, k={center}",
            )
    print("three exact specialization profiles verify direct, dual, and odd-order sign conventions")


def verify_source_integrity() -> None:
    expected_tolerance = arb("1e-52")
    lower_ratio = arb("0.999999999999")
    upper_ratio = arb("1.000000000001")
    source_path = Path(moment_source.__file__).resolve()
    source_sha256 = hashlib.sha256(source_path.read_bytes()).hexdigest()
    require(
        moment_source.moment_ball.__module__ == "check_c90_mellin_loewner_obstruction",
        "the canonical moment_ball implementation was replaced",
    )
    require(source_sha256 == EXPECTED_MOMENT_SOURCE_SHA256, "canonical moment source bytes changed")
    require(moment_source.N_THETA == 5, "the canonical moment-source default changed")
    require(moment_source.X_LEFT == 60, "the canonical left cutoff changed")
    require(moment_source.Y_RIGHT == 1, "the canonical right cutoff changed")
    for tolerance, name in (
        (moment_source.REL_TOL, "relative"),
        (moment_source.ABS_TOL, "absolute"),
    ):
        ratio = tolerance / expected_tolerance
        require(
            ratio.lower() > lower_ratio and ratio.upper() < upper_ratio,
            f"the canonical {name} tolerance changed",
        )
    require(MAXIMUM_COEFFICIENT == 2 * ORDER - 1, "the p=9 boundary must use A_0 through A_17")
    print(
        "canonical moment source verified: default theta indices 1..5, x in [-60,1], "
        f"complete tails; order-nine certificate will retain 1..{CERTIFICATE_THETA_COMPONENTS}; "
        f"A_0..A_17, sha256={source_sha256}"
    )


def verify_canonical_scaling_and_dual_indices() -> None:
    for center in range(BOUNDARY_CENTERS):
        for permutation, _sign in signed_permutations():
            require(
                ORDER * center
                == sum(center + permutation[row] - row for row in range(ORDER)),
                f"A-to-h weight identity failed at k={center}",
            )
    for center in range(1, BOUNDARY_CENTERS):
        indices = [
            ORDER + column - row
            for row in range(center)
            for column in range(center)
        ]
        require(min(indices) == ORDER - center + 1, f"dual minimum index failed at k={center}")
        require(max(indices) == ORDER + center - 1, f"dual maximum index failed at k={center}")
        require(max(indices) <= MAXIMUM_COEFFICIENT, f"dual index exceeds A_17 at k={center}")
    print(
        "exact scaling and dual indices verified: det[b_(k+j-i)]="
        "A_0^(-9) 4^(9k) D(k,9), dual indices through e_17"
    )


def verify_reciprocal_sign_convention() -> None:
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
    require(reciprocal[1] == h1, "E(z)=1/H(-z) linear sign changed")
    require(reciprocal[2] == h1**2 - h2, "E(z)=1/H(-z) quadratic sign changed")
    require(reciprocal[3] == h1**3 - 2 * h1 * h2 + h3, "E(z)=1/H(-z) cubic sign changed")
    require(ORDER & 1 == 1, "the wrong-reciprocal parity gate requires odd order")
    print("exact E(z)=1/H(-z) convention verified; 1/H(z) would flip every odd-k sign")


def verify_tail_composition_indices() -> None:
    require(reverse_sign(ORDER) == 1, "epsilon_9 must equal +1")
    threshold_parameters = [sp.Rational(-3, 2) + 2 * index for index in range(1, ORDER + 1)]
    require(
        threshold_parameters
        == [sp.Rational(1, 2) + 2 * index for index in range(ORDER)],
        "the C-124 r=9,m=4 threshold parameters changed",
    )
    require(all(parameter > 0 for parameter in threshold_parameters), "k=10 parameters are not positive")
    require(ORDER * (ORDER - 1) == 72, "the order-nine confluent exponent changed")
    boundary_first_parameter = (
        (BOUNDARY_CENTERS - 1)
        - ORDER
        - sp.Rational(5, 2)
        + 2
    )
    require(boundary_first_parameter == sp.Rational(-1, 2), "the k=9 endpoint changed")
    print(
        "exact C-124 r=9,m=4 interface verified: k>=10, epsilon_9=+1, "
        "threshold parameters=(1/2,5/2,...,33/2), k=9 remains boundary"
    )


def theta_coefficient_balls() -> tuple[list[arb], list[dict[str, arb]]]:
    coefficients: list[arb] = []
    error_ledgers: list[dict[str, arb]] = []
    original_theta_components = moment_source.N_THETA
    require(original_theta_components == 5, "unexpected canonical moment-source default")
    moment_source.moment_ball.cache_clear()
    moment_source.N_THETA = CERTIFICATE_THETA_COMPONENTS
    try:
        for index in range(MAXIMUM_COEFFICIENT + 1):
            moment, errors = moment_source.moment_ball(2 * index, 0)
            coefficient = moment / arb(factorial(2 * index))
            require(coefficient.lower() > 0, f"A_{index} is not certified positive")
            coefficients.append(coefficient)
            error_ledgers.append(errors)
            print(f"A_{index} = {coefficient}")
    finally:
        moment_source.N_THETA = original_theta_components
        moment_source.moment_ball.cache_clear()
    require(moment_source.N_THETA == 5, "canonical moment-source state was not restored")
    return coefficients, error_ledgers


def verify_error_ledgers(error_ledgers: list[dict[str, arb]]) -> None:
    expected = {"left", "theta", "right"}
    require(len(error_ledgers) == MAXIMUM_COEFFICIENT + 1, "coefficient ledger count is incomplete")
    for index, errors in enumerate(error_ledgers):
        require(set(errors) == expected, f"A_{index} error ledger is incomplete")
        require(all(error.lower() >= 0 for error in errors.values()), f"A_{index} has a negative error")
    print("all canonical coefficient balls include left, theta-index, and right tails")


def reciprocal_series_directed(coefficients: list[arb]) -> list[arb]:
    normalized = [arb(1)] + [
        coefficients[index] / coefficients[0]
        for index in range(1, MAXIMUM_COEFFICIENT + 1)
    ]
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
    size = len(matrix)
    states: dict[int, arb] = {0: arb(1)}
    for _row, entries in enumerate(matrix):
        next_states: dict[int, arb] = {}
        for mask, value in states.items():
            for column, entry in enumerate(entries):
                bit = 1 << column
                if mask & bit:
                    continue
                term = value * entry
                if ((mask >> (column + 1)).bit_count() & 1) == 1:
                    term = -term
                new_mask = mask | bit
                next_states[new_mask] = next_states.get(new_mask, arb(0)) + term
        states = next_states
    return states[(1 << size) - 1]


def certify_boundary_determinants(coefficients: list[arb]) -> list[arb]:
    polynomials = exact_boundary_polynomials()
    reciprocal = reciprocal_series_directed(coefficients)

    def coefficient(index: int) -> arb:
        return coefficients[index] if index >= 0 else arb(0)

    determinants: list[arb] = []
    for center, polynomial in enumerate(polynomials):
        entries = [
            [coefficient(center + column - row) for column in range(ORDER)]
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
        expanded = evaluate_collected_polynomial(polynomial, coefficients)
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
        routes = {
            "direct": direct,
            "transposed": transposed,
            "subset-DP": subset,
            "expanded": expanded,
            "dual": dual,
        }
        for name, value in routes.items():
            require(value.lower() > 0, f"{name} D({center},9) is not certified positive")
            require((direct - value).contains(0), f"direct and {name} D({center},9) do not overlap")
        normalized = direct / coefficients[center] ** ORDER
        require(normalized.lower() > 0, f"normalized D({center},9) is not positive")
        determinants.append(direct)
        for name, value in routes.items():
            print(f"{name} D({center},9) = {value}")
        print(f"D({center},9) / A_{center}^9 = {normalized}")
    return determinants


def main() -> None:
    ctx.dps = max(ctx.dps, MINIMUM_DPS)
    exact_boundary_polynomials()
    verify_exact_specializations()
    verify_source_integrity()
    verify_canonical_scaling_and_dual_indices()
    verify_reciprocal_sign_convention()
    verify_tail_composition_indices()
    coefficients, error_ledgers = theta_coefficient_balls()
    verify_error_ledgers(error_ledgers)
    certify_boundary_determinants(coefficients)
    print(
        "RIGOROUS FINITE RESULT: D(k,9)>0 for 0<=k<=9. The separately "
        "audited C-139 composition gives D(k,9)>0 for k>=10. No order "
        "above nine, all-order coefficient, Hankel, Stieltjes, or RH theorem follows."
    )


if __name__ == "__main__":
    main()
