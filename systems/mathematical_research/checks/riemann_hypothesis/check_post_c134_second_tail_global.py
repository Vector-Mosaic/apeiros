"""Rigorous all-Q certificate for the second-tail eighth Wronskian.

With the canonical C-134 notation, this checker proves

    F_8(Q) = B(Q)^(-8) W_8[Psi_2](x_Q) > 0,  Q >= pi.

The proof is continuous, not a sampled-grid inference.  It has two
overlapping pieces:

* 165 whole-cell Taylor certificates cover ``[pi, pi+55]``.  A convergent
  logarithmic incomplete-gamma series gives the sharp dominant second-tail
  value at each center.  Exact normalized-tail ODE jets and complete theta
  derivative tails control every Taylor coefficient and the whole-cell
  remainder.
* A symbolic one-component expansion and complete 255-subset Hadamard bound
  prove positivity for every ``Q>=58``.  The compact and far regions overlap.

This is a finite order-eight theorem only.  Composition to reverse-rule
regularity and coefficient minors is separate.  Nothing here proves an
all-order Hankel ladder, the Stieltjes bridge, or the Riemann Hypothesis.
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from itertools import combinations
from math import prod
import os

import sympy as sp
from flint import arb, arb_mat, ctx

from check_post_c126_jp_certificate import (
    P_COEFFICIENTS,
    P_SYMBOLIC,
    Q,
    epsilon,
    jet_determinant,
    scalar_determinant,
    sigma_jet,
)
from check_post_c130_seventh_order_dominance import (
    normalized_theta_tail_radius,
    weight_tail,
)
from check_post_c133_second_tail_synthesis import (
    complete_first_tail,
    omitted_weight_tail,
    second_tail_component,
    source_weight,
)


MINIMUM_DPS = max(180, int(os.environ.get("RH_C135_ARB_DPS", "180")))
ctx.dps = max(ctx.dps, MINIMUM_DPS)

ORDER = 8
MAXIMUM_SIGMA_ORDER = 12
COMPACT_WORKERS = 5
COMPACT_END_OFFSET = sp.Rational(55)
FAR_THRESHOLD = 58
FAR_SERIES_ORDER = 20
FAR_DETERMINANT_POWER = 20
RAW_NORMALIZED_DETERMINANT_POWER = 48
FAR_TAIL_RESCALING_POWER = (
    RAW_NORMALIZED_DETERMINANT_POWER - FAR_DETERMINANT_POWER
)

# label, exact offset, cell count, exact width, Taylor order
COMPACT_PARTITIONS = (
    ("A", sp.Rational(0), 10, sp.Rational(1, 10), 17),
    ("B", sp.Rational(1), 10, sp.Rational(1, 10), 17),
    ("C", sp.Rational(2), 25, sp.Rational(1, 5), 21),
    ("D", sp.Rational(7), 60, sp.Rational(2, 5), 31),
    ("E", sp.Rational(31), 60, sp.Rational(2, 5), 31),
)


def require(condition: bool, message: str) -> None:
    """Enforce a proof gate even under ``python -O``."""

    if not condition:
        raise RuntimeError(message)


def rational_arb(value: sp.Rational | sp.Integer) -> arb:
    """Convert an exact SymPy rational to Arb without decimal rounding."""

    value = sp.Rational(value)
    return arb(int(value.p)) / int(value.q)


def symmetric_error(radius: arb) -> arb:
    """Return the zero-centered Arb ball of the supplied upper radius."""

    return arb(0, radius.upper())


def hull_zero_to(upper: arb) -> arb:
    """Return an Arb interval containing ``[0, upper]``."""

    half = upper.upper() / 2
    return arb(half, half.upper())


def zero_jet(order: int) -> list[arb]:
    return [arb(0)] * (order + 1)


def jet_add(left: list[arb], right: list[arb], order: int) -> list[arb]:
    return [left[index] + right[index] for index in range(order + 1)]


def jet_scale(value: list[arb], scalar: arb | int, order: int) -> list[arb]:
    return [value[index] * scalar for index in range(order + 1)]


def jet_multiply(left: list[arb], right: list[arb], order: int) -> list[arb]:
    result = zero_jet(order)
    for left_index in range(order + 1):
        for right_index in range(order + 1 - left_index):
            result[left_index + right_index] += (
                left[left_index] * right[right_index]
            )
    return result


def subset_determinant(
    matrix: list[list[list[arb]]], order: int
) -> list[arb]:
    """Division-free O(n 2^n) determinant over truncated Arb series."""

    size = len(matrix)
    dynamic = {0: [arb(1)] + [arb(0)] * order}
    for _row in range(size):
        next_dynamic: dict[int, list[arb]] = {}
        for mask, partial in dynamic.items():
            for column in range(size):
                if mask & (1 << column):
                    continue
                term = jet_multiply(partial, matrix[_row][column], order)
                if ((mask >> (column + 1)).bit_count() & 1) != 0:
                    term = jet_scale(term, -1, order)
                new_mask = mask | (1 << column)
                next_dynamic[new_mask] = jet_add(
                    next_dynamic.get(new_mask, zero_jet(order)),
                    term,
                    order,
                )
        dynamic = next_dynamic
    return dynamic[(1 << size) - 1]


def normalized_tail_ode_jet(
    q: arb, initial: arb, source: list[arb], order: int
) -> list[arb]:
    """Solve y'=(1-5/(4Q))y-source/(4Q) in Taylor coefficients."""

    inverse_q = [
        (-1) ** index / q ** (index + 1) for index in range(order + 1)
    ]
    multiplier = [-arb(5) * value / 4 for value in inverse_q]
    multiplier[0] += 1
    source_multiplier = [value / 4 for value in inverse_q]
    result = [initial] + [arb(0)] * order
    for degree in range(order):
        coefficient = arb(0)
        for index in range(degree + 1):
            coefficient += (
                multiplier[index] * result[degree - index]
                - source_multiplier[index] * source[degree - index]
            )
        result[degree + 1] = coefficient / (degree + 1)
    return result


def logarithmic_gamma_tail(parameter: arb, z: arb, terms: int) -> arb:
    """Enclose integral_z^inf exp(-y)y^(a-1)log(y/z)dy."""

    require(parameter.lower() > 0, "log-gamma parameter is not positive")
    require(z.lower() > 0, "log-gamma argument is not positive")
    require(terms > 0, "log-gamma truncation is empty")

    term = arb(1) / parameter**2
    series = term
    for index in range(1, terms):
        term *= (
            -z
            / index
            * ((parameter + index - 1) / (parameter + index)) ** 2
        )
        series += term
    omitted = (
        term
        * (-z / terms)
        * ((parameter + terms - 1) / (parameter + terms)) ** 2
    )
    ratio = (
        z.upper()
        / (terms + 1)
        * ((parameter + terms) / (parameter + terms + 1)) ** 2
    )
    require(ratio.upper() < 1, "log-gamma absolute tail is not decreasing")
    geometric_tail = abs(omitted).upper() / (1 - ratio.upper())
    return (
        parameter.gamma() * (parameter.digamma() - z.log())
        + z**parameter * series
        + symmetric_error(z**parameter * geometric_tail)
    )


def sharp_u(z: arb) -> arb:
    """Sharp dominant-component second-tail value U(z)."""

    # The exact convergent series has cancellation of size exp(z).  The
    # generous linear surplus keeps its certified tail far below every compact
    # determinant margin.  The explicit ratio gate above, not this heuristic
    # choice, proves convergence.
    terms = max(180, 3 * int(float(z.upper())) + 200)
    five_fourths = arb(5) / 4
    nine_fourths = arb(9) / 4
    numerator = 2 * logarithmic_gamma_tail(nine_fourths, z, terms)
    numerator -= 3 * logarithmic_gamma_tail(five_fourths, z, terms)
    value = z.exp() * numerator / (16 * z**five_fourths)
    require(value.lower() > 0, "sharp U enclosure is not positive")
    return value


def sharp_t2(q: arb) -> arb:
    """Complete sharp T2 center enclosure."""

    result = sharp_u(q)
    for component in range(2, 5):
        result += source_weight(component, q) * second_tail_component(
            arb(component * component) * q
        )
    result += symmetric_error(omitted_weight_tail(q) / 2)
    require(result.lower() > 0, "complete sharp T2 is not positive")
    return result


def coarse_t2_range(q: arb) -> arb:
    """Rigorous whole-cell range from 0<U(z)<R(z)/8."""

    lower_q = q.lower()
    require(lower_q > 0, "coarse T2 range crosses Q=0")
    upper = (1 + weight_tail(q)) * (
        1 / (8 * lower_q) + 1 / (32 * lower_q**2)
    )
    return hull_zero_to(upper)


def sequence_jet(
    q: arb, order: int, sharp_center: bool
) -> list[list[arb]]:
    """Return jets of (T2,-T1,S0,...,S12)."""

    sigma = [sigma_jet(q, degree, order) for degree in range(13)]
    t1 = normalized_tail_ode_jet(
        q, complete_first_tail(q), sigma[0], order
    )
    t2 = normalized_tail_ode_jet(
        q,
        sharp_t2(q) if sharp_center else coarse_t2_range(q),
        t1,
        order,
    )
    return [t2, jet_scale(t1, -1, order)] + sigma


def determinant_jet(q: arb, order: int, sharp_center: bool) -> list[arb]:
    """Return the Taylor jet of F8 at an exact point or over a cell."""

    sequence = sequence_jet(q, order, sharp_center)
    matrix = [
        [sequence[row + column] for column in range(ORDER)]
        for row in range(ORDER)
    ]
    return subset_determinant(matrix, order)


def compact_tasks() -> list[tuple[object, ...]]:
    """Return every exact rational compact cell."""

    tasks: list[tuple[object, ...]] = []
    ordinal = 0
    cursor = sp.Rational(0)
    for label, start, count, width, taylor_order in COMPACT_PARTITIONS:
        require(start == cursor, "compact partitions have a gap or overlap")
        radius = width / 2
        for cell in range(count):
            midpoint = start + (cell + sp.Rational(1, 2)) * width
            tasks.append(
                (
                    ordinal,
                    label,
                    cell,
                    int(midpoint.p),
                    int(midpoint.q),
                    int(radius.p),
                    int(radius.q),
                    taylor_order,
                )
            )
            ordinal += 1
        cursor += count * width
    require(cursor == COMPACT_END_OFFSET, "compact endpoint changed")
    require(len(tasks) == 165, "compact cell count changed")
    return tasks


def compact_cell_certificate(task: tuple[object, ...]) -> dict[str, object]:
    """Certify one complete compact cell by Taylor's theorem."""

    (
        ordinal,
        label,
        cell,
        midpoint_numerator,
        midpoint_denominator,
        radius_numerator,
        radius_denominator,
        taylor_order,
    ) = task
    midpoint = arb(midpoint_numerator) / midpoint_denominator
    radius = arb(radius_numerator) / radius_denominator
    center = arb.pi() + midpoint
    whole_cell = center + symmetric_error(radius)
    center_jet = determinant_jet(center, taylor_order + 1, True)
    interval_jet = determinant_jet(
        whole_cell, taylor_order + 1, False
    )

    variation = arb(0)
    for degree in range(1, taylor_order + 1):
        variation += abs(center_jet[degree]).upper() * radius**degree
    remainder = (
        abs(interval_jet[taylor_order + 1]).upper()
        * radius ** (taylor_order + 1)
    )
    lower = center_jet[0].lower() - variation - remainder
    require(
        lower > 0,
        (
            f"compact F8 cell failed at {label}{cell}, "
            f"Q=pi+{midpoint_numerator}/{midpoint_denominator}, "
            f"center={center_jet[0]}, variation={variation}, "
            f"remainder={remainder}"
        ),
    )
    ratio = (variation + remainder) / abs(center_jet[0].mid())
    return {
        "ordinal": ordinal,
        "label": f"{label}{cell}",
        "center_offset": f"{midpoint_numerator}/{midpoint_denominator}",
        "ratio": str(ratio),
        "ratio_key": float(ratio),
        "lower": str(lower),
        "lower_key": float(lower),
    }


def verify_compact_batch(tasks: list[tuple[object, ...]]) -> dict[str, object]:
    """Certify one deterministic round-robin batch of compact cells."""

    require(bool(tasks), "compact worker received an empty batch")
    results = [compact_cell_certificate(task) for task in tasks]
    return {
        "count": len(results),
        "worst": max(results, key=lambda result: result["ratio_key"]),
        "minimum": min(results, key=lambda result: result["lower_key"]),
    }


def verify_compact_cover() -> None:
    """Prove F8>0 on every Q in [pi,pi+55]."""

    tasks = compact_tasks()
    batches = [
        tasks[index::COMPACT_WORKERS] for index in range(COMPACT_WORKERS)
    ]
    with ProcessPoolExecutor(max_workers=COMPACT_WORKERS) as executor:
        summaries = list(executor.map(verify_compact_batch, batches))
    require(
        sum(int(summary["count"]) for summary in summaries) == len(tasks),
        "compact parallel coverage is incomplete",
    )
    worst = max(
        (summary["worst"] for summary in summaries),
        key=lambda result: result["ratio_key"],
    )
    minimum = min(
        (summary["minimum"] for summary in summaries),
        key=lambda result: result["lower_key"],
    )
    require(
        (arb.pi() + rational_arb(COMPACT_END_OFFSET)).lower()
        > FAR_THRESHOLD,
        "compact and far certificates do not overlap",
    )
    print(
        "compact F8 certificate passed: cells=165, "
        "interval=[pi,pi+55], "
        "partitions=A:10x(1/10)@17;B:10x(1/10)@17;"
        "C:25x(1/5)@21;D:60x(2/5)@31;E:60x(2/5)@31, "
        f"worst_ratio={worst['ratio']} at {worst['label']} "
        f"(Q=pi+{worst['center_offset']}), "
        f"minimum_lower={minimum['lower']} at {minimum['label']} "
        f"(Q=pi+{minimum['center_offset']})"
    )


def falling_coefficients(alpha: sp.Rational, count: int) -> list[sp.Rational]:
    """Return alpha falling-factorial coefficients."""

    values = [sp.Integer(1)]
    for index in range(1, count):
        values.append(sp.cancel(values[-1] * (alpha - (index - 1))))
    return values


R_SYMBOL, U_SYMBOL = sp.symbols("R_symbol U_symbol")
FAR_SEQUENCE = [U_SYMBOL, -sp.Rational(1, 2) + R_SYMBOL / 8] + list(
    P_SYMBOLIC[:13]
)
FAR_HANKEL = sp.Matrix(
    ORDER,
    ORDER,
    lambda row, column: FAR_SEQUENCE[row + column],
).det(method="domain-ge")
FAR_HANKEL_POLY = sp.Poly(FAR_HANKEL, U_SYMBOL, R_SYMBOL)
FAR_A = FAR_HANKEL_POLY.coeff_monomial(U_SYMBOL)
FAR_B = FAR_HANKEL_POLY.coeff_monomial(R_SYMBOL**2)
FAR_C = FAR_HANKEL_POLY.coeff_monomial(R_SYMBOL)
FAR_D = FAR_HANKEL_POLY.coeff_monomial(1)

FAR_FALLING = falling_coefficients(
    sp.Rational(1, 4), FAR_SERIES_ORDER + 1
)
FAR_R_TRUNCATION = sum(
    FAR_FALLING[index] * Q ** (-index - 1)
    for index in range(FAR_SERIES_ORDER)
)
FAR_U_TRUNCATION = FAR_R_TRUNCATION / 8
FAR_I_REMAINDER_CONSTANT = sp.Integer(0)
for source_index in range(FAR_SERIES_ORDER):
    inverse_power = source_index + 1
    term_count = FAR_SERIES_ORDER - source_index - 1
    endpoint = sp.Integer(0)
    coefficient = sp.Integer(1)
    for term_index in range(term_count):
        if term_index:
            coefficient = sp.cancel(
                coefficient
                * (
                    sp.Rational(1, 4)
                    - inverse_power
                    - (term_index - 1)
                )
            )
        endpoint += (
            coefficient
            * sp.Rational(1, 4)
            * Q ** (-inverse_power - term_index - 1)
        )
    FAR_U_TRUNCATION -= FAR_FALLING[source_index] * endpoint / 8

    next_coefficient = sp.Integer(1)
    for term_index in range(term_count):
        next_coefficient = sp.cancel(
            next_coefficient
            * (
                sp.Rational(1, 4)
                - inverse_power
                - term_index
            )
        )
    FAR_I_REMAINDER_CONSTANT += (
        abs(FAR_FALLING[source_index] * next_coefficient) / 4
    )

FAR_R_ERROR_CONSTANT = abs(FAR_FALLING[FAR_SERIES_ORDER])
FAR_U_ERROR_CONSTANT = sp.cancel(
    (
        FAR_R_ERROR_CONSTANT
        + FAR_R_ERROR_CONSTANT / (4 * FAR_THRESHOLD)
        + FAR_I_REMAINDER_CONSTANT
    )
    / 8
)
INV_Q = sp.symbols("inv_q", nonnegative=True)
FAR_NOMINAL = sp.Poly(
    sp.cancel(
        INV_Q**FAR_DETERMINANT_POWER
        * (
            FAR_A * FAR_U_TRUNCATION
            + FAR_B * FAR_R_TRUNCATION**2
            + FAR_C * FAR_R_TRUNCATION
            + FAR_D
        ).subs(Q, 1 / INV_Q)
    ),
    INV_Q,
)
FAR_U_ERROR_POLYNOMIAL = sp.Poly(
    sp.cancel(
        INV_Q
        ** (FAR_DETERMINANT_POWER + FAR_SERIES_ORDER + 1)
        * FAR_A.subs(Q, 1 / INV_Q)
    ),
    INV_Q,
)
FAR_R_ERROR_POLYNOMIAL = sp.Poly(
    sp.cancel(
        INV_Q
        ** (FAR_DETERMINANT_POWER + FAR_SERIES_ORDER + 1)
        * (
            2 * FAR_B * FAR_R_TRUNCATION + FAR_C
        ).subs(Q, 1 / INV_Q)
    ),
    INV_Q,
)
FAR_R_SQUARED_ERROR_POLYNOMIAL = sp.Poly(
    sp.cancel(
        INV_Q
        ** (FAR_DETERMINANT_POWER + 2 * FAR_SERIES_ORDER + 2)
        * FAR_B.subs(Q, 1 / INV_Q)
    ),
    INV_Q,
)


def polynomial_abs_upper(polynomial: sp.Poly, threshold: int) -> arb:
    """Bound an exact polynomial absolutely on 0<=u<=1/threshold."""

    total = arb(0)
    for (power,), coefficient in polynomial.terms():
        require(power >= 0, "far polynomial contains a negative power")
        total += abs(rational_arb(coefficient)) / arb(threshold) ** power
    return total.upper()


def polynomial_lower(polynomial: sp.Poly, threshold: int) -> arb:
    """Lower-bound a polynomial by retaining its constant and negative terms."""

    total = arb(0)
    for (power,), coefficient in polynomial.terms():
        require(power >= 0, "far polynomial contains a negative power")
        if power == 0 and coefficient > 0:
            total += rational_arb(coefficient)
        elif coefficient < 0:
            total += rational_arb(coefficient) / arb(threshold) ** power
    return total.lower()


def far_weight_tail(threshold: int) -> arb:
    """Bound sum_(n>=2)n^2 exp(-(n^2-1)Q) at Q=threshold."""

    first = arb(4) * (-arb(3 * threshold)).exp()
    ratio = (arb(3) / 2) ** 2 * (-arb(5 * threshold)).exp()
    require(ratio.upper() < 1, "far theta-weight ratio failed")
    return (first / (1 - ratio)).upper()


def far_pure_entry_bounds(threshold: int) -> list[arb]:
    """Uniform absolute bounds for Q^(1-k) times the n=1 sequence."""

    values = [
        arb(1) / 8 + arb(1) / (32 * threshold),
        arb(1) / 2,
    ]
    for polynomial_order in range(13):
        degree = polynomial_order + 1
        value = arb(0)
        for power, coefficient in enumerate(
            P_COEFFICIENTS[polynomial_order]
        ):
            value += (
                abs(arb(coefficient))
                / arb(threshold) ** (degree - power)
            )
        values.append(value.upper())
    return values


def far_theta_error_bounds(threshold: int) -> list[arb]:
    """Uniform normalized n>=2 errors at the far threshold."""

    weights = far_weight_tail(threshold)
    values = [arb(threshold) * weights / 2, weights / 2]
    values.extend(
        normalized_theta_tail_radius(order, threshold)
        for order in range(13)
    )
    return values


def verify_far_certificate() -> None:
    """Prove F8>0 for every Q>=58."""

    threshold = FAR_THRESHOLD
    leading_constant = (
        sp.Integer(2) ** 104
        * sp.Integer(3) ** 7
        * sp.Integer(5) ** 3
        * 7
    )
    require(
        FAR_HANKEL_POLY.degree(U_SYMBOL) == 1,
        "pure determinant is not affine in U",
    )
    require(
        FAR_HANKEL_POLY.degree(R_SYMBOL) == 2,
        "pure determinant is not quadratic in R",
    )
    require(
        sp.expand(
            FAR_HANKEL
            - (
                FAR_A * U_SYMBOL
                + FAR_B * R_SYMBOL**2
                + FAR_C * R_SYMBOL
                + FAR_D
            )
        )
        == 0,
        "pure determinant contains an unrecorded U/R monomial",
    )
    require(
        FAR_NOMINAL.nth(0) == leading_constant,
        "far leading constant changed",
    )
    require(FAR_NOMINAL.nth(1) == 0, "far Q^19 term did not vanish")

    nominal_lower = polynomial_lower(FAR_NOMINAL, threshold)
    u_error = rational_arb(FAR_U_ERROR_CONSTANT) * polynomial_abs_upper(
        FAR_U_ERROR_POLYNOMIAL, threshold
    )
    r_error = rational_arb(FAR_R_ERROR_CONSTANT) * polynomial_abs_upper(
        FAR_R_ERROR_POLYNOMIAL, threshold
    )
    r_squared_error = rational_arb(
        FAR_R_ERROR_CONSTANT**2
    ) * polynomial_abs_upper(FAR_R_SQUARED_ERROR_POLYNOMIAL, threshold)
    pure_lower = nominal_lower - u_error - r_error - r_squared_error
    require(
        pure_lower > arb("0.999") * rational_arb(leading_constant),
        "far pure-component reserve failed",
    )

    pure_entries = far_pure_entry_bounds(threshold)
    theta_errors = far_theta_error_bounds(threshold)
    pure_column_norms = []
    error_column_norms = []
    for column in range(ORDER):
        pure_column_norms.append(
            sum(
                (
                    pure_entries[row + column] ** 2
                    for row in range(ORDER)
                ),
                arb(0),
            ).sqrt().upper()
        )
        error_column_norms.append(
            sum(
                (
                    theta_errors[row + column] ** 2
                    for row in range(ORDER)
                ),
                arb(0),
            ).sqrt().upper()
        )

    normalized_tail = arb(0)
    for subset_size in range(1, ORDER + 1):
        for tail_columns in combinations(range(ORDER), subset_size):
            tail_set = set(tail_columns)
            normalized_tail += prod(
                error_column_norms[column]
                if column in tail_set
                else pure_column_norms[column]
                for column in range(ORDER)
            )
    require(
        3 * threshold > FAR_TAIL_RESCALING_POWER + 1,
        "far theta-error monotonicity gate failed",
    )
    scaled_theta_tail = (
        arb(threshold) ** FAR_TAIL_RESCALING_POWER * normalized_tail
    )
    require(
        scaled_theta_tail
        < arb("0.09") * rational_arb(leading_constant),
        "far complete-theta perturbation gate failed",
    )
    complete_lower = pure_lower - scaled_theta_tail
    require(
        complete_lower > arb("0.90") * rational_arb(leading_constant),
        "far complete F8 reserve failed",
    )
    print(
        f"far F8 certificate passed: Q>={threshold}, "
        f"nominal/C={nominal_lower / rational_arb(leading_constant)}, "
        "pure_remainder/C="
        f"{(u_error + r_error + r_squared_error) / rational_arb(leading_constant)}, "
        "theta_error/C="
        f"{scaled_theta_tail / rational_arb(leading_constant)}, "
        f"complete_lower/C={complete_lower / rational_arb(leading_constant)}"
    )


def verify_determinant_engine() -> None:
    """Cross-check the subset-series determinant on a representative jet."""

    q = arb.pi() + arb(3)
    order = 2
    sequence = sequence_jet(q, order, True)
    matrix = [
        [sequence[row + column] for column in range(ORDER)]
        for row in range(ORDER)
    ]
    subset = subset_determinant(matrix, order)
    permutation = jet_determinant(matrix)
    for degree in range(order + 1):
        require(
            (subset[degree] - permutation[degree]).contains(0),
            f"determinant jet cross-check failed at degree {degree}",
        )
    scalar_matrix = [[entry[0] for entry in row] for row in matrix]
    lu = arb_mat(
        ORDER,
        ORDER,
        [entry for row in scalar_matrix for entry in row],
    ).det()
    scalar = scalar_determinant(scalar_matrix)
    require((subset[0] - lu).contains(0), "subset/LU determinant mismatch")
    require(
        (subset[0] - scalar).contains(0),
        "subset/permutation scalar determinant mismatch",
    )
    print(
        "determinant engine verified against permutation jets, Arb LU, and "
        "the scalar Leibniz formula"
    )


def verify_symbolic_ledger() -> None:
    """Verify domains, indices, recurrences, coverage, and normalizations."""

    require(epsilon(ORDER) == 1, "epsilon_8 orientation changed")
    require(MAXIMUM_SIGMA_ORDER == 2 * ORDER - 4, "sigma range changed")
    require(len(P_SYMBOLIC) >= 13, "derivative-polynomial ledger is short")
    for index in range(12):
        recurrence = sp.expand(
            (5 - 4 * Q) * P_SYMBOLIC[index]
            + 4 * Q * sp.diff(P_SYMBOLIC[index], Q)
        )
        require(
            sp.expand(P_SYMBOLIC[index + 1] - recurrence) == 0,
            f"P_{index + 1} recurrence failed",
        )
    require(
        FAR_TAIL_RESCALING_POWER == 28,
        "far determinant rescaling changed",
    )
    require(
        FAR_DETERMINANT_POWER
        == ORDER * (ORDER - 3) // 2,
        "far Q^20 power changed",
    )
    compact_tasks()
    require(
        (arb.pi() + rational_arb(COMPACT_END_OFFSET)).lower()
        > FAR_THRESHOLD,
        "compact/far overlap failed",
    )
    print(
        "exact C-135 ledger verified: epsilon_8=+1, "
        "sequence=(T2,-T1,S0,...,S12), 165 compact cells, "
        "and overlapping Q^20 far normalization"
    )


def main() -> None:
    # Other exact-check modules share python-flint's global context and some
    # legacy imports may lower it after this module is imported by the aggregate
    # runner.  Reassert the proof-specific floor at execution time.
    ctx.dps = max(ctx.dps, MINIMUM_DPS)
    verify_symbolic_ledger()
    verify_determinant_engine()
    verify_far_certificate()
    verify_compact_cover()
    print(
        "Post-C-134 global second-tail certificate passed: F_8(Q)>0 for "
        "every Q>=pi.  This is a finite order-eight result only; no "
        "all-order Hankel, Stieltjes, or RH inference is licensed here."
    )


if __name__ == "__main__":
    main()
