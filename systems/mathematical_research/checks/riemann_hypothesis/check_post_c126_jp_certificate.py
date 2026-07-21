"""Rigorous certificate for the post-C-126 mixed-column theorem.

For ``2 <= p <= 5`` this checker certifies the source-defined inequalities

    epsilon_p J_p(x, s) > 0,  s >= x >= 0,

where ``J_p`` is the complete-local / single-remote theta determinant from
C-126.  The proof is not a grid in the two free variables.  It has four exact
parts:

* reduce the remote incomplete-gamma term to two global Taylor bounds;
* turn each endpoint determinant into a polynomial in ``Z-Q``;
* certify every coefficient on a compact Q interval by Taylor-model Arb
  enclosures with rigorous Gaussian derivative tails; and
* prove every coefficient on the remaining half-line by a normalized
  first-component dominance estimate.

The checker also certifies a negative labeled component tuple.  That witness
excludes tuplewise-positive expansion as a proof mechanism; it does not
contradict the positive complete determinant.

The resulting theorem is finite-order.  It does not prove an all-order
coefficient theorem, either complete Hankel ladder, the Stieltjes bridge, or
RH.
"""

from __future__ import annotations

from functools import lru_cache
from itertools import combinations, permutations
from math import comb, factorial

import sympy as sp
from flint import arb, ctx


ctx.dps = 110


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


Q, Z, REMOTE_R, GAP, SHIFT, INV_Q = sp.symbols(
    "Q Z R gap shift inv_q", positive=True
)


def derivative_polynomials(maximum_order: int) -> list[sp.Expr]:
    """Return P_d with Phi_n^(d)=B_n P_d(pi*n^2*exp(4x))."""

    values = [2 * Q - 3]
    for _ in range(maximum_order):
        previous = values[-1]
        values.append(
            sp.expand((5 - 4 * Q) * previous + 4 * Q * sp.diff(previous, Q))
        )
    return values


P_SYMBOLIC = derivative_polynomials(13)
P_COEFFICIENTS = [
    tuple(int(item) for item in reversed(sp.Poly(value, Q).all_coeffs()))
    for value in P_SYMBOLIC
]


def epsilon(order: int) -> int:
    """Return the reverse-rule sign epsilon_p."""

    return (-1) ** (order * (order - 1) // 2)


LOWER_R = 1 / Z + sp.Rational(1, 4) / Z**2 - sp.Rational(3, 16) / Z**3
UPPER_R = LOWER_R + sp.Rational(21, 64) / Z**4


def symbolic_endpoint_coefficients() -> dict[tuple[int, bool], list[sp.Expr]]:
    """Return ascending GAP coefficients for both rigorous R endpoints."""

    p_at_z = [value.subs(Q, Z) for value in P_SYMBOLIC]
    remote = [sp.Rational(1, 2) - REMOTE_R / 8]
    remote.extend(-p_at_z[index - 1] for index in range(1, 6))
    result: dict[tuple[int, bool], list[sp.Expr]] = {}

    for order in range(2, 6):
        matrix = sp.Matrix(
            order,
            order,
            lambda row, column: (
                P_SYMBOLIC[row + column]
                if column < order - 1
                else remote[row]
            ),
        )
        determinant = sum(
            (-1) ** (row + order - 1)
            * remote[row]
            * matrix.minor_submatrix(row, order - 1).det(method="domain-ge")
            for row in range(order)
        )
        for upper, bound in ((False, LOWER_R), (True, UPPER_R)):
            expression = sp.expand(
                sp.cancel(
                    sp.together(
                        epsilon(order) * determinant.subs(REMOTE_R, bound) * Z**4
                    )
                ).subs(Z, Q + GAP)
            )
            polynomial = sp.Poly(expression, GAP)
            coefficients = list(reversed(polynomial.all_coeffs()))
            require(
                len(coefficients) == order + 4,
                f"unexpected endpoint coefficient count at p={order}",
            )
            result[order, upper] = coefficients
    return result


ENDPOINT_COEFFICIENTS = symbolic_endpoint_coefficients()


def verify_one_component_cross_determinants() -> None:
    """Prove the remote one-component determinant by positive coefficients."""

    for (order, upper), coefficients in ENDPOINT_COEFFICIENTS.items():
        for gap_power, coefficient in enumerate(coefficients):
            shifted = sp.Poly(
                sp.expand(coefficient.subs(Q, SHIFT + 3)), SHIFT
            )
            require(
                all(value > 0 for value in shifted.all_coeffs()),
                (
                    "one-component endpoint is not coefficient-positive at "
                    f"p={order}, upper={upper}, gap_power={gap_power}"
                ),
            )
    print(
        "exact one-component mixed determinants proved for p=2..5 "
        "and every Z>=Q>=3"
    )


def arb_polynomial_evaluate(coefficients: tuple[int, ...], value: arb) -> arb:
    """Evaluate an ascending integer-coefficient polynomial in Arb."""

    result = arb(0)
    for coefficient in reversed(coefficients):
        result = result * value + coefficient
    return result


def symmetric_error(radius: arb) -> arb:
    """Return the zero-centered Arb ball with the supplied upper radius."""

    return arb(0, radius.upper())


@lru_cache(maxsize=None)
def component_derivative_coefficients(
    polynomial_order: int, derivative_order: int, component: int
) -> tuple[int, ...]:
    """Return (d/dQ-(n^2-1))^k P_d(n^2 Q), ascending."""

    coefficients = [
        coefficient * component ** (2 * power)
        for power, coefficient in enumerate(P_COEFFICIENTS[polynomial_order])
    ]
    decay = component * component - 1
    for _ in range(derivative_order):
        previous = coefficients
        coefficients = [0] * len(previous)
        for power, coefficient in enumerate(previous):
            coefficients[power] -= decay * coefficient
            if power:
                coefficients[power - 1] += power * coefficient
    return tuple(coefficients)


@lru_cache(maxsize=None)
def derivative_tail_constant(polynomial_order: int, derivative_order: int) -> int:
    """Return a valid absolute coefficient constant C_(d,k)."""

    total = 0
    for derivative_hits in range(derivative_order + 1):
        inner = 0
        for power, coefficient in enumerate(P_COEFFICIENTS[polynomial_order]):
            if power >= derivative_hits:
                inner += (
                    abs(coefficient)
                    * factorial(power)
                    // factorial(power - derivative_hits)
                )
        total += comb(derivative_order, derivative_hits) * inner
    return total


def sigma_derivative(q: arb, polynomial_order: int, derivative_order: int) -> arb:
    """Enclose the requested Q derivative of the complete local theta sum."""

    value = arb(0)
    for component in range(1, 5):
        square = component * component
        value += (
            square
            * (-arb(square - 1) * q).exp()
            * arb_polynomial_evaluate(
                component_derivative_coefficients(
                    polynomial_order, derivative_order, component
                ),
                q,
            )
        )

    first_omitted = 5
    degree = 2 * (polynomial_order + derivative_order) + 4
    lower_q = q.lower()
    upper_q = q.upper()
    first = (
        derivative_tail_constant(polynomial_order, derivative_order)
        * upper_q ** (polynomial_order + 1)
        * first_omitted**degree
        * (-arb(first_omitted * first_omitted - 1) * lower_q).exp()
    )
    ratio = (
        (arb(first_omitted + 1) / first_omitted) ** degree
        * (-arb(2 * first_omitted + 1) * lower_q).exp()
    )
    require(ratio.upper() < 1, "compact Gaussian derivative-tail ratio failed")
    return value + symmetric_error(first / (1 - ratio))


Jet = list[arb]


def jet_constant(value: arb, order: int) -> Jet:
    return [value] + [arb(0)] * order


def jet_add(left: Jet, right: Jet) -> Jet:
    return [left[index] + right[index] for index in range(len(left))]


def jet_negate(value: Jet) -> Jet:
    return [-item for item in value]


def jet_scale(value: Jet, scalar: arb | int) -> Jet:
    return [scalar * item for item in value]


def jet_multiply(left: Jet, right: Jet) -> Jet:
    length = len(left)
    result = [arb(0)] * length
    for left_index in range(length):
        for right_index in range(length - left_index):
            result[left_index + right_index] += (
                left[left_index] * right[right_index]
            )
    return result


def jet_power(value: Jet, power: int) -> Jet:
    result = jet_constant(arb(1), len(value) - 1)
    for _ in range(power):
        result = jet_multiply(result, value)
    return result


def permutation_sign(permutation: tuple[int, ...]) -> int:
    inversions = sum(
        permutation[left] > permutation[right]
        for left in range(len(permutation))
        for right in range(left + 1, len(permutation))
    )
    return -1 if inversions % 2 else 1


def jet_determinant(matrix: list[list[Jet]]) -> Jet:
    """Compute a small determinant without lossy interval matrix pivots."""

    size = len(matrix)
    require(size > 0, "jet determinant requires a nonempty matrix")
    result = jet_constant(arb(0), len(matrix[0][0]) - 1)
    for permutation in permutations(range(size)):
        term = jet_constant(arb(1), len(result) - 1)
        for row, column in enumerate(permutation):
            term = jet_multiply(term, matrix[row][column])
        if permutation_sign(permutation) < 0:
            term = jet_negate(term)
        result = jet_add(result, term)
    return result


def scalar_determinant(matrix: list[list[arb]]) -> arb:
    """Compute a small scalar Arb determinant by the Leibniz formula."""

    size = len(matrix)
    if size == 0:
        return arb(1)
    result = arb(0)
    for permutation in permutations(range(size)):
        term = arb(1)
        for row, column in enumerate(permutation):
            term *= matrix[row][column]
        result += permutation_sign(permutation) * term
    return result


def sigma_jet(q: arb, polynomial_order: int, jet_order: int) -> Jet:
    """Return derivatives divided by factorial, as Taylor coefficients."""

    return [
        sigma_derivative(q, polynomial_order, derivative_order)
        / factorial(derivative_order)
        for derivative_order in range(jet_order + 1)
    ]


def cofactor_jets(sigma: list[Jet], order: int) -> list[Jet]:
    """Return the signed last-column cofactors of the local matrix."""

    cofactors: list[Jet] = []
    for omitted_row in range(order):
        matrix = [
            [sigma[row + column] for column in range(order - 1)]
            for row in range(order)
            if row != omitted_row
        ]
        value = jet_determinant(matrix)
        if (omitted_row + order - 1) % 2:
            value = jet_negate(value)
        cofactors.append(value)
    return cofactors


def remote_z4_coefficients(row: int, upper: bool) -> list[arb]:
    """Return ascending Z coefficients of Z^4 times the remote row."""

    if row == 0:
        return [
            -arb(21) / 512 if upper else arb(0),
            arb(3) / 128,
            -arb(1) / 32,
            -arb(1) / 8,
            arb(1) / 2,
        ]
    return [arb(0)] * 4 + [
        -arb(coefficient) for coefficient in P_COEFFICIENTS[row - 1]
    ]


def shifted_remote_jets(
    coefficients: list[arb], q_jet: Jet, jet_order: int
) -> list[Jet]:
    """Return GAP coefficients after substituting Z=Q+GAP."""

    result = [jet_constant(arb(0), jet_order) for _ in coefficients]
    q_powers = [jet_power(q_jet, power) for power in range(len(coefficients))]
    for z_power, coefficient in enumerate(coefficients):
        for gap_power in range(z_power + 1):
            result[gap_power] = jet_add(
                result[gap_power],
                jet_scale(
                    q_powers[z_power - gap_power],
                    coefficient * comb(z_power, gap_power),
                ),
            )
    return result


def endpoint_coefficient_jets(
    cofactors: list[Jet], q: arb, order: int, upper: bool, jet_order: int
) -> list[Jet]:
    """Return Taylor jets of every endpoint GAP coefficient."""

    q_jet = [q, arb(1)] + [arb(0)] * (jet_order - 1)
    result = [jet_constant(arb(0), jet_order) for _ in range(order + 4)]
    for row, cofactor in enumerate(cofactors):
        shifted = shifted_remote_jets(
            remote_z4_coefficients(row, upper), q_jet, jet_order
        )
        for gap_power, remote_coefficient in enumerate(shifted):
            result[gap_power] = jet_add(
                result[gap_power],
                jet_scale(
                    jet_multiply(cofactor, remote_coefficient), epsilon(order)
                ),
            )
    return result


def verify_compact_complete_coefficients() -> None:
    """Certify every endpoint coefficient on Q in [pi, pi+17]."""

    subdivisions_per_unit = 40
    cell_count = 17 * subdivisions_per_unit
    taylor_order = 4
    minimum_lower: arb | None = None
    minimum_metadata: tuple[int, bool, int, int] | None = None

    for cell in range(cell_count):
        midpoint = arb(2 * cell + 1) / (2 * subdivisions_per_unit)
        radius = arb(1) / (2 * subdivisions_per_unit)
        center_q = arb.pi() + midpoint
        interval_q = center_q + symmetric_error(radius)
        center_sigma = [
            sigma_jet(center_q, polynomial_order, taylor_order)
            for polynomial_order in range(8)
        ]
        interval_sigma = [
            sigma_jet(interval_q, polynomial_order, taylor_order + 1)
            for polynomial_order in range(8)
        ]

        for order in range(2, 6):
            center_cofactors = cofactor_jets(center_sigma, order)
            interval_cofactors = cofactor_jets(interval_sigma, order)
            for upper in (False, True):
                center_coefficients = endpoint_coefficient_jets(
                    center_cofactors, center_q, order, upper, taylor_order
                )
                interval_coefficients = endpoint_coefficient_jets(
                    interval_cofactors,
                    interval_q,
                    order,
                    upper,
                    taylor_order + 1,
                )
                for gap_power, center_jet in enumerate(center_coefficients):
                    lower = center_jet[0].lower()
                    for derivative_order in range(1, taylor_order + 1):
                        lower -= (
                            abs(center_jet[derivative_order]).upper()
                            * radius**derivative_order
                        )
                    lower -= (
                        abs(interval_coefficients[gap_power][taylor_order + 1]).upper()
                        * radius ** (taylor_order + 1)
                    )
                    require(
                        lower > 0,
                        (
                            "compact endpoint coefficient failed at "
                            f"cell={cell}, p={order}, upper={upper}, "
                            f"gap_power={gap_power}: {lower}"
                        ),
                    )
                    if minimum_lower is None or lower < minimum_lower:
                        minimum_lower = lower
                        minimum_metadata = (cell, upper, order, gap_power)

    print(
        "compact complete-theta coefficient certificate passed: "
        f"cells={cell_count}, minimum={minimum_lower}, metadata={minimum_metadata}"
    )


def first_component_far_data() -> dict[tuple[int, bool, int], tuple[int, sp.Expr]]:
    """Factor each normalized first-component coefficient as u^r g(u)."""

    result: dict[tuple[int, bool, int], tuple[int, sp.Expr]] = {}
    for (order, upper), coefficients in ENDPOINT_COEFFICIENTS.items():
        for gap_power, coefficient in enumerate(coefficients):
            maximum_degree = order * (order - 1) + 4 - gap_power
            normalized = sp.Poly(
                sp.expand(
                    sp.cancel(coefficient.subs(Q, 1 / INV_Q) * INV_Q**maximum_degree)
                ),
                INV_Q,
            )
            first_power = min(
                monomial[0] for monomial, value in normalized.terms() if value
            )
            quotient = sp.expand(normalized.as_expr() / INV_Q**first_power)
            result[order, upper, gap_power] = (first_power, quotient)
    return result


FIRST_COMPONENT_FAR_DATA = first_component_far_data()


def evaluate_sympy_polynomial(expression: sp.Expr, value: arb) -> arb:
    """Evaluate a rational SymPy polynomial in INV_Q with Arb."""

    result = arb(0)
    for coefficient in sp.Poly(expression, INV_Q).all_coeffs():
        rational = sp.Rational(coefficient)
        result = result * value + arb(int(rational.p)) / int(rational.q)
    return result


def normalized_first_entry(polynomial_order: int, inv_q: arb) -> arb:
    """Return Q^(-d-1) P_d(Q), represented as a polynomial in 1/Q."""

    return sum(
        arb(coefficient) * inv_q ** (polynomial_order + 1 - power)
        for power, coefficient in enumerate(P_COEFFICIENTS[polynomial_order])
    )


def normalized_theta_tail_radius(polynomial_order: int, threshold: int) -> arb:
    """Bound Q^(-d-1) times the complete n>=2 local theta tail."""

    coefficient_sum = sum(abs(item) for item in P_COEFFICIENTS[polynomial_order])
    degree = 2 * polynomial_order + 4
    first = (
        coefficient_sum
        * arb(2) ** degree
        * (-arb(3 * threshold)).exp()
    )
    ratio = (
        (arb(3) / 2) ** degree * (-arb(5 * threshold)).exp()
    )
    require(ratio.upper() < 1, "far normalized theta-tail ratio failed")
    return (first / (1 - ratio)).upper()


def normalized_cofactor_difference_bound(
    first_entries: list[arb],
    tail_radii: list[arb],
    order: int,
    omitted_row: int,
) -> arb:
    """Bound the cofactor difference by its nonempty column expansion."""

    retained_rows = [row for row in range(order) if row != omitted_row]
    column_count = order - 1
    total = arb(0)
    for subset_size in range(1, column_count + 1):
        for tail_columns in combinations(range(column_count), subset_size):
            matrix = [
                [
                    (
                        symmetric_error(tail_radii[row + column])
                        if column in tail_columns
                        else first_entries[row + column]
                    )
                    for column in range(column_count)
                ]
                for row in retained_rows
            ]
            total += abs(scalar_determinant(matrix)).upper()
    return total


def normalized_remote_coefficient(
    row: int, gap_power: int, upper: bool, inv_q: arb
) -> arb:
    """Return the remote coefficient after its exact Q homogeneity is removed."""

    coefficients = remote_z4_coefficients(row, upper)
    total_degree = row + 4
    return sum(
        (
            coefficients[z_power]
            * comb(z_power, gap_power)
            * inv_q ** (total_degree - z_power)
            for z_power in range(gap_power, len(coefficients))
        ),
        arb(0),
    )


def verify_far_complete_coefficients() -> None:
    """Certify every endpoint coefficient for Q>=20."""

    threshold = 20
    inv_q = arb(1) / (2 * threshold) + symmetric_error(
        arb(1) / (2 * threshold)
    )
    worst_ratio = arb(0)
    worst_metadata: tuple[int, bool, int, int] | None = None

    for order in range(2, 6):
        first_entries = [
            normalized_first_entry(polynomial_order, inv_q)
            for polynomial_order in range(2 * order - 2)
        ]
        tail_radii = [
            normalized_theta_tail_radius(polynomial_order, threshold)
            for polynomial_order in range(2 * order - 2)
        ]
        cofactor_errors = [
            normalized_cofactor_difference_bound(
                first_entries, tail_radii, order, omitted_row
            )
            for omitted_row in range(order)
        ]

        for upper in (False, True):
            for gap_power in range(order + 4):
                first_power, quotient = FIRST_COMPONENT_FAR_DATA[
                    order, upper, gap_power
                ]
                require(
                    3 * threshold > first_power,
                    "scaled far-tail monotonicity threshold failed",
                )
                base_lower = evaluate_sympy_polynomial(quotient, inv_q).lower()
                error = sum(
                    cofactor_errors[row]
                    * abs(
                        normalized_remote_coefficient(
                            row, gap_power, upper, inv_q
                        )
                    ).upper()
                    for row in range(order)
                )
                # Every cofactor-difference term contains at least one n>=2
                # tail.  Q^r exp(-3mQ) decreases for Q>=20, m>=1, and the
                # geometric denominators improve with Q.  Therefore scaling
                # the threshold error by 20^r bounds error/u^r on the ray.
                scaled_error = error * arb(threshold) ** first_power
                require(
                    base_lower > scaled_error.upper(),
                    (
                        "far endpoint coefficient failed at "
                        f"p={order}, upper={upper}, gap_power={gap_power}: "
                        f"base={base_lower}, error={scaled_error}"
                    ),
                )
                ratio = scaled_error.upper() / base_lower
                if ratio > worst_ratio:
                    worst_ratio = ratio
                    worst_metadata = (order, upper, gap_power, first_power)

    print(
        "far complete-theta coefficient certificate passed: Q>=20, "
        f"worst_error_ratio={worst_ratio}, metadata={worst_metadata}"
    )


def verify_negative_labeled_tuple() -> None:
    """Certify that tuplewise-positive expansion of J_5 is false."""

    q = arb.pi()
    scaled_gamma = q.exp() * q.gamma_upper(arb(5) / 4) / q ** (arb(5) / 4)
    remote = [arb(1) / 2 - scaled_gamma / 8]
    remote.extend(
        -arb_polynomial_evaluate(P_COEFFICIENTS[row - 1], q)
        for row in range(1, 5)
    )

    witnesses: list[arb] = []
    for labels in ((1, 1, 1, 2), (2, 1, 1, 1)):
        matrix: list[list[arb]] = []
        for row in range(5):
            values: list[arb] = []
            for column, component in enumerate(labels):
                square = component * component
                values.append(
                    square
                    * (-arb(square - 1) * q).exp()
                    * arb_polynomial_evaluate(
                        P_COEFFICIENTS[row + column], square * q
                    )
                )
            values.append(remote[row])
            matrix.append(values)
        witness = scalar_determinant(matrix)
        require(witness.upper() < 0, f"labeled tuple {labels} is not negative")
        witnesses.append(witness)

    print(f"directed-Arb negative labeled J_5 tuples = {witnesses}")


def main() -> None:
    verify_one_component_cross_determinants()
    verify_compact_complete_coefficients()
    verify_far_complete_coefficients()
    verify_negative_labeled_tuple()
    print(
        "Post-C-126 J_p certificate passed for p=2..5. This licenses only "
        "finite-order first-tail RR5 after independent mathematical audit; "
        "no all-order, Hankel, Stieltjes, or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
