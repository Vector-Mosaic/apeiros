"""Rigorous certificate for the post-C-128 sixth-order dominance theorem.

With the canonical C-126 normalization, put

    c_n(Q) = n^2 exp(-(n^2-1)Q) epsilon_6 D_6(Q, n^2 Q),

where ``epsilon_6=-1`` and ``D_6`` is the complete-local / single-remote
determinant.  This checker proves

    c_1(Q) > sum_(n>=2) |c_n(Q)|,  Q >= pi.

The proof is continuous, not a sampled grid.  It uses:

* rigorous five- and six-term integration-by-parts bounds for the scaled
  incomplete gamma entry;
* seventh-order directed Taylor models with whole-cell eighth-derivative
  remainders on ``[pi, pi+22]``;
* exact directed treatment of the dominant remote indices 2, 3, and 4;
* explicit Gaussian/geometric bounds for every omitted remote index; and
* a normalized first-component/cofactor-error proof on ``Q >= 25``.

The overlap ``25 < pi+22`` closes the whole ray.  The resulting theorem is
finite-order: it proves the sixth Wronskian sign and first-tail ``RR6`` only.
It proves no coefficient-boundary signs at order six, no higher order, no
canonical logarithmic Hankel ladder, no Stieltjes bridge, and no RH result.
"""

from __future__ import annotations

from math import comb

import sympy as sp
from flint import arb, ctx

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


if ctx.dps < 110:
    ctx.dps = 110

ORDER = 6
GAMMA_SCALE = 6
COMPACT_SUBDIVISIONS_PER_UNIT = 20
COMPACT_UNITS = 22
COMPACT_TAYLOR_ORDER = 7
FAR_THRESHOLD = 25
COMMON_NORMALIZATION_DEGREE = 36
FAR_FIRST_POWER = 15


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def gamma_coefficients(count: int) -> list[sp.Rational]:
    """Return the first ``count`` falling-factorial coefficients for R."""

    values = [sp.Integer(1)]
    for index in range(1, count):
        values.append(values[-1] * (sp.Rational(1, 4) - (index - 1)))
    return values


GAMMA_COEFFICIENTS = gamma_coefficients(7)


def gamma_truncation(term_count: int) -> sp.Expr:
    """Return sum_(j<term_count) a_j Q^(-j-1)."""

    return sum(
        GAMMA_COEFFICIENTS[index] / Q ** (index + 1)
        for index in range(term_count)
    )


LOWER_R_5 = gamma_truncation(5)
UPPER_R_6 = gamma_truncation(6)


def rational_arb(value: sp.Rational | sp.Integer) -> arb:
    """Convert an exact SymPy rational to Arb without a decimal round trip."""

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
    """Return the Q Taylor jet of Q^6 epsilon_6 D_6 at Z=Q."""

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
        lower -= abs(center_jet[derivative_order]).upper() * radius**derivative_order
    lower -= abs(interval_jet[order + 1]).upper() * radius ** (order + 1)
    return lower


def taylor_absolute_upper(
    center_jet: list[arb],
    interval_jet: list[arb],
    radius: arb,
    order: int,
) -> arb:
    """Return a directed upper bound for the absolute value on one cell."""

    upper = arb(0)
    for derivative_order in range(order + 1):
        upper += abs(center_jet[derivative_order]) * radius**derivative_order
    upper += abs(interval_jet[order + 1]) * radius ** (order + 1)
    return upper


def compact_polynomial_tail(q: arb, polynomial_order: int) -> arb:
    """Bound sum_(n>=2) n^2 e^(-(n^2-1)Q)|P_d(n^2 Q)|."""

    value = arb(0)
    for component in range(2, 5):
        square = component * component
        value += abs(
            arb(square)
            * (-arb(square - 1) * q).exp()
            * arb_polynomial_evaluate(
                P_COEFFICIENTS[polynomial_order], arb(square) * q
            )
        )

    first_omitted = 5
    degree = 2 * polynomial_order + 4
    first = (
        derivative_tail_constant(polynomial_order, 0)
        * q.upper() ** (polynomial_order + 1)
        * first_omitted**degree
        * (-arb(first_omitted**2 - 1) * q.lower()).exp()
    )
    ratio = (
        (arb(first_omitted + 1) / first_omitted) ** degree
        * (-arb(2 * first_omitted + 1) * q.lower()).exp()
    )
    require(ratio.upper() < 1, "compact polynomial-tail ratio failed")
    return value + first / (1 - ratio)


def compact_weight_tail(q: arb) -> arb:
    """Bound sum_(n>=2) n^2 exp(-(n^2-1)Q) on a compact cell."""

    value = sum(
        (
            arb(component * component)
            * (-arb(component * component - 1) * q).exp()
            for component in range(2, 5)
        ),
        arb(0),
    )
    first_omitted = 5
    first = arb(first_omitted**2) * (
        -arb(first_omitted**2 - 1) * q.lower()
    ).exp()
    ratio = (arb(6) / 5) ** 2 * (-arb(11) * q.lower()).exp()
    require(ratio.upper() < 1, "compact weight-tail ratio failed")
    return value + first / (1 - ratio)


def symbolic_endpoint_data() -> list[tuple[bool, int, sp.Expr]]:
    """Derive the pure-first-component far endpoint factorizations."""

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
            scaled.subs(Q, 1 / INV_Q) * INV_Q**COMMON_NORMALIZATION_DEGREE
        )
        polynomial = sp.Poly(normalized, INV_Q)
        first_power = min(
            monomial[0] for monomial, coefficient in polynomial.terms() if coefficient
        )
        quotient = sp.expand(normalized / INV_Q**first_power)
        require(first_power == FAR_FIRST_POWER, "unexpected far endpoint power")
        require(
            sp.Poly(quotient, INV_Q).eval(0) > 0,
            "far endpoint has nonpositive leading coefficient",
        )
        result.append((upper, first_power, quotient))
    return result


ENDPOINT_DATA = symbolic_endpoint_data()


def verify_symbolic_ledger() -> None:
    """Check the gamma orientation and common-factor normalizations exactly."""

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
    # Repeated integration by parts leaves a positive incomplete-gamma
    # integral.  The signs of a_5 and a_6 therefore give L_5 < R < U_6.
    require(
        GAMMA_COEFFICIENTS[5] > 0 > GAMMA_COEFFICIENTS[6],
        "five/six-term gamma remainder orientation failed",
    )
    # Concavity gives
    # R(Z) <= Z^(-1) + (4 Z^2)^(-1) for Z>0.  Every remote tail has
    # Z=n^2 Q>=4*pi, so this also certifies 0<v_0(Z)<1/2.
    minimum_remote_z = 4 * arb.pi()
    require(
        (
            1 / minimum_remote_z
            + 1 / (4 * minimum_remote_z**2)
        ).upper()
        < 1,
        "row-zero remote absolute bound failed",
    )

    n = sp.symbols("n", positive=True)
    q = sp.symbols("q", positive=True)
    b_ratio = sp.cancel(
        n ** sp.Rational(-1, 2)
        * ((n**2 * q) ** sp.Rational(5, 4) * sp.exp(-n**2 * q))
        / (q ** sp.Rational(5, 4) * sp.exp(-q))
    )
    require(
        sp.simplify(
            b_ratio - n**2 * sp.exp(-(n**2 - 1) * q)
        )
        == 0,
        "C-126 remote common-factor normalization failed",
    )
    require(epsilon(ORDER) == -1, "epsilon_6 orientation failed")
    print(
        "exact gamma, epsilon_6, remote common-factor, Q^36, and u^15 "
        "normalizations verified"
    )


def verify_compact_dominance() -> None:
    """Certify dominance on every Q in [pi, pi+22]."""

    subdivisions = COMPACT_SUBDIVISIONS_PER_UNIT
    cell_count = COMPACT_UNITS * subdivisions
    taylor_order = COMPACT_TAYLOR_ORDER
    radius = arb(1) / (2 * subdivisions)
    minimum_margin: arb | None = None
    minimum_metadata: tuple[int, arb] | None = None
    worst_ratio = arb(0)
    worst_metadata: tuple[int, arb] | None = None

    for cell in range(cell_count):
        midpoint = arb(2 * cell + 1) / (2 * subdivisions)
        center_q = arb.pi() + midpoint
        interval_q = center_q + symmetric_error(radius)
        center_sigma = [
            sigma_jet(center_q, polynomial_order, taylor_order)
            for polynomial_order in range(10)
        ]
        interval_sigma = [
            sigma_jet(interval_q, polynomial_order, taylor_order + 1)
            for polynomial_order in range(10)
        ]
        center_cofactors = cofactor_jets(center_sigma, ORDER)
        interval_cofactors = cofactor_jets(interval_sigma, ORDER)

        endpoint_lowers = []
        for upper in (False, True):
            endpoint_lowers.append(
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
            )
        leading_lower = min(endpoint_lowers)

        cofactor_uppers = [
            taylor_absolute_upper(
                center_cofactors[row],
                interval_cofactors[row],
                radius,
                taylor_order,
            )
            for row in range(ORDER)
        ]
        triangle = (
            cofactor_uppers[0] * compact_weight_tail(interval_q) / 2
        )
        for row in range(1, ORDER):
            triangle += cofactor_uppers[row] * compact_polynomial_tail(
                interval_q, row - 1
            )
        scaled_triangle = interval_q**GAMMA_SCALE * triangle
        margin = leading_lower - scaled_triangle.upper()
        require(
            margin > 0,
            (
                "compact sixth-order dominance failed at "
                f"cell={cell}, Q={center_q}: lead={leading_lower}, "
                f"triangle={scaled_triangle}"
            ),
        )
        ratio = scaled_triangle.upper() / leading_lower
        if ratio > worst_ratio:
            worst_ratio = ratio
            worst_metadata = (cell, center_q)
        if minimum_margin is None or margin < minimum_margin:
            minimum_margin = margin
            minimum_metadata = (cell, center_q)

    print(
        "compact sixth-order dominance passed: "
        f"cells={cell_count}, interval=[pi,pi+{COMPACT_UNITS}], "
        f"worst_ratio={worst_ratio}, worst_metadata={worst_metadata}, "
        f"minimum_margin={minimum_margin}, "
        f"minimum_metadata={minimum_metadata}"
    )


def far_scaled_remote(row: int, upper: bool, inv_q: arb) -> arb:
    """Return Q^(-(row+6)) times the scaled endpoint remote row."""

    coefficients = scaled_remote_coefficients(row, upper)
    total_degree = row + GAMMA_SCALE
    return sum(
        (
            coefficient * inv_q ** (total_degree - power)
            for power, coefficient in enumerate(coefficients)
        ),
        arb(0),
    )


def far_weight_tail(threshold: int) -> arb:
    """Uniformly bound the normalized row-zero remote weight tail."""

    first = arb(4) * (-arb(3 * threshold)).exp()
    ratio = (arb(3) / 2) ** 2 * (-arb(5 * threshold)).exp()
    require(ratio.upper() < 1, "far weight-tail ratio failed")
    return (first / (1 - ratio)).upper()


def verify_far_dominance() -> None:
    """Certify dominance for every Q >= 25 by normalized tail control."""

    threshold = FAR_THRESHOLD
    inv_q = arb(1) / (2 * threshold) + symmetric_error(
        arb(1) / (2 * threshold)
    )
    first_entries = [
        normalized_first_entry(polynomial_order, inv_q)
        for polynomial_order in range(10)
    ]
    tail_radii = [
        normalized_theta_tail_radius(polynomial_order, threshold)
        for polynomial_order in range(10)
    ]
    cofactor_errors = [
        normalized_cofactor_difference_bound(
            first_entries, tail_radii, ORDER, omitted_row
        )
        for omitted_row in range(ORDER)
    ]
    first_cofactors = []
    for omitted_row in range(ORDER):
        retained_rows = [row for row in range(ORDER) if row != omitted_row]
        matrix = [
            [first_entries[row + column] for column in range(ORDER - 1)]
            for row in retained_rows
        ]
        first_cofactors.append(
            (-1) ** (omitted_row + ORDER - 1) * scalar_determinant(matrix)
        )

    endpoint_reserves = []
    endpoint_ratios = []
    for upper, first_power, quotient in ENDPOINT_DATA:
        base_lower = evaluate_sympy_polynomial(quotient, inv_q).lower()
        endpoint_error = sum(
            (
                cofactor_errors[row]
                * abs(far_scaled_remote(row, upper, inv_q)).upper()
                for row in range(ORDER)
            ),
            arb(0),
        )
        # Every cofactor-error term contains m>=1 normalized theta tails.
        # Since first_power/Q - 3m < 0 on Q>=25, division by u^15 is
        # bounded by multiplying the threshold error by 25^15.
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
        (
            "far sixth-order dominance failed: "
            f"reserve={minimum_reserve}, triangle={scaled_triangle}"
        ),
    )
    require(
        3 * threshold > FAR_FIRST_POWER,
        "far exponential monotonicity threshold failed",
    )
    print(
        "far sixth-order dominance passed: "
        f"Q>={threshold}, endpoint_error_ratios={endpoint_ratios}, "
        f"minimum_endpoint_reserve={minimum_reserve}, "
        f"scaled_triangle={scaled_triangle}"
    )


def main() -> None:
    verify_symbolic_ledger()
    verify_compact_dominance()
    verify_far_dominance()
    print(
        "Post-C-128 sixth-order dominance certificate passed. This proves "
        "only the complete first-tail sixth Wronskian sign and RR6; no "
        "order-six coefficient boundary, higher-order, Hankel, Stieltjes, "
        "or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
