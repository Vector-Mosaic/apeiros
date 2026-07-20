r"""Exact and finite-diagnostic checks for the C-98 reserve boundary.

The exact checks cover the endpoint collapse

    A - J = C - d P + Q_u(P) - Q_v(R)

and the smallest consecutive-prime-power witness showing that the local
``q, r, w`` geometry is insufficient after the entering slope ``P`` is
discarded.  The optional segmented scan uses python-flint/Arb directed balls.
It is finite diagnostic evidence only: it proves no all-horizon production
inequality, screw sign, Hankel sign, T-001, Stieltjes bridge, or RH.

The normal verification run uses the quick default bound 2,000,000.  From a
PowerShell prompt, the reproducible directed scan through 1,000,000,000 is:

    $env:C98_SCAN_LIMIT='1000000000'
    .\.venv-mathematical-research\Scripts\python.exe `
      systems/mathematical_research/checks/riemann_hypothesis/check_c98_prime_power_reserve.py

Set ``C98_SCAN_LIMIT=0`` to run only the exact algebra and witness checks.
"""

from __future__ import annotations

import math
import os

import sympy as sp
from flint import arb, ctx


DEFAULT_SCAN_LIMIT = 2_000_000
SEGMENT_SIZE = 10_000_000
SCAN_PRECISION_BITS = 96


def check_exact_endpoint_collapse() -> None:
    """Verify the complete continuous-plus-jump endpoint cancellation."""

    t, u, v, p_enter = sp.symbols("t u v P", real=True)
    q_u, q_l, q_r = sp.symbols("Q_u Q_L Q_R", real=True)
    duration = v - u

    slope = p_enter - 4 * (sp.sinh(t / 2) - sp.sinh(u / 2))
    integrated_slope = sp.integrate(slope, (t, u, v))
    curvature_reserve = (
        8 * (sp.cosh(v / 2) - sp.cosh(u / 2))
        - 4 * duration * sp.sinh(u / 2)
    )
    assert sp.simplify(
        integrated_slope - (p_enter * duration - curvature_reserve)
    ) == 0

    # E=-g_0-Q.  At the left endpoint Q=Q_u(P), immediately before the
    # right jump Q=Q_v(L), and immediately after it Q=Q_v(R).
    g_difference = p_enter * duration - curvature_reserve
    production = -g_difference + q_u - q_l
    injection = q_r - q_l
    collapsed = curvature_reserve - duration * p_enter + q_u - q_r
    assert sp.simplify(production - injection - collapsed) == 0

    q, r = sp.symbols("q r", positive=True)
    arithmetic_reserve = (
        4 * ((r + 1) / sp.sqrt(r) - (q + 1) / sp.sqrt(q))
        - 2 * sp.log(r / q) * (q - 1) / sp.sqrt(q)
    )
    hyperbolic_reserve = curvature_reserve.subs(
        {u: sp.log(q), v: sp.log(r)}
    )
    assert sp.simplify(
        (hyperbolic_reserve - arithmetic_reserve).rewrite(sp.exp)
    ) == 0


def check_reserve_and_envelope_algebra() -> None:
    """Verify the first-upcrossing threshold and characteristic envelope."""

    a, source_reserve, duration, excess, c_v = sp.symbols(
        "a C d s c_v", positive=True
    )
    upcrossing_margin = (
        source_reserve
        + duration * a
        - (excess - a) ** 2 / (4 * c_v)
    )
    threshold_root = (
        excess
        + 2 * c_v * duration
        - 2
        * sp.sqrt(
            c_v
            * (
                source_reserve
                + excess * duration
                + c_v * duration**2
            )
        )
    )
    assert sp.simplify(upcrossing_margin.subs(a, threshold_root)) == 0
    assert sp.simplify(
        sp.diff(upcrossing_margin, a)
        - ((excess - a) / (2 * c_v) + duration)
    ) == 0

    p_enter, c_u, gap_minus_weight = sp.symbols(
        "P c_u K", positive=True
    )
    positive_margin = (
        source_reserve
        - duration * p_enter
        + p_enter**2 / (4 * c_u)
        - (p_enter - gap_minus_weight) ** 2 / (4 * c_v)
    )
    alpha = (c_v - c_u) / (4 * c_u * c_v)
    beta = -duration + gap_minus_weight / (2 * c_v)
    gamma = source_reserve - gap_minus_weight**2 / (4 * c_v)
    assert sp.simplify(
        positive_margin - (alpha * p_enter**2 + beta * p_enter + gamma)
    ) == 0

    t, x = sp.symbols("t x", real=True, positive=True)
    zero_time = 2 * sp.asinh(sp.sinh(t / 2) + x / 4)
    envelope = (
        (x + 4 * sp.sinh(t / 2)) * (zero_time - t)
        - 8 * (sp.cosh(zero_time / 2) - sp.cosh(t / 2))
    )
    assert sp.simplify(sp.diff(envelope, x) - (zero_time - t)) == 0
    assert sp.simplify(
        sp.diff(envelope, x, 2) - 1 / (2 * sp.cosh(zero_time / 2))
    ) == 0
    assert sp.simplify(
        sp.diff(envelope, t)
        - 2 * sp.cosh(t / 2) * sp.diff(envelope, x)
        + x
    ) == 0


def _positive_part_square(value: arb) -> arb:
    if value <= 0:
        return arb(0)
    if value > 0:
        return value * value
    raise AssertionError(f"directed interval straddles the positive-part corner: {value}")


def _pair_margin(q_value: int, r_value: int, base_r: int, p_enter: arb) -> tuple[arb, ...]:
    q = arb(q_value)
    r = arb(r_value)
    root_q = q.sqrt()
    root_r = r.sqrt()
    duration = r.log() - q.log()
    c_q = (root_q + 1 / root_q) / 2
    c_r = (root_r + 1 / root_r) / 2
    slope_drop = 2 * (
        (root_r - 1 / root_r) - (root_q - 1 / root_q)
    )
    weight = arb(base_r).log() / root_r
    left_slope = p_enter - slope_drop
    right_slope = left_slope + weight
    reserve = (
        4 * ((r + 1) / root_r - (q + 1) / root_q)
        - 2 * duration * (q - 1) / root_q
    )
    q_enter = _positive_part_square(p_enter) / (4 * c_q)
    q_right = _positive_part_square(right_slope) / (4 * c_r)
    margin = reserve - duration * p_enter + q_enter - q_right
    return margin, reserve, left_slope, right_slope, weight


def _characteristic_envelope(t: arb, slope: arb) -> arb:
    """Return the no-future-jump positive area from a positive state."""

    if slope <= 0:
        return arb(0)
    if not slope > 0:
        raise AssertionError(f"directed interval straddles the envelope corner: {slope}")
    sinh_half_t = (t / 2).sinh()
    zero_time = 2 * (sinh_half_t + slope / 4).asinh()
    return (
        (slope + 4 * sinh_half_t) * (zero_time - t)
        - 8 * ((zero_time / 2).cosh() - (t / 2).cosh())
    )


def check_16_to_17_mechanism_witness() -> None:
    """Certify the state-forgetting failure and the safe actual source state."""

    old_precision = ctx.prec
    ctx.prec = 128
    try:
        synthetic = _pair_margin(16, 17, 17, arb(0))
        synthetic_margin, synthetic_reserve, _, synthetic_right, _ = synthetic
        assert synthetic_right > arb("0.4260151")
        assert synthetic_right < arb("0.4260152")
        assert synthetic_margin < arb("-0.0129056")
        synthetic_envelope = _characteristic_envelope(
            arb(17).log(), synthetic_right
        )
        assert synthetic_envelope > arb("0.0204911051")
        assert synthetic_reserve - synthetic_envelope < arb("-0.0126107")

        source_events = (
            (2, 2),
            (3, 3),
            (4, 2),
            (5, 5),
            (7, 7),
            (8, 2),
            (9, 3),
            (11, 11),
            (13, 13),
            (16, 2),
        )
        weighted_sum = arb(0)
        for value, base in source_events:
            weighted_sum += arb(base).log() / arb(value).sqrt()
        root_16 = arb(16).sqrt()
        actual_enter = weighted_sum - 2 * (root_16 - 1 / root_16)
        actual_margin, _, _, actual_right, _ = _pair_margin(
            16, 17, 17, actual_enter
        )
        assert actual_enter < arb("-2.3548288")
        assert actual_right < arb("-1.9288136")
        assert actual_margin > arb("0.1506409")
    finally:
        ctx.prec = old_precision


def _simple_primes(limit: int) -> list[int]:
    if limit < 2:
        return []
    sieve = bytearray(b"\x01") * (limit + 1)
    sieve[:2] = b"\x00\x00"
    for prime in range(2, math.isqrt(limit) + 1):
        if sieve[prime]:
            sieve[prime * prime : limit + 1 : prime] = b"\x00" * (
                (limit - prime * prime) // prime + 1
            )
    return [value for value in range(2, limit + 1) if sieve[value]]


def _higher_prime_powers(limit: int, base_primes: list[int]) -> list[tuple[int, int]]:
    powers: list[tuple[int, int]] = []
    for prime in base_primes:
        value = prime * prime
        while value <= limit:
            powers.append((value, prime))
            if value > limit // prime:
                break
            value *= prime
    powers.sort()
    return powers


def diagnostic_directed_scan(limit: int) -> None:
    """Run a segmented finite directed scan; never treat it as all-order proof."""

    if limit < 0:
        raise ValueError("C98_SCAN_LIMIT must be a nonnegative integer")
    if limit < 2:
        print(
            "C-98 FINITE DIAGNOSTIC ONLY: "
            f"limit={limit} events=0 primes=0 higher_prime_powers=0 "
            "max_right_slope=none any_J_gt_zero=false"
        )
        return

    old_precision = ctx.prec
    ctx.prec = SCAN_PRECISION_BITS
    try:
        base_primes = _simple_primes(math.isqrt(limit))
        higher_powers = _higher_prime_powers(limit, base_primes)
        higher_index = 0
        weighted_sum = arb(0)
        event_count = 0
        prime_count = 0
        positive_j_count = 0
        ambiguous_j_count = 0
        first_positive_j: int | None = None
        max_right: arb | None = None
        max_at: int | None = None
        max_at_ambiguous = False

        for low in range(2, limit + 1, SEGMENT_SIZE):
            high = min(limit, low + SEGMENT_SIZE - 1)
            segment = bytearray(b"\x01") * (high - low + 1)
            for prime in base_primes:
                if prime * prime > high:
                    break
                start = max(prime * prime, ((low + prime - 1) // prime) * prime)
                segment[start - low : high - low + 1 : prime] = b"\x00" * (
                    (high - start) // prime + 1
                )

            position = segment.find(b"\x01")
            next_prime = low + position if position >= 0 else limit + 1
            while next_prime <= high or (
                higher_index < len(higher_powers)
                and higher_powers[higher_index][0] <= high
            ):
                next_power = (
                    higher_powers[higher_index][0]
                    if higher_index < len(higher_powers)
                    and higher_powers[higher_index][0] <= high
                    else limit + 1
                )
                if next_prime < next_power:
                    value = next_prime
                    base = value
                    prime_count += 1
                    position = segment.find(b"\x01", position + 1)
                    next_prime = low + position if position >= 0 else limit + 1
                else:
                    value, base = higher_powers[higher_index]
                    higher_index += 1

                root = arb(value).sqrt()
                weight = arb(base).log() / root
                left_slope = weighted_sum - 2 * (root - 1 / root)
                weighted_sum += weight
                right_slope = left_slope + weight
                event_count += 1

                if max_right is None or right_slope > max_right:
                    max_right = right_slope
                    max_at = value
                    max_at_ambiguous = False
                elif not (right_slope < max_right):
                    max_right = max_right.union(right_slope)
                    max_at_ambiguous = True

                if right_slope > 0:
                    positive_j_count += 1
                    if first_positive_j is None:
                        first_positive_j = value
                elif not (right_slope < 0):
                    ambiguous_j_count += 1

        if max_right is None:
            raise AssertionError("nonempty scan produced no source events")
        any_j = (
            "true"
            if positive_j_count
            else "inconclusive"
            if ambiguous_j_count
            else "false"
        )
        max_location = "ambiguous" if max_at_ambiguous else str(max_at)
        print(
            "C-98 FINITE DIAGNOSTIC ONLY: "
            f"limit={limit} precision_bits={SCAN_PRECISION_BITS} "
            f"events={event_count} primes={prime_count} "
            f"higher_prime_powers={len(higher_powers)} "
            f"max_right_slope={max_right} max_at={max_location} "
            f"any_J_gt_zero={any_j} positive_J_events={positive_j_count} "
            f"ambiguous_J_events={ambiguous_j_count} "
            f"first_positive_J_at={first_positive_j}"
        )
    finally:
        ctx.prec = old_precision


def main() -> None:
    check_exact_endpoint_collapse()
    check_reserve_and_envelope_algebra()
    check_16_to_17_mechanism_witness()
    limit_text = os.environ.get("C98_SCAN_LIMIT", str(DEFAULT_SCAN_LIMIT))
    try:
        limit = int(limit_text)
    except ValueError as exc:
        raise ValueError("C98_SCAN_LIMIT must be a nonnegative integer") from exc
    diagnostic_directed_scan(limit)
    print("C-98 exact endpoint and mechanism checks passed")


if __name__ == "__main__":
    main()
