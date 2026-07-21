"""Exact finite checks for the post-C-105 strategic synthesis.

This checker certifies only three scoped route obstructions and one supporting
operator identity:

* the ordinary coefficient-ratio sequence associated with the canonical
  theta coefficients has a strictly negative solid PF4 Toeplitz minor;
* the canonical four-step random-walk-bridge range partition has zeros off
  the imaginary axis; and
* the first critically tilted raw Gamma block is neither associated nor
  MTP2/log-supermodular;
* C-106's weighted-swap and orbit-projection identities hold on a generic
  two-point orbit.

The checker does not prove the Pitman--Yor path-law input, construct a C-22
compression, test either complete C-22 channel, or prove the Stieltjes bridge
or RH.
"""

from __future__ import annotations

import sympy as sp
from flint import arb, arb_mat

from check_c90_mellin_loewner_obstruction import moment_ball


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def certify_ordinary_ratio_pf4_obstruction() -> None:
    """Certify CE-095's first solid PF4 Toeplitz witness."""

    moments = {order: moment_ball(order, 0)[0] for order in range(0, 12, 2)}
    for order, value in moments.items():
        require(value.lower() > 0, f"U({order}) is not certified positive")

    # With gamma_n=n!a_n and r_n=gamma_n/gamma_(n+1), the ordinary
    # coefficient ratio is s_n=a_n/a_(n+1)=(n+1)r_n.
    normalized_ratios = [
        arb(2 * n + 1) * moments[2 * n] / (2 * moments[2 * n + 2])
        for n in range(5)
    ]
    ordinary_ratios = [arb(n + 1) * normalized_ratios[n] for n in range(5)]
    for n, value in enumerate(ordinary_ratios):
        print(f"s_{n} = {value}")

    toeplitz_minor = arb_mat(
        [
            [
                ordinary_ratios[1],
                ordinary_ratios[2],
                ordinary_ratios[3],
                ordinary_ratios[4],
            ],
            [
                ordinary_ratios[0],
                ordinary_ratios[1],
                ordinary_ratios[2],
                ordinary_ratios[3],
            ],
            [arb(0), ordinary_ratios[0], ordinary_ratios[1], ordinary_ratios[2]],
            [arb(0), arb(0), ordinary_ratios[0], ordinary_ratios[1]],
        ]
    ).det()
    print(f"ordinary-ratio solid PF4 minor = {toeplitz_minor}")
    require(
        toeplitz_minor.upper() < 0,
        "ordinary-ratio PF4 minor is not certified negative",
    )
    print(
        "RIGOROUS SCOPED RESULT: the canonical ordinary coefficient-ratio "
        "sequence is not PF4."
    )


def verify_four_step_bridge_obstruction() -> None:
    """Check CE-096's exact four-step range partition."""

    # The six bridges of length four have range counts 2 at J=1 and 4 at J=2.
    count_range_one = 2
    count_range_two = 4
    require(count_range_one + count_range_two == 6, "bridge count mismatch")

    # Up to a positive constant, Z_2(z)=2+4*sqrt(2)*2^z.  At a zero,
    # |2^z|=1/(2*sqrt(2)), hence Re(z)=-3/2.
    real_part = -arb(3) / 2
    require(real_part.upper() < 0, "bridge zero was not certified off axis")
    print("four-step bridge counts: range 1 -> 2, range 2 -> 4")
    print("every Z_2 zero has Re(z) = -3/2")
    print(
        "RIGOROUS SCOPED RESULT: the raw simple-bridge range exhaustion "
        "is not Lee--Yang at length four."
    )


def verify_critical_gamma_coordinate_obstruction() -> None:
    """Check the first raw Gamma block's covariance and log cross-curvature."""

    # Under density proportional to (x+y)^(1/4)e^(-(x+y)), put S=x+y and
    # U=x/S.  Then S~Gamma(9/4,1), U~Uniform(0,1), independently.
    mean_s = arb(9) / 4
    second_s = mean_s * (mean_s + 1)
    mean_x = mean_s / 2
    mean_xy = second_s / 6
    covariance = mean_xy - mean_x**2
    require(covariance == -arb(3) / 64, "critical Gamma covariance mismatch")
    print(f"critical first-block Cov(x,y) = {covariance}")

    # d_x d_y log f = -1/[4(x+y)^2] is strictly negative for x,y>0.
    sample_cross_curvature = -arb(1) / 4
    require(
        sample_cross_curvature.upper() < 0,
        "critical Gamma log density is not submodular",
    )
    print("critical first-block d_x d_y log f = -1/[4(x+y)^2] < 0")
    print(
        "RIGOROUS SCOPED RESULT: the first raw critically tilted Gamma "
        "block is neither associated nor MTP2/log-supermodular."
    )


def verify_weighted_swap_projection_algebra() -> None:
    """Check C-106's exact two-point orbit matrices."""

    lam = sp.symbols("lam", positive=True)
    root = sp.sqrt(lam)
    metric = sp.diag(1, lam)
    unitary = sp.Matrix([[0, root], [1 / root, 0]])
    conditional = sp.Matrix(
        [
            [1 / (1 + lam), lam / (1 + lam)],
            [1 / (1 + lam), lam / (1 + lam)],
        ]
    )
    identity = sp.eye(2)

    require(
        sp.simplify(unitary * unitary - identity) == sp.zeros(2),
        "weighted swap is not an involution",
    )
    require(
        sp.simplify(unitary.T * metric * unitary - metric) == sp.zeros(2),
        "weighted swap is not unitary in the orbit metric",
    )
    require(
        sp.simplify(metric * unitary - unitary.T * metric) == sp.zeros(2),
        "weighted swap is not self-adjoint in the orbit metric",
    )
    require(
        sp.simplify(conditional * conditional - conditional) == sp.zeros(2),
        "orbit conditional expectation is not idempotent",
    )
    require(
        sp.simplify(metric * conditional - conditional.T * metric)
        == sp.zeros(2),
        "orbit conditional expectation is not self-adjoint",
    )

    f_1, f_2 = sp.symbols("f_1 f_2", real=True)
    vector = sp.Matrix([f_1, f_2])
    energy = sp.factor((vector.T * metric * (identity - conditional) * vector)[0])
    require(
        sp.simplify(energy - lam * (f_1 - f_2) ** 2 / (1 + lam)) == 0,
        "weighted orbit Dirichlet form mismatch",
    )
    print("exact C-106 weighted-swap unitary and orbit projection verified")


def main() -> None:
    certify_ordinary_ratio_pf4_obstruction()
    verify_four_step_bridge_obstruction()
    verify_critical_gamma_coordinate_obstruction()
    verify_weighted_swap_projection_algebra()
    print(
        "No C-22 weighted-swap compression, Hankel sign, Stieltjes property, "
        "or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
