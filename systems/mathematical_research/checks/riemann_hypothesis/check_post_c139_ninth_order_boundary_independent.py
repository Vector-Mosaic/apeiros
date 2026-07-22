"""Independent positive-u certificate for the C-139 order-nine boundary.

Unlike ``check_post_c139_ninth_order_boundary``, this checker does not call the
canonical ``moment_ball`` implementation.  It integrates the first twelve
theta components directly in the positive source variable and supplies its
own complete bounds for the left endpoint, omitted theta indices, and right
tail.  It then certifies D(k,9)>0 for 0<=k<=9 by four determinant algorithms
and a complete 9! Leibniz audit of the hardest center.

This remains a finite order-nine certificate.  It proves no higher order,
Hankel ladder, Stieltjes bridge, or Riemann Hypothesis result.
"""

from __future__ import annotations

import os
from itertools import permutations
from math import factorial

from flint import acb, arb, arb_mat, ctx


MINIMUM_DPS = max(190, int(os.environ.get("RH_C140_INDEPENDENT_ARB_DPS", "190")))
ctx.dps = max(ctx.dps, MINIMUM_DPS)

ORDER = 9
BOUNDARY_CENTERS = 10
MAXIMUM_COEFFICIENT = 17
N_THETA = 12
DELTA_EXPONENT = 600
UPPER_ENDPOINT = arb(7) / 4
RELATIVE_TOLERANCE = arb("1e-150")
ABSOLUTE_TOLERANCE = arb("1e-160")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def symmetric_error(radius: arb) -> arb:
    return arb(0, radius.upper())


def gaussian_power_tail(first_n: int, q: arb, degree: int) -> arb:
    """Bound sum_{n>=first_n} n^degree exp(-q n^2) by its first ratio."""

    first = arb(first_n) ** degree * (-q * first_n * first_n).exp()
    ratio = (
        (arb(first_n + 1) / first_n) ** degree
        * (-q * (2 * first_n + 1)).exp()
    )
    require(ratio.upper() < 1, "Gaussian power-tail ratio is not below one")
    return first / (1 - ratio)


def integration_endpoints() -> tuple[arb, ...]:
    delta = arb(2) ** (-DELTA_EXPONENT)
    endpoints = (
        delta,
        arb(1) / 80,
        arb(1) / 40,
        arb(1) / 20,
        arb(1) / 10,
        arb(1) / 5,
        arb(3) / 10,
        arb(2) / 5,
        arb(1) / 2,
        arb(3) / 5,
        arb(7) / 10,
        arb(4) / 5,
        arb(9) / 10,
        arb(1),
        arb(6) / 5,
        arb(7) / 5,
        arb(3) / 2,
        UPPER_ENDPOINT,
    )
    require(len(endpoints) == 18, "the independent integration must use 17 cells")
    require(
        all(left.upper() < right.lower() for left, right in zip(endpoints, endpoints[1:])),
        "the independent integration cells are not strictly ordered",
    )
    return endpoints


def theta_source_twelve(u: acb) -> acb:
    """Return the first twelve exact components of the canonical theta source."""

    pi = acb.pi()
    e4u = (4 * u).exp()
    total = acb(0)
    for index in range(1, N_THETA + 1):
        q = pi * index * index * e4u
        total += pi * index * index * (5 * u - q).exp() * (2 * q - 3)
    return total


def analytic_tail_bounds(power: int) -> dict[str, arb]:
    """Return complete raw-moment errors outside the finite twelve-term integral."""

    pi = arb.pi()
    delta = arb(2) ** (-DELTA_EXPONENT)
    global_source_bound = 2 * pi**2 * gaussian_power_tail(1, pi, 4)
    omitted_source_bound = 2 * pi**2 * gaussian_power_tail(N_THETA + 1, pi, 4)
    left = global_source_bound * delta ** (power + 1) / (power + 1)
    theta = omitted_source_bound * (
        UPPER_ENDPOINT ** (power + 1) - delta ** (power + 1)
    ) / (power + 1)

    q0 = pi * (4 * UPPER_ENDPOINT).exp()
    require(q0.lower() > UPPER_ENDPOINT.upper(), "q does not dominate u on the right tail")
    theta_ratio = 16 * (-3 * q0).exp()
    require(theta_ratio.upper() < 1, "right-tail theta ratio is not below one")
    source_factor = 2 * pi**2 / (1 - theta_ratio)
    exponent = arb(power) + arb(5) / 4
    require(exponent.upper() < q0.lower(), "right-tail gamma denominator is not positive")
    right = (
        source_factor
        * q0**exponent
        * (-q0).exp()
        / ((1 - exponent / q0) * 4 * pi ** (arb(9) / 4))
    )
    errors = {"left": left, "theta": theta, "right": right}
    require(all(error.lower() >= 0 for error in errors.values()), "a source error is negative")
    return errors


def independent_coefficient(index: int) -> tuple[arb, dict[str, arb], dict[str, arb]]:
    """Enclose A_index by direct positive-u integration and independent tails."""

    power = 2 * index

    def integrand(u: acb, analytic: bool) -> acb:
        del analytic
        return u**power * theta_source_twelve(u)

    finite = acb(0)
    endpoints = integration_endpoints()
    for left, right in zip(endpoints, endpoints[1:]):
        finite += acb.integral(
            integrand,
            left,
            right,
            rel_tol=RELATIVE_TOLERANCE,
            abs_tol=ABSOLUTE_TOLERANCE,
            deg_limit=240,
            eval_limit=350000,
            depth_limit=55,
            use_heap=True,
        )
    require(finite.imag.contains(0), f"A_{index} finite integral is not real")
    raw_errors = analytic_tail_bounds(power)
    raw_radius = sum(raw_errors.values(), arb(0))
    scale = arb(factorial(power))
    coefficient = (finite.real + symmetric_error(raw_radius)) / scale
    errors = {name: value / scale for name, value in raw_errors.items()}
    require(coefficient.lower() > 0, f"independent A_{index} is not positive")
    return coefficient, errors, raw_errors


def independent_coefficients() -> tuple[list[arb], list[dict[str, arb]], list[dict[str, arb]]]:
    coefficients: list[arb] = []
    error_ledgers: list[dict[str, arb]] = []
    raw_error_ledgers: list[dict[str, arb]] = []
    for index in range(MAXIMUM_COEFFICIENT + 1):
        coefficient, errors, raw_errors = independent_coefficient(index)
        coefficients.append(coefficient)
        error_ledgers.append(errors)
        raw_error_ledgers.append(raw_errors)
        require(set(errors) == {"left", "theta", "right"}, f"A_{index} ledger is incomplete")
        print(f"independent A_{index} = {coefficient}")
        print(f"  coefficient errors = {errors}")
    for name in ("left", "theta", "right"):
        maximum = max((ledger[name] for ledger in raw_error_ledgers), key=lambda value: value.upper())
        print(f"maximum raw {name} error = {maximum}")
    return coefficients, error_ledgers, raw_error_ledgers


def reciprocal_series(coefficients: list[arb]) -> list[arb]:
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
    for entries in matrix:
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


def permutation_sign(permutation: tuple[int, ...]) -> int:
    inversions = sum(
        permutation[left] > permutation[right]
        for left in range(len(permutation))
        for right in range(left + 1, len(permutation))
    )
    return -1 if inversions & 1 else 1


def full_leibniz_determinant(matrix: list[list[arb]]) -> arb:
    total = arb(0)
    count = 0
    for permutation in permutations(range(len(matrix))):
        term = arb(permutation_sign(permutation))
        for row, column in enumerate(permutation):
            term *= matrix[row][column]
        total += term
        count += 1
    require(count == factorial(ORDER), "the complete Leibniz audit omitted a permutation")
    return total


def certify_independent_boundary(coefficients: list[arb]) -> None:
    reciprocal = reciprocal_series(coefficients)

    def coefficient(index: int) -> arb:
        return coefficients[index] if index >= 0 else arb(0)

    hardest_matrix: list[list[arb]] | None = None
    hardest_lu: arb | None = None
    for center in range(BOUNDARY_CENTERS):
        scale = coefficients[center]
        matrix = [
            [coefficient(center + column - row) / scale for column in range(ORDER)]
            for row in range(ORDER)
        ]
        transposed_matrix = [
            [coefficient(center + row - column) / scale for column in range(ORDER)]
            for row in range(ORDER)
        ]
        lu = arb_mat(ORDER, ORDER, [value for row in matrix for value in row]).det()
        transposed = arb_mat(
            ORDER,
            ORDER,
            [value for row in transposed_matrix for value in row],
        ).det()
        subset = subset_determinant(matrix)
        if center == 0:
            dual = arb(1)
        else:
            dual = (coefficients[0] / scale) ** ORDER * arb_mat(
                center,
                center,
                [
                    reciprocal[ORDER + column - row]
                    for row in range(center)
                    for column in range(center)
                ],
            ).det()
        routes = {"LU": lu, "transpose": transposed, "subset-DP": subset, "dual": dual}
        for name, value in routes.items():
            require(value.lower() > 0, f"independent {name} D({center},9) is not positive")
            require((lu - value).contains(0), f"independent LU and {name} disagree at k={center}")
        raw = lu * scale**ORDER
        require(raw.lower() > 0, f"independent raw D({center},9) is not positive")
        print(f"independent D({center},9) = {raw}")
        for name, value in routes.items():
            print(f"  normalized {name} = {value}")
        if center == BOUNDARY_CENTERS - 1:
            hardest_matrix = matrix
            hardest_lu = lu

    require(hardest_matrix is not None and hardest_lu is not None, "hardest center was not retained")
    leibniz = full_leibniz_determinant(hardest_matrix)
    require(leibniz.lower() > 0, "the complete k=9 Leibniz sum is not positive")
    require((hardest_lu - leibniz).contains(0), "k=9 LU and complete Leibniz sum disagree")
    print(f"complete normalized 9! Leibniz D(9,9) = {leibniz}")


def verify_configuration() -> None:
    require(ORDER == 9, "the independent order changed")
    require(BOUNDARY_CENTERS == 10, "the boundary-center count changed")
    require(MAXIMUM_COEFFICIENT == 17, "the independent coefficient range changed")
    require(N_THETA == 12, "the independent retained theta count changed")
    require((-1) ** (ORDER * (ORDER - 1) // 2) == 1, "epsilon_9 changed")
    require(RELATIVE_TOLERANCE < arb("1e-149"), "relative tolerance weakened")
    require(ABSOLUTE_TOLERANCE < arb("1e-159"), "absolute tolerance weakened")
    integration_endpoints()
    for index in range(MAXIMUM_COEFFICIENT + 1):
        analytic_tail_bounds(2 * index)
    print(
        "independent positive-u configuration verified: n=1..12, 17 cells on "
        "[2^-600,7/4], complete left/theta/right errors, A_0..A_17"
    )


def main() -> None:
    ctx.dps = max(ctx.dps, MINIMUM_DPS)
    verify_configuration()
    coefficients, _errors, _raw_errors = independent_coefficients()
    certify_independent_boundary(coefficients)
    print(
        "INDEPENDENT RIGOROUS FINITE RESULT: D(k,9)>0 for 0<=k<=9. "
        "No order-ten, all-order, Hankel, Stieltjes, or RH theorem follows."
    )


if __name__ == "__main__":
    main()
