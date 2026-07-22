"""Directed scalar certificates for the corrected Michalowski Gate A audit.

This checker reconstructs the explicit numerical margins used in the
zero-free saddle disk and all-degree coefficient estimate of C-143.  It also
certifies CE-132's counterexample to the source's overbroad kernel-tube lemma.

The complex-analytic continuation, contour deformation, logarithm/square-root
branches, monotonic reductions, and Cauchy arguments remain written proofs in
the audit receipt.  Passing this checker does not certify Gate B, Gate C, the
reported cubic Toeplitz wedge, either logarithmic Hankel ladder, the Stieltjes
bridge, or RH.
"""

from __future__ import annotations

from flint import arb, ctx


ctx.dps = max(ctx.dps, 120)


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def tube_bound(x_zero: str, nu: str) -> tuple[arb, arb]:
    """Return the corrected geometric ratio and theta-tail tube bound."""

    x_value = arb(x_zero)
    nu_value = arb(nu)
    require(nu_value >= 0, "tube half-width is negative")
    require(nu_value < arb.pi() / 8, "tube crosses the first cosine zero")

    x_exp = (4 * x_value).exp()
    require(2 * arb.pi() * x_exp > 3, "first theta component may vanish")
    q_value = 16 * (-3 * arb.pi() * x_exp * (4 * nu_value).cos()).exp()
    require(q_value < 1, "geometric theta-tail ratio is not below one")
    bound = (
        (2 * arb.pi() * x_exp + 3)
        / (2 * arb.pi() * x_exp - 3)
        * q_value
        / (1 - q_value)
    )
    return q_value, bound


def verify_tube_scope_and_values() -> dict[str, arb]:
    """Certify the repaired tube and the source lemma's missing hypotheses."""

    # CE-132: the printed assumptions hold at (0, 3/8), but q > 1 and
    # the displayed geometric-series right side is negative.  At u=0 the
    # n=2-to-n=1 component ratio is strictly positive.
    nu_bad = arb(3) / 8
    require((4 * nu_bad).cos() > 0, "CE-132 cosine hypothesis did not hold")
    require(2 * arb.pi() > 3, "CE-132 denominator hypothesis did not hold")
    q_bad = 16 * (-3 * arb.pi() * (4 * nu_bad).cos()).exp()
    rhs_bad = (2 * arb.pi() + 3) / (2 * arb.pi() - 3) * q_bad / (1 - q_bad)
    phi_ratio_first = (
        4
        * (8 * arb.pi() - 3)
        / (2 * arb.pi() - 3)
        * (-3 * arb.pi()).exp()
    )
    require(q_bad > 1, "CE-132 geometric ratio did not exceed one")
    require(rhs_bad < 0, "CE-132 printed right side was not negative")
    require(phi_ratio_first > 0, "CE-132 positive left-side term failed")

    bounds: dict[str, arb] = {}
    for x_zero, nu, threshold in (
        ("0.3", "0.1", "6.51e-12"),
        ("0.35", "0.1", "1.05e-14"),
        ("0.4", "0.1", "4.13e-18"),
        ("0.92", "0.08", "1.50e-153"),
    ):
        _, value = tube_bound(x_zero, nu)
        require(value < arb(threshold), f"tube bound failed at x0={x_zero}")
        bounds[x_zero] = value

    print(f"CE-132 q = {q_bad}; printed RHS = {rhs_bad}")
    print(
        "corrected tube bounds: "
        + ", ".join(f"x0={key}: {value}" for key, value in bounds.items())
    )
    return bounds


def verify_saddle_continuation(tube_bounds: dict[str, arb]) -> None:
    """Certify the scalar margins in the principal and full-saddle proofs."""

    pi = arb.pi()
    b_minimum = 2 * pi * arb("1.8").exp()
    h_ratio = 1 - arb("4.5") / b_minimum - 6 / (b_minimum * (b_minimum - 3))
    k_at_point_45 = arb("0.45") * (
        b_minimum - arb("4.5") - 6 / (b_minimum - 3)
    )
    b_at_one = 2 * pi * arb(4).exp()
    k_at_one = b_at_one - arb("4.5") - 6 / (b_at_one - 3)

    require(k_at_point_45 < 16, "K(0.45) is not below 16")
    require(k_at_one < arb(10) ** 9, "K(1) is not below 10^9")
    require(h_ratio > arb(21) / 25, "H(u_k)/B_0 floor failed")
    require(
        arb("0.42") * pi * arb(16).log() > 1,
        "u_k < log(k)/4 endpoint reduction failed",
    )
    require(
        arb(16) / 20 - arb(16).log() / 4 - arb("0.05") > 0,
        "u_k+0.05 < k/20 endpoint reduction failed",
    )

    denominator_ratio = arb("-0.2").exp() - 3 / b_minimum
    h_prime_ratio = 4 * arb("1.25") + 24 * arb("1.25") / (
        arb("0.7") ** 2 * b_minimum**2
    )
    h_second_ratio = (
        16 * arb("1.25")
        + 96 * arb("1.25") / (arb("0.7") ** 2 * b_minimum**2)
        + 192
        * arb("1.25") ** 2
        / (arb("0.7") ** 3 * b_minimum**2)
    )
    k_second_ratio = (
        2 * arb("5.1") + (arb("0.45") + arb("0.05")) * 22
    ) / (arb("0.45") * arb("0.84"))

    require(denominator_ratio > arb("0.7"), "|B-3| disk floor failed")
    require(h_prime_ratio < arb("5.1"), "H' disk bound failed")
    require(h_second_ratio < 22, "H'' disk bound failed")
    require(k_second_ratio < 60, "K''/k disk bound failed")
    require(arb("0.2") > arb("0.125"), "outer Rouche margin failed")
    require(arb("0.06") > arb("0.05675"), "drift Rouche margin failed")

    r_bound = tube_bounds["0.35"]
    perturbation = arb("0.625") * r_bound / (1 - r_bound)
    require(
        perturbation < arb("6.53e-15"),
        "full-kernel saddle perturbation bound failed",
    )
    require(
        arb("0.125") + perturbation < arb("0.2"),
        "full-kernel outer Rouche margin failed",
    )
    require(
        arb("0.05675") + perturbation < arb("0.06"),
        "full-kernel drift Rouche margin failed",
    )


def verify_concavity_and_phase(tube_bounds: dict[str, arb]) -> tuple[arb, arb]:
    """Certify the global concavity and local phase-derivative constants."""

    pi = arb.pi()
    log_tail_30 = -(1 - tube_bounds["0.3"]).log()
    global_tail_second = 2 * log_tail_30 / arb("0.05") ** 2
    angle_z_over_u2 = (arb(1) / 19).atan() + 2 * (arb(1) / 7).atan()
    b_line_minimum = 2 * pi * arb("1.4").exp()
    theta = arb("0.2")
    angle_resolvent = theta + 2 * (
        b_line_minimum
        * theta.sin()
        / (b_line_minimum * theta.cos() - 3)
    ).atan()
    first_coefficient = (
        2 * arb(19) / 20 * angle_z_over_u2.cos() / (1 + arb(1) / 49)
    )
    b_coefficient = 8 * theta.cos() * arb(9) / 20
    curvature_floor = (
        arb(21) / 25 * 2 * pi * arb("1.8").exp() / (arb(9) / 20)
    )

    require(global_tail_second < arb("1e-8"), "global log-tail Cauchy loss failed")
    require(angle_z_over_u2 < arb("0.34"), "z/u^2 sector failed")
    require(angle_resolvent < arb("0.66"), "resolvent sector failed")
    require(first_coefficient > arb("1.75"), "left concavity coefficient failed")
    require(b_coefficient > arb("1.7"), "right concavity coefficient failed")
    require(curvature_floor > 56, "global curvature scale floor failed")
    require(
        (first_coefficient - arb("1.6")) * curvature_floor
        > global_tail_second,
        "left 8/5 concavity margin failed",
    )
    require(
        (b_coefficient - arb("1.6")) * curvature_floor > global_tail_second,
        "right 8/5 concavity margin failed",
    )

    b_zero = 2 * pi * arb(4).exp()
    b_upper_ratio = arb("0.16").exp()
    b_real_ratio = arb("-0.16").exp() * arb("0.16").cos()
    b_minus_three_ratio = b_real_ratio - 3 / b_zero
    local_z_sector = (arb(1) / 19).atan() + 2 * (arb(1) / 24).atan()
    local_b_minimum = arb("-0.16").exp() * b_zero
    local_b_minus_three_angle = (
        local_b_minimum
        * arb("0.16").sin()
        / (local_b_minimum * arb("0.16").cos() - 3)
    ).atan()
    local_resolvent_sector = arb("0.16") + 2 * local_b_minus_three_angle
    local_log_tail = -(1 - tube_bounds["0.92"]).log()
    cauchy_radius = arb("0.04")
    local_tail_second = (
        2 * local_log_tail / cauchy_radius**2 * 25 / (21 * b_zero)
    )
    local_tail_third = (
        6 * local_log_tail / cauchy_radius**3 * 25 / (21 * b_zero)
    )

    a_lower = 8 * b_real_ratio - local_tail_second
    a_z = 2 * arb("1.05") / arb("0.96") ** 2
    a_b = 8 * b_upper_ratio * 25 / 21
    a_resolvent = (
        48
        * b_upper_ratio
        * 25
        / (21 * b_minus_three_ratio**2 * b_zero**2)
    )
    a_upper = a_z + a_b + a_resolvent + local_tail_second

    third_z = 4 * arb("1.05") / arb("0.96") ** 3
    third_b = 32 * b_upper_ratio * 25 / 21
    third_resolvent = (
        (
            192 * b_upper_ratio / b_minus_three_ratio**2
            + 384 * b_upper_ratio**2 / b_minus_three_ratio**3
        )
        * 25
        / (21 * b_zero**2)
    )
    third_upper = third_z + third_b + third_resolvent + local_tail_third
    saddle_action_constant = 4 / (arb("0.96") ** 2 * a_lower)

    require(b_zero > 343, "B_0 floor at u_k=1 failed")
    require(local_z_sector < arb("0.135869"), "local z/u^2 sector failed")
    require(
        local_resolvent_sector < arb("0.483304"),
        "local resolvent sector failed",
    )
    require(local_z_sector < pi / 2, "local z/u^2 positivity sector failed")
    require(
        local_resolvent_sector < pi / 2,
        "local resolvent positivity sector failed",
    )
    require(b_real_ratio > arb("0.8412"), "local Re(B)/B_0 floor failed")
    require(
        b_minus_three_ratio > arb("0.8324"),
        "local |B-3|/B_0 floor failed",
    )
    require(a_lower > arb("6.730"), "local phase curvature floor failed")
    require(a_upper < arb("14.185"), "local phase second-derivative cap failed")
    require(third_upper < arb("52.381"), "local phase third-derivative cap failed")
    require(saddle_action_constant < arb("0.645"), "saddle-action S0'' cap failed")

    print(
        f"local sectors: z/u^2<{local_z_sector}; "
        f"resolvent<{local_resolvent_sector}"
    )
    print(
        f"phase bounds: Re(A)>{a_lower}; |A|<{a_upper}; "
        f"third ratio<{third_upper}; k|S0''|<{saddle_action_constant}"
    )
    return a_lower, a_upper


def radial_phi_bound() -> arb:
    """Bound Phi on the radial connector by a summable positive majorant."""

    pi = arb.pi()
    x_maximum = arb("0.35")
    y_maximum = arb("0.015")
    cosine_floor = (4 * y_maximum).cos()
    exp_five = (5 * x_maximum).exp()
    exp_four = (4 * x_maximum).exp()

    def term(index: int) -> arb:
        n_value = arb(index)
        return (
            pi
            * n_value**2
            * exp_five
            * (2 * pi * n_value**2 * exp_four + 3)
            * (-pi * n_value**2 * cosine_floor).exp()
        )

    head = sum((term(index) for index in range(1, 4)), arb(0))
    first_tail = term(4)
    tail_ratio = (arb(5) / 4) ** 4 * (-9 * pi * cosine_floor).exp()
    require(tail_ratio < 1, "radial theta-series tail ratio failed")
    result = head + first_tail / (1 - tail_ratio)
    require(result < 24, "radial connector Phi bound failed")
    return result


def verify_zero_free_error_budget(a_upper: arb) -> None:
    """Certify the conservative local, horizontal, and connector budgets."""

    pi = arb.pi()
    k_minimum = arb(10) ** 9
    u_upper = k_minimum.log() / 4
    local_remainder = 100 * (u_upper / k_minimum).sqrt() * 8 / 6
    window_radius = 2 * (u_upper / k_minimum).sqrt()
    gaussian_lower = (2 * pi / a_upper).sqrt()
    gaussian_tail = arb(-12).exp() / 6
    local_difference = (arb("0.01").exp() - 1) * (pi / 3).sqrt()
    first_horizontal_tail = 2 * arb(-10).exp() / 10

    require(local_remainder < arb("0.01"), "local cubic Taylor budget failed")
    require(window_radius < arb(1) / 40, "local Gaussian window is too wide")
    require(gaussian_lower > arb("0.665"), "complex Gaussian lower bound failed")
    require(gaussian_tail < arb("1.1e-6"), "Gaussian tail bound failed")
    require(local_difference < arb("0.0103"), "local phase replacement failed")
    require(first_horizontal_tail < arb("1e-5"), "near horizontal tail failed")

    b_value = arb("0.8") * k_minimum / u_upper**2
    delta = arb(1) / 40
    far_horizontal = (
        k_minimum.sqrt() / (b_value * delta) * (-(b_value * delta**2)).exp()
    )
    require(far_horizontal < arb("1e-100"), "far horizontal tail failed")

    phi_radial = radial_phi_bound()
    radial_decay = (
        arb(19) / 10 * (-arb("0.36").log())
        - arb(1) / 10 * (arb(1) / 7).atan()
    )
    _, r_bound = tube_bound("0.35", "0.1")
    saddle_lower = (
        2 * arb(21) / 20 * (arb(19) / 20).log()
        - arb(1) / 10 * (arb(1) / 19).atan()
        - arb(125) / 168
        + (1 - r_bound).log() / k_minimum
    )
    require(radial_decay > arb("1.9"), "radial decay exponent failed")
    require(saddle_lower > arb("-0.9"), "saddle main-term lower bound failed")
    connector_relative = (
        arb("0.36")
        * phi_radial
        / gaussian_lower
        * k_minimum.sqrt()
        * (-k_minimum).exp()
    )
    require(connector_relative < arb("1e-100"), "radial connector ratio failed")

    relative_error = (
        local_difference + gaussian_tail + arb("1e-4") + connector_relative
    ) / gaussian_lower
    require(relative_error < arb("0.018"), "zero-free relative error failed")
    print(
        f"zero-free budget: radial |Phi|<{phi_radial}; "
        f"relative error<{relative_error}"
    )


def verify_all_degree_budget() -> None:
    """Certify the conservative normalized Cauchy/polygamma budget."""

    k_minimum = arb(10) ** 9
    degree = 3
    saddle = arb(5) / (1600 * degree * (degree - 1))
    curvature = arb(1) / 2
    analytic_error = arb("0.019") / k_minimum
    gamma = (
        1 / (degree * 40**degree * k_minimum)
        + arb(2) / (degree * (degree - 1) * 40**degree)
    )
    total = saddle + curvature + analytic_error + gamma

    require(total < arb("0.5006"), "all-degree normalized budget failed")
    require(total < 3, "all-degree coefficient constant failed")
    require(
        analytic_error > arb("7.6e-12"),
        "printed analytic-error component unexpectedly follows from 0.019 alone",
    )
    require(
        arb(3) * 40**degree * 2 ** (degree - 1)
        <= arb(2) * 80**degree,
        "tau-normalized coefficient arithmetic failed",
    )
    print(
        f"normalized d=3 coefficient budget = {total}; "
        f"displayed-error consequence = {analytic_error}"
    )


def main() -> None:
    """Run every corrected Gate A directed scalar certificate."""

    tube_bounds = verify_tube_scope_and_values()
    verify_saddle_continuation(tube_bounds)
    _, a_upper = verify_concavity_and_phase(tube_bounds)
    verify_zero_free_error_budget(a_upper)
    verify_all_degree_budget()
    print(
        "PASS: corrected Michalowski Gate A scalar margins and scoped CE-132. "
        "The written analytic proof remains mandatory; Gate B, Gate C, the "
        "cubic wedge, both Hankel ladders, the Stieltjes bridge, and RH are "
        "not certified."
    )


if __name__ == "__main__":
    main()
