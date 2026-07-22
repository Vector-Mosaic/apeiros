"""Rigorous global certificate for seventh-order component dominance.

With the canonical C-126 normalization, define

    c_n(Q) = n^2 exp(-(n^2-1)Q) epsilon_7 D_7(Q, n^2 Q),

where ``epsilon_7=-1`` and ``D_7`` has six complete-local columns and one
single-remote column.  This checker proves

    c_1(Q) > sum_(n>=2) |c_n(Q)|,  Q >= pi.

The proof is continuous, not a sampled grid.  It uses:

* rigorous five- and six-term integration-by-parts bounds for the scaled
  incomplete-gamma entry;
* three directed Taylor partitions covering ``[pi, pi+31]``, with whole-cell
  derivative remainders and exact theta-tail bounds;
* exact directed treatment of remote indices 2, 3, and 4 plus Gaussian/
  geometric bounds for every omitted remote index; and
* the independently normalized ``Q^48 u^21`` cofactor-error proof on
  ``Q>=34``.

The overlap ``34 < pi+31`` closes the whole ray.  This checker certifies only
the displayed component-dominance statement.  Promotion to ``RR7`` or any
order-seven coefficient theorem is separate; no Hankel positivity, Stieltjes
bridge, or Riemann Hypothesis result is asserted here.
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor

import sympy as sp
from flint import arb, arb_mat, ctx

from check_post_c126_jp_certificate import (
    INV_Q,
    P_COEFFICIENTS,
    P_SYMBOLIC,
    Q,
    arb_polynomial_evaluate,
    cofactor_jets,
    derivative_tail_constant,
    epsilon,
    evaluate_sympy_polynomial,
    jet_add,
    jet_constant,
    jet_multiply,
    jet_scale,
    normalized_cofactor_difference_bound,
    normalized_first_entry,
    normalized_theta_tail_radius,
    scalar_determinant,
    shifted_remote_jets,
    sigma_jet,
    symmetric_error,
)


if ctx.dps < 130:
    ctx.dps = 130

ORDER = 7
MAXIMUM_LOCAL_ORDER = 11
MAXIMUM_REMOTE_POLYNOMIAL_ORDER = 5
EXPLICIT_REMOTE_END = 4
FIRST_OMITTED_REMOTE = 5
RATIO_GATE = arb("0.142")
MARGIN_GATE = arb("1.50e42")
GAMMA_SCALE = 6
COMMON_NORMALIZATION_DEGREE = 48
FAR_FIRST_POWER = 21
FAR_THRESHOLD = 34
COMPACT_END_OFFSET = 31
COMPACT_WORKERS = 4

# (label, left offset from pi, cell count, cell width, Taylor order).
# Every endpoint is exact rational data; no sampled-grid inference occurs.
COMPACT_PARTITIONS = (
    ("A", sp.Rational(0), 10, sp.Rational(1, 10), 13),
    ("B", sp.Rational(1), 30, sp.Rational(1, 5), 17),
    ("C", sp.Rational(7), 60, sp.Rational(2, 5), 23),
)


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even under ``python -O``."""

    if not condition:
        raise RuntimeError(message)


def remote_entry(row: int, z: arb) -> arb:
    """Return the actual normalized remote-column entry at ``z``."""

    if row == 0:
        scaled_gamma = z.exp() * z.gamma_upper(arb(5) / 4) / z ** (arb(5) / 4)
        return arb(1) / 2 - scaled_gamma / 8
    return -arb_polynomial_evaluate(P_COEFFICIENTS[row - 1], z)


def determinant_matrix(local: list[arb], z: arb) -> list[list[arb]]:
    """Build the exact 7 by 7 complete-local/single-remote matrix."""

    return [
        [local[row + column] for column in range(ORDER - 1)]
        + [remote_entry(row, z)]
        for row in range(ORDER)
    ]


def polynomial_tail(q: arb, polynomial_order: int) -> arb:
    """Bound the complete n>=2 weighted absolute P_d remote tail."""

    value = arb(0)
    for component in range(2, EXPLICIT_REMOTE_END + 1):
        square = component * component
        value += abs(
            arb(square)
            * (-arb(square - 1) * q).exp()
            * arb_polynomial_evaluate(
                P_COEFFICIENTS[polynomial_order], arb(square) * q
            )
        )

    coefficient_sum = sum(
        abs(coefficient) for coefficient in P_COEFFICIENTS[polynomial_order]
    )
    degree = 2 * polynomial_order + 4
    first = (
        arb(coefficient_sum)
        * q.upper() ** (polynomial_order + 1)
        * FIRST_OMITTED_REMOTE**degree
        * (
            -arb(FIRST_OMITTED_REMOTE**2 - 1) * q.lower()
        ).exp()
    )
    ratio = (
        (arb(FIRST_OMITTED_REMOTE + 1) / FIRST_OMITTED_REMOTE) ** degree
        * (-arb(2 * FIRST_OMITTED_REMOTE + 1) * q.lower()).exp()
    )
    require(ratio.upper() < 1, "polynomial remote-tail ratio failed")
    return value + first / (1 - ratio)


def weight_tail(q: arb) -> arb:
    """Bound sum_(n>=2) n^2 exp(-(n^2-1)Q)."""

    value = sum(
        (
            arb(component * component)
            * (-arb(component * component - 1) * q).exp()
            for component in range(2, EXPLICIT_REMOTE_END + 1)
        ),
        arb(0),
    )
    first = arb(FIRST_OMITTED_REMOTE**2) * (
        -arb(FIRST_OMITTED_REMOTE**2 - 1) * q.lower()
    ).exp()
    ratio = (
        (arb(FIRST_OMITTED_REMOTE + 1) / FIRST_OMITTED_REMOTE) ** 2
        * (-arb(2 * FIRST_OMITTED_REMOTE + 1) * q.lower()).exp()
    )
    require(ratio.upper() < 1, "weight remote-tail ratio failed")
    return value + first / (1 - ratio)


def verify_symbolic_ledger() -> None:
    """Verify every p=7 index, source factor, and orientation exactly."""

    require(epsilon(ORDER) == -1, "epsilon_7 orientation failed")
    require(
        GAMMA_COEFFICIENTS[:7]
        == [
            1,
            sp.Rational(1, 4),
            sp.Rational(-3, 16),
            sp.Rational(21, 64),
            sp.Rational(-231, 256),
            sp.Rational(3465, 1024),
            sp.Rational(-65835, 4096),
        ],
        "scaled-gamma falling-factorial coefficients changed",
    )
    require(
        GAMMA_COEFFICIENTS[5] > 0 > GAMMA_COEFFICIENTS[6],
        "five/six-term gamma remainder orientation failed",
    )
    require(
        len(P_SYMBOLIC) > MAXIMUM_LOCAL_ORDER,
        "derivative-polynomial ledger is too short",
    )
    for index in range(MAXIMUM_LOCAL_ORDER):
        recurrence = sp.expand(
            (5 - 4 * Q) * P_SYMBOLIC[index]
            + 4 * Q * sp.diff(P_SYMBOLIC[index], Q)
        )
        require(
            sp.expand(P_SYMBOLIC[index + 1] - recurrence) == 0,
            f"P_{index + 1} recurrence failed",
        )

    n, q = sp.symbols("n q", positive=True)
    b_ratio = sp.cancel(
        n ** sp.Rational(-1, 2)
        * ((n**2 * q) ** sp.Rational(5, 4) * sp.exp(-n**2 * q))
        / (q ** sp.Rational(5, 4) * sp.exp(-q))
    )
    require(
        sp.simplify(b_ratio - n**2 * sp.exp(-(n**2 - 1) * q)) == 0,
        "remote common-factor identity failed",
    )
    require(
        MAXIMUM_LOCAL_ORDER == 2 * ORDER - 3,
        "local derivative range changed",
    )
    require(
        MAXIMUM_REMOTE_POLYNOMIAL_ORDER == ORDER - 2,
        "remote derivative range changed",
    )
    require(
        COMMON_NORMALIZATION_DEGREE
        == ORDER * (ORDER - 1) + GAMMA_SCALE,
        "Q^48 common normalization changed",
    )
    require(
        FAR_FIRST_POWER == ORDER * (ORDER - 1) // 2,
        "u^21 first power changed",
    )

    minimum_remote_z = 4 * arb.pi()
    require(
        (
            1 / minimum_remote_z
            + 1 / (4 * minimum_remote_z**2)
        ).upper()
        < 1,
        "row-zero remote absolute bound failed",
    )

    cursor = sp.Rational(0)
    cell_count = 0
    for _, start, count, width, taylor_order in COMPACT_PARTITIONS:
        require(start == cursor, "compact partitions have a gap or overlap")
        require(count > 0 and width > 0, "compact partition is empty")
        require(taylor_order > 0, "compact Taylor order is nonpositive")
        cursor += count * width
        cell_count += count
    require(cursor == COMPACT_END_OFFSET, "compact cover endpoint changed")
    require(cell_count == 100, "compact cover cell count changed")
    require(
        (arb.pi() + COMPACT_END_OFFSET).lower() > FAR_THRESHOLD,
        "compact and far certificates do not overlap",
    )

    expected_endpoint_constants = (
        sp.Integer(3764660879292391281585763123200),
        sp.Integer(3760242869329342585006089830400),
    )
    for (_, first_power, quotient), expected in zip(
        ENDPOINT_DATA, expected_endpoint_constants, strict=True
    ):
        require(first_power == FAR_FIRST_POWER, "far endpoint power changed")
        require(
            sp.Poly(quotient, INV_Q).eval(0) == expected,
            "far endpoint leading constant changed",
        )
    print(
        "exact p=7 ledger verified: epsilon_7=-1, local S_0..S_11, "
        "remote P_0..P_5, B(Q)^7, Q^48, u^21, and the 100-cell cover"
    )


def verify_origin_parity_structure(local: list[arb]) -> None:
    """Verify the exact even-source cofactor factorization at the origin."""

    symbols = sp.symbols("s0:12")
    parity_values = [symbols[index] if index % 2 == 0 else sp.Integer(0) for index in range(12)]
    local_block = sp.Matrix(
        ORDER,
        ORDER - 1,
        lambda row, column: parity_values[row + column],
    )
    symbolic_cofactors = [
        (-1) ** (row + ORDER - 1)
        * local_block.extract(
            [index for index in range(ORDER) if index != row],
            list(range(ORDER - 1)),
        ).det(method="domain-ge")
        for row in range(ORDER)
    ]

    s0, s2, s4, s6, s8, s10 = (
        symbols[0],
        symbols[2],
        symbols[4],
        symbols[6],
        symbols[8],
        symbols[10],
    )
    delta = s10 * s2 * s6 - s10 * s4**2 - s2 * s8**2 + 2 * s4 * s6 * s8 - s6**3
    b2 = s0 * s10 * s6 - s0 * s8**2 - s10 * s2 * s4 + s2 * s6 * s8 + s4**2 * s8 - s4 * s6**2
    b4 = s0 * s10 * s4 - s0 * s6 * s8 - s10 * s2**2 + s2 * s4 * s8 + s2 * s6**2 - s4**2 * s6
    b6 = s0 * s4 * s8 - s0 * s6**2 - s2**2 * s8 + 2 * s2 * s4 * s6 - s4**3
    expected = [-delta**2, 0, delta * b2, 0, -delta * b4, 0, delta * b6]
    for row in range(ORDER):
        require(
            sp.expand(symbolic_cofactors[row] - expected[row]) == 0,
            f"origin parity cofactor factorization failed at row {row}",
        )

    numeric_delta = (
        local[10] * local[2] * local[6]
        - local[10] * local[4] ** 2
        - local[2] * local[8] ** 2
        + 2 * local[4] * local[6] * local[8]
        - local[6] ** 3
    )
    numeric_b2 = (
        local[0] * local[10] * local[6]
        - local[0] * local[8] ** 2
        - local[10] * local[2] * local[4]
        + local[2] * local[6] * local[8]
        + local[4] ** 2 * local[8]
        - local[4] * local[6] ** 2
    )
    numeric_b4 = (
        local[0] * local[10] * local[4]
        - local[0] * local[6] * local[8]
        - local[10] * local[2] ** 2
        + local[2] * local[4] * local[8]
        + local[2] * local[6] ** 2
        - local[4] ** 2 * local[6]
    )
    numeric_b6 = (
        local[0] * local[4] * local[8]
        - local[0] * local[6] ** 2
        - local[2] ** 2 * local[8]
        + 2 * local[2] * local[4] * local[6]
        - local[4] ** 3
    )
    require(numeric_delta.lower() > 0, "origin Delta is not positive")
    require(numeric_b2.upper() < 0, "origin B2 is not negative")
    require(numeric_b4.lower() > 0, "origin B4 is not positive")
    require(numeric_b6.upper() < 0, "origin B6 is not negative")

    shifted_variable = sp.symbols("y", nonnegative=True)
    for polynomial_order in range(MAXIMUM_REMOTE_POLYNOMIAL_ORDER + 1):
        shifted = sp.Poly(
            sp.expand(
                (-1) ** polynomial_order
                * P_SYMBOLIC[polynomial_order].subs(Q, shifted_variable + 12)
            ),
            shifted_variable,
        )
        require(
            all(coefficient > 0 for coefficient in shifted.all_coeffs()),
            f"shifted P_{polynomial_order} sign failed",
        )
    require((4 * arb.pi()).lower() > 12, "remote sign threshold failed")
    print(
        "exact origin parity factorization and every n>=2 remote-package "
        "sign verified"
    )


def verify_origin_dominance() -> None:
    """Prove the complete first-component inequality at Q=pi."""

    q = arb.pi()
    local_jets = [
        sigma_jet(q, derivative_order, 0)
        for derivative_order in range(MAXIMUM_LOCAL_ORDER + 1)
    ]
    local = [jet[0] for jet in local_jets]
    verify_origin_parity_structure(local)
    cofactors = [jet[0] for jet in cofactor_jets(local_jets, ORDER)]
    matrix = determinant_matrix(local, q)
    direct = arb_mat(
        ORDER,
        ORDER,
        [entry for row in matrix for entry in row],
    ).det()
    permutation = scalar_determinant(matrix)
    cofactor = sum(
        (cofactors[row] * remote_entry(row, q) for row in range(ORDER)),
        arb(0),
    )
    require(
        (direct - permutation).contains(0),
        "direct and permutation determinants disagree",
    )
    require(
        (direct - cofactor).contains(0),
        "direct and cofactor determinants disagree",
    )

    first_component = epsilon(ORDER) * cofactor
    require(first_component.lower() > 0, "first component is not positive")

    tail = abs(cofactors[0]) * weight_tail(q) / 2
    for row in range(1, ORDER):
        tail += abs(cofactors[row]) * polynomial_tail(q, row - 1)

    ratio = tail / first_component
    margin = first_component.lower() - tail.upper()
    require(ratio.upper() < RATIO_GATE, "origin tail/base ratio gate failed")
    require(margin > MARGIN_GATE, "origin dominance margin gate failed")

    # The largest omitted polynomial has degree six.  Including the n^2
    # allocation weight gives O(n^14 exp(-(n^2-1)Q)), uniformly summable on
    # Q>=pi.  The explicit tail ratio above is the directed finite certificate.
    require(
        sp.degree(P_SYMBOLIC[MAXIMUM_REMOTE_POLYNOMIAL_ORDER], Q) == 6,
        "remote polynomial degree changed",
    )
    require(
        derivative_tail_constant(MAXIMUM_REMOTE_POLYNOMIAL_ORDER, 0) > 0,
        "remote convergence constant failed",
    )
    print(f"direct p=7 determinant at Q=pi = {direct}")
    print(f"c_1(pi) = {first_component}")
    print(f"complete absolute remote-tail majorant = {tail}")
    print(f"tail/base ratio = {ratio}")
    print(f"strict dominance margin = {margin}")


def gamma_coefficients(count: int) -> list[sp.Rational]:
    """Return the falling-factorial coefficients in the expansion of R."""

    values = [sp.Integer(1)]
    for index in range(1, count):
        values.append(values[-1] * (sp.Rational(1, 4) - (index - 1)))
    return values


GAMMA_COEFFICIENTS = gamma_coefficients(GAMMA_SCALE + 1)


def gamma_truncation(term_count: int) -> sp.Expr:
    """Return the requested integration-by-parts endpoint for R(Q)."""

    return sum(
        GAMMA_COEFFICIENTS[index] / Q ** (index + 1)
        for index in range(term_count)
    )


LOWER_R_5 = gamma_truncation(5)
UPPER_R_6 = gamma_truncation(6)


def rational_arb(value: sp.Rational | sp.Integer) -> arb:
    """Convert an exact SymPy rational to Arb without decimal rounding."""

    rational = sp.Rational(value)
    return arb(int(rational.p)) / int(rational.q)


def scaled_remote_coefficients(row: int, upper: bool) -> list[arb]:
    """Return ascending coefficients of Z^6 times an endpoint remote row."""

    if row == 0:
        values = [sp.Integer(0)] * (GAMMA_SCALE + 1)
        values[GAMMA_SCALE] = sp.Rational(1, 2)
        term_count = 6 if upper else 5
        for index in range(term_count):
            values[GAMMA_SCALE - index - 1] -= (
                GAMMA_COEFFICIENTS[index] / 8
            )
        return [rational_arb(value) for value in values]
    return [arb(0)] * GAMMA_SCALE + [
        -arb(coefficient) for coefficient in P_COEFFICIENTS[row - 1]
    ]


def endpoint_jet(
    cofactors: list[list[arb]],
    q: arb,
    upper: bool,
    jet_order: int,
) -> list[arb]:
    """Return the Q Taylor jet of Q^6 epsilon_7 D_7 at Z=Q."""

    q_jet = [q, arb(1)] + [arb(0)] * (jet_order - 1)
    value = jet_constant(arb(0), jet_order)
    for row, cofactor in enumerate(cofactors):
        shifted = shifted_remote_jets(
            scaled_remote_coefficients(row, upper), q_jet, jet_order
        )
        value = jet_add(
            value,
            jet_scale(
                jet_multiply(cofactor, shifted[0]),
                epsilon(ORDER),
            ),
        )
    return value


def taylor_lower(
    center_jet: list[arb],
    interval_jet: list[arb],
    radius: arb,
    order: int,
) -> arb:
    """Return a directed lower Taylor bound on one symmetric cell."""

    lower = center_jet[0].lower()
    for derivative_order in range(1, order + 1):
        lower -= (
            abs(center_jet[derivative_order]).upper()
            * radius**derivative_order
        )
    lower -= (
        abs(interval_jet[order + 1]).upper() * radius ** (order + 1)
    )
    return lower


def taylor_absolute_upper(
    center_jet: list[arb],
    interval_jet: list[arb],
    radius: arb,
    order: int,
) -> arb:
    """Return a directed absolute upper bound on one symmetric cell."""

    upper_bound = arb(0)
    for derivative_order in range(order + 1):
        upper_bound += (
            abs(center_jet[derivative_order]) * radius**derivative_order
        )
    upper_bound += (
        abs(interval_jet[order + 1]).upper() * radius ** (order + 1)
    )
    return upper_bound


def symbolic_endpoint_data() -> list[tuple[bool, int, sp.Expr]]:
    """Derive both pure-first-component far endpoint quotients exactly."""

    remote_r = sp.symbols("remote_r")
    remote = [sp.Rational(1, 2) - remote_r / 8]
    remote.extend(-P_SYMBOLIC[row - 1] for row in range(1, ORDER))
    local = sp.Matrix(
        ORDER,
        ORDER,
        lambda row, column: (
            P_SYMBOLIC[row + column]
            if column < ORDER - 1
            else remote[row]
        ),
    )
    determinant = sum(
        (-1) ** (row + ORDER - 1)
        * remote[row]
        * local.minor_submatrix(row, ORDER - 1).det(method="domain-ge")
        for row in range(ORDER)
    )

    result: list[tuple[bool, int, sp.Expr]] = []
    for upper, endpoint in ((False, LOWER_R_5), (True, UPPER_R_6)):
        scaled = sp.expand(
            sp.cancel(
                epsilon(ORDER)
                * determinant.subs(remote_r, endpoint)
                * Q**GAMMA_SCALE
            )
        )
        normalized = sp.expand(
            scaled.subs(Q, 1 / INV_Q)
            * INV_Q**COMMON_NORMALIZATION_DEGREE
        )
        polynomial = sp.Poly(normalized, INV_Q)
        first_power = min(
            monomial[0]
            for monomial, coefficient in polynomial.terms()
            if coefficient
        )
        quotient = sp.expand(normalized / INV_Q**first_power)
        require(first_power == FAR_FIRST_POWER, "unexpected far endpoint power")
        result.append((upper, first_power, quotient))
    return result


ENDPOINT_DATA = symbolic_endpoint_data()


def compact_tasks() -> list[tuple[int, str, int, int, int, int, int, int]]:
    """Return the exact rational cells in the compact continuous cover."""

    tasks: list[tuple[int, str, int, int, int, int, int, int]] = []
    ordinal = 0
    for label, start, count, width, taylor_order in COMPACT_PARTITIONS:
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
    return tasks


def compact_cell_certificate(
    task: tuple[int, str, int, int, int, int, int, int],
) -> dict[str, object]:
    """Certify one whole compact cell by directed Taylor bounds."""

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
    center_q = arb.pi() + midpoint
    interval_q = center_q + symmetric_error(radius)

    center_sigma = [
        sigma_jet(center_q, polynomial_order, taylor_order)
        for polynomial_order in range(MAXIMUM_LOCAL_ORDER + 1)
    ]
    interval_sigma = [
        sigma_jet(interval_q, polynomial_order, taylor_order + 1)
        for polynomial_order in range(MAXIMUM_LOCAL_ORDER + 1)
    ]
    center_cofactors = cofactor_jets(center_sigma, ORDER)
    interval_cofactors = cofactor_jets(interval_sigma, ORDER)

    endpoint_lowers = [
        taylor_lower(
            endpoint_jet(
                center_cofactors, center_q, upper, taylor_order
            ),
            endpoint_jet(
                interval_cofactors,
                interval_q,
                upper,
                taylor_order + 1,
            ),
            radius,
            taylor_order,
        )
        for upper in (False, True)
    ]
    leading_lower = min(endpoint_lowers)
    require(
        leading_lower > 0,
        (
            "compact p=7 leading endpoint failed at "
            f"{label}{cell}, Q=pi+{midpoint_numerator}/{midpoint_denominator}: "
            f"endpoint_lowers={endpoint_lowers}"
        ),
    )

    cofactor_uppers = [
        taylor_absolute_upper(
            center_cofactors[row],
            interval_cofactors[row],
            radius,
            taylor_order,
        )
        for row in range(ORDER)
    ]
    triangle = cofactor_uppers[0] * weight_tail(interval_q) / 2
    for row in range(1, ORDER):
        triangle += cofactor_uppers[row] * polynomial_tail(
            interval_q, row - 1
        )
    scaled_triangle = interval_q**GAMMA_SCALE * triangle
    margin = leading_lower - scaled_triangle.upper()
    require(
        margin > 0,
        (
            "compact p=7 dominance failed at "
            f"{label}{cell}, Q=pi+{midpoint_numerator}/{midpoint_denominator}: "
            f"lead={leading_lower}, triangle={scaled_triangle}"
        ),
    )
    ratio = scaled_triangle.upper() / leading_lower
    return {
        "ordinal": ordinal,
        "label": f"{label}{cell}",
        "center_offset": f"{midpoint_numerator}/{midpoint_denominator}",
        "ratio": str(ratio),
        "ratio_key": float(ratio),
        "margin": str(margin),
        "margin_key": float(margin),
    }


def verify_compact_batch(
    tasks: list[tuple[int, str, int, int, int, int, int, int]],
) -> dict[str, object]:
    """Certify one deterministic round-robin batch of compact cells."""

    require(bool(tasks), "compact worker received an empty batch")
    results = [compact_cell_certificate(task) for task in tasks]
    worst = max(results, key=lambda result: result["ratio_key"])
    minimum = min(results, key=lambda result: result["margin_key"])
    return {
        "count": len(results),
        "worst": worst,
        "minimum": minimum,
    }


def verify_compact_dominance() -> None:
    """Certify dominance on every Q in [pi, pi+31], without sampling."""

    tasks = compact_tasks()
    require(len(tasks) == 100, "compact task count changed")
    batches = [tasks[index::COMPACT_WORKERS] for index in range(COMPACT_WORKERS)]
    with ProcessPoolExecutor(max_workers=COMPACT_WORKERS) as executor:
        summaries = list(executor.map(verify_compact_batch, batches))

    require(
        sum(int(summary["count"]) for summary in summaries) == len(tasks),
        "compact worker coverage is incomplete",
    )
    worst = max(
        (summary["worst"] for summary in summaries),
        key=lambda result: result["ratio_key"],
    )
    minimum = min(
        (summary["minimum"] for summary in summaries),
        key=lambda result: result["margin_key"],
    )
    print(
        "compact p=7 dominance passed: cells=100, interval=[pi,pi+31], "
        "partitions=A:10x(1/10)@13;B:30x(1/5)@17;"
        "C:60x(2/5)@23, "
        f"worst_ratio={worst['ratio']} at {worst['label']} "
        f"(Q=pi+{worst['center_offset']}), "
        f"minimum_margin={minimum['margin']} at {minimum['label']} "
        f"(Q=pi+{minimum['center_offset']})"
    )


def far_scaled_remote(row: int, upper: bool, inverse_q: arb) -> arb:
    """Return Q^(-(row+6)) times the scaled endpoint remote row."""

    coefficients = scaled_remote_coefficients(row, upper)
    total_degree = row + GAMMA_SCALE
    return sum(
        (
            coefficient * inverse_q ** (total_degree - power)
            for power, coefficient in enumerate(coefficients)
        ),
        arb(0),
    )


def far_weight_tail(threshold: int) -> arb:
    """Bound the normalized row-zero remote weight tail uniformly."""

    first = arb(4) * (-arb(3 * threshold)).exp()
    ratio = (arb(3) / 2) ** 2 * (-arb(5 * threshold)).exp()
    require(ratio.upper() < 1, "far weight-tail ratio failed")
    return (first / (1 - ratio)).upper()


def verify_far_dominance() -> None:
    """Prove first-component dominance for every Q>=34."""

    threshold = FAR_THRESHOLD
    inverse_q = arb(1) / (2 * threshold) + arb(
        0, arb(1) / (2 * threshold)
    )
    first_entries = [
        normalized_first_entry(polynomial_order, inverse_q)
        for polynomial_order in range(MAXIMUM_LOCAL_ORDER + 1)
    ]
    tail_radii = [
        normalized_theta_tail_radius(polynomial_order, threshold)
        for polynomial_order in range(MAXIMUM_LOCAL_ORDER + 1)
    ]
    cofactor_errors = [
        normalized_cofactor_difference_bound(
            first_entries, tail_radii, ORDER, omitted_row
        )
        for omitted_row in range(ORDER)
    ]
    first_cofactors = []
    for omitted_row in range(ORDER):
        retained_rows = [
            row for row in range(ORDER) if row != omitted_row
        ]
        matrix = [
            [first_entries[row + column] for column in range(ORDER - 1)]
            for row in retained_rows
        ]
        first_cofactors.append(
            (-1) ** (omitted_row + ORDER - 1)
            * scalar_determinant(matrix)
        )

    endpoint_reserves = []
    endpoint_ratios = []
    for upper, first_power, quotient in ENDPOINT_DATA:
        base_lower = evaluate_sympy_polynomial(quotient, inverse_q).lower()
        endpoint_error = sum(
            (
                cofactor_errors[row]
                * abs(far_scaled_remote(row, upper, inverse_q)).upper()
                for row in range(ORDER)
            ),
            arb(0),
        )
        scaled_error = endpoint_error * arb(threshold) ** first_power
        reserve = base_lower - scaled_error.upper()
        require(reserve > 0, "far endpoint reserve is nonpositive")
        endpoint_reserves.append(reserve)
        endpoint_ratios.append(scaled_error.upper() / base_lower)

    triangle = (
        (abs(first_cofactors[0]).upper() + cofactor_errors[0])
        * far_weight_tail(threshold)
        / 2
    )
    for row in range(1, ORDER):
        triangle += (
            abs(first_cofactors[row]).upper() + cofactor_errors[row]
        ) * tail_radii[row - 1]
    scaled_triangle = triangle * arb(threshold) ** FAR_FIRST_POWER
    minimum_reserve = min(endpoint_reserves)
    require(
        minimum_reserve > scaled_triangle.upper(),
        "far seventh-order dominance failed",
    )
    require(
        3 * threshold > FAR_FIRST_POWER,
        "far exponential monotonicity threshold failed",
    )
    print(
        f"far p=7 dominance passed: Q>={threshold}, "
        "Q^48 u^21 normalization, "
        f"endpoint_error_ratios={endpoint_ratios}, "
        f"minimum_endpoint_reserve={minimum_reserve}, "
        f"scaled_triangle={scaled_triangle}"
    )


def main() -> None:
    verify_symbolic_ledger()
    verify_origin_dominance()
    verify_far_dominance()
    verify_compact_dominance()
    print(
        "Post-C-130 global seventh-order component-dominance certificate "
        "passed for every Q>=pi. Promotion to RR7 or any order-seven "
        "coefficient theorem remains separate; no Hankel, Stieltjes, or RH "
        "conclusion is licensed."
    )


if __name__ == "__main__":
    main()
