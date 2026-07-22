"""Rigorous global certificate for the fourth-tail ninth Wronskian.

The candidate is

    F_9^(4)(Q) = B(Q)^(-9) W_9[Psi_4](x_Q),  Q >= pi,

with normalized derivative sequence

    (T_4, -T_3, T_2, -T_1, S_0, ..., S_12).

This module extends the audited C-135 Taylor-jet machinery.  A continuous
compact cover and an overlapping complete-source far-ray certificate together
prove the displayed finite order-nine sign on the complete positive ray.
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
import hashlib
from itertools import combinations, product as cartesian_product
from math import prod
import os
from pathlib import Path

import sympy as sp
from flint import arb, arb_mat, ctx

import check_post_c134_second_tail_global as c135
import check_post_c137_third_tail_discriminator as c138


c137 = c138.c137

MINIMUM_DPS = max(380, int(os.environ.get("RH_C139_ARB_DPS", "380")))
ctx.dps = max(ctx.dps, MINIMUM_DPS)

ORDER = 9
MAXIMUM_SIGMA_ORDER = 12
COMPACT_WORKERS = 5
COMPACT_END_OFFSET = sp.Rational(77)
FAR_THRESHOLD = 63
FAR_SERIES_ORDER = 32
FAR_DETERMINANT_POWER = 9
RAW_NORMALIZED_DETERMINANT_POWER = 45
FAR_TAIL_RESCALING_POWER = (
    RAW_NORMALIZED_DETERMINANT_POWER - FAR_DETERMINANT_POWER
)

# label, exact offset, cell count, exact width, Taylor order
COMPACT_PARTITIONS = (
    ("A", sp.Rational(0), 20, sp.Rational(1, 10), 25),
    ("B", sp.Rational(2), 25, sp.Rational(1, 5), 29),
    ("C", sp.Rational(7), 96, sp.Rational(1, 4), 35),
    ("D", sp.Rational(31), 184, sp.Rational(1, 4), 39),
)

SOURCE_HASHES = {
    "check_post_c134_second_tail_global.py":
        "d8716c817225f35c884433d0e829fec99752e5310bfe400adf37842123e47655",
    "check_post_c137_third_tail_discriminator.py":
        "4783057546bef6793bf17948a9894fc71bfb6ee2cf17dfbbd397e30c6003e902",
}


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even under ``python -O``."""

    if not condition:
        raise RuntimeError(message)


def verify_source_hashes() -> None:
    """Pin the complete prior analytic ledgers used by this certificate."""

    root = Path(__file__).resolve().parent
    for name, expected in SOURCE_HASHES.items():
        actual = hashlib.sha256((root / name).read_bytes()).hexdigest()
        require(actual == expected, f"source hash changed: {name}")
    c138.verify_source_hashes()


def polygamma_two_five_fourths() -> arb:
    """Return psi_2(5/4) from its exact quarter-value identity."""

    return 128 - 2 * arb.pi() ** 3 - 56 * arb(3).zeta()


def logarithmic_cube_gamma_tail(z: arb, terms: int) -> arb:
    """Enclose integral_z^inf exp(-y)y^(1/4)log(y/z)^3 dy."""

    require(z.lower() > 0, "log-cube gamma argument is not positive")
    # For a=5/4 the successive absolute-term ratio
    # z/(k+1)*((a+k)/(a+k+1))^4 decreases for every k>=2.  The frozen
    # truncations are much later, so the first omitted ratio majorizes the
    # entire remaining tail.
    require(terms >= 3, "log-cube gamma truncation precedes ratio monotonicity")
    parameter = arb(5) / 4
    term = arb(1) / parameter**4
    series = term
    for index in range(1, terms):
        term *= (
            -z
            / index
            * ((parameter + index - 1) / (parameter + index)) ** 4
        )
        series += term

    omitted = (
        term
        * (-z / terms)
        * ((parameter + terms - 1) / (parameter + terms)) ** 4
    )
    ratio = (
        z.upper()
        / (terms + 1)
        * ((parameter + terms) / (parameter + terms + 1)) ** 4
    )
    require(ratio.upper() < 1, "log-cube gamma absolute tail is not decreasing")
    geometric_tail = abs(omitted).upper() / (1 - ratio.upper())

    shifted_digamma = parameter.digamma() - z.log()
    complete = parameter.gamma() * (
        shifted_digamma**3
        + 3 * shifted_digamma * c138.quarter_trigamma(5)
        + polygamma_two_five_fourths()
    )
    scale = 6 * z**parameter
    return (
        complete
        + scale * series
        + c137.symmetric_error(scale.upper() * geometric_tail)
    )


def fourth_tail_component(z: arb) -> arb:
    """Enclose the normalized one-component fourth tail ``T_4(z)``."""

    # L_3(9/4)=5/4 L_3(5/4)+3 L_2(5/4), so the original
    # 2 L_3(9/4)-3 L_3(5/4) numerator is 6 L_2-L_3/2.
    terms = max(800, 4 * int(float(z.upper())) + 800)
    logarithmic_square = c138.logarithmic_square_gamma_tail(5, z, terms)
    logarithmic_cube = logarithmic_cube_gamma_tail(z, terms)
    numerator = 6 * logarithmic_square - logarithmic_cube / 2
    value = z.exp() * numerator / (1536 * z ** (arb(5) / 4))
    require(value.lower() > 0, "fourth-tail component enclosure is not positive")
    return value


def sharp_t3(q: arb) -> arb:
    """Tight complete T3 center enclosure with an analytic n>=3 tail."""

    value = c138.third_tail_component(q)
    value += c137.source_weight(2, q) * c138.third_tail_component(4 * q)
    tail = c137.gaussian_weight_tail(q, 3) / (
        2 * (4 * 9 * q.lower() - 5) ** 2
    )
    result = value + c137.symmetric_error(tail)
    require(result.lower() > 0, "sharp complete T3 is not positive")
    return result


def sharp_t4(q: arb) -> arb:
    """Tight complete T4 center enclosure with an analytic n>=3 tail."""

    value = fourth_tail_component(q)
    value += c137.source_weight(2, q) * fourth_tail_component(4 * q)
    tail = c137.gaussian_weight_tail(q, 3) / (
        2 * (4 * 9 * q.lower() - 5) ** 3
    )
    result = value + c137.symmetric_error(tail)
    require(result.lower() > 0, "sharp complete T4 is not positive")
    return result


def global_tail_upper(q: arb, tail_number: int) -> arb:
    """Bound complete T_m over an interval for 1<=m<=4."""

    require(1 <= tail_number <= 4, "unsupported normalized tail number")
    lower_q = q.lower()
    total_weight = 1 + c135.weight_tail(q).upper()
    return total_weight / (2 * (4 * lower_q - 5) ** (tail_number - 1))


def local_tail_range(
    center_value: arb,
    whole_cell: arb,
    radius: arb,
    tail_number: int,
) -> arb:
    """Localize T_m by its exact normalized first-order ODE."""

    own_upper = global_tail_upper(whole_cell, tail_number)
    source_upper = global_tail_upper(whole_cell, tail_number - 1)
    multiplier = 1 - 5 / (4 * whole_cell.upper())
    require(multiplier.lower() > 0, "normalized-tail multiplier is not positive")
    derivative_upper = (
        multiplier.upper() * own_upper
        + source_upper / (4 * whole_cell.lower())
    )
    return center_value + c137.symmetric_error(radius * derivative_upper)


def sequence_jet_from_initials(
    q: arb,
    order: int,
    t2_initial: arb,
    t3_initial: arb,
    t4_initial: arb,
) -> list[list[arb]]:
    """Return jets of (T4,-T3,T2,-T1,S0,...,S12)."""

    sigma = [
        c135.sigma_jet(q, degree, order)
        for degree in range(MAXIMUM_SIGMA_ORDER + 1)
    ]
    t1 = c135.normalized_tail_ode_jet(
        q,
        c135.complete_first_tail(q),
        sigma[0],
        order,
    )
    t2 = c135.normalized_tail_ode_jet(q, t2_initial, t1, order)
    t3 = c135.normalized_tail_ode_jet(q, t3_initial, t2, order)
    t4 = c135.normalized_tail_ode_jet(q, t4_initial, t3, order)
    return [
        t4,
        c135.jet_scale(t3, -1, order),
        t2,
        c135.jet_scale(t1, -1, order),
    ] + sigma


def determinant_jet_from_initials(
    q: arb,
    order: int,
    t2_initial: arb,
    t3_initial: arb,
    t4_initial: arb,
) -> list[arb]:
    """Return the Taylor jet of complete F9^(4)."""

    sequence = sequence_jet_from_initials(
        q,
        order,
        t2_initial,
        t3_initial,
        t4_initial,
    )
    matrix = [
        [sequence[row + column] for column in range(ORDER)]
        for row in range(ORDER)
    ]
    return c135.subset_determinant(matrix, order)


def compact_cell_certificate(
    offset: sp.Rational,
    width: sp.Rational,
    taylor_order: int,
    label: str = "probe",
) -> dict[str, object]:
    """Certify one Q-cell by a center jet and interval Taylor remainder."""

    offset = sp.Rational(offset)
    width = sp.Rational(width)
    midpoint = offset + width / 2
    radius = c135.rational_arb(width / 2)
    center = arb.pi() + c135.rational_arb(midpoint)
    whole_cell = center + c137.symmetric_error(radius)

    center_t2 = c135.sharp_t2(center)
    center_t3 = sharp_t3(center)
    center_t4 = sharp_t4(center)
    center_jet = determinant_jet_from_initials(
        center,
        taylor_order + 1,
        center_t2,
        center_t3,
        center_t4,
    )

    interval_t2 = local_tail_range(
        center_t2,
        whole_cell,
        radius,
        2,
    )
    interval_t3 = local_tail_range(
        center_t3,
        whole_cell,
        radius,
        3,
    )
    interval_t4 = local_tail_range(
        center_t4,
        whole_cell,
        radius,
        4,
    )
    interval_jet = determinant_jet_from_initials(
        whole_cell,
        taylor_order + 1,
        interval_t2,
        interval_t3,
        interval_t4,
    )

    variation = sum(
        (
            abs(center_jet[degree]).upper() * radius**degree
            for degree in range(1, taylor_order + 1)
        ),
        arb(0),
    )
    remainder = (
        abs(interval_jet[taylor_order + 1]).upper()
        * radius ** (taylor_order + 1)
    )
    lower = center_jet[0].lower() - variation - remainder
    require(
        lower > 0,
        (
            f"compact fourth-tail cell failed at {label}, "
            f"Q=pi+{midpoint}, center={center_jet[0]}, "
            f"variation={variation}, remainder={remainder}"
        ),
    )
    ratio = (variation + remainder) / abs(center_jet[0].mid())
    return {
        "label": label,
        "center_offset": str(midpoint),
        "width": str(width),
        "order": taylor_order,
        "ratio": str(ratio),
        "ratio_key": float(ratio),
        "lower": str(lower),
        "lower_key": float(lower),
    }


def verify_probe_cells() -> None:
    """Exercise representative cells while the global partition is tuned."""

    probes = (
        (sp.Rational(0), sp.Rational(1, 200), 19, "origin"),
        (sp.Rational(1, 4), sp.Rational(1, 40), 19, "early"),
        (sp.Rational(1), sp.Rational(1, 10), 23, "middle"),
        (sp.Rational(7), sp.Rational(1, 4), 31, "late"),
    )
    for offset, width, order, label in probes:
        result = compact_cell_certificate(offset, width, order, label)
        print(result)


def compact_tasks() -> list[tuple[object, ...]]:
    """Return every exact rational cell in the compact cover."""

    tasks: list[tuple[object, ...]] = []
    ordinal = 0
    cursor = sp.Rational(0)
    for label, start, count, width, taylor_order in COMPACT_PARTITIONS:
        require(start == cursor, "compact partitions have a gap or overlap")
        for cell in range(count):
            offset = start + cell * width
            tasks.append(
                (
                    ordinal,
                    label,
                    cell,
                    int(offset.p),
                    int(offset.q),
                    int(width.p),
                    int(width.q),
                    taylor_order,
                )
            )
            ordinal += 1
        cursor += count * width
    require(cursor == COMPACT_END_OFFSET, "compact endpoint changed")
    require(len(tasks) == 325, "compact cell count changed")
    return tasks


def compact_task_certificate(task: tuple[object, ...]) -> dict[str, object]:
    """Convert a deterministic task tuple into one compact certificate."""

    (
        ordinal,
        label,
        cell,
        offset_numerator,
        offset_denominator,
        width_numerator,
        width_denominator,
        taylor_order,
    ) = task
    result = compact_cell_certificate(
        sp.Rational(offset_numerator, offset_denominator),
        sp.Rational(width_numerator, width_denominator),
        int(taylor_order),
        f"{label}{cell}",
    )
    result["ordinal"] = int(ordinal)
    return result


def verify_compact_batch(tasks: list[tuple[object, ...]]) -> dict[str, object]:
    """Certify one deterministic round-robin compact batch."""

    require(bool(tasks), "compact worker received an empty batch")
    results = [compact_task_certificate(task) for task in tasks]
    return {
        "count": len(results),
        "worst": max(results, key=lambda item: item["ratio_key"]),
        "minimum": min(results, key=lambda item: item["lower_key"]),
    }


def verify_compact_cover() -> None:
    """Prove F9^(4)>0 on every Q in [pi,pi+77]."""

    tasks = compact_tasks()
    batches = [
        tasks[index::COMPACT_WORKERS]
        for index in range(COMPACT_WORKERS)
    ]
    with ProcessPoolExecutor(max_workers=COMPACT_WORKERS) as executor:
        summaries = list(executor.map(verify_compact_batch, batches))
    require(
        sum(int(summary["count"]) for summary in summaries) == len(tasks),
        "compact parallel coverage is incomplete",
    )
    worst = max(
        (summary["worst"] for summary in summaries),
        key=lambda item: item["ratio_key"],
    )
    minimum = min(
        (summary["minimum"] for summary in summaries),
        key=lambda item: item["lower_key"],
    )
    print(
        "compact fourth-tail cover: "
        f"cells={len(tasks)}, worst={worst}, minimum={minimum}"
    )


def falling_value(alpha: sp.Rational, count: int) -> sp.Rational:
    """Return the exact falling factorial ``alpha^(underline count)``."""

    value = sp.Integer(1)
    for index in range(count):
        value = sp.cancel(value * (alpha - index))
    return value


def volterra_series(
    coefficients: dict[int, sp.Rational],
) -> dict[int, sp.Rational]:
    """Truncate the normalized Volterra map through ``Q^-32``."""

    result: dict[int, sp.Rational] = {}
    for inverse_power, source_coefficient in coefficients.items():
        for term_index in range(FAR_SERIES_ORDER - inverse_power):
            output_power = inverse_power + term_index + 1
            coefficient = (
                source_coefficient
                * sp.Rational(1, 4)
                * falling_value(
                    sp.Rational(1, 4) - inverse_power,
                    term_index,
                )
            )
            result[output_power] = sp.cancel(
                result.get(output_power, sp.Integer(0)) + coefficient
            )
    return result


def series_expression(
    coefficients: dict[int, sp.Rational],
    inverse_q: sp.Symbol,
) -> sp.Expr:
    """Convert an inverse-power coefficient dictionary to an expression."""

    return sum(
        coefficient * inverse_q**power
        for power, coefficient in coefficients.items()
    )


def volterra_monomial_remainder(
    coefficients: dict[int, sp.Rational],
) -> sp.Rational:
    """Bound all monomial remainders at the common ``Q^-33`` scale.

    For an input monomial ``c Q^-p``, 32-p integrations by parts leave the
    first omitted term at exactly ``Q^-33``.  Its residual exponent is
    negative, so the absolute remainder is bounded by the displayed falling
    factorial coefficient times ``Q^-33`` on the full positive ray.
    """

    return sp.cancel(
        sum(
            abs(source_coefficient)
            * abs(
                falling_value(
                    sp.Rational(1, 4) - inverse_power,
                    FAR_SERIES_ORDER - inverse_power,
                )
            )
            / 4
            for inverse_power, source_coefficient in coefficients.items()
        )
    )


@lru_cache(maxsize=1)
def far_symbolic_ledger() -> dict[str, object]:
    """Build the exact pure determinant and every nonlinear error polynomial.

    This is deliberately lazy.  Windows compact-cover workers import this
    module, but they do not need to rebuild the comparatively expensive far
    determinant in every child process.
    """

    q_symbol = c137.jp.Q
    inverse_q = sp.symbols("fourth_tail_inv_q", nonnegative=True)
    r_symbol, u_symbol, j_symbol, k_symbol = sp.symbols(
        "fourth_tail_R fourth_tail_U fourth_tail_J fourth_tail_K"
    )
    tail_symbols = (k_symbol, j_symbol, u_symbol, r_symbol)

    sequence = [
        k_symbol,
        -j_symbol,
        u_symbol,
        -sp.Rational(1, 2) + r_symbol / 8,
    ] + list(c137.P_SYMBOLIC[: MAXIMUM_SIGMA_ORDER + 1])
    require(len(sequence) == 2 * ORDER - 1, "far sequence length changed")
    determinant = sp.Matrix(
        ORDER,
        ORDER,
        lambda row, column: sequence[row + column],
    ).det(method="domain-ge")
    determinant_polynomial = sp.Poly(
        sp.expand(determinant),
        *tail_symbols,
    )

    quarter = sp.Rational(1, 4)
    r_coefficients = {
        index + 1: falling_value(quarter, index)
        for index in range(FAR_SERIES_ORDER)
    }
    v_coefficients: dict[int, sp.Rational] = {0: sp.Rational(1, 2)}
    for power, coefficient in r_coefficients.items():
        v_coefficients[power] = sp.cancel(
            v_coefficients.get(power, sp.Integer(0)) - coefficient / 8
        )
    u_coefficients = volterra_series(v_coefficients)
    j_coefficients = volterra_series(u_coefficients)
    k_coefficients = volterra_series(j_coefficients)
    truncations = tuple(
        series_expression(coefficients, inverse_q)
        for coefficients in (
            k_coefficients,
            j_coefficients,
            u_coefficients,
            r_coefficients,
        )
    )

    # Substitute X=X_32+e_X Q^-33 and retain the exact coefficient of every
    # error monomial.  Taking absolute values happens only after equal error
    # monomials from the full determinant have been combined.
    error_expressions: dict[tuple[int, ...], sp.Expr] = {}
    for powers, q_coefficient in determinant_polynomial.terms():
        choices = cartesian_product(*(range(power + 1) for power in powers))
        for error_powers in choices:
            expression = q_coefficient.subs(q_symbol, 1 / inverse_q)
            expression *= inverse_q ** (
                FAR_DETERMINANT_POWER
                + (FAR_SERIES_ORDER + 1) * sum(error_powers)
            )
            for power, error_power, truncation in zip(
                powers,
                error_powers,
                truncations,
            ):
                expression *= (
                    sp.binomial(power, error_power)
                    * truncation ** (power - error_power)
                )
            error_expressions[error_powers] = (
                error_expressions.get(error_powers, sp.Integer(0))
                + expression
            )
    error_polynomials = {
        powers: sp.Poly(sp.expand(expression), inverse_q)
        for powers, expression in error_expressions.items()
    }

    return {
        "determinant_polynomial": determinant_polynomial,
        "error_polynomials": error_polynomials,
        "r_error": abs(falling_value(quarter, FAR_SERIES_ORDER)),
        "v_remainder": volterra_monomial_remainder(v_coefficients),
        "u_remainder": volterra_monomial_remainder(u_coefficients),
        "j_remainder": volterra_monomial_remainder(j_coefficients),
    }


def exact_polynomial_lower(
    polynomial: sp.Poly,
    threshold: int,
) -> sp.Rational:
    """Lower-bound a polynomial on ``0<=u<=1/threshold`` exactly."""

    result = sp.Integer(0)
    for (power,), coefficient in polynomial.terms():
        require(power >= 0, "far polynomial contains a negative power")
        if power == 0 and coefficient > 0:
            result += coefficient
        elif coefficient < 0:
            result += coefficient / sp.Integer(threshold) ** power
    return sp.cancel(result)


def exact_polynomial_abs_upper(
    polynomial: sp.Poly,
    threshold: int,
) -> sp.Rational:
    """Upper-bound a polynomial absolutely on the far inverse-Q interval."""

    result = sp.Integer(0)
    for (power,), coefficient in polynomial.terms():
        require(power >= 0, "far error polynomial has a negative power")
        result += abs(coefficient) / sp.Integer(threshold) ** power
    return sp.cancel(result)


def far_pure_lower(threshold: int) -> tuple[sp.Rational, sp.Rational, sp.Rational]:
    """Return nominal, nonlinear-error, and pure lower bounds at ``Q0``."""

    ledger = far_symbolic_ledger()
    error_polynomials = ledger["error_polynomials"]
    require(isinstance(error_polynomials, dict), "far error ledger is invalid")
    zero_powers = (0, 0, 0, 0)
    nominal_polynomial = error_polynomials[zero_powers]
    leading_constant = (
        sp.Integer(2) ** 104
        * sp.Integer(3) ** 9
        * sp.Integer(5) ** 4
        * sp.Integer(7) ** 2
    )
    require(
        nominal_polynomial.nth(0) == leading_constant,
        "fourth-tail far leading constant changed",
    )

    r_error = sp.Rational(ledger["r_error"])
    v_error = r_error / 8
    u_error = sp.cancel(
        sp.Rational(ledger["v_remainder"])
        + v_error / (4 * threshold)
    )
    j_error = sp.cancel(
        sp.Rational(ledger["u_remainder"])
        + u_error / (4 * threshold)
    )
    k_error = sp.cancel(
        sp.Rational(ledger["j_remainder"])
        + j_error / (4 * threshold)
    )
    error_constants = (k_error, j_error, u_error, r_error)

    nominal_lower = exact_polynomial_lower(nominal_polynomial, threshold)
    nonlinear_error = sp.Integer(0)
    for powers, polynomial in error_polynomials.items():
        if powers == zero_powers:
            continue
        nonlinear_error += exact_polynomial_abs_upper(
            polynomial,
            threshold,
        ) * prod(
            constant**power
            for constant, power in zip(error_constants, powers)
        )
    nonlinear_error = sp.cancel(nonlinear_error)
    pure_lower = sp.cancel(nominal_lower - nonlinear_error)
    require(pure_lower > 0, "far pure fourth-tail reserve failed")
    return nominal_lower, nonlinear_error, pure_lower


def far_weight_tail(threshold: int) -> arb:
    """Bound ``sum_(n>=2) n^2 exp(-(n^2-1)Q)`` at the threshold."""

    first = arb(4) * (-arb(3 * threshold)).exp()
    ratio = (arb(3) / 2) ** 2 * (-arb(5 * threshold)).exp()
    require(ratio.upper() < 1, "far fourth-tail weight ratio failed")
    return (first / (1 - ratio)).upper()


def far_pure_entry_bounds(threshold: int) -> list[arb]:
    """Uniform bounds for ``Q^(3-k)`` times the pure sequence entries."""

    q = arb(threshold)
    decay = arb(4) - arb(5) / threshold
    require(decay.lower() > 0, "far pure tail decay is not positive")
    values = [
        1 / (2 * decay**3),
        1 / (2 * decay**2),
        1 / (2 * decay),
        arb(1) / 2,
    ]
    for degree, coefficients in enumerate(
        c137.P_COEFFICIENTS[: MAXIMUM_SIGMA_ORDER + 1]
    ):
        values.append(
            sum(
                (
                    abs(arb(coefficient))
                    / q ** (degree + 1 - power)
                    for power, coefficient in enumerate(coefficients)
                ),
                arb(0),
            ).upper()
        )
    return values


def far_theta_error_bounds(threshold: int) -> list[arb]:
    """Bound every normalized complete ``n>=2`` theta-source entry."""

    q = arb(threshold)
    weights = far_weight_tail(threshold)
    remote_decay = arb(16) - arb(5) / threshold
    require(remote_decay.lower() > 0, "far remote-tail decay is not positive")
    values = [
        weights / (2 * remote_decay**3),
        weights / (2 * remote_decay**2),
        weights / (2 * remote_decay),
        weights / 2,
    ]
    for degree, coefficients in enumerate(
        c137.P_COEFFICIENTS[: MAXIMUM_SIGMA_ORDER + 1]
    ):
        value = arb(0)
        for power, coefficient in enumerate(coefficients):
            gaussian_degree = 2 * power + 2
            first = (
                abs(arb(coefficient))
                / q ** (degree + 1 - power)
                * arb(2) ** gaussian_degree
                * (-arb(3 * threshold)).exp()
            )
            ratio = (
                (arb(3) / 2) ** gaussian_degree
                * (-arb(5 * threshold)).exp()
            )
            require(
                ratio.upper() < 1,
                "coefficient-sensitive theta-tail ratio failed",
            )
            value += first / (1 - ratio)
        values.append(value.upper())
    return values


def verify_far_certificate() -> None:
    """Prove complete ``F9^(4)(Q)>0`` for every ``Q>=63``."""

    threshold = FAR_THRESHOLD
    leading_constant = (
        sp.Integer(2) ** 104
        * sp.Integer(3) ** 9
        * sp.Integer(5) ** 4
        * sp.Integer(7) ** 2
    )
    require(FAR_SERIES_ORDER == 32, "far truncation order changed")
    require(
        ORDER * 3 - 2 * sum(range(ORDER))
        == -RAW_NORMALIZED_DETERMINANT_POWER,
        "far determinant normalization changed",
    )
    require(
        FAR_TAIL_RESCALING_POWER == 36,
        "far theta-tail rescaling changed",
    )

    nominal_lower, nonlinear_error, pure_lower = far_pure_lower(threshold)
    pure_entries = far_pure_entry_bounds(threshold)
    theta_errors = far_theta_error_bounds(threshold)
    require(
        len(pure_entries) == 2 * ORDER - 1,
        "far pure entry ledger is incomplete",
    )
    require(
        len(theta_errors) == 2 * ORDER - 1,
        "far theta-error ledger is incomplete",
    )

    # For the pure/complete sequence a_k, put
    # C_ij=Q^(3-i-j)a_(i+j)=Q^3 D H D.  Hence det(C)=Q^-45 F, and Q^36 det(C)
    # is exactly the Q^-9 normalization used by the symbolic pure reserve.
    pure_column_norms = [
        sum(
            (
                pure_entries[row + column] ** 2
                for row in range(ORDER)
            ),
            arb(0),
        ).sqrt().upper()
        for column in range(ORDER)
    ]
    error_column_norms = [
        sum(
            (
                theta_errors[row + column] ** 2
                for row in range(ORDER)
            ),
            arb(0),
        ).sqrt().upper()
        for column in range(ORDER)
    ]

    normalized_tail = arb(0)
    subset_count = 0
    for subset_size in range(1, ORDER + 1):
        for tail_columns in combinations(range(ORDER), subset_size):
            tail_set = set(tail_columns)
            normalized_tail += prod(
                error_column_norms[column]
                if column in tail_set
                else pure_column_norms[column]
                for column in range(ORDER)
            )
            subset_count += 1
    require(subset_count == 2**ORDER - 1, "far subset coverage changed")
    product_cross_check = prod(
        pure_column_norms[column] + error_column_norms[column]
        for column in range(ORDER)
    ) - prod(pure_column_norms)
    require(
        (normalized_tail - product_cross_check).contains(0),
        "far subset/product cross-check failed",
    )

    # Each normalized error column decays at least as exp(-3(Q-Q0)).
    # A term with r>=1 error columns therefore remains decreasing after the
    # Q^36 determinant rescaling when 3*r*Q0>36; r=1 is the hard case.
    require(
        3 * threshold > FAR_TAIL_RESCALING_POWER,
        "far theta-error monotonicity gate failed",
    )
    scaled_theta_tail = (
        arb(threshold) ** FAR_TAIL_RESCALING_POWER * normalized_tail
    )
    pure_lower_arb = c135.rational_arb(pure_lower)
    require(
        scaled_theta_tail.upper() < pure_lower_arb.lower(),
        "far complete-theta perturbation exceeds the pure reserve",
    )
    complete_lower = pure_lower_arb - scaled_theta_tail
    require(complete_lower.lower() > 0, "far complete fourth-tail reserve failed")
    require(
        (arb.pi() + c135.rational_arb(COMPACT_END_OFFSET)).lower()
        > threshold,
        "compact and far fourth-tail certificates do not overlap",
    )

    constant_arb = c135.rational_arb(leading_constant)
    print(
        "far fourth-tail certificate: "
        f"Q>={threshold}, truncation={FAR_SERIES_ORDER}, subsets={subset_count}, "
        f"nominal/C={c135.rational_arb(nominal_lower) / constant_arb}, "
        f"pure_remainder/C={c135.rational_arb(nonlinear_error) / constant_arb}, "
        f"pure_lower/C={pure_lower_arb / constant_arb}, "
        f"theta_error/C={scaled_theta_tail / constant_arb}, "
        f"complete_lower/C={complete_lower / constant_arb}"
    )


def verify_symbolic_ledger() -> None:
    """Verify the exact indexing, recurrence, and far-ledger invariants."""

    require(c137.jp.epsilon(ORDER) == 1, "epsilon_9 orientation changed")
    require(
        4 + MAXIMUM_SIGMA_ORDER + 1 == 2 * ORDER - 1,
        "fourth-tail sequence length changed",
    )
    require(
        len(c137.P_SYMBOLIC) > MAXIMUM_SIGMA_ORDER,
        "P_0 through P_12 are unavailable",
    )
    q_symbol = c137.jp.Q
    for index in range(MAXIMUM_SIGMA_ORDER):
        recurrence = sp.expand(
            (5 - 4 * q_symbol) * c137.P_SYMBOLIC[index]
            + 4 * q_symbol * sp.diff(c137.P_SYMBOLIC[index], q_symbol)
        )
        require(
            sp.expand(c137.P_SYMBOLIC[index + 1] - recurrence) == 0,
            f"P_{index + 1} recurrence failed",
        )
    ledger = far_symbolic_ledger()
    determinant_polynomial = ledger["determinant_polynomial"]
    error_polynomials = ledger["error_polynomials"]
    require(
        isinstance(determinant_polynomial, sp.Poly)
        and len(determinant_polynomial.terms()) == 21,
        "pure fourth-tail determinant monomial ledger changed",
    )
    require(
        isinstance(error_polynomials, dict) and len(error_polynomials) == 21,
        "fourth-tail nonlinear error ledger is incomplete",
    )
    compact_tasks()
    print(
        "exact fourth-tail ledger verified: epsilon_9=+1, "
        "sequence=(T4,-T3,T2,-T1,S0,...,S12), 325 compact cells, "
        "and the complete 21-monomial Q^-9 far normalization"
    )


def verify_determinant_engine() -> None:
    """Cross-check the order-nine subset determinant against Arb LU."""

    q = arb.pi() + 3
    t2 = c135.sharp_t2(q)
    t3 = sharp_t3(q)
    t4 = sharp_t4(q)
    sequence = sequence_jet_from_initials(q, 0, t2, t3, t4)
    matrix = [
        [sequence[row + column][0] for column in range(ORDER)]
        for row in range(ORDER)
    ]
    subset = determinant_jet_from_initials(q, 0, t2, t3, t4)[0]
    lu = arb_mat(
        ORDER,
        ORDER,
        [entry for row in matrix for entry in row],
    ).det()
    require((subset - lu).contains(0), "order-nine subset/LU determinant mismatch")
    require(subset.lower() > 0 and lu.lower() > 0, "order-nine audit point is not positive")
    print("order-nine fourth-tail determinant engine verified against Arb LU")


def main() -> None:
    """Run the overlapping compact and complete-source far certificates."""

    ctx.dps = max(ctx.dps, MINIMUM_DPS)
    verify_source_hashes()
    verify_symbolic_ledger()
    verify_determinant_engine()
    verify_compact_cover()
    verify_far_certificate()
    print(
        "PASS: complete fourth-tail F9 is positive on Q>=pi by overlapping "
        "continuous compact and complete-source far certificates. No D(k,9), "
        "RR10, all-order, Hankel, Stieltjes, or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
