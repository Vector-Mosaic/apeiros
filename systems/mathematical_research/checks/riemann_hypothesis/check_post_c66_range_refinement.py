"""Exact checks for the post-C-66 range and finite-horizon refinement.

The symbolic checks guard C-67's state, Krein, and theta-pair algebra.  The
directed-interval check certifies CE-055 at N=1 with 128 midpoint panels per
smooth segment.  It does not check the N -> infinity target, either Hankel
sign, T-001, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

from fractions import Fraction

import mpmath as mp
import sympy as sp


mp.mp.dps = 80
mp.iv.dps = 60
iv = mp.iv

COMPONENTS = 4
C = iv.log(2)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"PASS: {message}")


def check_state_and_krein_algebra() -> None:
    c = sp.symbols("c", positive=True)
    alpha2 = sp.Rational(1, 2)
    shear = sp.Matrix([[1, 0], [-c, 1]])
    norm_sq = (2 + c**2 + c * sp.sqrt(c**2 + 4)) / 4
    require(
        sp.simplify(norm_sq.subs(c, 1 / sp.sqrt(2)) - 1) == 0,
        "shift-shear norm reaches one only at c=1/sqrt(2)",
    )
    seven_tenths = sp.Rational(7, 10)
    exp_lower = sum(seven_tenths**k / sp.factorial(k) for k in range(5))
    require(
        exp_lower > 2 and seven_tenths**2 < sp.Rational(1, 2),
        "elementary rational bounds prove log(2)<7/10<1/sqrt(2)",
    )

    j0 = sp.Matrix([[0, 1], [1, 0]])
    defect = sp.simplify(j0 - alpha2 * shear.T * j0 * shear)
    require(
        defect == sp.Matrix([[c, sp.Rational(1, 2)], [sp.Rational(1, 2), 0]])
        and defect.det() == -sp.Rational(1, 4),
        "ordinary shift-shear contraction has an indefinite parity defect",
    )

    cp, dp, cm, dm = sp.symbols("cp dp cm dm", real=True)
    lam = (1 + sp.sqrt(2)) / 2
    mu = (sp.sqrt(2) - 1) / 2
    z_plus = lam * (dp + cp) ** 2 / 2 + mu * (dm - cm) ** 2 / 2
    z_minus = lam * (dp - cp) ** 2 / 2 + mu * (dm + cm) ** 2 / 2
    quadratic = 2 * lam * dp * cp - 2 * mu * dm * cm
    require(
        sp.simplify(z_plus - z_minus - quadratic) == 0,
        "complete derivative-state form has the stated Krein decomposition",
    )


def check_theta_pair_algebra() -> None:
    x, y = sp.symbols("X Y", positive=True)
    s, r = x + y, x - y
    m0 = sp.Matrix([[s**2, s * r], [s * r, r**2]])
    require(
        m0 == sp.Matrix([s, r]) * sp.Matrix([s, r]).T,
        "theta-pair Euler moment matrix is rank-one positive componentwise",
    )

    def d_euler(expression: sp.Expr) -> sp.Expr:
        return sp.expand(x * sp.diff(expression, x) + y * sp.diff(expression, y))

    def e_euler(expression: sp.Expr) -> sp.Expr:
        return sp.expand(x * sp.diff(expression, x) - y * sp.diff(expression, y))

    component = x * y * sp.exp(-x - y)
    delta_d = lambda expression: sp.expand(d_euler(expression) - 2 * expression)
    m1 = sp.Matrix(
        [
            [
                delta_d(delta_d(component)) - delta_d(component),
                delta_d(e_euler(component)) - e_euler(component),
            ],
            [
                delta_d(e_euler(component)) - e_euler(component),
                e_euler(e_euler(component)) - delta_d(component),
            ],
        ]
    )
    expected_m1 = component * sp.Matrix([s, r]) * sp.Matrix([s, r]).T
    require(
        all(sp.simplify(entry) == 0 for entry in (m1 - expected_m1)),
        "shifted theta-pair Euler moment matrix retains the positive rank-one form",
    )

    first_remaining = sp.expand((2 * x - 3) * (2 * y - 3))
    require(
        sp.expand(first_remaining - (s**2 - r**2 - 6 * s + 9)) == 0,
        "first remaining C-57 factor has the stated signed multiplier",
    )

    z = sp.symbols("z", positive=True)
    rho_component = z ** sp.Rational(1, 4) * sp.exp(-z)
    z_euler = lambda expression: sp.expand(z * sp.diff(expression, z))
    radial = lambda value: 8 * value**2 - 30 * value + 15
    p_component = -8 * z_euler(
        z_euler(z_euler(rho_component)) - sp.Rational(1, 16) * rho_component
    )
    require(
        sp.simplify(p_component / (z * rho_component) - radial(z)) == 0,
        "complete one-variable theta differential has radial factor R_*(z)",
    )
    require(
        sp.simplify(radial(sp.Rational(22, 7)) + sp.Rational(13, 49)) == 0,
        "legal direct-sheet component has a negative final radial factor",
    )


def iv_rat(value: Fraction | int) -> object:
    if isinstance(value, int):
        return iv.mpf(value)
    return iv.mpf(value.numerator) / value.denominator


def derivative_tail(order: int) -> object:
    """Uniform n>=5 absolute tail for phi and its first two derivatives."""

    n = COMPONENTS + 1
    q = iv.pi * n**2
    if order == 0:
        polynomial = 2 * q + 3
        power = 4
    elif order == 1:
        polynomial = 4 * q**2 + 15 * q + iv.mpf(15) / 2
        power = 6
    elif order == 2:
        polynomial = (
            8 * q**3 + 56 * q**2 + iv.mpf(165) * q / 2 + iv.mpf(75) / 4
        )
        power = 8
    else:
        raise ValueError(order)
    first = 2 * iv.pi * n**2 * polynomial * iv.exp(-q)
    ratio = ((iv.mpf(n + 1) / n) ** power) * iv.exp(-iv.pi * (2 * n + 1))
    # The adjacent-n bound decreases for n>=5, so this first ratio controls
    # the full geometric tail.
    if not ratio < 1:
        raise AssertionError("theta derivative tail ratio is not below one")
    return first / (1 - ratio)


TAILS = tuple(derivative_tail(order) for order in range(3))


def phi_jet(x: object) -> tuple[object, object, object]:
    values = [iv.mpf(0), iv.mpf(0), iv.mpf(0)]
    for n in range(1, COMPONENTS + 1):
        q = iv.pi * n**2 * iv.exp(2 * x)
        common = 2 * iv.pi * n**2 * iv.exp(iv.mpf(5) * x / 2 - q)
        values[0] += common * (2 * q - 3)
        values[1] += common * (-4 * q**2 + 15 * q - iv.mpf(15) / 2)
        values[2] += common * (
            8 * q**3 - 56 * q**2 + iv.mpf(165) * q / 2 - iv.mpf(75) / 4
        )
    values[0] += iv.mpf([0, 1]) * TAILS[0]
    values[1] += iv.mpf([-1, 1]) * TAILS[1]
    values[2] += iv.mpf([-1, 1]) * TAILS[2]
    return values[0], values[1], values[2]


def feature(argument: object, slope: int) -> tuple[object, object, object]:
    p0, p1, p2 = phi_jet(C * argument)
    return p0, slope * C * p1, C**2 * p2


def product_integrand(
    u: object,
    *,
    weight_offset: Fraction,
    weight_slope: int,
    first_offset: Fraction,
    first_slope: int,
    second_offset: Fraction,
    second_slope: int,
) -> tuple[object, object]:
    weight = iv_rat(weight_offset) + weight_slope * u
    p0, p1, p2 = feature(iv_rat(first_offset) + first_slope * u, first_slope)
    q0, q1, q2 = feature(iv_rat(second_offset) + second_slope * u, second_slope)
    value = weight * p0 * q0
    second = (
        2 * weight_slope * (p1 * q0 + p0 * q1)
        + weight * (p2 * q0 + 2 * p1 * q1 + p0 * q2)
    )
    return value, second


def midpoint_integral(
    left: Fraction,
    right: Fraction,
    panels: int,
    **parameters: object,
) -> object:
    if right <= left:
        return iv.mpf(0)
    width = right - left
    h = width / panels
    total = iv.mpf(0)
    error = iv.mpf(0)
    for index in range(panels):
        cell_left = left + index * h
        cell_right = cell_left + h
        middle = left + Fraction(2 * index + 1, 2) * h
        value, _ = product_integrand(iv_rat(middle), **parameters)
        total += value
        cell = iv.mpf([iv_rat(cell_left).a, iv_rat(cell_right).b])
        _, second = product_integrand(cell, **parameters)
        error += iv_rat(h) ** 3 * abs(second) / 24
    return iv_rat(h) * total + iv.mpf([-1, 1]) * error


def same_ray(t: Fraction, s: Fraction, panels: int) -> object:
    value = midpoint_integral(
        Fraction(0),
        1 - max(t, s),
        panels,
        weight_offset=(t + s) / 2,
        weight_slope=1,
        first_offset=t,
        first_slope=1,
        second_offset=s,
        second_slope=1,
    )
    return 2 * C**2 * value


def exchanged_ray(t: Fraction, s: Fraction, panels: int) -> object:
    if t != s:
        low, high = sorted((t, s))
        if low + high < 1:
            raise ValueError("off-diagonal certificate requires t+s>=c")
        value = midpoint_integral(
            low + high - 1,
            low,
            panels,
            weight_offset=(low + high) / 2,
            weight_slope=-1,
            first_offset=low + high,
            first_slope=-1,
            second_offset=Fraction(0),
            second_slope=1,
        )
        return 2 * C**2 * value

    upper = 1 - t
    segments: list[tuple[Fraction, Fraction, int]] = []
    split = min(t, upper)
    if split > 0:
        segments.append((Fraction(0), split, -1))
    if upper > t:
        segments.append((t, upper, 1))
    total = iv.mpf(0)
    for left, right, second_slope in segments:
        total += midpoint_integral(
            left,
            right,
            panels,
            weight_offset=Fraction(0),
            weight_slope=1,
            first_offset=t,
            first_slope=1,
            second_offset=(-t if second_slope == 1 else t),
            second_slope=second_slope,
        )
    return 2 * C**2 * total


def determinant_interval(
    sigma: int, first: Fraction, second: Fraction, panels: int
) -> object:
    def kernel(t: Fraction, s: Fraction) -> object:
        return same_ray(t, s, panels) - sigma * exchanged_ray(t, s, panels)

    k11 = kernel(first, first)
    k22 = kernel(second, second)
    k12 = kernel(first, second)
    return k11 * k22 - k12**2


def check_finite_horizon_certificate() -> None:
    panels = 128
    even = determinant_interval(-1, Fraction(17, 40), Fraction(7, 10), panels)
    odd = determinant_interval(1, Fraction(21, 40), Fraction(33, 40), panels)
    require(even < 0, f"CE-055 even N=1 determinant is negative: {even}")
    require(odd < 0, f"CE-055 odd N=1 determinant is negative: {odd}")


def main() -> None:
    check_state_and_krein_algebra()
    check_theta_pair_algebra()
    check_finite_horizon_certificate()
    print("BOUNDARY: no limiting positivity or RH-facing conclusion is checked")


if __name__ == "__main__":
    main()
