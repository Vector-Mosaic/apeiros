"""Rigorous finite certificates for the post-C-133 second-tail synthesis.

The written C-134 audit derives the exact two-remote-column identity

    W_8[Psi_2](x) / B(Q)^8
      = integral_Q^infinity B(Y)/B(Q)
          det[s_0(Q),...,s_5(Q),u(Q),u(Y)] dY/(4Y),

where ``Q=pi*exp(4x)`` and ``u=(Psi_1/B,-S_0,...,-S_6)``.
This checker certifies the finite facts used to select the global-integral
successor and to scope CE-126:

* the direct second-tail eighth Wronskian is strictly positive at ``Q=pi``
  and at the previous first-tail failure point ``Q=9/2``;
* the raw mixed-column density is strictly negative at ``(Q,Y)=(9/2,13/2)``
  and strictly positive at ``(9/2,19/2)``; and
* raw labeled two-remote components have both signs.

Every theta sum has a complete omitted-index bound.  The second-tail first
entry is enclosed by integrating rigorous incomplete-gamma bounds.  These
finite certificates do not prove the all-Q second-tail sign, RR8, any
coefficient theorem, either Hankel ladder, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp
from flint import arb, arb_mat, ctx

from check_post_c126_jp_certificate import (
    P_COEFFICIENTS,
    P_SYMBOLIC,
    Q,
    arb_polynomial_evaluate,
    epsilon,
    scalar_determinant,
    sigma_jet,
)
from check_post_c132_eighth_order_transition import (
    FIRST_OMITTED_REMOTE,
    omitted_weight_tail,
    remote_entry,
)


if ctx.dps < 180:
    ctx.dps = 180

ORDER = 8
EXPLICIT_COMPONENT_END = 4


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even under ``python -O``."""

    if not condition:
        raise RuntimeError(message)


def symmetric_error(radius: arb) -> arb:
    """Return the zero-centered Arb ball with the supplied upper radius."""

    return arb(0, radius.upper())


def interval_hull(lower: arb, upper: arb) -> arb:
    """Return one Arb ball containing both directed endpoint balls."""

    lo = lower.lower()
    hi = upper.upper()
    require(lo <= hi, "directed interval endpoints are reversed")
    midpoint = (lo + hi) / 2
    return arb(midpoint, ((hi - lo) / 2).upper())


def source_weight(component: int, q: arb) -> arb:
    """Return n^2 exp(-(n^2-1)Q)."""

    square = component * component
    return arb(square) * (-arb(square - 1) * q).exp()


def complete_first_tail(q: arb) -> arb:
    """Enclose T_1(Q)=Psi_1(x_Q)/B(Q), including every theta index."""

    explicit = sum(
        (
            source_weight(component, q)
            * remote_entry(0, arb(component * component) * q)
            for component in range(1, EXPLICIT_COMPONENT_END + 1)
        ),
        arb(0),
    )
    # For z>=pi, 0 < 1/2-R(z)/8 < 1/2.  The symmetric enclosure is
    # deliberately wider than the one-sided tail but avoids using a midpoint
    # as proof evidence.
    tail = omitted_weight_tail(q) / 2
    return explicit + symmetric_error(tail)


def integrated_monomial(z: arb, inverse_power: int) -> arb:
    """Integrate y^(-k) against B(y)/B(z) dy/(4y)."""

    parameter = arb(5) / 4
    upper_gamma = z.gamma_upper(parameter)
    for _ in range(inverse_power):
        next_parameter = parameter - 1
        upper_gamma = (
            upper_gamma - z**next_parameter * (-z).exp()
        ) / next_parameter
        parameter = next_parameter
    return (
        z.exp()
        * upper_gamma
        / (4 * z ** (arb(5) / 4))
    )


def second_tail_component(z: arb) -> arb:
    """Enclose U(z), the normalized second-tail component.

    For z>=pi, repeated integration by parts gives

      z^-1 + 1/4 z^-2 - 3/16 z^-3
        < R(z)
        < z^-1 + 1/4 z^-2 - 3/16 z^-3 + 21/64 z^-4.

    Since the first-tail component is 1/2-R/8, integrating the two
    directed bounds term by term gives the enclosure below.
    """

    i0 = integrated_monomial(z, 0)
    i1 = integrated_monomial(z, 1)
    i2 = integrated_monomial(z, 2)
    i3 = integrated_monomial(z, 3)
    i4 = integrated_monomial(z, 4)
    upper = i0 / 2 - i1 / 8 - i2 / 32 + 3 * i3 / 128
    lower = upper - 21 * i4 / 512
    require(lower.lower() > 0, "second-tail component lower bound is not positive")
    return interval_hull(lower, upper)


def complete_second_tail(q: arb) -> arb:
    """Enclose T_2(Q)=Psi_2(x_Q)/B(Q), including every theta index."""

    explicit = sum(
        (
            source_weight(component, q)
            * second_tail_component(arb(component * component) * q)
            for component in range(1, EXPLICIT_COMPONENT_END + 1)
        ),
        arb(0),
    )
    # U(z) is the integral of a positive first-tail component and is below
    # the same integral with that component replaced by 1/2, hence U(z)<R(z)/8
    # and in particular U(z)<1/2 for z>=pi.  This complete Gaussian bound is
    # intentionally crude; at the two certified points it is negligible.
    tail = omitted_weight_tail(q) / 2
    return explicit + symmetric_error(tail)


def determinant_by_two_routes(matrix: list[list[arb]], label: str) -> arb:
    """Compute an 8-by-8 determinant by Arb LU and the Leibniz formula."""

    direct = arb_mat(
        ORDER,
        ORDER,
        [entry for row in matrix for entry in row],
    ).det()
    permutation = scalar_determinant(matrix)
    require(
        (direct - permutation).contains(0),
        f"{label}: Arb-LU and permutation determinants disagree",
    )
    return direct


def normalized_second_wronskian(q: arb) -> arb:
    """Return B(Q)^(-8) W_8[Psi_2](x_Q)."""

    sequence = [complete_second_tail(q), -complete_first_tail(q)] + [
        sigma_jet(q, derivative_order, 0)[0]
        for derivative_order in range(13)
    ]
    matrix = [
        [sequence[row + column] for column in range(ORDER)]
        for row in range(ORDER)
    ]
    return determinant_by_two_routes(matrix, f"second Wronskian Q={q}")


def u_vector(q: arb) -> list[arb]:
    """Return u(Q)=(T_1(Q),-S_0(Q),...,-S_6(Q))."""

    return [complete_first_tail(q)] + [
        -sigma_jet(q, derivative_order, 0)[0]
        for derivative_order in range(7)
    ]


def mixed_density(q: arb, y: arb) -> arb:
    """Return det[s_0(Q),...,s_5(Q),u(Q),u(Y)]."""

    local = [
        sigma_jet(q, derivative_order, 0)[0]
        for derivative_order in range(13)
    ]
    uq = u_vector(q)
    uy = u_vector(y)
    matrix = [
        [local[row + column] for column in range(6)]
        + [uq[row], uy[row]]
        for row in range(ORDER)
    ]
    return determinant_by_two_routes(matrix, f"mixed density Q={q},Y={y}")


def remote_vector(z: arb) -> list[arb]:
    """Return the normalized labeled first-tail component column v(z)."""

    return [remote_entry(0, z)] + [
        -arb_polynomial_evaluate(P_COEFFICIENTS[row - 1], z)
        for row in range(1, ORDER)
    ]


def labeled_two_remote(q: arb, z: arb, w: arb) -> arb:
    """Return E_8(Q;Z,W) with six complete local columns."""

    local = [
        sigma_jet(q, derivative_order, 0)[0]
        for derivative_order in range(13)
    ]
    vz = remote_vector(z)
    vw = remote_vector(w)
    matrix = [
        [local[row + column] for column in range(6)]
        + [vz[row], vw[row]]
        for row in range(ORDER)
    ]
    return determinant_by_two_routes(matrix, f"labeled E Q={q},Z={z},W={w}")


def verify_symbolic_ledger() -> None:
    """Verify the exact order, sign, derivative, and convergence indices."""

    require(epsilon(ORDER) == 1, "epsilon_8 orientation failed")
    require(
        EXPLICIT_COMPONENT_END + 1 == FIRST_OMITTED_REMOTE,
        "explicit/omitted theta-index boundary changed",
    )
    require(ORDER - 2 == 6, "two-remote local-column count changed")
    require(2 * ORDER - 4 == 12, "two-remote local derivative range changed")
    for index in range(12):
        recurrence = sp.expand(
            (5 - 4 * Q) * P_SYMBOLIC[index]
            + 4 * Q * sp.diff(P_SYMBOLIC[index], Q)
        )
        require(
            sp.expand(P_SYMBOLIC[index + 1] - recurrence) == 0,
            f"P_{index + 1} recurrence failed",
        )

    n, q, y = sp.symbols("n q y", positive=True)
    source_ratio = sp.cancel(
        n ** sp.Rational(-1, 2)
        * ((n**2 * q) ** sp.Rational(5, 4) * sp.exp(-n**2 * q))
        / (q ** sp.Rational(5, 4) * sp.exp(-q))
    )
    require(
        sp.simplify(source_ratio - n**2 * sp.exp(-(n**2 - 1) * q)) == 0,
        "theta source-weight identity failed",
    )
    jacobian = sp.diff(sp.log(y / q) / 4, y)
    require(sp.simplify(jacobian - 1 / (4 * y)) == 0, "Y Jacobian failed")
    require(
        (-1) ** (ORDER - 1) * (-1) ** (ORDER - 1) == 1,
        "one-column integration sign cancellation failed",
    )
    print(
        "exact second-tail ledger verified: six local columns, two remote "
        "columns, positive orientation, S_0..S_12, and dY/(4Y)"
    )


def verify_second_tail_fixed_points() -> None:
    """Certify the target sign at the origin and prior failure point."""

    values = [
        ("pi", arb.pi(), arb("7.2e48")),
        ("9/2", arb(9) / 2, arb("8.0e49")),
    ]
    for label, q, lower_gate in values:
        determinant = normalized_second_wronskian(q)
        require(
            determinant.lower() > lower_gate,
            f"second-tail W_8 fixed-point sign failed at Q={label}: {determinant}",
        )
        print(
            f"B(Q)^(-8) W_8[Psi_2] at Q={label} lies in "
            f"[{determinant.lower()}, {determinant.upper()}]"
        )


def verify_local_and_component_obstructions() -> None:
    """Certify CE-126's aggregate-density and labeled-package witnesses."""

    q = arb(9) / 2
    negative = mixed_density(q, arb(13) / 2)
    positive = mixed_density(q, arb(19) / 2)
    require(negative.upper() < 0, f"negative density witness failed: {negative}")
    require(positive.lower() > 0, f"positive density witness failed: {positive}")

    first = labeled_two_remote(q, q, arb(13) / 2)
    second = labeled_two_remote(q, 4 * q, arb(13) / 2)
    require(first.lower() > 0, f"positive labeled package witness failed: {first}")
    require(second.upper() < 0, f"negative labeled package witness failed: {second}")
    print(f"D(9/2,13/2)={negative}")
    print(f"D(9/2,19/2)={positive}")
    print(f"E_8(9/2;9/2,13/2)={first}")
    print(f"E_8(9/2;18,13/2)={second}")


def main() -> None:
    verify_symbolic_ledger()
    verify_second_tail_fixed_points()
    verify_local_and_component_obstructions()
    print(
        "Post-C-133 second-tail synthesis checks passed. The two frozen target "
        "points are positive, while raw local and componentwise positivity are "
        "false. No all-Q, RR8, coefficient, Hankel, Stieltjes, or RH inference "
        "is licensed."
    )


if __name__ == "__main__":
    main()
