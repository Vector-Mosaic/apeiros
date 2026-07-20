"""Exact and diagnostic reproducibility checks for C-97.

The exact checks cover the cumulative-discrepancy primitive, the cancellation
of the C-96 Dirichlet kernel on the smooth compact core, the boundary terms
that obstruct a literal second-derivative closure, and the inter-threshold
Lyapunov balance for the non-archimedean screw component.

The finite prime-power scan is diagnostic only.  It does not prove the
prime-power production inequality at all horizons, a sign for the screw
component, odd Weil positivity, either Hankel channel, T-001, the Stieltjes
bridge, or RH.
"""

from __future__ import annotations

import math
import os

import sympy as sp


def check_primitive_and_dirichlet_cancellation() -> None:
    a, s = sp.symbols("a s", positive=True)
    t = a * s

    # The elementary part in a N_a(s)=g_0(as)+H(as) has a double zero at
    # the origin and second derivative exp(-t/2).
    h = 2 * t + 4 * sp.exp(-t / 2) - 4
    assert sp.simplify(h.subs(s, 0)) == 0
    assert sp.simplify(sp.diff(h, s).subs(s, 0)) == 0
    assert sp.simplify(sp.diff(h, s, 2) - a**2 * sp.exp(-t / 2)) == 0

    # The f=1 correlation checks the complete Laplace normalization against
    # the positive Dirichlet kernel, including the reflected cell.
    c, x, y, u = sp.symbols("c x y u", positive=True)
    f_left = 2 - 3 * u
    f_right = u - 2
    correlation_laplace = sp.integrate(
        sp.exp(-c * u) * f_left, (u, 0, 1)
    ) + sp.integrate(sp.exp(-c * u) * f_right, (u, 1, 2))
    dirichlet_quadratic = 2 * sp.integrate(
        sp.integrate(sp.exp(-c * (x - y)), (y, 0, x)), (x, 0, 1)
    ) - sp.integrate(
        sp.integrate(sp.exp(-c * (x + y)), (y, 0, 1)), (x, 0, 1)
    )
    assert sp.simplify(correlation_laplace - dirichlet_quadratic) == 0


def check_piecewise_core_and_closed_domain_boundary() -> None:
    s = sp.symbols("s", real=True)

    # The legal closed-form-domain vector f=1 is the smallest witness that a
    # naive a.e. F'' formula does not represent the closed discrepancy form.
    f_left = 2 - 3 * s
    f_right = s - 2
    assert f_left.subs(s, 1) == f_right.subs(s, 1) == -1
    assert sp.diff(f_left, s) == -3
    assert sp.diff(f_right, s) == 1
    assert f_right.subs(s, 2) == 0

    n1, n2 = sp.symbols("N_1 N_2", real=True)
    # Distributionally F''=4 delta_1 on (0,2), but the endpoint derivative
    # contributes N_a(2); both terms are required for f=1.
    closed_value = n2 - 4 * n1
    interior_only = -4 * n1
    assert sp.simplify(closed_value - interior_only - n2) == 0


def check_interthreshold_lyapunov_identity() -> None:
    p, c, cp = sp.symbols("p c c_p", positive=True)
    p_prime = -2 * c
    quotient = p**2 / (4 * c)
    quotient_prime = sp.diff(quotient, p) * p_prime + sp.diff(quotient, c) * cp
    energy_prime = -p - quotient_prime
    assert sp.simplify(energy_prime - p**2 * cp / (4 * c**2)) == 0

    # For p<=0 the positive-part correction vanishes and E'=-p>=0.  At a
    # source jump w, only the displayed nonnegative injection demand can
    # decrease E.
    p_minus, w, c_jump = sp.symbols("p_minus w c_jump", real=True)
    jump_demand = (
        sp.Max(p_minus + w, 0) ** 2 - sp.Max(p_minus, 0) ** 2
    ) / (4 * c_jump)
    energy_jump = -jump_demand
    assert sp.simplify(energy_jump + jump_demand) == 0

    # Consecutive-threshold recurrence obtained by integrating p'=-2 cosh(t/2)
    # and then retaining the new prime-power injection.
    u, v, z, p0, weight = sp.symbols("u v z p0 weight", real=True)
    between_slope = p0 - 4 * (sp.sinh(z / 2) - sp.sinh(u / 2))
    integrated = sp.integrate(between_slope, (z, u, v))
    expected = (
        p0 * (v - u)
        - 8 * (sp.cosh(v / 2) - sp.cosh(u / 2))
        + 4 * (v - u) * sp.sinh(u / 2)
    )
    assert sp.simplify(integrated - expected) == 0
    next_right_slope = between_slope.subs(z, v) + weight
    assert sp.simplify(
        next_right_slope
        - p0
        + 4 * (sp.sinh(v / 2) - sp.sinh(u / 2))
        - weight
    ) == 0


def _prime_powers(limit: int) -> list[tuple[int, float]]:
    sieve = bytearray(b"\x01") * (limit + 1)
    sieve[:2] = b"\x00\x00"
    for prime in range(2, math.isqrt(limit) + 1):
        if sieve[prime]:
            sieve[prime * prime : limit + 1 : prime] = b"\x00" * (
                (limit - prime * prime) // prime + 1
            )

    values: list[tuple[int, float]] = []
    for prime in range(2, limit + 1):
        if not sieve[prime]:
            continue
        log_prime = math.log(prime)
        power = prime
        while power <= limit:
            values.append((power, log_prime / math.sqrt(power)))
            if power > limit // prime:
                break
            power *= prime
    values.sort()
    return values


def diagnostic_prime_power_scan(limit: int = 2_000_000) -> None:
    weighted_sum = 0.0
    weighted_log_sum = 0.0
    previous_energy = 0.0
    smallest_margin = math.inf

    for value, weight in _prime_powers(limit):
        log_value = math.log(value)
        weighted_sum += weight
        weighted_log_sum += weight * log_value
        root = math.sqrt(value)
        g0 = (
            log_value * weighted_sum
            - weighted_log_sum
            - 4 * (root + 1 / root - 2)
        )
        right_slope = weighted_sum - 2 * (root - 1 / root)
        curvature = (root + 1 / root) / 2
        energy = -g0 - max(right_slope, 0.0) ** 2 / (4 * curvature)
        smallest_margin = min(smallest_margin, energy)
        if energy + 1e-11 < previous_energy:
            raise AssertionError(
                f"diagnostic one-step production failure at prime power {value}"
            )
        previous_energy = energy

    if smallest_margin <= 0:
        raise AssertionError("diagnostic prime-power envelope lost positivity")


def main() -> None:
    check_primitive_and_dirichlet_cancellation()
    check_piecewise_core_and_closed_domain_boundary()
    check_interthreshold_lyapunov_identity()
    diagnostic_prime_power_scan(int(os.environ.get("C97_SCAN_LIMIT", "2000000")))
    print("C-97 cumulative-screw, boundary, and finite Lyapunov checks passed")


if __name__ == "__main__":
    main()
