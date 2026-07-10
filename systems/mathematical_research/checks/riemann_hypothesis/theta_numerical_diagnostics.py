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


if __name__ == "__main__":
    run_theta_normalization()
    run_finite_hankel()
