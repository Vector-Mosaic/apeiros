"""Exact finite algebra for C-92 and scoped gate CE-083.

The written proof supplies the endpoint-null bump construction, analytic
mixed-term estimates, prime-number-theorem asymptotics, Suzuki theorem input,
and every operator-domain statement.  This checker verifies only the finite
Poisson-resolvent, endpoint, completed-multiplier, Schur, and collision algebra.
It does not prove a horizon-flow inequality, global Weil positivity, either
Hankel sign, T-001, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce a check even when Python assertions are disabled."""

    if not condition:
        raise RuntimeError(message)


def main() -> None:
    q, z = sp.symbols("q z", positive=True)

    # The full Poisson tower is exactly the resolvent square.  The two rational
    # tails are the positive and negative shift series.
    poisson_resolvent = (1 - q**2) / ((1 - q * z) * (1 - q / z))
    bilateral_series = 1 + q * z / (1 - q * z) + (q / z) / (1 - q / z)
    require(
        sp.factor(poisson_resolvent - bilateral_series) == 0,
        "Poisson-resolvent identity failed",
    )

    # Its multiplier crosses one, so an Euler tower is not a positive reserve.
    p_zero = sp.simplify(poisson_resolvent.subs(z, 1))
    p_pi = sp.simplify(poisson_resolvent.subs(z, -1))
    require(sp.simplify(p_zero - (1 + q) / (1 - q)) == 0, "P_q(0) failed")
    require(sp.simplify(p_pi - (1 - q) / (1 + q)) == 0, "P_q(pi) failed")

    # Endpoint Krein split in real coordinates.
    ap, bp, am, bm = sp.symbols("ap bp am bm", real=True)
    endpoint = 2 * (ap * am + bp * bm)
    sum_square = (ap + am) ** 2 + (bp + bm) ** 2
    difference_square = (ap - am) ** 2 + (bp - bm) ** 2
    require(
        sp.expand(endpoint - (sum_square - difference_square) / 2) == 0,
        "endpoint Krein split failed",
    )

    # At zero frequency, both the completed gamma contribution and every
    # finite Euler contribution are strictly negative.
    log_p, r_p = sp.symbols("ell_p r_p", positive=True)
    q_p = r_p / (1 + r_p)
    psi_quarter = -sp.EulerGamma - sp.pi / 2 - 3 * sp.log(2)
    completed_zero = (
        psi_quarter
        - sp.log(sp.pi)
        - 2 * log_p * q_p / (1 - q_p)
    )
    require(
        psi_quarter.is_negative is True,
        "psi(1/4) sign was not certified",
    )
    require(
        sp.simplify(
            completed_zero
            - (psi_quarter - sp.log(sp.pi))
            + 2 * log_p * q_p / (1 - q_p)
        )
        == 0,
        "completed-Euler zero-frequency normalization failed",
    )
    require(
        sp.simplify(completed_zero).is_negative is True,
        "completed-Euler zero-frequency negativity failed",
    )

    # Scalar model of the exact two-block Schur complement.
    d, edge = sp.symbols("d edge", positive=True)
    block = sp.Matrix([[d, -edge], [-edge, d]])
    require(
        sp.factor(block.det()) == (d - edge) * (d + edge),
        "two-block Schur determinant failed",
    )

    # First direct-p^2/two-step-p collision at centers -log(2), 0, log(2).
    x = sp.symbols("x", positive=True)
    a = x / sp.sqrt(2)
    b = x / 2
    b2 = sp.Matrix([[0, a, b], [a, 0, a], [b, a, 0]])
    lam = sp.symbols("lambda")
    expected_charpoly = (lam + b) * (lam**2 - b * lam - 2 * a**2)
    require(
        sp.factor(b2.charpoly(lam).as_expr() - expected_charpoly) == 0,
        "three-node collision characteristic polynomial failed",
    )
    rho = sp.simplify((b + sp.sqrt(b**2 + 8 * a**2)) / 2)
    require(
        sp.simplify(rho**2 - b * rho - 2 * a**2) == 0,
        "three-node Perron root failed",
    )

    # d=3/4 passes every pairwise test but fails the complete skeleton.  The
    # written proof uses 2/3 < log(2) < 1.  The exact endpoint value below is
    # the decreasing quadratic evaluated at the lower bound x=2/3.
    d0 = sp.Rational(3, 4)
    lower_log_two = sp.Rational(2, 3)
    quadratic_at_lower_bound = sp.simplify(
        d0**2 - d0 * lower_log_two / 2 - lower_log_two**2
    )
    require(
        quadratic_at_lower_bound == -sp.Rational(19, 144),
        "three-node discriminator rational bound failed",
    )
    require(
        sp.simplify(sp.Rational(1, 2) - d0**2) < 0,
        "pairwise upper-bound comparison failed",
    )

    # First distinct-prime path collision is a Kronecker sum.  Its spectrum is
    # exactly every signed sum of the two edge magnitudes.
    a2, a3 = sp.symbols("a2 a3", positive=True)
    flip = sp.Matrix([[0, 1], [1, 0]])
    identity = sp.eye(2)
    b23 = sp.kronecker_product(a2 * flip, identity) + sp.kronecker_product(
        identity, a3 * flip
    )
    expected_tensor_charpoly = (
        (lam - a2 - a3)
        * (lam - a2 + a3)
        * (lam + a2 - a3)
        * (lam + a2 + a3)
    )
    require(
        sp.factor(b23.charpoly(lam).as_expr() - expected_tensor_charpoly) == 0,
        "distinct-prime tensor spectrum failed",
    )

    # A relative phase flip reverses every isolated distant-prime mixed edge.
    ell, prime = sp.symbols("ell prime", positive=True)
    same_phase = -ell / sp.sqrt(prime)
    opposite_phase = -same_phase
    require(same_phase.is_negative is True, "same-phase tail sign failed")
    require(opposite_phase.is_positive is True, "phase-flipped tail sign failed")

    log_two = sp.log(2)
    a2_value = log_two / sp.sqrt(2)
    b4_value = log_two / 2
    rho_value = (b4_value + sp.sqrt(b4_value**2 + 8 * a2_value**2)) / 2
    a3_value = sp.log(3) / sp.sqrt(3)

    print("C-92 Weil Schur/collision finite algebra: PASS")
    print(f"prime-power collision threshold = {sp.N(rho_value, 16)}")
    print(f"distinct-prime path threshold = {sp.N(a2_value + a3_value, 16)}")
    print("No horizon-flow, global Weil, Hankel, Stieltjes, T-001, or RH conclusion is licensed.")


if __name__ == "__main__":
    main()
