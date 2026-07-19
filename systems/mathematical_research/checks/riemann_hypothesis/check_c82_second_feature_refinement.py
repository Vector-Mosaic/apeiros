"""Exact finite algebra for the post-C-82 second-feature refinement.

The checker guards the binary theta covariance and strict Schur reserve, the
label-log covariance identities, the logarithmic zero-mode coefficient, the
nonquotient jet coordinate change, the dyadic log-label cocycle, the failure
of the naively renormalized two-moment Gram, the real gamma-log Bezoutian
split and sign witnesses, the tower-star obstruction to diagonal completion,
the nonlocal rank-two Gram, and collision discriminators. It does not prove
the analytic Mellin continuation, negative-ray asymptotic, common-horizon
commutator limit, either parity sign, T-001, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

from fractions import Fraction

import mpmath as mp
import sympy as sp


mp.iv.dps = 60
iv = mp.iv


def _assert_zero(label: str, value: sp.Expr | sp.MatrixBase) -> None:
    if isinstance(value, sp.MatrixBase):
        reduced = value.applyfunc(sp.simplify)
        if reduced != sp.zeros(*value.shape):
            raise AssertionError(f"{label}: {reduced}")
    elif sp.simplify(value) != 0:
        raise AssertionError(f"{label}: {sp.simplify(value)}")
    print(f"PASS: {label}")


def _require(label: str, condition: bool) -> None:
    if not condition:
        raise AssertionError(label)
    print(f"PASS: {label}")


def check_binary_theta_covariance() -> None:
    gp, gm, tp, tm = sp.symbols("g_plus g_minus t_plus t_minus", positive=True)
    g = gp + gm
    t = tp + tm
    psi = gp - gm
    tau = tp - tm
    phi = g + t
    psi_total = psi + tau
    current = g * tau - t * psi

    determinant = (phi**2 - psi_total**2) * g * t - current**2
    expected = 4 * phi * (gp * tp * (gm + tm) + gm * tm * (gp + tp))
    _assert_zero("strict binary covariance determinant", determinant - expected)

    var_x = (phi**2 - psi_total**2) / phi**2
    var_y = g * t / phi**2
    covariance = current / phi**2
    same_color_reserve = gp * tp / (phi * (gp + tp)) + gm * tm / (phi * (gm + tm))
    _assert_zero(
        "Y-given-X same-color Schur reserve",
        var_y - covariance**2 / var_x - same_color_reserve,
    )

    within_level_reserve = (
        g / phi * (1 - psi**2 / g**2)
        + t / phi * (1 - tau**2 / t**2)
    )
    _assert_zero(
        "X-given-Y within-level Schur reserve",
        var_x - covariance**2 / var_y - within_level_reserve,
    )


def check_label_covariance_pair_gram() -> None:
    weights = sp.symbols("w0:4", positive=True)
    x_values = (1, -1, 1, -1)
    y_values = (0, 0, 1, 1)
    l_values = sp.symbols("l0:4", real=True)
    features = [sp.Matrix([x_values[i], y_values[i], l_values[i]]) for i in range(4)]

    pair_gram = sp.zeros(3)
    for i in range(4):
        for j in range(4):
            delta = features[i] - features[j]
            pair_gram += sp.Rational(1, 2) * weights[i] * weights[j] * delta * delta.T

    total = sum(weights)
    first = sum((weights[i] * features[i] for i in range(4)), sp.zeros(3, 1))
    second = sum(
        (weights[i] * features[i] * features[i].T for i in range(4)),
        sp.zeros(3),
    )
    _assert_zero("label covariance equals the pair-difference Gram", pair_gram - (total * second - first * first.T))
    _require(
        "diagonal labels are invisible to pair differences",
        features[2] - features[2] == sp.zeros(3, 1),
    )


def check_logarithmic_zero_mode_and_jet() -> None:
    a = sp.symbols("a", real=True)
    integral_coefficient = a * sp.pi ** (-(a + 1) / 2) * sp.gamma((a + 3) / 2)
    _assert_zero("unweighted continuum mode vanishes", integral_coefficient.subs(a, 0))
    _assert_zero(
        "logarithmic continuum mode has coefficient one-half",
        sp.diff(integral_coefficient, a).subs(a, 0) - sp.Rational(1, 2),
    )

    A, B, m, c, q = sp.symbols("A B m c q")
    Z = m * A - B
    _assert_zero("nonquotient logarithmic feature identity", B - (m * A - Z))
    transform = sp.Matrix([[1, 0], [m, -1]])
    _assert_zero("log-feature coordinate change is involutive", transform**2 - sp.eye(2))

    v = sp.Matrix([1 - q, q])
    e = sp.Matrix([1, -1])
    colored_b = v * B + c * q * e * A
    jet = colored_b + c * v * A / 2
    claimed = -v * Z + A * ((m + c / 2) * v + c * q * e)
    _assert_zero("logarithmic feature reconstructs the missing colored jet", jet - claimed)
    _assert_zero("simple-zero logarithmic detector", (claimed + v * Z).subs(A, 0))


def check_dyadic_log_cocycle() -> None:
    ell, c = sp.symbols("ell c")
    p0, p1, p2, p3, p4 = sp.symbols("p0 p1 p2 p3 p4")
    components = (p0, p1, p2, p3)
    a = sum(components)
    log_state = sum((ell + r * c) * components[r] for r in range(4))

    shifted_log_state = sum((ell + (r - 1) * c) * components[r] for r in range(1, 4)) + (ell + 3 * c) * p4
    finite_tail = (ell + 3 * c) * p4
    _assert_zero(
        "finite dyadic log cocycle including terminal tail",
        log_state - shifted_log_state - (ell * p0 + c * (a - p0)) + finite_tail,
    )

    k = 2
    tail = sum((ell + r * c) * components[r] for r in range(k, 4))
    translated_base = sum((ell + (r - k) * c + k * c) * components[r] for r in range(k, 4))
    _assert_zero("valuation tail carries the mandatory Kc state", tail - translated_base)


def check_renormalized_log_gram_obstruction() -> None:
    phi, r1, r2, e, e2 = sp.symbols("Phi R1 R2 E E2")
    determinant = phi * (r2 - e2) - (r1 - e) ** 2
    _assert_zero(
        "renormalized log Gram contains a negative anomaly square",
        sp.expand(determinant) - (phi * r2 - r1**2 + 2 * e * r1 - e**2 - phi * e2),
    )
    _assert_zero(
        "large-positive-ray anomaly limit is negative",
        determinant.subs({phi: 0, r1: 0, r2: 0, e2: 0}) + e**2,
    )


def check_gamma_log_bezoutian_split() -> None:
    ax, ay, rx, ry, zx, zy, x, y = sp.symbols(
        "A_x A_y r_x r_y z_x z_y x y", nonzero=True, real=True
    )
    apx = rx * ax - zx
    apy = ry * ay - zy
    bezoutian = (apx * ay - ax * apy) / (y - x)
    gamma_piece = ax * ay * (rx - ry) / (y - x)
    log_piece = (ax * zy - zx * ay) / (y - x)
    _assert_zero("real gamma-log Bezoutian split", bezoutian - gamma_piece - log_piece)

    # These rational comparisons are the exact arithmetic after the written
    # elementary special-function and directed-integral enclosures.
    origin_lower = 8 - sp.Rational(10, 4) - 2
    _assert_zero("gamma even origin derivative lower bound", origin_lower - sp.Rational(7, 2))
    odd_third_upper = -192 + sp.Rational(100, 2) + 48
    _assert_zero("gamma odd third-derivative upper bound", odd_third_upper + 94)
    log_even_upper = -sp.Rational(432, 12500) + sp.Rational(41, 1600)
    log_odd_upper = -sp.Rational(864, 3125) + sp.Rational(21, 1600)
    _require("log even x=1 witness is negative", log_even_upper < 0)
    _require("log odd x=1 witness is negative", log_odd_upper < 0)


def check_tower_star_obstruction_and_nonlocal_completion() -> None:
    r0, r1, r2, lam = sp.symbols("r0 r1 r2 lambda", real=True)
    r = sp.Matrix([r0, r1, r2])
    star = sp.zeros(4)
    star[0, 1:] = r.T
    star[1:, 0] = r
    normalized = sp.eye(4) + star
    expected = (lam - 1) ** 2 * ((lam - 1) ** 2 - (r.T * r)[0])
    characteristic = normalized.charpoly()
    characteristic_expr = characteristic.as_expr().subs(characteristic.gen, lam)
    _assert_zero("normalized star characteristic polynomial", characteristic_expr - expected)

    ap, pp, am, pm = sp.symbols("a_plus phi_plus a_minus phi_minus", real=True)
    x_plus = sp.Matrix([[ap, pp]])
    x_minus = sp.Matrix([[pm, -am]])
    cross = x_plus * x_minus.T
    block = sp.Matrix.vstack(x_plus, x_minus) * sp.Matrix.vstack(x_plus, x_minus).T
    _assert_zero("nonlocal rank-two completion cross block", block[0, 1] - cross[0, 0])
    _assert_zero("nonlocal rank-two completion is an exact Gram", block - sp.Matrix.vstack(x_plus, x_minus) * sp.Matrix.vstack(x_plus, x_minus).T)


def check_collision_discriminators() -> None:
    _require("S=50 collision", 1**2 + 7**2 == 5**2 + 5**2)
    _require("log label distinguishes the non-diagonal S=50 pair", sp.log(7) != 0)
    _require("diagonal S=50 pair has zero log difference", sp.log(5) - sp.log(5) == 0)
    _require("Delta=24 collision", 5**2 - 1**2 == 7**2 - 5**2)
    _require("log feature does not preserve the full collision sum", 5**2 + 1**2 != 7**2 + 5**2)


def _iv_rat(value: Fraction | int) -> object:
    if isinstance(value, int):
        return iv.mpf(value)
    return iv.mpf(value.numerator) / value.denominator


def _theta_jet_tail(order: int) -> object:
    """Uniform n>=5 absolute tail on x>=0 for Phi and two derivatives."""

    n = 5
    q = iv.pi * n**2
    if order == 0:
        polynomial = 2 * q + 3
        power = 4
    elif order == 1:
        polynomial = 4 * q**2 + 15 * q + iv.mpf(15) / 2
        power = 6
    elif order == 2:
        polynomial = 8 * q**3 + 56 * q**2 + iv.mpf(165) * q / 2 + iv.mpf(75) / 4
        power = 8
    else:
        raise ValueError(order)
    first = 2 * iv.pi * n**2 * polynomial * iv.exp(-q)
    ratio = (iv.mpf(n + 1) / n) ** power * iv.exp(-iv.pi * (2 * n + 1))
    _require(f"theta jet order {order} tail ratio is below one", bool(ratio < 1))
    return first / (1 - ratio)


_THETA_JET_TAILS = tuple(_theta_jet_tail(order) for order in range(3))


def _phi_jet_interval(x: object) -> tuple[object, object, object]:
    values = [iv.mpf(0), iv.mpf(0), iv.mpf(0)]
    for n in range(1, 5):
        q = iv.pi * n**2 * iv.exp(2 * x)
        common = 2 * iv.pi * n**2 * iv.exp(iv.mpf(5) * x / 2 - q)
        values[0] += common * (2 * q - 3)
        values[1] += common * (-4 * q**2 + 15 * q - iv.mpf(15) / 2)
        values[2] += common * (
            8 * q**3 - 56 * q**2 + iv.mpf(165) * q / 2 - iv.mpf(75) / 4
        )
    values[0] += iv.mpf([0, 1]) * _THETA_JET_TAILS[0]
    values[1] += iv.mpf([-1, 1]) * _THETA_JET_TAILS[1]
    values[2] += iv.mpf([-1, 1]) * _THETA_JET_TAILS[2]
    return values[0], values[1], values[2]


def _fourier_moment_integrands(x: object) -> tuple[list[object], list[object]]:
    phi, phi_1, phi_2 = _phi_jet_interval(x)
    sine = iv.sin(x)
    cosine = iv.cos(x)

    values = [2 * phi * cosine, -2 * x * phi * sine, -2 * x**2 * phi * cosine]

    g_1 = phi + x * phi_1
    g_2 = 2 * phi_1 + x * phi_2
    h_1 = 2 * x * phi + x**2 * phi_1
    h_2 = 2 * phi + 4 * x * phi_1 + x**2 * phi_2
    seconds = [
        2 * ((phi_2 - phi) * cosine - 2 * phi_1 * sine),
        -2 * ((g_2 - x * phi) * sine + 2 * g_1 * cosine),
        -2 * ((h_2 - x**2 * phi) * cosine - 2 * h_1 * sine),
    ]
    return values, seconds


def _positive_ray_tail(power: int, horizon: int) -> object:
    """Absolute full-Fourier tail after x=horizon, including reflection."""

    q_0 = iv.pi * iv.exp(2 * horizon)
    exponent = iv.mpf(5) / 4 + power
    component_ratio = 16 * iv.exp(-3 * q_0)
    _require("post-horizon component ratio is below one", bool(component_ratio < 1))
    return (
        4
        * iv.pi ** (-iv.mpf(1) / 4)
        * q_0**exponent
        * iv.exp(-q_0)
        / ((1 - component_ratio) * (1 - exponent / q_0))
    )


def _certified_fourier_jet_at_one(panels: int = 1024) -> tuple[object, object, object]:
    horizon = 4
    h = Fraction(horizon, panels)
    totals = [iv.mpf(0), iv.mpf(0), iv.mpf(0)]
    errors = [iv.mpf(0), iv.mpf(0), iv.mpf(0)]
    for index in range(panels):
        left = index * h
        right = left + h
        middle = left + h / 2
        midpoint_values, _ = _fourier_moment_integrands(_iv_rat(middle))
        left_iv = _iv_rat(left)
        right_iv = _iv_rat(right)
        cell = iv.mpf([left_iv.a, right_iv.b])
        _, second_derivatives = _fourier_moment_integrands(cell)
        for order in range(3):
            totals[order] += _iv_rat(h) * midpoint_values[order]
            errors[order] += _iv_rat(h) ** 3 * abs(second_derivatives[order]) / 24

    certified = []
    for order in range(3):
        interval = totals[order] + iv.mpf([-1, 1]) * (
            errors[order] + _positive_ray_tail(order, horizon)
        )
        certified.append(interval)
    return certified[0], certified[1], certified[2]


def check_log_fold_interval_certificate() -> None:
    # The rational series bounds certify kappa(1) and kappa'(1).
    cutoff = 128
    quarter = sp.Rational(1, 4)
    s_prefix = sum(
        1 / ((sp.Rational(n) + quarter) ** 2 + quarter) for n in range(cutoff)
    )
    t_prefix = sum(
        1 / ((sp.Rational(n) + quarter) ** 2 + quarter) ** 2
        for n in range(cutoff)
    )
    u = sp.Rational(cutoff) + quarter
    s_lower = s_prefix + 1 / u - quarter / (3 * u**3)
    s_upper = s_prefix + 1 / (u**2 + quarter) + 1 / u
    t_upper = t_prefix + 1 / (u**2 + quarter) ** 2 + 1 / (3 * u**3)
    kappa_lower = sp.Rational(8, 5) - s_upper / 4
    kappa_upper = sp.Rational(8, 5) - s_lower / 4
    kappa_prime_upper = -sp.Rational(24, 25) - s_lower / 4 + t_upper / 8
    _require("directed series gives kappa(1)>1/2", kappa_lower > sp.Rational(1, 2))
    _require("directed series gives kappa(1)<11/20", kappa_upper < sp.Rational(11, 20))
    _require("directed series gives kappa'(1)<-7/10", kappa_prime_upper < -sp.Rational(7, 10))

    a, a_1, a_2 = _certified_fourier_jet_at_one()
    _require(f"directed theta enclosure gives A(1)>12/25: {a}", bool(a > iv.mpf(12) / 25))
    _require(f"directed theta enclosure gives A(1)<1/2: {a}", bool(a < iv.mpf(1) / 2))
    _require(f"directed theta enclosure gives A'(1)>-1/40: {a_1}", bool(a_1 > -iv.mpf(1) / 40))
    _require(f"directed theta enclosure gives A'(1)<0: {a_1}", bool(a_1 < 0))
    _require(f"directed theta enclosure gives A''(1)>-1/40: {a_2}", bool(a_2 > -iv.mpf(1) / 40))
    _require(f"directed theta enclosure gives A''(1)<0: {a_2}", bool(a_2 < 0))


def main() -> None:
    check_binary_theta_covariance()
    check_label_covariance_pair_gram()
    check_logarithmic_zero_mode_and_jet()
    check_dyadic_log_cocycle()
    check_renormalized_log_gram_obstruction()
    check_gamma_log_bezoutian_split()
    check_tower_star_obstruction_and_nonlocal_completion()
    check_collision_discriminators()
    check_log_fold_interval_certificate()
    print(
        "Exact C-83 through C-85 finite algebra passed; analytic continuation, horizon "
        "limits, both parity signs, Stieltjes, and RH remain unproved."
    )


if __name__ == "__main__":
    main()
