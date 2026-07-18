"""Exact checks for the complete C-22 theta-index pair refinement.

The symbolic checks guard the orientation-symmetrized component ledger,
parity folds, score-dispersion law, monotone index transport, and the natural
dyadic Lorentz-current obstruction.  The directed-interval check certifies
that the second canonical cumulative score increment has a positive cubic
coefficient and therefore a negative odd-fold diagonal near the origin.

These checks prove no complete P0/P1 sign, Stieltjes representation, RH-facing
dependency edge, or Riemann Hypothesis conclusion.
"""

from __future__ import annotations

import mpmath as mp
import sympy as sp

import check_c22_limit_first_refinement as limit_first


mp.iv.dps = 60
iv = mp.iv

PANELS = 512
HORIZON = iv.mpf(6) / 5


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"PASS: {message}")


def check_pair_ledger() -> None:
    p, q, c = sp.symbols("p q c", nonzero=True)
    x_part, y_part = sp.symbols("X Y")
    same = c * (x_part + y_part) / (p + q)
    reflected = c * (x_part - y_part) / (p - q)
    even = sp.simplify((same + reflected) / 2)
    odd = sp.simplify((same - reflected) / 2)
    require(
        sp.simplify(even - c * (p * x_part - q * y_part) / (p**2 - q**2))
        == 0,
        "orientation-symmetrized even component fold has the exact factor",
    )
    require(
        sp.simplify(odd - c * (p * y_part - q * x_part) / (p**2 - q**2))
        == 0,
        "orientation-symmetrized odd component fold has the exact factor",
    )

    a, b, rn, rm = sp.symbols("a b r_n r_m")
    ordered_residue = (a * rn * b - a * b * rm) / 4
    reverse_residue = (b * rm * a - b * a * rn) / 4
    require(
        sp.simplify(ordered_residue - a * b * (rn - rm) / 4) == 0,
        "an ordered off-diagonal component has the claimed reflection pole residue",
    )
    require(
        sp.simplify(ordered_residue + reverse_residue) == 0,
        "the two component orientations cancel the reflection pole exactly",
    )

    rnp, rmp = sp.symbols("r_n_prime r_m_prime")
    ap = a * rn
    bp = b * rm
    app = a * (rnp + rn**2)
    bpp = b * (rmp + rm**2)
    reflected_limit = sp.expand(a * bpp + b * app - 2 * ap * bp)
    reflected_score = a * b * (rnp + rmp + (rn - rm) ** 2)
    require(
        sp.simplify(reflected_limit - reflected_score) == 0,
        "the reflected unordered-pair limit has the exact score-square form",
    )


def check_score_transport() -> None:
    weights = sp.symbols("w0:4", nonnegative=True)
    scores = sp.symbols("r0:4", real=True)
    derivatives = sp.symbols("d0:4", real=True)
    mean = sum(weights[index] * scores[index] for index in range(4))
    transported = sum(
        weights[index]
        * ((scores[index] - mean) * scores[index] + derivatives[index])
        for index in range(4)
    )
    variance = sum(
        weights[index] * (scores[index] - mean) ** 2 for index in range(4)
    )
    normalized = {weights[-1]: 1 - sum(weights[:-1])}
    require(
        sp.simplify((transported - sum(weights[index] * derivatives[index] for index in range(4)) - variance).subs(normalized))
        == 0,
        "replicator differentiation gives mean component curvature plus score variance",
    )

    cumulative = [sum(weights[: index + 1]) for index in range(4)]
    terminal_scores = list(scores) + [sp.Integer(0)]
    abel = sum(
        cumulative[index]
        * (terminal_scores[index] - terminal_scores[index + 1])
        for index in range(4)
    )
    require(
        sp.expand(abel - mean) == 0,
        "finite cumulative Abel allocation telescopes to the weighted score",
    )

    n_small, n_large, z = sp.symbols(
        "N_small N_large z", positive=True
    )
    ratio_log_derivative = (
        2 * n_small / (2 * n_small * z - 3)
        - 2 * n_large / (2 * n_large * z - 3)
        + n_large
        - n_small
    )
    positive_form = (n_large - n_small) * (
        1 + 6 / ((2 * n_small * z - 3) * (2 * n_large * z - 3))
    )
    require(
        sp.simplify(ratio_log_derivative - positive_form) == 0,
        "theta component likelihood-ratio derivative has the exact positive form",
    )

    linear, cubic, quintic, probe = sp.symbols(
        "linear cubic quintic probe", real=True
    )
    score = linear * probe + cubic * probe**3 + quintic * probe**5
    odd_diagonal = sp.expand((score / probe - sp.diff(score, probe)) / 2)
    require(
        sp.expand(odd_diagonal + cubic * probe**2 + 2 * quintic * probe**4)
        == 0,
        "a positive cubic score coefficient gives a negative odd-fold diagonal term",
    )


def check_lorentz_discriminator() -> None:
    u = sp.symbols("u", real=True)
    ch, sh = sp.cosh(u), sp.sinh(u)
    transform = sp.Matrix([[ch, -sh], [-sh, ch]])
    metric = sp.diag(1, -1)
    require(
        sp.simplify(transform.T * metric * transform - metric) == sp.zeros(2),
        "the dyadic source shift preserves the Lorentz metric",
    )
    shear = sp.simplify(sp.diff(transform, u).T * metric * transform)
    require(
        sp.simplify(shear + shear.T) == sp.zeros(2),
        "the differentiated Lorentz shear contributes no diagonal quadratic current",
    )

    n_value, x_value = sp.symbols("n x", positive=True)
    radial = sp.pi * n_value**2 * sp.exp(2 * x_value)
    phi = (
        2
        * sp.pi
        * n_value**2
        * sp.exp(sp.Rational(5, 2) * x_value)
        * (2 * radial - 3)
        * sp.exp(-radial)
    )
    doubled = phi.subs(n_value, 2 * n_value)
    shifted = phi.subs(x_value, x_value + sp.log(2)) / sp.sqrt(2)
    require(
        sp.simplify(doubled - shifted) == 0,
        "the C-56 x-variable components have the exact dyadic shift scaling",
    )

    t_value = sp.symbols("t", real=True)
    radial_t = sp.pi * n_value**2 * sp.exp(4 * t_value)
    phi_t = (
        sp.pi
        * n_value**2
        * sp.exp(5 * t_value)
        * (2 * radial_t - 3)
        * sp.exp(-radial_t)
    )
    doubled_t = phi_t.subs(n_value, 2 * n_value)
    shifted_t = (
        phi_t.subs(t_value, t_value + sp.log(2) / 2) / sp.sqrt(2)
    )
    require(
        sp.simplify(doubled_t - shifted_t) == 0,
        "the C-22 t-variable components have the exact half-log-two shift scaling",
    )

    m0, m1, m2 = sp.symbols("m0 m1 m2", real=True)
    p, q = sp.symbols("p q", real=True)
    polarized_linear = (
        m2 * p * m0 - m1**2 * q + m0 * m2 * q - m1**2 * p
    ) / 2
    delta = m0 * m2 - m1**2
    require(
        sp.expand(polarized_linear - delta * (p + q) / 2) == 0,
        "the Lorentz polarization has the claimed moment-variance leading term",
    )

    variance = sp.symbols("variance", positive=True)
    leading = lambda left, right: variance * (left + right) / 2
    determinant = sp.expand(
        leading(p, p) * leading(q, q) - leading(p, q) * leading(q, p)
    )
    require(
        sp.factor(determinant + variance**2 * (p - q) ** 2 / 4) == 0,
        "the polarized Lorentz current has a negative two-probe leading determinant",
    )


def component_jet(index: int, x: object) -> tuple[object, object, object]:
    n_value = iv.pi * index * index
    radial = n_value * iv.exp(4 * x)
    common = n_value * iv.exp(5 * x - radial)
    return (
        common * (2 * radial - 3),
        common * (-8 * radial**2 + 30 * radial - 15),
        common * (32 * radial**3 - 224 * radial**2 + 330 * radial - 75),
    )


def cell_moments(jet: object, panels: int = PANELS) -> list[object]:
    step = HORIZON / panels
    totals = [iv.mpf(0) for _ in range(5)]
    for index in range(panels):
        low = HORIZON * index / panels
        high = HORIZON * (index + 1) / panels
        midpoint = (low + high) / 2
        interval = iv.mpf([low, high])
        phi_0, phi_1, phi_2 = jet(interval)
        midpoint_phi = jet(midpoint)[0]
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
            midpoint_rule = step * midpoint**power * midpoint_phi
            remainder = step**3 * abs(second) / 24
            totals[power] += midpoint_rule + iv.mpf([-1, 1]) * remainder
    return totals


def moment_tail(power: int, component: int | None = None) -> object:
    """Upper-bound int_H^infinity t^power Phi(t) dt.

    The substitution z=N exp(4t), 2z-3 <= 2z, log(z/N) <= z,
    and one integration-by-parts geometric bound give the component estimate.
    For the complete source, the adjacent-index ratio is bounded by its n=1
    value because N_n=pi n^2 and the exponential decrement grows with n.
    """

    exponential = iv.exp(4 * HORIZON)
    exponent = iv.mpf(5) / 4 + power
    index = 1 if component is None else component
    n_value = iv.pi * index * index
    radial = n_value * exponential
    bound = (
        iv.mpf(1)
        / (2 * 4**power)
        * n_value ** (-iv.mpf(1) / 4)
        * radial**exponent
        * iv.exp(-radial)
        / (1 - exponent / radial)
    )
    if component is None:
        ratio = (
            2 ** (2 * (exponent - iv.mpf(1) / 4))
            * iv.exp(-3 * iv.pi * exponential)
        )
        require(ratio < 1, f"complete moment-{power} theta tail ratio is below one")
        bound /= 1 - ratio
    return bound


def cumulative_second_increment() -> object:
    complete = cell_moments(limit_first.phi_jet)
    components = {
        index: cell_moments(lambda x, index=index: component_jet(index, x))
        for index in (1, 2, 3)
    }
    for power in (0, 2, 4):
        complete[power] += iv.mpf([0, 1]) * moment_tail(power)
        for index in components:
            components[index][power] += (
                iv.mpf([0, 1]) * moment_tail(power, index)
            )

    total_mass = complete[0]
    total_second = complete[2] / total_mass
    masses = {index: components[index][0] for index in components}
    second = {
        index: components[index][2] / masses[index] for index in components
    }
    fourth_cumulant = {
        index: components[index][4] / masses[index] - 3 * second[index] ** 2
        for index in components
    }

    cumulative_mass = (masses[1] + masses[2]) / total_mass
    cumulative_quadratic = (
        components[1][2]
        + components[2][2]
        - (masses[1] + masses[2]) * total_second
    ) / (2 * total_mass)
    cubic = (
        cumulative_mass * (fourth_cumulant[2] - fourth_cumulant[3]) / 6
        + cumulative_quadratic * (second[2] - second[3])
    )
    return cubic


def main() -> None:
    check_pair_ledger()
    check_score_transport()
    check_lorentz_discriminator()
    cubic = cumulative_second_increment()
    require(
        cubic > 0,
        "second cumulative score increment has a rigorously positive cubic coefficient: "
        f"{cubic}",
    )
    print("BOUNDARY: no complete P0/P1 sign or RH-facing conclusion is checked")


if __name__ == "__main__":
    main()
