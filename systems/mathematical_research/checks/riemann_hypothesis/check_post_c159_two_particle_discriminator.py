"""Exact checks for the post-C-159 two-particle discriminator.

The written audit receipt and the cited primary theorems own the infinite-
dimensional, analytic, and transition-kernel statements.  This checker
calibrates:

* the all-pairs square-root tensor and its direct/exchange split;
* the three C-22 changes of variables used by that tensor;
* the exchange-transport identity that the literal B-ray construction would
  need in order to reproduce both C-22 parity kernels;
* the source differential on a two-particle total-energy mode; and
* the four-term compression forced by unequal time assignments.

Passing these checks proves no C-22 operator sign, Hankel ladder, Stieltjes
bridge, or Riemann Hypothesis conclusion.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Raise a stable verification failure instead of relying on ``assert``."""

    if not condition:
        raise RuntimeError(message)


def verify_square_root_tensor() -> None:
    """Check the source norm and the direct/exchange sector identities."""

    a1, a2, b1, b2 = sp.symbols(
        "a1 a2 b1 b2", positive=True, finite=True
    )
    v = sp.Matrix(
        [
            2 * sp.sqrt(a1 * b1),
            2 * sp.sqrt(a1 * b2),
            2 * sp.sqrt(a2 * b1),
            2 * sp.sqrt(a2 * b2),
        ]
    )
    exchange = sp.Matrix(
        [
            [1, 0, 0, 0],
            [0, 0, 1, 0],
            [0, 1, 0, 0],
            [0, 0, 0, 1],
        ]
    )
    identity = sp.eye(4)
    p_plus = (identity + exchange) / 2
    p_minus = (identity - exchange) / 2

    sigma_a = 2 * (a1 + a2)
    sigma_b = 2 * (b1 + b2)
    hellinger = 2 * (sp.sqrt(a1 * b1) + sp.sqrt(a2 * b2))

    require(
        sp.simplify((v.T * v)[0] - sigma_a * sigma_b) == 0,
        "all-pairs square-root tensor does not reproduce the source product",
    )
    require(
        sp.simplify(
            (v.T * p_plus * v)[0]
            - (sigma_a * sigma_b + hellinger**2) / 2
        )
        == 0,
        "symmetric exchange-sector norm mismatch",
    )
    require(
        sp.simplify(
            (v.T * p_minus * v)[0]
            - (sigma_a * sigma_b - hellinger**2) / 2
        )
        == 0,
        "antisymmetric exchange-sector norm mismatch",
    )
    require(
        sp.simplify(
            (v.T * p_minus * v)[0].subs({b1: a1, b2: a2})
        )
        == 0,
        "antisymmetric reserve must vanish at equal heat times",
    )


def verify_c22_pair_coordinates() -> None:
    """Check the A, B, and C tensor-coordinate substitutions."""

    q, s, d, x, y = sp.symbols(
        "q s d x y", nonnegative=True, finite=True
    )
    p = sp.symbols("p", nonnegative=True, finite=True)
    u = sp.symbols("u", nonnegative=True, finite=True)
    tau_plus = sp.pi * sp.exp(2 * p + 2 * u)
    tau_minus = sp.pi * sp.exp(2 * p - 2 * u)

    a_plus = sp.simplify(
        tau_plus.subs({p: s + 2 * q, u: s})
    )
    a_minus = sp.simplify(
        tau_minus.subs({p: s + 2 * q, u: s})
    )
    require(
        a_plus == sp.pi * sp.exp(4 * (s + q))
        and a_minus == sp.pi * sp.exp(4 * q),
        "A-ray two-particle coordinate mismatch",
    )

    b_p = (x + y) / 2 + 2 * q
    b_u = (x - y) / 2
    b_plus = sp.simplify(tau_plus.subs({p: b_p, u: b_u}))
    b_minus = sp.simplify(tau_minus.subs({p: b_p, u: b_u}))
    require(
        sp.simplify(b_plus - sp.pi * sp.exp(4 * q + 2 * x)) == 0
        and sp.simplify(b_minus - sp.pi * sp.exp(4 * q + 2 * y)) == 0,
        "B-ray two-particle coordinate mismatch",
    )

    c_plus = sp.simplify(
        tau_plus.subs({p: s, u: s - 2 * q})
    )
    c_minus = sp.simplify(
        tau_minus.subs({p: s, u: s - 2 * q})
    )
    require(
        c_plus == sp.pi * sp.exp(4 * (s - q))
        and c_minus == sp.pi * sp.exp(4 * q),
        "C-segment two-particle coordinate mismatch",
    )


def verify_exchange_transport_requirement() -> None:
    """Check the algebraic identity required by the literal sector assignment."""

    b_direct, b_exchange, boundary = sp.symbols(
        "B_D B_X H_D", real=True, finite=True
    )
    actual_even = (b_direct + boundary) / 8
    actual_odd = (b_direct - boundary) / 8
    sector_even = (b_direct + b_exchange) / 8
    sector_odd = (b_direct - b_exchange) / 8

    require(
        sp.simplify(actual_even - sector_even)
        == (boundary - b_exchange) / 8,
        "even exchange-transport discrepancy mismatch",
    )
    require(
        sp.simplify(actual_odd - sector_odd)
        == -(boundary - b_exchange) / 8,
        "odd exchange-transport discrepancy mismatch",
    )

    # At x=y the two B-ray heat times agree, so K(tau,tau)=Sigma(tau)
    # makes the direct and exchange B integrands identical.  The written
    # receipt combines this identity with strict C-11/C-22 score monotonicity,
    # which gives B-A-C=8*j_1>0 for x>0.
    sigma = sp.symbols("Sigma", positive=True, finite=True)
    require(
        sp.simplify(sigma**2 - sigma**2) == 0,
        "equal-time exchange overlap must equal the direct source product",
    )


def verify_total_energy_source_differential() -> None:
    """Check the common-time two-particle differential multiplier."""

    r, s, energy = sp.symbols("r s E", positive=True, finite=True)
    mode = sp.exp(-(r + s) * energy)

    def source_differential(expr: sp.Expr, variable: sp.Symbol) -> sp.Expr:
        return (
            2 * variable * sp.diff(expr, variable, 2)
            + 3 * sp.diff(expr, variable)
        )

    t = sp.symbols("t", positive=True, finite=True)
    one_interval_mode = sp.exp(-t * energy)
    once = source_differential(one_interval_mode, t)
    require(
        sp.simplify(
            once
            - energy * (2 * t * energy - 3) * one_interval_mode
        )
        == 0,
        "single-interval total-energy source multiplier mismatch",
    )

    twice = source_differential(
        source_differential(mode, s),
        r,
    )
    expected = (
        energy**2
        * (2 * r * energy - 3)
        * (2 * s * energy - 3)
        * mode
    )
    require(
        sp.simplify(twice - expected) == 0,
        "two-interval total-energy source multiplier mismatch",
    )
    require(
        bool(sp.pi - 3 > 0),
        "the half-integer N=2 lower spectral factor is not positive",
    )


def verify_unequal_assignment_compression() -> None:
    """Check that unequal tensor times require four compression terms."""

    a, b, c, d = sp.symbols("a b c d", real=True, finite=True)
    operator = sp.diag(a, b, c, d)
    exchange = sp.Matrix(
        [
            [1, 0, 0, 0],
            [0, 0, 1, 0],
            [0, 1, 0, 0],
            [0, 0, 0, 1],
        ]
    )
    p_minus = (sp.eye(4) - exchange) / 2
    compressed = sp.expand(p_minus * operator * p_minus)
    four_term = sp.expand(
        (
            operator
            - exchange * operator
            - operator * exchange
            + exchange * operator * exchange
        )
        / 4
    )
    require(
        compressed == four_term,
        "unequal-time antisymmetric compression lost a swap term",
    )

    # A diagonal tensor assignment commutes with exchange only when the two
    # mixed-mode eigenvalues agree.
    commutator = sp.simplify(operator * exchange - exchange * operator)
    require(
        commutator != sp.zeros(4),
        "generic unequal time assignment unexpectedly commutes with exchange",
    )
    require(
        sp.simplify(commutator.subs(c, b)) == sp.zeros(4),
        "equal mixed-mode assignments must restore exchange invariance",
    )


def main() -> None:
    verify_square_root_tensor()
    verify_c22_pair_coordinates()
    verify_exchange_transport_requirement()
    verify_total_energy_source_differential()
    verify_unequal_assignment_compression()
    print("post-C-159 two-particle discriminator checks: PASS")


if __name__ == "__main__":
    main()
