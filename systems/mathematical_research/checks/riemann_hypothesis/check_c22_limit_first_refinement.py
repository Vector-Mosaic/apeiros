"""Exact checks for the limit-first C-22 refinement.

The symbolic checks guard the C-22 block identities, the H=A+C moment
reduction, the Laplace/Loewner factors, and the shared-survival implication.
The directed-interval check certifies the unnormalized numerator
A_Phi^2 H_rho[1-6x,1-6x] < 0 for the complete theta source.  It does not
determine either complete residual sign, T-001, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import mpmath as mp
import sympy as sp


mp.iv.dps = 60
iv = mp.iv

PANELS = 1024
HORIZON = iv.mpf(6) / 5
COMPONENTS = 4


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"PASS: {message}")


def check_symbolic_algebra() -> None:
    A, B, C = sp.symbols("A B C", real=True)
    j0 = (A + B + C) / 8
    j1 = (B - A - C) / 8
    require(sp.simplify(j0 + j1 - B / 4) == 0, "C-22 sum recovers B/4")
    require(
        sp.simplify(j0 - j1 - (A + C) / 4) == 0,
        "C-22 difference recovers H/4",
    )

    q, t, a = sp.symbols("q t a", nonnegative=True)
    d = t - q

    def moment_weight(left: int, right: int) -> sp.Expr:
        a_part = 8 * (t + q) * sp.integrate(
            (2 * a) ** left * (2 * (d - a)) ** right,
            (a, 0, d),
        )
        c_part = 8 * d * sp.integrate(
            (2 * (q + a)) ** left * (2 * (t - a)) ** right,
            (a, 0, d),
        )
        return sp.factor(a_part + c_part)

    expected = {
        (0, 0): 16 * t * d,
        (0, 1): 16 * d**2 * (t + q),
        (1, 0): 16 * d**2 * (t + q),
        (1, 1): sp.Rational(32, 3) * t * d**2 * (2 * q + t),
    }
    require(
        all(sp.simplify(moment_weight(*key) - value) == 0 for key, value in expected.items()),
        "H=A+C has the exact constant-linear moment weights",
    )

    weight_6 = sp.expand(
        expected[(0, 0)]
        - 12 * expected[(0, 1)]
        + 36 * expected[(1, 1)]
    )
    expanded_6 = (
        768 * q**3 * t
        - 192 * q**3
        - 1152 * q**2 * t**2
        + 192 * q**2 * t
        + 192 * q * t**2
        - 16 * q * t
        + 384 * t**4
        - 192 * t**3
        + 16 * t**2
    )
    require(sp.expand(weight_6 - expanded_6) == 0, "H[1-6x] weight is exact")

    p, r, lx, ly = sp.symbols("p r Lx Ly", nonzero=True)
    rp = p * lx / 2
    rr = r * ly / 2
    same = sp.simplify((rp + rr) / (p + r))
    crossed = sp.simplify((rp - rr) / (p - r))
    x = p**2 / 4
    y = r**2 / 4
    require(
        sp.simplify(same + crossed - (x * lx - y * ly) / (x - y)) == 0,
        "even Laplace fold gives the xL divided difference",
    )
    require(
        sp.simplify(same - crossed - p * r * (ly - lx) / (4 * (x - y))) == 0,
        "odd Laplace fold gives the L divided difference",
    )

    spectral = sp.symbols("spectral", positive=True)
    require(
        sp.simplify(
            (
                x / (x + spectral) - y / (y + spectral)
            )
            / (x - y)
            - spectral / ((x + spectral) * (y + spectral))
        )
        == 0,
        "Stieltjes even fold has the claimed positive feature factor",
    )
    require(
        sp.simplify(
            (
                1 / (y + spectral) - 1 / (x + spectral)
            )
            / (x - y)
            - 1 / ((x + spectral) * (y + spectral))
        )
        == 0,
        "Stieltjes odd fold has the claimed positive feature factor",
    )


def theta_tail(order: int) -> object:
    n = COMPONENTS + 1
    N = iv.pi * n * n
    if order == 0:
        polynomial = 2 * N + 3
        power = 4
    elif order == 1:
        polynomial = 8 * N**2 + 30 * N + 15
        power = 6
    elif order == 2:
        polynomial = 32 * N**3 + 224 * N**2 + 330 * N + 75
        power = 8
    else:
        raise ValueError(order)
    first = N * polynomial * iv.exp(-N)
    ratio = (iv.mpf(n + 1) / n) ** power * iv.exp(-iv.pi * (2 * n + 1))
    if not ratio < 1:
        raise AssertionError("theta component tail ratio is not below one")
    return first / (1 - ratio)


THETA_TAILS = tuple(theta_tail(order) for order in range(3))


def phi_jet(x: object) -> tuple[object, object, object]:
    total = [iv.mpf(0), iv.mpf(0), iv.mpf(0)]
    for n in range(1, COMPONENTS + 1):
        N = iv.pi * n * n
        radial = N * iv.exp(4 * x)
        common = N * iv.exp(5 * x - radial)
        total[0] += common * (2 * radial - 3)
        total[1] += common * (-8 * radial**2 + 30 * radial - 15)
        total[2] += common * (
            32 * radial**3 - 224 * radial**2 + 330 * radial - 75
        )
    total[0] += iv.mpf([0, 1]) * THETA_TAILS[0]
    total[1] += iv.mpf([-1, 1]) * THETA_TAILS[1]
    total[2] += iv.mpf([-1, 1]) * THETA_TAILS[2]
    return total[0], total[1], total[2]


def source_mass_upper() -> object:
    N = iv.pi
    first = (
        iv.mpf(1) / 2 * N * iv.exp(-N) / (1 - iv.mpf(5) / (4 * N))
    )
    ratio = 4 * iv.exp(-3 * iv.pi)
    return first / (1 - ratio)


def horizon_tail() -> object:
    N = iv.pi
    radial = N * iv.exp(4 * HORIZON)
    first = (
        776
        * N ** (-iv.mpf(5) / 4)
        * radial ** (iv.mpf(9) / 4)
        * iv.exp(-radial)
        / (1 - iv.mpf(9) / (4 * radial))
    )
    ratio = 4 * iv.exp(-3 * iv.pi * iv.exp(4 * HORIZON))
    return source_mass_upper() * first / (1 - ratio)


def cell_moments(panels: int) -> list[list[object]]:
    h = HORIZON / panels
    cells: list[list[object]] = []
    for index in range(panels):
        low = HORIZON * index / panels
        high = HORIZON * (index + 1) / panels
        midpoint = (low + high) / 2
        interval = iv.mpf([low, high])
        phi_0, phi_1, phi_2 = phi_jet(interval)
        midpoint_phi = phi_jet(midpoint)[0]
        row: list[object] = []
        for power in range(5):
            if power == 0:
                second = phi_2
            elif power == 1:
                second = 2 * phi_1 + interval * phi_2
            else:
                second = (
                    power * (power - 1) * interval ** (power - 2) * phi_0
                    + 2 * power * interval ** (power - 1) * phi_1
                    + interval**power * phi_2
                )
            midpoint_rule = h * midpoint**power * midpoint_phi
            remainder = h**3 * abs(second) / 24
            row.append(midpoint_rule + iv.mpf([-1, 1]) * remainder)
        cells.append(row)
    return cells


def ordered_moment(cells: list[list[object]], left: int, right: int) -> object:
    panels = len(cells)
    prefix = iv.mpf(0)
    total = iv.mpf(0)
    for index, row in enumerate(cells):
        total += prefix * row[right]
        low = HORIZON * index / panels
        high = HORIZON * (index + 1) / panels
        power_range = iv.mpf([low ** (left + right), high ** (left + right)])
        total += power_range * row[0] ** 2 / 2
        prefix += row[left]
    return total


def h_linear_witness(panels: int = PANELS) -> object:
    cells = cell_moments(panels)
    compact = [sum((row[power] for row in cells), iv.mpf(0)) for power in range(5)]
    result = (
        768 * ordered_moment(cells, 3, 1)
        - 192 * ordered_moment(cells, 3, 0)
        + 384 * ordered_moment(cells, 0, 4)
        - 192 * ordered_moment(cells, 0, 3)
        + 16 * ordered_moment(cells, 0, 2)
        - 576 * compact[2] ** 2
        + 192 * compact[1] * compact[2]
        - 8 * compact[1] ** 2
    )
    return result + iv.mpf([-1, 1]) * horizon_tail()


def main() -> None:
    check_symbolic_algebra()
    require(source_mass_upper() < 1, "elementary theta bound gives total source mass below one")
    require(horizon_tail() < iv.mpf("1e-150"), "post-horizon contribution is negligible with a rigorous bound")
    witness = h_linear_witness()
    require(
        witness < 0,
        f"complete A_Phi^2 H_rho[1-6x] interval is strictly negative: {witness}",
    )
    print("BOUNDARY: no complete P0/P1 sign or RH-facing conclusion is checked")


if __name__ == "__main__":
    main()
