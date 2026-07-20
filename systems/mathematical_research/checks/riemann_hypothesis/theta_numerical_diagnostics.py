"""High-precision, non-interval theta normalization diagnostics."""

from __future__ import annotations

import mpmath as mp


mp.mp.dps = 45
SEGMENTS = [
    0,
    mp.mpf("0.25"),
    mp.mpf("0.5"),
    mp.mpf("0.75"),
    1,
    mp.mpf("1.5"),
    2,
]


def xi(s: mp.mpf) -> mp.mpf:
    return (
        mp.mpf("0.5")
        * s
        * (s - 1)
        * mp.power(mp.pi, -s / 2)
        * mp.gamma(s / 2)
        * mp.zeta(s)
    )


def phi(t: mp.mpf, nmax: int = 12) -> mp.mpf:
    return mp.fsum(
        (
            2 * mp.pi**2 * n**4 * mp.exp(9 * t)
            - 3 * mp.pi * n**2 * mp.exp(5 * t)
        )
        * mp.exp(-mp.pi * n**2 * mp.exp(4 * t))
        for n in range(1, nmax + 1)
    )


def source_coefficients(max_order: int) -> tuple[mp.mpf, list[mp.mpf]]:
    normalizer = mp.quad(lambda t: phi(t), SEGMENTS)
    coefficients: list[mp.mpf] = []
    for order in range(max_order + 1):
        value = mp.quad(lambda t, order=order: (2 * t) ** (2 * order) * phi(t), SEGMENTS)
        coefficients.append(value / (normalizer * mp.factorial(2 * order)))
    return normalizer, coefficients


def derived_moments(coefficients: list[mp.mpf], count: int) -> list[mp.mpf]:
    reciprocal = [mp.mpf(0)] * len(coefficients)
    reciprocal[0] = 1
    for n in range(1, len(coefficients)):
        reciprocal[n] = -sum(coefficients[k] * reciprocal[n - k] for k in range(1, n + 1))
    return [
        (-1) ** n
        * sum((q + 1) * coefficients[q + 1] * reciprocal[n - q] for q in range(n + 1))
        for n in range(count)
    ]


def run_theta_normalization() -> None:
    normalizer, coefficients = source_coefficients(9)
    xi_half = xi(mp.mpf("0.5"))
    print("A from theta quadrature =", mp.nstr(normalizer, 40))
    print("xi(1/2)/8             =", mp.nstr(xi_half / 8, 40))
    print("absolute difference    =", mp.nstr(abs(normalizer - xi_half / 8), 8))
    for order in range(5):
        derivative = mp.diff(lambda z: xi(mp.mpf("0.5") + z), 0, 2 * order)
        direct = derivative / (mp.factorial(2 * order) * xi_half)
        print(
            f"a_{order}: source={mp.nstr(coefficients[order], 30)} "
            f"direct={mp.nstr(direct, 30)} "
            f"diff={mp.nstr(abs(coefficients[order] - direct), 5)}"
        )
    print("\nFirst source-derived m_n:")
    for index, value in enumerate(derived_moments(coefficients, 4)):
        print(f"m_{index} = {mp.nstr(value, 30)}")
    print("\nNUMERICAL OBSERVATION ONLY - not an interval certificate.")


def run_finite_hankel() -> None:
    _, coefficients = source_coefficients(9)
    moments = derived_moments(coefficients, 9)
    print("First moments:")
    for index in range(7):
        print(f"m_{index} = {mp.nstr(moments[index], 24)}")
    print("\nFinite Hankel determinants:")
    for size in range(1, 5):
        h0 = mp.matrix([[moments[i + j] for j in range(size)] for i in range(size)])
        h1 = mp.matrix([[moments[i + j + 1] for j in range(size)] for i in range(size)])
        print(
            f"size={size}: det H0={mp.nstr(mp.det(h0), 16)} "
            f"det H1={mp.nstr(mp.det(h1), 16)}"
        )
    print("\nFINITE DIAGNOSTIC ONLY - no all-order conclusion.")


def run_bernstein_pick_candidate_diagnostic() -> None:
    """Check finite integer complete-alternation signs for the selected candidate."""
    _, coefficients = source_coefficients(16)
    values = [
        coefficients[n - 1] / (n * coefficients[n])
        for n in range(1, len(coefficients))
    ]

    print("Theta Mellin-ratio interpolation at positive integers:")
    for n, value in enumerate(values, start=1):
        print(f"phi_theta({n}) = {mp.nstr(value, 24)}")

    differences = values
    print("\nFinite complete-alternation diagnostics:")
    for order in range(1, 8):
        differences = [
            differences[index + 1] - differences[index]
            for index in range(len(differences) - 1)
        ]
        signed = [(-1) ** (order - 1) * value for value in differences]
        print(
            f"order={order}: min signed difference="
            f"{mp.nstr(min(signed), 18)}"
        )

    print("\nFINITE INTEGER DIAGNOSTIC ONLY - no Bernstein, Pick, or RH conclusion.")


def run_pf5_interval_reproduction() -> None:
    """Reproduce the CE-036 Toeplitz sign with an explicit theta-tail bound."""
    mp.iv.dps = 80
    iv = mp.iv
    u_0 = iv.mpf(1) / 100
    spacing = iv.mpf(1) / 20

    def phi_interval(t: mp.ctx_iv.ivmpf, nmax: int = 12) -> mp.ctx_iv.ivmpf:
        return sum(
            (
                2 * iv.pi**2 * n**4 * iv.exp(9 * t)
                - 3 * iv.pi * n**2 * iv.exp(5 * t)
            )
            * iv.exp(-iv.pi * n**2 * iv.exp(4 * t))
            for n in range(1, nmax + 1)
        )

    entries = [
        [phi_interval(abs(u_0 + (i - j) * spacing)) for j in range(5)]
        for i in range(5)
    ]
    matrix = iv.matrix(entries)
    determinant = iv.det(matrix)

    # For every Toeplitz argument t in [0.01,0.21] and n>=13, discard the
    # negative summand and use exp(4t)>=1 and exp(9t)<=exp(1.89).
    first_tail = 2 * mp.pi**2 * mp.exp(mp.mpf("1.89")) * 13**4 * mp.exp(
        -mp.pi * 13**2
    )
    ratio = (mp.mpf(14) / 13) ** 4 * mp.exp(-27 * mp.pi)
    entry_tail_bound = first_tail / (1 - ratio)
    determinant_tail_bound = 600 * entry_tail_bound * (1 + entry_tail_bound) ** 4

    if not all(entry.a > 0 and entry.b < 1 for row in entries for entry in row):
        raise AssertionError("PF5 partial theta entries left the certified (0,1) range")
    if not (determinant.b < iv.mpf("-1e-9")):
        raise AssertionError(f"PF5 interval did not stay negative: {determinant}")
    if not (determinant_tail_bound < mp.mpf("1e-100")):
        raise AssertionError("PF5 theta-tail perturbation bound is too large")

    print("PF5 D_5 interval, n<=12 =", determinant)
    print("entry tail bound          =", mp.nstr(entry_tail_bound, 8))
    print("determinant tail bound    =", mp.nstr(determinant_tail_bound, 8))
    print("INTERVAL REPRODUCTION OF ONE PF5 COUNTEREXAMPLE - no RH conclusion.")


if __name__ == "__main__":
    run_theta_normalization()
    run_finite_hankel()
    run_pf5_interval_reproduction()
