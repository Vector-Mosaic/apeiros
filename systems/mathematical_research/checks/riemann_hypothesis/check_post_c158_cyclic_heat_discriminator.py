"""Exact checks for the post-C-158 cyclic-heat discriminator.

The written audit receipt owns the all-order confluence argument and the
analytic tail estimates.  This checker calibrates:

* the theta heat/source differential and both physical-coordinate factors;
* the unequal-modulus C-22 change of variables;
* the common-time determinant Leibniz correction;
* the odd and even lowest-order cyclic sign discriminators;
* the conserved-index Haar Gram versus the all-pairs source product; and
* the exact two-time negative direction against a PSD-remainder repair.

Passing these checks proves no C-22 operator sign, Hankel ladder, Stieltjes
bridge, or Riemann Hypothesis conclusion.
"""

from __future__ import annotations

import sympy as sp
from flint import arb, ctx


def require(condition: bool, message: str) -> None:
    """Raise a stable verification failure instead of relying on ``assert``."""

    if not condition:
        raise RuntimeError(message)


def verify_source_differential() -> None:
    """Check the exact multiplier produced by 2*tau*d^2+3*d."""

    tau, k = sp.symbols("tau k", positive=True)
    gaussian = sp.exp(-tau * k**2)
    source = 2 * tau * sp.diff(gaussian, tau, 2) + 3 * sp.diff(
        gaussian, tau
    )
    expected = k**2 * (2 * tau * k**2 - 3) * gaussian
    require(
        sp.simplify(source - expected) == 0,
        "theta source differential multiplier mismatch",
    )

    theta = sp.symbols("theta", real=True)
    heat_mode = gaussian * sp.exp(sp.I * k * theta)
    heat_identity = sp.diff(heat_mode, tau) - sp.diff(heat_mode, theta, 2)
    require(
        sp.simplify(heat_identity) == 0,
        "circle heat equation convention mismatch",
    )


def verify_physical_normalizations() -> None:
    """Check the C-22 and C-56 coordinate and factor conventions."""

    t, x, n = sp.symbols("t x n", real=True, positive=True)

    tau_c22 = sp.pi * sp.exp(4 * t)
    c_c22 = n**2 * (2 * tau_c22 * n**2 - 3) * sp.exp(-tau_c22 * n**2)
    phi_c22 = (
        sp.pi
        * n**2
        * sp.exp(5 * t)
        * (2 * sp.pi * n**2 * sp.exp(4 * t) - 3)
        * sp.exp(-sp.pi * n**2 * sp.exp(4 * t))
    )
    require(
        sp.simplify(phi_c22 - sp.pi * sp.exp(5 * t) * c_c22) == 0,
        "C-22 component normalization mismatch",
    )

    tau_c56 = sp.pi * sp.exp(2 * x)
    c_c56 = n**2 * (2 * tau_c56 * n**2 - 3) * sp.exp(-tau_c56 * n**2)
    phi_c56 = (
        2
        * sp.pi
        * n**2
        * sp.exp(sp.Rational(5, 2) * x)
        * (2 * sp.pi * n**2 * sp.exp(2 * x) - 3)
        * sp.exp(-sp.pi * n**2 * sp.exp(2 * x))
    )
    require(
        sp.simplify(
            phi_c56 - 2 * sp.pi * sp.exp(sp.Rational(5, 2) * x) * c_c56
        )
        == 0,
        "C-56 component normalization mismatch",
    )
    require(
        sp.simplify(phi_c56.subs(x, 2 * t) - 2 * phi_c22) == 0,
        "C-22/C-56 coordinate conversion mismatch",
    )


def verify_c22_heat_coordinates() -> None:
    """Check the product/ratio rays and the source-product prefactor."""

    p, u, source_mass = sp.symbols("p u A_Phi", real=True, positive=True)
    t_plus = (p + u) / 2
    t_minus = (p - u) / 2
    tau_plus = sp.pi * sp.exp(4 * t_plus)
    tau_minus = sp.pi * sp.exp(4 * t_minus)

    require(
        sp.simplify(tau_plus * tau_minus - sp.pi**2 * sp.exp(4 * p))
        == 0,
        "C-22 heat-time product mismatch",
    )
    require(
        sp.simplify(tau_plus / tau_minus - sp.exp(4 * u)) == 0,
        "C-22 heat-time ratio mismatch",
    )

    s_plus, s_minus = sp.symbols("S_plus S_minus", real=True)
    rho_plus = (
        sp.pi * sp.exp(5 * t_plus) * s_plus / (2 * source_mass)
    )
    rho_minus = (
        sp.pi * sp.exp(5 * t_minus) * s_minus / (2 * source_mass)
    )
    expected = (
        sp.pi**2
        * sp.exp(5 * p)
        * s_plus
        * s_minus
        / (4 * source_mass**2)
    )
    require(
        sp.simplify(rho_plus * rho_minus - expected) == 0,
        "C-22 heat-source product prefactor mismatch",
    )


def verify_common_time_leibniz_term() -> None:
    """Check why differentiating a full determinant is not entrywise."""

    tau = sp.symbols("tau", positive=True)
    f1 = sp.Function("f1")(tau)
    f2 = sp.Function("f2")(tau)
    g1 = sp.Function("g1")(tau)
    g2 = sp.Function("g2")(tau)

    determinant = f1 * g2 - f2 * g1

    def source(expr: sp.Expr) -> sp.Expr:
        return 2 * tau * sp.diff(expr, tau, 2) + 3 * sp.diff(expr, tau)

    entrywise = (
        source(f1) * g2
        - f2 * source(g1)
        + f1 * source(g2)
        - source(f2) * g1
    )
    mixed = 4 * tau * (
        sp.diff(f1, tau) * sp.diff(g2, tau)
        - sp.diff(f2, tau) * sp.diff(g1, tau)
    )
    require(
        sp.simplify(source(determinant) - entrywise - mixed) == 0,
        "common-time determinant mixed Leibniz term mismatch",
    )


def verify_odd_cyclic_discriminator() -> None:
    """Certify the monotone alternating-series gate at tau=pi."""

    pi = arb.pi()
    envelope = (
        arb(32) * pi / (arb(2) * pi - 3) * (-arb(3) * pi).exp()
    )
    require(
        envelope.upper() < arb(1),
        "odd cyclic coefficient-ratio envelope is not below one",
    )

    # The written proof shows that this envelope decreases for tau>=pi.
    # The finite value below is only a calibration of the strict witness.
    value = arb(0)
    for n in range(1, 9):
        nn = arb(n)
        coefficient = (
            nn**2
            * (arb(2) * pi * nn**2 - 3)
            * (-pi * nn**2).exp()
        )
        value += arb(2) * (-1 if n % 2 else 1) * coefficient
    next_n = arb(9)
    omitted = (
        arb(2)
        * next_n**2
        * (arb(2) * pi * next_n**2 - 3)
        * (-pi * next_n**2).exp()
    )
    require(
        (value + arb(0, omitted.upper())).upper() < arb(0),
        "odd cyclic order-one source witness is not strictly negative",
    )


def verify_even_cyclic_discriminator() -> None:
    """Certify nu_0<0<nu_2 for the half-integer source at tau=pi."""

    pi = arb.pi()
    rho = arb(2) * (arb(5) / 3) ** 4 * (-arb(4) * pi).exp()
    require(
        rho.upper() < arb(1) / 100,
        "even half-integer tail-ratio bound failed",
    )

    positive_tail = (
        arb(81)
        * pi
        / 8
        * (-arb(9) * pi / 4).exp()
        / (1 - rho)
    )
    negative_first = (arb(6) - pi) / 8 * (-pi / 4).exp()
    require(
        positive_tail.upper() < negative_first.lower(),
        "even source zeroth moment is not certified negative",
    )

    bracket = (
        arb(81) * (arb(9) * pi - 6)
        - (arb(6) - pi) * (arb(2) * pi).exp()
    )
    require(
        bracket.lower() > arb(0),
        "even source second moment is not certified positive",
    )

    epsilon, nu0, nu2, nu4 = sp.symbols(
        "epsilon nu0 nu2 nu4", real=True
    )
    source_at_epsilon = (
        nu0 - nu2 * epsilon**2 / 2 + nu4 * epsilon**4 / 24
    )
    cyclic = 4 * sp.sin(epsilon / 2) ** 2 * (
        nu0**2 - source_at_epsilon**2
    )
    coefficient = sp.expand(sp.series(cyclic, epsilon, 0, 6).removeO()).coeff(
        epsilon, 4
    )
    require(
        sp.simplify(coefficient - nu0 * nu2) == 0,
        "even double-confluence coefficient mismatch",
    )


def verify_matched_index_obstruction() -> None:
    """Check the all-pairs mismatch and its exact negative direction."""

    a, b, c, d, lam = sp.symbols(
        "a b c d lambda", real=True, positive=True
    )
    u1 = a + b
    u2 = c + d
    q = sp.Matrix([u2, -u1])
    rank_one = sp.Matrix([u1, u2]) * sp.Matrix([u1, u2]).T
    diagonal_gram = sp.Matrix([[a * a + b * b, a * c + b * d],
                               [a * c + b * d, c * c + d * d]])
    quadratic = sp.factor((q.T * (rank_one - lam * diagonal_gram) * q)[0])
    require(
        sp.simplify(quadratic + 2 * lam * (a * d - b * c) ** 2) == 0,
        "matched-index PSD-remainder negative direction mismatch",
    )

    tau = sp.symbols("tau", positive=True)
    ratio = 4 * (8 * tau - 3) / (2 * tau - 3) * sp.exp(-3 * tau)
    require(
        sp.simplify(
            sp.diff(sp.log(ratio), tau)
            + 3
            + 18 / ((2 * tau - 3) * (8 * tau - 3))
        )
        == 0,
        "c_2/c_1 logarithmic derivative mismatch",
    )

    source_product = (a + b) * (c + d)
    matched = a * c + b * d
    cross = a * d + b * c
    require(
        sp.expand(source_product - matched - cross) == 0,
        "two-component all-pairs decomposition mismatch",
    )


def main() -> None:
    """Run the complete post-C-158 exact calibration suite."""

    prior_precision = ctx.prec
    try:
        ctx.prec = max(prior_precision, 160)
        verify_source_differential()
        verify_physical_normalizations()
        verify_c22_heat_coordinates()
        verify_common_time_leibniz_term()
        verify_odd_cyclic_discriminator()
        verify_even_cyclic_discriminator()
        verify_matched_index_obstruction()
    finally:
        ctx.prec = prior_precision
    print(
        "Post-C-158 cyclic-heat discriminator checks passed: source and "
        "coordinate normalizations, determinant Leibniz term, odd/even "
        "cyclic witnesses, matched-index Gram, and PSD-remainder obstruction."
    )
    print(
        "The written receipt owns the analytic all-order scope; no C-22, "
        "Hankel, Stieltjes, or RH sign is certified."
    )


if __name__ == "__main__":
    main()
