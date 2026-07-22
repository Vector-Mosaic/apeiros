"""Rigorous discriminator for the complete second-tail ninth Wronskian.

The normalized sequence is

    (T_2, -T_1, S_0, ..., S_14),

so its 9-by-9 Hankel determinant is

    F_9(Q) = B(Q)^(-9) W_9[Psi_2](x_Q).

This checker retains eight theta components explicitly and encloses every
remaining component by a directed Gaussian-ratio tail.  It certifies positive
values on both sides of a strictly negative compact witness.  Consequently the
literal complete-second-tail RR9 continuation is false.  It proves nothing
about D(k,9), a later iterated tail, an all-order coefficient theorem, either
Hankel ladder, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import sympy as sp
from flint import arb, arb_mat, ctx

import check_post_c126_jp_certificate as jp
from check_post_c132_eighth_order_transition import remote_entry
from check_post_c133_second_tail_synthesis import source_weight, symmetric_error
from check_post_c134_second_tail_global import sharp_u


MINIMUM_DPS = 300
if ctx.dps < MINIMUM_DPS:
    ctx.dps = MINIMUM_DPS

ORDER = 9
EXPLICIT_COMPONENT_END = 8
MAXIMUM_SIGMA_ORDER = 14

SOURCE_HASHES = {
    "check_post_c126_jp_certificate.py":
        "052b6ed8758d7fb92b48fda41472e55dcc752a625dd62cae38b7db67308aaa3e",
    "check_post_c132_eighth_order_transition.py":
        "07e620b267df9d201ffef0632f82f20f9418250c8630de2bcf3337a907af7f76",
    "check_post_c133_second_tail_synthesis.py":
        "669c155ec75b215ccb145cc28c94f5d3af6d62a9559a01392ac9134d6c9f2f8a",
    "check_post_c134_second_tail_global.py":
        "d8716c817225f35c884433d0e829fec99752e5310bfe400adf37842123e47655",
}

P_SYMBOLIC = jp.derivative_polynomials(MAXIMUM_SIGMA_ORDER)
P_COEFFICIENTS = [
    tuple(int(item) for item in reversed(sp.Poly(value, jp.Q).all_coeffs()))
    for value in P_SYMBOLIC
]

EXPECTED_P14 = (
    -18310546875,
    114365651727930,
    -13666442542946144,
    238843111418533472,
    -1241101241344124160,
    2672925853801781760,
    -2865275799523737600,
    1707860817827946496,
    -607046800260792320,
    134406387974144000,
    -18987714877587456,
    1722664274100224,
    -99055552167936,
    3461441650688,
    -66571993088,
    536870912,
)


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even under ``python -O``."""

    if not condition:
        raise RuntimeError(message)


def verify_source_hashes() -> None:
    """Pin every imported analytic helper used by the certificate."""

    root = Path(__file__).resolve().parent
    for name, expected in SOURCE_HASHES.items():
        actual = hashlib.sha256((root / name).read_bytes()).hexdigest()
        require(actual == expected, f"source hash changed: {name}")


def gaussian_weight_tail(q: arb, first: int, degree: int = 2) -> arb:
    """Bound sum n^degree exp(-(n^2-1)Q) from ``first`` onward."""

    require(first >= 2, "Gaussian tail must begin beyond the first component")
    first_term = arb(first**degree) * (
        -arb(first * first - 1) * q.lower()
    ).exp()
    ratio = (
        (arb(first + 1) / first) ** degree
        * (-arb(2 * first + 1) * q.lower()).exp()
    )
    require(ratio.upper() < 1, "Gaussian tail ratio is not contracting")
    return first_term / (1 - ratio)


def complete_sigma(q: arb, degree: int) -> arb:
    """Enclose S_degree(Q), retaining every omitted theta component."""

    value = arb(0)
    coefficients = P_COEFFICIENTS[degree]
    for component in range(1, EXPLICIT_COMPONENT_END + 1):
        square = component * component
        value += (
            arb(square)
            * (-arb(square - 1) * q).exp()
            * jp.arb_polynomial_evaluate(coefficients, arb(square) * q)
        )

    first = EXPLICIT_COMPONENT_END + 1
    polynomial_degree = 2 * degree + 4
    coefficient_sum = sum(abs(item) for item in coefficients)
    first_term = (
        arb(coefficient_sum)
        * q.upper() ** (degree + 1)
        * first**polynomial_degree
        * (-arb(first * first - 1) * q.lower()).exp()
    )
    ratio = (
        (arb(first + 1) / first) ** polynomial_degree
        * (-arb(2 * first + 1) * q.lower()).exp()
    )
    require(ratio.upper() < 1, "sigma tail ratio is not contracting")
    return value + symmetric_error(first_term / (1 - ratio))


def complete_t1(q: arb) -> arb:
    """Enclose T_1(Q), with the omitted positive terms bounded by 1/2."""

    value = sum(
        (
            source_weight(component, q)
            * remote_entry(0, arb(component * component) * q)
            for component in range(1, EXPLICIT_COMPONENT_END + 1)
        ),
        arb(0),
    )
    tail = gaussian_weight_tail(q, EXPLICIT_COMPONENT_END + 1) / 2
    return value + symmetric_error(tail)


def complete_t2(q: arb) -> arb:
    """Enclose T_2(Q) using the convergent exact U-series componentwise."""

    value = sum(
        (
            source_weight(component, q)
            * sharp_u(arb(component * component) * q)
            for component in range(1, EXPLICIT_COMPONENT_END + 1)
        ),
        arb(0),
    )
    tail = gaussian_weight_tail(q, EXPLICIT_COMPONENT_END + 1) / 2
    return value + symmetric_error(tail)


def subset_determinant(matrix: list[list[arb]]) -> arb:
    """Evaluate a determinant by division-free row/subset dynamic programming."""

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


def normalized_wronskian(q: arb) -> tuple[arb, arb]:
    """Return F_9(Q) by independent Arb-LU and subset-DP routes."""

    sequence = [complete_t2(q), -complete_t1(q)] + [
        complete_sigma(q, degree)
        for degree in range(MAXIMUM_SIGMA_ORDER + 1)
    ]
    require(len(sequence) == 2 * ORDER - 1, "order-nine sequence length changed")
    matrix = [
        [sequence[row + column] for column in range(ORDER)]
        for row in range(ORDER)
    ]
    direct = arb_mat(
        ORDER,
        ORDER,
        [entry for row in matrix for entry in row],
    ).det()
    subset = subset_determinant(matrix)
    require((direct - subset).contains(0), "determinant routes do not overlap")
    return direct, subset


def main() -> None:
    """Run the complete order-nine sign-change certificate."""

    if ctx.dps < MINIMUM_DPS:
        ctx.dps = MINIMUM_DPS
    verify_source_hashes()
    require(jp.epsilon(ORDER) == 1, "epsilon_9 orientation changed")
    require(P_SYMBOLIC[: len(jp.P_SYMBOLIC)] == jp.P_SYMBOLIC, "P_0..P_13 changed")
    require(P_COEFFICIENTS[14] == EXPECTED_P14, "P_14 recurrence changed")

    points = (
        ("left", arb(1009) / 250, 1),
        ("first_grid_negative", arb(40361) / 10000, -1),
        ("clean_negative", arb(109) / 27, -1),
        ("later_negative", arb(17) / 4, -1),
        ("right", arb(9) / 2, 1),
    )
    for label, q, sign in points:
        direct, subset = normalized_wronskian(q)
        if sign > 0:
            require(direct.lower() > 0, f"{label}: direct sign is not positive")
            require(subset.lower() > 0, f"{label}: subset sign is not positive")
        else:
            require(direct.upper() < 0, f"{label}: direct sign is not negative")
            require(subset.upper() < 0, f"{label}: subset sign is not negative")
        print(f"{label} Q={q}: direct={direct}; subset={subset}")

    print(
        "PASS: complete second-tail F_9 changes sign; literal K_2 in RR9 is "
        "excluded. No D(k,9), later-tail, all-order, Hankel, Stieltjes, or RH "
        "conclusion is licensed."
    )


if __name__ == "__main__":
    main()
