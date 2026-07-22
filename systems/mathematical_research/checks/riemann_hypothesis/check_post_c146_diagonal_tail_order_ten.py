"""Directed workbench for the post-C-146 diagonal order-ten discriminator.

The candidate is

    -F_10^(6)(Q) = -B(Q)^(-10) W_10[Psi_6](x_Q) > 0,
    Q = pi exp(4 x_Q) >= pi.

This file reuses the already audited theta-tail, normalized-ODE, and Arb
determinant machinery.  A 635-cell continuous compact cover and an overlapping
exact far-ray certificate prove the displayed sign on the complete ray.  This
is still a finite order-ten result: it does not prove an all-order tail law,
either Hankel ladder, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from fractions import Fraction
from functools import lru_cache
from itertools import combinations
from math import comb, factorial, prod
from pathlib import Path
import hashlib
import os

import sympy as sp
from flint import arb, arb_mat, ctx, fmpq, fmpq_poly

import check_post_c138_fourth_tail_global as c139


MINIMUM_DPS = max(450, int(os.environ.get("RH_C147_ARB_DPS", "450")))
ctx.dps = max(ctx.dps, MINIMUM_DPS)

ORDER = 10
SOURCE_TAIL_DEPTH = 5
TARGET_TAIL_DEPTH = 6
MAXIMUM_SIGMA_ORDER = 12
EXPLICIT_TAIL_COMPONENT_END = 8
COMPACT_WORKERS = 5
COMPACT_END_OFFSET = sp.Rational(125)
FAR_THRESHOLD = 128
FAR_SERIES_ORDER = 64
RAW_SCALED_DETERMINANT_POWER = 40
FAR_DETERMINANT_POWER = 5
FAR_RESERVE_POWER = 45

# label, exact offset, cell count, exact width, Taylor order
COMPACT_PARTITIONS = (
    ("A", sp.Rational(0), 20, sp.Rational(1, 10), 25),
    ("B", sp.Rational(2), 25, sp.Rational(1, 5), 35),
    ("C", sp.Rational(7), 120, sp.Rational(1, 5), 43),
    ("D", sp.Rational(31), 160, sp.Rational(1, 5), 47),
    ("E", sp.Rational(63), 310, sp.Rational(1, 5), 55),
)

SOURCE_HASHES = {
    "check_post_c138_fourth_tail_global.py":
        "25af0b35a5fd313d5808ca28c7514d57b5c7b104056935f531d4fdcb60868309",
}


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even under ``python -O``."""

    if not condition:
        raise RuntimeError(message)


def symmetric_error(radius: arb) -> arb:
    """Return the zero-centered Arb ball of the supplied upper radius."""

    return arb(0, radius.upper())


def verify_source_hashes() -> None:
    """Pin the complete prior checker used by this workbench."""

    root = Path(__file__).resolve().parent
    for name, expected in SOURCE_HASHES.items():
        actual = hashlib.sha256((root / name).read_bytes()).hexdigest()
        require(actual == expected, f"source hash changed: {name}")
    c139.verify_source_hashes()


def epsilon(order: int) -> int:
    """Return the reverse-rule orientation at ``order``."""

    return (-1) ** (order * (order - 1) // 2)


def verify_one_column_orientation() -> None:
    """Check every parity and indexing identity in the production ledger."""

    # If F=I f, then C_0^F=int c_f, while C_j^F=-C_(j-1)^f for
    # 1<=j<r.  The r-1 negative columns cancel the r-1 swaps that move
    # C_0^F from the first to the last position.
    for order in range(2, 25):
        require(
            (-1) ** (order - 1) * (-1) ** (order - 1) == 1,
            f"one-column orientation failed at order {order}",
        )

    # An independent exact exponential-mixture calibration verifies the
    # determinant identity itself, rather than only its parity.  The written
    # receipt remains the general proof; this is a finite regression guard.
    for order in range(1, 7):
        rates = [sp.Integer(index + 1) for index in range(order + 1)]
        weights = [sp.Integer((index + 1) ** 2 + 1) for index in range(order + 1)]

        def derivative(degree: int, integrated: bool = False) -> sp.Expr:
            return sum(
                weight
                * (-rate) ** degree
                / (rate if integrated else 1)
                for rate, weight in zip(rates, weights)
            )

        direct = sp.Matrix(
            order,
            order,
            lambda row, column: derivative(
                row + column,
                integrated=True,
            ),
        ).det(method="domain-ge")
        local_columns = [
            sp.Matrix([derivative(row + column) for row in range(order)])
            for column in range(max(0, order - 1))
        ]
        remote_integral = sp.Matrix(
            [derivative(row, integrated=True) for row in range(order)]
        )
        bordered = sp.Matrix.hstack(*local_columns, remote_integral).det(
            method="domain-ge"
        )
        require(
            sp.expand(direct - bordered) == 0,
            f"one-column exponential calibration failed at order {order}",
        )

    # In the specialization r=m+5, the four local columns with j>=m are
    # pure Phi columns.  Moving them before the m mixed-tail columns uses
    # 4m swaps, and extracting (-1)^m from each uses another factor
    # (-1)^(4m).  Both are +1.
    for tail_depth in range(1, 20):
        require(
            (-1) ** (4 * tail_depth) * (-1) ** (4 * tail_depth) == 1,
            f"source-column orientation failed at depth {tail_depth}",
        )

    require(ORDER == SOURCE_TAIL_DEPTH + 5, "diagonal order changed")
    require(TARGET_TAIL_DEPTH == SOURCE_TAIL_DEPTH + 1, "tail step changed")
    require(epsilon(ORDER) == -1, "epsilon_10 orientation changed")
    require(
        TARGET_TAIL_DEPTH + MAXIMUM_SIGMA_ORDER + 1 == 2 * ORDER - 1,
        "normalized order-ten sequence length changed",
    )


def shifted_log_moment(parameter: arb, z: arb, power: int) -> arb:
    """Return the complete shifted log moment by its cumulant recurrence."""

    require(parameter.lower() > 0, "gamma parameter is not positive")
    require(z.lower() > 0, "logarithmic shift is not positive")
    require(power >= 0, "negative logarithmic power")
    if power == 0:
        return parameter.gamma()

    cumulants: list[arb | None] = [None, parameter.digamma() - z.log()]
    for index in range(2, power + 1):
        cumulants.append(
            (-1) ** index
            * factorial(index - 1)
            * arb(index).zeta(parameter)
        )

    moments = [arb(1)]
    for degree in range(1, power + 1):
        value = arb(0)
        for index in range(1, degree + 1):
            cumulant = cumulants[index]
            require(cumulant is not None, "missing shifted-log cumulant")
            value += (
                comb(degree - 1, index - 1)
                * cumulant
                * moments[degree - index]
            )
        moments.append(value)
    return parameter.gamma() * moments[power]


def logarithmic_gamma_tail(
    parameter: arb,
    z: arb,
    power: int,
    terms: int,
) -> arb:
    """Enclose ``int_z^inf e^-y y^(a-1) log(y/z)^power dy``.

    Expanding the lower incomplete integral gives an everywhere-convergent
    alternating series.  Once the absolute-term ratio is below one, its
    monotone rational ratio supplies a geometric bound for every omitted
    term.  The complete moment is evaluated independently through the gamma
    cumulants above.
    """

    require(terms > 0, "empty logarithmic-gamma truncation")
    term = arb(1) / parameter ** (power + 1)
    series = term
    for index in range(1, terms):
        term *= (
            -z
            / index
            * ((parameter + index - 1) / (parameter + index))
            ** (power + 1)
        )
        series += term

    omitted = (
        term
        * (-z / terms)
        * ((parameter + terms - 1) / (parameter + terms)) ** (power + 1)
    )
    ratio = (
        z.upper()
        / (terms + 1)
        * ((parameter + terms) / (parameter + terms + 1))
        ** (power + 1)
    )
    # For k>=terms, the logarithmic derivative of the absolute-term ratio is
    # negative once
    #   (k+a)(k+a+1) > (power+1)(k+1).
    # The difference and its derivative are then both increasing.  The
    # frozen calls begin far beyond this elementary threshold.
    monotonicity = (
        (parameter + terms) * (parameter + terms + 1)
        - (power + 1) * (terms + 1)
    )
    monotonicity_derivative = 2 * terms + 2 * parameter + 1 - (power + 1)
    require(monotonicity.lower() > 0, "term-ratio monotonicity gate failed")
    require(
        monotonicity_derivative.lower() > 0,
        "term-ratio monotonicity derivative failed",
    )
    require(ratio.upper() < 1, "logarithmic-gamma tail is not contracting")
    geometric_tail = abs(omitted).upper() / (1 - ratio.upper())

    scale = arb(factorial(power)) * z**parameter
    value = shifted_log_moment(parameter, z, power)
    value += (-1) ** (power + 1) * scale * series
    return value + symmetric_error(scale.upper() * geometric_tail)


def tail_component(tail_depth: int, z: arb) -> arb:
    """Enclose the normalized one-component ``T_m(z)`` for 1<=m<=6."""

    require(1 <= tail_depth <= 6, "unsupported component tail")
    if tail_depth == 1:
        scaled_gamma = (
            z.exp()
            * z.gamma_upper(arb(5) / 4)
            / z ** (arb(5) / 4)
        )
        value = arb(1) / 2 - scaled_gamma / 8
        require(value.lower() > 0, "T_1 component is not positive")
        return value

    power = tail_depth - 1
    terms = max(1100, 4 * int(float(z.upper())) + 1100)
    parameter = arb(5) / 4
    current = logarithmic_gamma_tail(parameter, z, power, terms)
    previous = logarithmic_gamma_tail(parameter, z, power - 1, terms)

    # L_p(9/4,z)=(5/4)L_p(5/4,z)+p L_(p-1)(5/4,z).
    # Hence 2L_p(9/4,z)-3L_p(5/4,z)=2pL_(p-1)-L_p/2.
    numerator = 2 * power * previous - current / 2
    value = (
        z.exp()
        * numerator
        / (
            4**tail_depth
            * factorial(tail_depth - 1)
            * z ** (arb(5) / 4)
        )
    )
    require(value.lower() > 0, f"T_{tail_depth} component is not positive")
    return value


def complete_tail(
    tail_depth: int,
    q: arb,
    explicit_end: int = EXPLICIT_TAIL_COMPONENT_END,
) -> arb:
    """Enclose a complete theta tail at one positive point.

    For z>=pi, ``0<T_1(z)<1/2`` and

        B(z exp(4v))/B(z) <= exp(-(4z-5)v).

    Repeating the Volterra integration therefore gives

        0<T_m(z)<=1/[2(4z-5)^(m-1)]

    for every integer m>=1.  This is the all-depth argument used below for
    the omitted theta components; no helper previously scoped only through
    depth four is being silently generalized.
    """

    require(1 <= tail_depth <= 6, "unsupported complete tail")
    require(explicit_end >= 1, "complete tail retains no theta component")
    require(q.lower() >= arb.pi().lower(), "complete-tail domain crosses Q=pi")
    value = arb(0)
    for component in range(1, explicit_end + 1):
        value += (
            c139.c137.source_weight(component, q)
            * tail_component(tail_depth, arb(component * component) * q)
        )

    first = explicit_end + 1
    omitted = c139.c137.gaussian_weight_tail(q, first) / (
        2
        * (4 * first * first * q.lower() - 5) ** (tail_depth - 1)
    )
    result = value + symmetric_error(omitted)
    require(result.lower() > 0, f"complete T_{tail_depth} is not positive")
    return result


def compact_explicit_component_end(q: arb) -> int:
    """Choose a rigorous, conditioning-safe explicit theta cutoff.

    Every omitted component is enclosed analytically, so this choice affects
    only sharpness and runtime.  Keeping each directly evaluated gamma
    argument below 250 prevents avoidable exponential cancellation at late
    compact centers.
    """

    explicit_end = 1
    while (
        explicit_end < EXPLICIT_TAIL_COMPONENT_END
        and (explicit_end + 1) ** 2 * q.upper() <= 250
    ):
        explicit_end += 1
    return explicit_end


def complete_sequence(q: arb) -> list[arb]:
    """Return ``(T6,-T5,T4,-T3,T2,-T1,S0,...,S12)``."""

    tails = {
        tail_depth: complete_tail(tail_depth, q)
        for tail_depth in range(1, TARGET_TAIL_DEPTH + 1)
    }
    sequence = [
        (-1) ** derivative * tails[TARGET_TAIL_DEPTH - derivative]
        for derivative in range(TARGET_TAIL_DEPTH)
    ]
    sequence.extend(
        c139.c137.complete_sigma(q, degree)
        for degree in range(MAXIMUM_SIGMA_ORDER + 1)
    )
    require(len(sequence) == 2 * ORDER - 1, "complete sequence is incomplete")
    return sequence


def scalar_determinants(q: arb) -> tuple[arb, arb]:
    """Return the order-ten determinant by LU and subset-DP routes."""

    sequence = complete_sequence(q)
    matrix = [
        [sequence[row + column] for column in range(ORDER)]
        for row in range(ORDER)
    ]
    direct = arb_mat(
        ORDER,
        ORDER,
        [entry for row in matrix for entry in row],
    ).det()
    subset = c139.c137.subset_determinant(matrix)
    require((direct - subset).contains(0), "order-ten determinant routes disagree")
    return direct, subset


def global_tail_upper(q: arb, tail_depth: int) -> arb:
    """Bound complete ``T_m`` on an interval for ``0<=m<=6``.

    Here ``T_0=S_0``.  The bound is the same all-depth Volterra estimate used
    in :func:`complete_tail`, now multiplied by the complete normalized theta
    weight.  It is used only to bound derivatives over a whole compact cell;
    every center value is evaluated by the sharper component expansion.
    """

    require(0 <= tail_depth <= TARGET_TAIL_DEPTH, "unsupported global tail")
    # The actual compact cells start at the exact endpoint Q=pi.  Arb's
    # outward rounding may place the interval lower endpoint infinitesimally
    # below its own independently rounded ``arb.pi().lower()``.  Evaluating
    # the decreasing majorant at that slightly smaller lower endpoint only
    # enlarges the bound.
    require(q.lower() > 3, "global-tail domain leaves the Q>=pi neighborhood")
    if tail_depth == 0:
        # S_0 is not the normalized theta weight: its n-th component is
        # n^2 exp(-(n^2-1)Q)(2n^2 Q-3).  The first component is exact and
        # every remote component is bounded after dropping the favorable -3.
        upper_q = q.upper()
        return (
            2 * upper_q
            - 3
            + 2
            * upper_q
            * c139.c137.gaussian_weight_tail(q, 2, degree=4).upper()
        )
    total_weight = 1 + c139.c135.weight_tail(q).upper()
    return total_weight / (
        2 * (4 * q.lower() - 5) ** (tail_depth - 1)
    )


def local_tail_range(
    center_value: arb,
    whole_cell: arb,
    radius: arb,
    tail_depth: int,
) -> arb:
    """Enclose one complete tail throughout a symmetric compact cell."""

    require(1 <= tail_depth <= TARGET_TAIL_DEPTH, "unsupported local tail")
    own_upper = global_tail_upper(whole_cell, tail_depth)
    source_upper = global_tail_upper(whole_cell, tail_depth - 1)
    multiplier = 1 - 5 / (4 * whole_cell.upper())
    require(multiplier.lower() > 0, "normalized-tail multiplier is not positive")
    derivative_upper = (
        multiplier.upper() * own_upper
        + source_upper / (4 * whole_cell.lower())
    )
    return center_value + symmetric_error(radius * derivative_upper)


def sequence_jet_from_initials(
    q: arb,
    order: int,
    tail_initials: dict[int, arb],
) -> list[list[arb]]:
    """Return jets of ``(T6,-T5,T4,-T3,T2,-T1,S0,...,S12)``."""

    require(
        set(tail_initials) == set(range(1, TARGET_TAIL_DEPTH + 1)),
        "complete tail-initial ledger changed",
    )
    sigma = [
        c139.c135.sigma_jet(q, degree, order)
        for degree in range(MAXIMUM_SIGMA_ORDER + 1)
    ]
    tails: dict[int, list[arb]] = {}
    tails[1] = c139.c135.normalized_tail_ode_jet(
        q,
        tail_initials[1],
        sigma[0],
        order,
    )
    for tail_depth in range(2, TARGET_TAIL_DEPTH + 1):
        tails[tail_depth] = c139.c135.normalized_tail_ode_jet(
            q,
            tail_initials[tail_depth],
            tails[tail_depth - 1],
            order,
        )
    sequence = [
        c139.c135.jet_scale(
            tails[TARGET_TAIL_DEPTH - derivative],
            (-1) ** derivative,
            order,
        )
        for derivative in range(TARGET_TAIL_DEPTH)
    ]
    sequence.extend(sigma)
    require(len(sequence) == 2 * ORDER - 1, "compact sequence is incomplete")
    return sequence


def determinant_jet_from_initials(
    q: arb,
    order: int,
    tail_initials: dict[int, arb],
) -> list[arb]:
    """Return the Taylor jet of complete ``F_10^(6)``."""

    sequence = sequence_jet_from_initials(q, order, tail_initials)
    matrix = [
        [sequence[row + column] for column in range(ORDER)]
        for row in range(ORDER)
    ]
    return c139.c135.subset_determinant(matrix, order)


def compact_cell_certificate(
    offset: sp.Rational,
    width: sp.Rational,
    taylor_order: int,
    label: str = "probe",
) -> dict[str, object]:
    """Certify one whole Q-cell by a center jet and Taylor remainder."""

    offset = sp.Rational(offset)
    width = sp.Rational(width)
    require(width > 0, "compact cell has nonpositive width")
    midpoint = offset + width / 2
    radius = c139.c135.rational_arb(width / 2)
    center = arb.pi() + c139.c135.rational_arb(midpoint)
    whole_cell = center + symmetric_error(radius)

    explicit_end = compact_explicit_component_end(center)
    center_tails = {
        tail_depth: complete_tail(tail_depth, center, explicit_end)
        for tail_depth in range(1, TARGET_TAIL_DEPTH + 1)
    }
    center_jet = determinant_jet_from_initials(
        center,
        taylor_order + 1,
        center_tails,
    )
    interval_tails = {
        tail_depth: local_tail_range(
            center_tails[tail_depth],
            whole_cell,
            radius,
            tail_depth,
        )
        for tail_depth in range(1, TARGET_TAIL_DEPTH + 1)
    }
    interval_jet = determinant_jet_from_initials(
        whole_cell,
        taylor_order + 1,
        interval_tails,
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
    upper = center_jet[0].upper() + variation + remainder
    require(
        upper < 0,
        (
            f"compact sixth-tail cell failed at {label}, "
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
        "upper": str(upper),
        "upper_key": float(upper),
    }


def compact_tasks() -> list[tuple[object, ...]]:
    """Return every exact rational cell in the continuous compact cover."""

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
    require(len(tasks) == 635, "compact cell count changed")
    return tasks


def compact_task_certificate(task: tuple[object, ...]) -> dict[str, object]:
    """Convert one deterministic task tuple into a compact certificate."""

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
        "maximum": max(results, key=lambda item: item["upper_key"]),
    }


def verify_compact_cover() -> None:
    """Prove ``F_10^(6)<0`` on every ``Q`` in ``[pi,pi+125]``."""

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
    maximum = max(
        (summary["maximum"] for summary in summaries),
        key=lambda item: item["upper_key"],
    )
    print(
        "compact sixth-tail cover: "
        f"cells={len(tasks)}, worst={worst}, maximum={maximum}"
    )


def fraction_falling(alpha: Fraction, count: int) -> Fraction:
    """Return the exact falling factorial ``alpha^(underline count)``."""

    require(count >= 0, "negative falling-factorial count")
    value = Fraction(1)
    for index in range(count):
        value *= alpha - index
    return value


def volterra_coefficients(
    source: dict[int, Fraction],
) -> dict[int, Fraction]:
    """Truncate one normalized Volterra map through ``Q^-64``."""

    alpha = Fraction(1, 4)
    result: dict[int, Fraction] = {}
    for inverse_power, source_coefficient in source.items():
        falling = Fraction(1)
        for term_index in range(FAR_SERIES_ORDER - inverse_power):
            output_power = inverse_power + term_index + 1
            result[output_power] = (
                result.get(output_power, Fraction(0))
                + source_coefficient * falling / 4
            )
            falling *= alpha - inverse_power - term_index
    return result


def volterra_monomial_remainder(
    source: dict[int, Fraction],
) -> Fraction:
    """Bound every first omitted monomial at the ``Q^-65`` scale."""

    alpha = Fraction(1, 4)
    return sum(
        (
            abs(source_coefficient)
            * abs(
                fraction_falling(
                    alpha - inverse_power,
                    FAR_SERIES_ORDER - inverse_power,
                )
            )
            / 4
            for inverse_power, source_coefficient in source.items()
        ),
        Fraction(0),
    )


def fraction_to_fmpq(value: Fraction) -> fmpq:
    """Convert an exact Python fraction to a FLINT rational."""

    return fmpq(value.numerator, value.denominator)


def fraction_polynomial(coefficients: dict[int, Fraction]) -> fmpq_poly:
    """Build an exact FLINT polynomial from a sparse coefficient map."""

    require(bool(coefficients), "empty exact polynomial")
    values = [fmpq(0)] * (max(coefficients) + 1)
    for degree, coefficient in coefficients.items():
        require(degree >= 0, "exact polynomial has a negative degree")
        values[degree] = fraction_to_fmpq(coefficient)
    return fmpq_poly(values)


def polynomial_valuation(polynomial: fmpq_poly) -> int:
    """Return the least degree carrying a nonzero exact coefficient."""

    for degree in range(polynomial.degree() + 1):
        if polynomial[degree] != 0:
            return degree
    raise RuntimeError("zero polynomial has no finite valuation")


def subset_polynomial_determinant(
    matrix: list[list[fmpq_poly]],
) -> fmpq_poly:
    """Division-free exact determinant over univariate FLINT polynomials."""

    size = len(matrix)
    require(size > 0, "empty exact determinant")
    require(all(len(row) == size for row in matrix), "nonsquare exact matrix")
    dynamic = {0: fmpq_poly([1])}
    for row in range(size):
        next_dynamic: dict[int, fmpq_poly] = {}
        for mask, partial in dynamic.items():
            for column in range(size):
                if mask & (1 << column):
                    continue
                term = partial * matrix[row][column]
                if ((mask >> (column + 1)).bit_count() & 1) != 0:
                    term = -term
                new_mask = mask | (1 << column)
                next_dynamic[new_mask] = (
                    next_dynamic.get(new_mask, fmpq_poly()) + term
                )
        dynamic = next_dynamic
    return dynamic[(1 << size) - 1]


@lru_cache(maxsize=1)
def far_exact_ledger() -> dict[str, object]:
    """Build the exact one-component inverse-Q determinant and remainders."""

    alpha = Fraction(1, 4)
    r_coefficients = {
        index + 1: fraction_falling(alpha, index)
        for index in range(FAR_SERIES_ORDER)
    }
    tails: list[dict[int, Fraction] | None] = [None]
    tails.append(
        {0: Fraction(1, 2)}
        | {
            power: -coefficient / 8
            for power, coefficient in r_coefficients.items()
        }
    )
    errors: list[Fraction | None] = [None]
    errors.append(
        abs(fraction_falling(alpha, FAR_SERIES_ORDER)) / 8
    )
    for tail_depth in range(2, TARGET_TAIL_DEPTH + 1):
        previous = tails[tail_depth - 1]
        previous_error = errors[tail_depth - 1]
        require(previous is not None, "missing previous far tail")
        require(previous_error is not None, "missing previous far error")
        tails.append(volterra_coefficients(previous))
        errors.append(
            volterra_monomial_remainder(previous)
            + previous_error / (4 * FAR_THRESHOLD)
        )

    sequence: list[fmpq_poly] = []
    for index in range(TARGET_TAIL_DEPTH):
        tail_depth = TARGET_TAIL_DEPTH - index
        coefficients = tails[tail_depth]
        require(coefficients is not None, "missing far tail coefficients")
        minimum_power = tail_depth - 1
        require(
            all(
                coefficient == 0
                for power, coefficient in coefficients.items()
                if power < minimum_power
            ),
            f"T_{tail_depth} begins before its legal inverse power",
        )
        sequence.append(
            fraction_polynomial(
                {
                    power - minimum_power:
                        Fraction((-1) ** index) * coefficient
                    for power, coefficient in coefficients.items()
                    if power >= minimum_power
                }
            )
        )

    for degree, coefficients in enumerate(
        c139.c137.P_COEFFICIENTS[: MAXIMUM_SIGMA_ORDER + 1]
    ):
        sequence.append(
            fraction_polynomial(
                {
                    degree + 1 - power: Fraction(int(coefficient))
                    for power, coefficient in enumerate(coefficients)
                }
            )
        )
    require(len(sequence) == 2 * ORDER - 1, "far sequence is incomplete")

    matrix = [
        [sequence[row + column] for column in range(ORDER)]
        for row in range(ORDER)
    ]
    determinant = subset_polynomial_determinant(matrix)
    require(determinant.degree() == 418, "far determinant degree changed")
    require(
        polynomial_valuation(determinant) == FAR_RESERVE_POWER,
        "far determinant valuation changed",
    )
    leading_constant = (
        fmpq(2) ** 100
        * fmpq(3) ** 13
        * fmpq(5) ** 5
        * fmpq(7) ** 3
    )
    require(
        determinant[FAR_RESERVE_POWER] == -leading_constant,
        "far leading constant changed",
    )

    lower = leading_constant
    for degree in range(FAR_RESERVE_POWER + 1, determinant.degree() + 1):
        reserve_coefficient = -determinant[degree]
        if reserve_coefficient < 0:
            lower += (
                reserve_coefficient
                / fmpq(FAR_THRESHOLD) ** (degree - FAR_RESERVE_POWER)
            )
    require(lower > fmpq(19, 100) * leading_constant, "far nominal reserve failed")
    normalized_lower = lower / leading_constant
    lower_hash = hashlib.sha256(
        str(normalized_lower).encode("ascii")
    ).hexdigest()
    require(
        lower_hash
        == "8f3ab2493a8f45e0b597667a887518c29796f7034399228576929b8a3d64002a",
        f"far exact lower-bound hash changed: {lower_hash}",
    )
    return {
        "tails": tails,
        "errors": errors,
        "sequence": sequence,
        "matrix": matrix,
        "determinant": determinant,
        "leading_constant": leading_constant,
        "nominal_lower": lower,
    }


def polynomial_abs_norm(polynomial: fmpq_poly, threshold: int) -> arb:
    """Bound an exact polynomial on ``0<=u<=1/threshold``."""

    q = arb(threshold)
    return sum(
        (
            abs(arb(polynomial[degree])) / q**degree
            for degree in range(polynomial.degree() + 1)
        ),
        arb(0),
    ).upper()


def pascal_congruence(
    matrix: list[list[fmpq_poly]],
) -> list[list[fmpq_poly]]:
    """Return ``L matrix L^T`` for the determinant-one q-Pascal matrix."""

    pascal = [
        [
            comb(row, column) * 4 ** (row - column)
            if column <= row
            else 0
            for column in range(ORDER)
        ]
        for row in range(ORDER)
    ]
    require(
        prod(pascal[index][index] for index in range(ORDER)) == 1,
        "Pascal determinant changed",
    )
    return [
        [
            sum(
                (
                    pascal[row][left]
                    * matrix[left][right]
                    * pascal[column][right]
                    for left in range(row + 1)
                    for right in range(column + 1)
                ),
                fmpq_poly(),
            )
            for column in range(ORDER)
        ]
        for row in range(ORDER)
    ]


def transformed_error_matrix(errors: list[arb]) -> list[list[arb]]:
    """Transform a Hankel entry-error ledger by the same Pascal congruence."""

    require(len(errors) == 2 * ORDER - 1, "entry-error ledger is incomplete")
    pascal = [
        [
            comb(row, column) * 4 ** (row - column)
            if column <= row
            else 0
            for column in range(ORDER)
        ]
        for row in range(ORDER)
    ]
    return [
        [
            sum(
                (
                    abs(pascal[row][left] * pascal[column][right])
                    * errors[left + right]
                    for left in range(row + 1)
                    for right in range(column + 1)
                ),
                arb(0),
            ).upper()
            for column in range(ORDER)
        ]
        for row in range(ORDER)
    ]


def column_norms(matrix: list[list[arb]]) -> list[arb]:
    """Return outward Euclidean column-norm bounds."""

    require(len(matrix) == ORDER, "column-norm matrix height changed")
    require(all(len(row) == ORDER for row in matrix), "column-norm matrix width changed")
    return [
        sum(
            (matrix[row][column] ** 2 for row in range(ORDER)),
            arb(0),
        ).sqrt().upper()
        for column in range(ORDER)
    ]


def subset_hadamard_sum(base: list[arb], errors: list[arb]) -> arb:
    """Sum every nonempty perturbed-column Hadamard product."""

    require(len(base) == ORDER and len(errors) == ORDER, "Hadamard ledger changed")
    total = arb(0)
    subset_count = 0
    for subset_size in range(1, ORDER + 1):
        for selected in combinations(range(ORDER), subset_size):
            selected_set = set(selected)
            total += prod(
                errors[column]
                if column in selected_set
                else base[column]
                for column in range(ORDER)
            )
            subset_count += 1
    require(subset_count == 2**ORDER - 1, "Hadamard subset coverage changed")
    cross_check = prod(
        base[column] + errors[column]
        for column in range(ORDER)
    ) - prod(base)
    require((total - cross_check).contains(0), "Hadamard product cross-check failed")
    return total.upper()


def gaussian_moment_tail(degree: int, threshold: int) -> arb:
    """Bound ``sum_(n>=2)n^degree exp(-(n^2-1)Q)`` on the far ray."""

    q = arb(threshold)
    first = arb(2) ** degree * (-arb(3) * q).exp()
    ratio = (arb(3) / 2) ** degree * (-arb(5) * q).exp()
    require(ratio.upper() < 1, "far Gaussian moment ratio failed")
    return (first / (1 - ratio)).upper()


def verify_far_certificate() -> None:
    """Prove complete ``F_10^(6)(Q)<0`` for every ``Q>=128``."""

    ledger = far_exact_ledger()
    matrix = ledger["matrix"]
    errors = ledger["errors"]
    leading_constant = ledger["leading_constant"]
    nominal_lower = ledger["nominal_lower"]
    require(isinstance(matrix, list), "far matrix ledger is invalid")
    require(isinstance(errors, list), "far error ledger is invalid")
    require(isinstance(leading_constant, fmpq), "far constant is invalid")
    require(isinstance(nominal_lower, fmpq), "far nominal lower is invalid")

    require(
        ORDER * (TARGET_TAIL_DEPTH - 1) - 2 * sum(range(ORDER))
        == -RAW_SCALED_DETERMINANT_POWER,
        "far matrix scaling changed",
    )
    require(
        RAW_SCALED_DETERMINANT_POWER + FAR_DETERMINANT_POWER
        == FAR_RESERVE_POWER,
        "far reserve scaling changed",
    )
    require(
        FAR_SERIES_ORDER - 4 > FAR_RESERVE_POWER,
        "pure far errors need a larger truncation order",
    )
    require(
        3 * FAR_THRESHOLD > FAR_RESERVE_POWER,
        "theta far errors are not decreasing after rescaling",
    )

    transformed_nominal = pascal_congruence(matrix)
    nominal_entry_bounds = [
        [
            polynomial_abs_norm(transformed_nominal[row][column], FAR_THRESHOLD)
            for column in range(ORDER)
        ]
        for row in range(ORDER)
    ]
    nominal_columns = column_norms(nominal_entry_bounds)

    q = arb(FAR_THRESHOLD)
    pure_entry_errors = [arb(0)] * (2 * ORDER - 1)
    for index in range(TARGET_TAIL_DEPTH):
        tail_error = errors[TARGET_TAIL_DEPTH - index]
        require(isinstance(tail_error, Fraction), "missing pure far-tail error")
        pure_entry_errors[index] = (
            arb(tail_error.numerator)
            / tail_error.denominator
            / q ** (FAR_SERIES_ORDER + index - 4)
        ).upper()
    pure_error_columns = column_norms(
        transformed_error_matrix(pure_entry_errors)
    )
    pure_remainder = (
        q**FAR_RESERVE_POWER
        * subset_hadamard_sum(nominal_columns, pure_error_columns)
    ).upper()

    theta_entry_errors = [arb(0)] * (2 * ORDER - 1)
    theta_weight = gaussian_moment_tail(2, FAR_THRESHOLD)
    remote_decay = arb(16) - arb(5) / FAR_THRESHOLD
    require(remote_decay.lower() > 0, "remote Volterra decay is not positive")
    for index in range(TARGET_TAIL_DEPTH):
        theta_entry_errors[index] = (
            theta_weight
            / (
                2
                * remote_decay
                ** (TARGET_TAIL_DEPTH - index - 1)
            )
        ).upper()
    for degree, coefficients in enumerate(
        c139.c137.P_COEFFICIENTS[: MAXIMUM_SIGMA_ORDER + 1]
    ):
        value = arb(0)
        for power, coefficient in enumerate(coefficients):
            value += (
                abs(arb(coefficient))
                / q ** (degree + 1 - power)
                * gaussian_moment_tail(2 * power + 2, FAR_THRESHOLD)
            )
        theta_entry_errors[TARGET_TAIL_DEPTH + degree] = value.upper()
    theta_error_columns = column_norms(
        transformed_error_matrix(theta_entry_errors)
    )
    base_columns = [
        nominal_columns[column] + pure_error_columns[column]
        for column in range(ORDER)
    ]
    theta_remainder = (
        q**FAR_RESERVE_POWER
        * subset_hadamard_sum(base_columns, theta_error_columns)
    ).upper()

    constant_arb = arb(leading_constant)
    nominal_lower_arb = arb(nominal_lower)
    require(
        pure_remainder / constant_arb < arb("6.307e-15"),
        "pure far-tail remainder changed",
    )
    require(
        theta_remainder / constant_arb < arb("2.907e-133"),
        "complete-theta far remainder changed",
    )
    complete_lower = nominal_lower_arb - pure_remainder - theta_remainder
    require(
        complete_lower > arb("0.19") * constant_arb,
        "complete far reserve failed",
    )
    require(
        (arb.pi() + c139.c135.rational_arb(COMPACT_END_OFFSET)).lower()
        > FAR_THRESHOLD,
        "compact and far certificates do not overlap",
    )
    print(
        "far sixth-tail certificate: "
        f"Q>={FAR_THRESHOLD}, series={FAR_SERIES_ORDER}, "
        f"nominal/C={nominal_lower_arb / constant_arb}, "
        f"pure_error/C={pure_remainder / constant_arb}, "
        f"theta_error/C={theta_remainder / constant_arb}, "
        f"complete_lower/C={complete_lower / constant_arb}"
    )


def verify_endpoint() -> None:
    """Certify the first unseen point Q=pi without claiming a global sign."""

    q = arb.pi()
    direct, subset = scalar_determinants(q)
    require(direct.upper() < 0, "Q=pi direct determinant is not negative")
    require(subset.upper() < 0, "Q=pi subset determinant is not negative")
    print(f"Q=pi: direct={direct}; subset={subset}; signed={-direct}")


def main() -> None:
    """Run the complete compact and far post-C-146 certificate."""

    ctx.dps = max(ctx.dps, MINIMUM_DPS)
    verify_source_hashes()
    verify_one_column_orientation()
    verify_endpoint()
    verify_compact_cover()
    verify_far_certificate()
    print(
        "PASS: exact one-column orientation and overlapping continuous "
        "compact/far certificates prove -F_10^(6)(Q)>0 for every Q>=pi. "
        "The separate audited composition gives K_6 in RR10 and the strict "
        "coefficient tail k>=12. Zero padding gives D(0,10)>0; the eleven "
        "nontrivial boundary centers k=1,...,11, all higher orders, both "
        "Hankel ladders, Stieltjes bridge, and RH remain unproved."
    )


if __name__ == "__main__":
    main()
