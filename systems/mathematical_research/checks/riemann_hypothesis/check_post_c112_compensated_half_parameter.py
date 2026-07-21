"""Exact checks for C-113's compensated-source and half-parameter ledger.

This checker verifies finite symbolic identities and rigorous ball enclosures:

* the critical-gauge source and cumulative constant;
* the first-prime sign change used by CE-107;
* the generic finite-data counterexample transform;
* the theta-one/theta-two coefficient and convolution-square factors; and
* the sharp finite-source transform and its easy ``c > 1/2`` boundary.

It does not prove UCHE for ``0 < c <= 1/2``, ST2, either Hankel sign, the
Stieltjes bridge, or RH.
"""

from __future__ import annotations

from flint import acb, arb, ctx
import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def verify_critical_gauge_algebra() -> None:
    """Check the critical density, cumulative, and compensated derivative."""

    x, r = sp.symbols("x r", positive=True)
    q_continuous = 4 * x * (
        sp.exp(-5 * x / 2) / (1 - sp.exp(-2 * x)) - sp.exp(x / 2)
    )
    critical = sp.simplify(sp.exp(-x / 2) * q_continuous)
    expected = 4 * x * (sp.exp(-3 * x) / (1 - sp.exp(-2 * x)) - 1)
    require(sp.simplify(critical - expected) == 0, "critical density mismatch")

    # The nontrivial model K(x)=x exp(-rho x), q(x)=2 exp(-rho x)
    # satisfies xK=q*K.  Its transforms check both the minus derivative and
    # the critical half-shift without comparing an expression to itself.
    rho = sp.symbols("rho", positive=True)
    k_hat = 1 / (r + rho) ** 2
    q_hat = 2 / (r + rho)
    require(
        sp.simplify(-sp.diff(k_hat, r) - q_hat * k_hat) == 0,
        "Volterra transform sign mismatch",
    )
    shifted_k_hat = k_hat.subs(r, r + sp.Rational(1, 2))
    shifted_q_hat = q_hat.subs(r, r + sp.Rational(1, 2))
    require(
        sp.simplify(-sp.diff(shifted_k_hat, r) - shifted_q_hat * shifted_k_hat)
        == 0,
        "critical-gauge Volterra shift mismatch",
    )


def verify_constant_and_first_prime_sign() -> None:
    """Certify C and both one-sided first-prime cumulative values."""

    ctx.prec = 256
    half = arb(1) / 2
    log_two = -half.log()
    odd_dilog_tail = (
        (half.polylog(2) - (-half).polylog(2)) / 2 - half
    )
    odd_log_tail = half.atanh() - half
    g_log_two = (
        arb.pi() ** 2 / 8
        - 1
        - odd_dilog_tail
        - log_two * odd_log_tail
    )
    q_minus = -2 * log_two**2 + 4 * g_log_two
    q_plus = q_minus + 2 * log_two**2

    euler = arb.const_euler()
    gamma_one = acb.stieltjes(1).real
    constant = arb.pi() ** 2 / 2 - 4 - 4 * euler**2 - 8 * gamma_one

    require(q_minus < arb("-0.2241189"), "Q(log 2-) upper sign failed")
    require(q_minus > arb("-0.2241190"), "Q(log 2-) lower sign failed")
    require(q_plus > arb("0.7367870"), "Q(log 2+) lower sign failed")
    require(q_plus < arb("0.7367871"), "Q(log 2+) upper sign failed")
    require(constant > 0, "critical cumulative constant must be positive")
    require(constant < 1, "critical cumulative constant upper bound failed")
    require(q_minus - constant < 0, "R(log 2-) must be negative")
    require(q_plus - constant > 0, "R(log 2+) must be positive")


def verify_generic_finite_data_counterexample() -> None:
    """Check a positive-location CE-107 source, its mass, tail, and pole."""

    z, x = sp.symbols("z x")
    b, gap, C, a, w = sp.symbols("b gap C a w", positive=True)
    d = b + gap
    B = d**2 * (C - 2 / b - w)
    f_hat = 4 * sp.pi**2 * (z + b) ** -2 * sp.exp(
        B / (z + d) + (w / a) * sp.exp(-a * z)
    )
    mu_hat = 2 / (z + b) + B / (z + d) ** 2 + w * sp.exp(-a * z)
    require(
        sp.simplify(-sp.diff(sp.log(f_hat), z) - mu_hat) == 0,
        "generic signed-source solution transform mismatch",
    )
    require(
        sp.simplify(2 / b + B / d**2 + w - C) == 0,
        "generic signed-source total mass mismatch",
    )
    density = 2 * sp.exp(-b * x) + B * x * sp.exp(-d * x)
    require(
        sp.limit(density, x, 0, dir="+") == 2,
        "generic source origin density mismatch",
    )
    centered_tail = (
        -2 * sp.exp(-b * x) / b
        - B * sp.exp(-d * x) * (1 + d * x) / d**2
    )
    require(
        sp.limit(centered_tail, x, sp.oo) == 0,
        "generic source centered cumulative must decay",
    )
    require(
        sp.limit(z**2 * f_hat, z, sp.oo) == 4 * sp.pi**2,
        "generic source origin normalization mismatch",
    )
    pole_coefficient = sp.simplify(sp.limit((z + b) ** 2 * f_hat, z, -b))
    expected_pole_coefficient = 4 * sp.pi**2 * sp.exp(
        B / gap + (w / a) * sp.exp(a * b)
    )
    require(
        sp.simplify(pole_coefficient - expected_pole_coefficient) == 0,
        "generic source double-pole coefficient mismatch",
    )
    require(
        expected_pole_coefficient.is_positive is True,
        "generic source double pole must persist",
    )
    sample_B = B.subs(
        {
            b: sp.Rational(1, 4),
            gap: sp.Rational(3, 4),
            C: sp.Rational(1, 5),
            w: sp.Rational(1, 10),
        }
    )
    require(sample_B < 0, "CE-107 B must not be assumed positive")


def verify_half_parameter_factorization() -> None:
    """Check xi splitting, first coefficients, and the convolution square."""

    s, z = sp.symbols("s z")
    zeta_log_derivative = sp.symbols("zeta_log_derivative")
    psi_half = sp.symbols("psi_half")
    completed_xi_log = (
        -2 / s
        - 2 / (s - 1)
        + sp.log(sp.pi)
        - psi_half
        - 2 * zeta_log_derivative
    )
    # psi(1+s/2)=psi(s/2)+2/s.
    gamma_log = sp.log(sp.pi) - (psi_half + 2 / s)
    arithmetic_log = 2 * (-zeta_log_derivative - 1 / (s - 1))
    require(
        sp.simplify(completed_xi_log - gamma_log - arithmetic_log) == 0,
        "half-parameter xi factorization mismatch",
    )

    lp, lq = sp.symbols("lp lq", positive=True)
    theta_one = sp.series(sp.exp(2 * lp * z / (1 - z)), z, 0, 3).removeO()
    one_p = sp.expand(theta_one).coeff(z, 1)
    one_p2 = sp.expand(theta_one).coeff(z, 2)
    require(one_p == 2 * lp, "lambda_1(p) mismatch")
    require(one_p2 == 2 * lp + 2 * lp**2, "lambda_1(p^2) mismatch")

    theta_two_p = sp.expand(2 * one_p)
    theta_two_p2 = sp.expand(2 * one_p2 + one_p**2)
    theta_two_pq = sp.expand(2 * (4 * lp * lq) + 2 * (2 * lp) * (2 * lq))
    require(theta_two_p == 4 * lp, "Dirichlet square lambda_2(p) mismatch")
    require(
        theta_two_p2 == 4 * lp + 8 * lp**2,
        "Dirichlet square lambda_2(p^2) mismatch",
    )
    require(theta_two_pq == 16 * lp * lq, "Dirichlet square lambda_2(pq) mismatch")

    x = sp.symbols("x", positive=True)
    origin_convolution = sp.integrate((2 * sp.pi) ** 2, (z, 0, x))
    require(
        sp.simplify(origin_convolution - 4 * sp.pi**2 * x) == 0,
        "K_1 convolution-square origin mismatch",
    )


def verify_finite_source_transform() -> None:
    """Check every factor in the sharp prime-minus-continuum cutoff."""

    s, T = sp.symbols("s T", positive=True)
    r = s - sp.Rational(1, 2)
    n = sp.symbols("n", positive=True)
    atom_transform = sp.simplify(
        2 * sp.symbols("Lambda") / sp.sqrt(n) * sp.exp(-r * sp.log(n))
    )
    require(
        sp.simplify(atom_transform - 2 * sp.symbols("Lambda") / n**s) == 0,
        "finite-source atom transform mismatch",
    )

    x = sp.symbols("x", nonnegative=True)
    continuum = sp.integrate(-2 * sp.exp(x / 2) * sp.exp(-r * x), (x, 0, T))
    expected = -2 * sp.integrate(sp.Symbol("u") ** (-s), (sp.Symbol("u"), 1, sp.exp(T)))
    require(
        sp.simplify(continuum - expected) == 0,
        "finite-source continuum transform mismatch",
    )

    c = sp.symbols("c", positive=True)
    sigma = sp.Rational(1, 2) + c
    hard_range = sp.solve_univariate_inequality(
        sigma <= 1, c, relational=False
    ).intersect(sp.Interval.open(0, sp.oo))
    require(
        hard_range == sp.Interval.Lopen(0, sp.Rational(1, 2)),
        "UCHE difficult parameter range mismatch",
    )


def main() -> None:
    verify_critical_gauge_algebra()
    verify_constant_and_first_prime_sign()
    verify_generic_finite_data_counterexample()
    verify_half_parameter_factorization()
    verify_finite_source_transform()
    print("Post-C-112 compensated half-parameter exact checks passed.")


if __name__ == "__main__":
    main()
