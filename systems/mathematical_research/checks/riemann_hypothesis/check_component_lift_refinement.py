"""Exact finite algebra for the post-C-55 component-lift refinement.

This checker guards the Freedman-coordinate theta scaling, derivative
polynomials, Mellin/Fourier factors, the algebraic symmetric-horizon boundary-
correction identity, component-pair multiplicities and origin gates, and the smallest
anisotropic representation-number collisions.

The L1 convergence estimates, strong-Hankel divergence argument, regulator
limit, and all operator-domain statements remain written mathematics in the
audit receipt.  Passing this module proves no parity sign, T-001, Stieltjes
bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def theta_component_checks() -> None:
    """Guard the unique odd-dyadic labels and source derivative recurrence."""
    x = sp.symbols("x", real=True)
    n = sp.symbols("n", positive=True, real=True)
    pi = sp.pi

    def phi(index: sp.Expr, argument: sp.Expr) -> sp.Expr:
        z = pi * index**2 * sp.exp(2 * argument)
        return (
            2
            * pi
            * index**2
            * sp.exp(sp.Rational(5, 2) * argument)
            * (2 * z - 3)
            * sp.exp(-z)
        )

    _assert_zero(
        "Freedman theta component translation scaling",
        phi(n, x) - n ** (-sp.Rational(1, 2)) * phi(1, x + sp.log(n)),
    )

    o = sp.symbols("o", positive=True, real=True)
    dilation = sp.symbols("d", positive=True, real=True)
    _assert_zero(
        "odd-dyadic component scaling",
        dilation ** (-sp.Rational(1, 2))
        * phi(o, x + sp.log(dilation))
        - phi(dilation * o, x),
    )

    z = sp.symbols("z", positive=True, real=True)
    p0 = 2 * z - 3

    def derivative_step(poly: sp.Expr) -> sp.Expr:
        return sp.expand(
            sp.Rational(5, 2) * poly + 2 * z * (sp.diff(poly, z) - poly)
        )

    p1 = derivative_step(p0)
    expected_p1 = -4 * z**2 + 15 * z - sp.Rational(15, 2)
    _assert_zero("first source derivative polynomial", p1 - expected_p1)

    prefactor = 2 * pi * n**2 * sp.exp(sp.Rational(5, 2) * x)
    z_x = pi * n**2 * sp.exp(2 * x)
    direct_derivative = sp.diff(prefactor * p0.subs(z, z_x) * sp.exp(-z_x), x)
    recurrent_derivative = (
        prefactor * p1.subs(z, z_x) * sp.exp(-z_x)
    )
    _assert_zero(
        "source derivative recurrence agrees with differentiation",
        direct_derivative - recurrent_derivative,
    )


def mellin_fourier_checks() -> None:
    """Guard the no-2pi transform and logarithmic derivative factor."""
    xi = sp.symbols("xi", real=True)
    n = sp.symbols("n", positive=True, real=True)
    gamma_factor = sp.gamma(sp.Rational(5, 4) - sp.I * xi / 2)
    mellin_integral = (
        2 * (sp.Rational(5, 4) - sp.I * xi / 2) * gamma_factor
        - 3 * gamma_factor
    )
    _assert_zero(
        "component Mellin gamma recurrence",
        mellin_integral - (-sp.Rational(1, 2) - sp.I * xi) * gamma_factor,
    )
    c_xi = (
        (-sp.Rational(1, 2) - sp.I * xi)
        * gamma_factor
        * sp.pi ** (-sp.Rational(1, 4) + sp.I * xi / 2)
    )
    g_n = n ** (-sp.Rational(1, 2) + sp.I * xi) * c_xi
    expected_zero = -sp.gamma(sp.Rational(5, 4)) / (2 * sp.pi ** sp.Rational(1, 4))
    _assert_zero("component Fourier zero mode", g_n.subs({xi: 0, n: 1}) - expected_zero)

    d_n = sp.I * sp.diff(g_n, xi)
    d_1 = sp.I * sp.diff(c_xi, xi)
    expected_d_n = n ** (-sp.Rational(1, 2) + sp.I * xi) * (
        d_1 - sp.log(n) * c_xi
    )
    _assert_zero("component derivative-transform scaling", d_n - expected_d_n)

    # This exponent is the exact source of the raw real-frequency divergence:
    # at xi=0 the component magnitude is a nonzero constant times n^(-1/2).
    _assert_zero(
        "zero-mode power is minus one half",
        sp.re(-sp.Rational(1, 2) + sp.I * xi) + sp.Rational(1, 2),
    )


def horizon_and_pair_checks() -> None:
    """Guard the regulator correction, pair multiplicity, and origin gates."""
    alpha = sp.symbols("alpha", positive=True, real=True)
    chi_x, chi_shift = sp.symbols("chi_x chi_shift", real=True)
    phi_x, phi_shift = sp.symbols("phi_x phi_shift", real=True)
    g = phi_x - alpha * phi_shift
    direct = chi_x * phi_x - alpha * chi_shift * phi_shift
    corrected = chi_x * g - alpha * (chi_shift - chi_x) * phi_shift
    _assert_zero("symmetric-horizon two-cell boundary correction", direct - corrected)

    k_ll, k_lm, k_ml, k_mm = sp.symbols("K_ll K_lm K_ml K_mm")
    sym_lm = (k_lm + k_ml) / 2
    ordered = k_ll + k_lm + k_ml + k_mm
    unordered = k_ll + 2 * sym_lm + k_mm
    _assert_zero("diagonal-once off-diagonal-twice multiplicity", ordered - unordered)

    l_00, a_o, a_p = sp.symbols("L_00 a_o a_p", real=True)
    even_origin = l_00 - l_00
    odd_origin = l_00 + l_00 - 2 * a_o * a_p
    integral_pp = sp.symbols("I_op", real=True)
    _assert_zero("even component-package origin gate", even_origin)
    _assert_zero(
        "odd component-package origin gate",
        odd_origin.subs(l_00, 2 * integral_pp)
        - (4 * integral_pp - 2 * a_o * a_p),
    )


def anisotropic_collision_checks() -> None:
    """Guard the first failures of scalar-invariant individual-pair profiles."""
    b, q, s, d = sp.symbols("B q S D", real=True)
    pair = 2 * sp.exp(-q * s * sp.cosh(b)) * sp.cosh(q * d * sp.sinh(b))
    expected_second = 2 * q * (d**2 * q - s) * sp.exp(-q * s)
    _assert_zero(
        "anisotropic symmetrized pair second derivative",
        sp.diff(pair, b, 2).subs(b, 0) - expected_second,
    )

    _assert_zero("sum collision 1^2+7^2 versus 5^2+5^2", 1**2 + 7**2 - 2 * 5**2)
    if (7**2 - 1**2) ** 2 == (5**2 - 5**2) ** 2:
        raise AssertionError("sum collision must retain distinct squared differences")
    print("PASS: an individual S-only pair profile loses the Delta coordinate")

    p1 = lambda value: -4 * value**2 + 15 * value - sp.Rational(15, 2)
    derivative_collision = 49 * p1(q) * p1(49 * q) - 625 * p1(25 * q) ** 2
    expected_collision = -432 * (
        9037888 * q**4
        - 2696000 * q**3
        + 248280 * q**2
        - 7500 * q
        + 75
    )
    _assert_zero(
        "sum collision retains distinct derivative-product profiles",
        derivative_collision - expected_collision,
    )
    if sp.Poly(derivative_collision, q).is_zero:
        raise AssertionError("derivative collision discriminator must be nonzero")
    print("PASS: multiplicity-only sum-class profile cannot replace both pairs")

    _assert_zero("difference collision 5^2-1^2 versus 7^2-5^2", 5**2 - 1**2 - (7**2 - 5**2))
    if 5**2 + 1**2 == 7**2 + 5**2:
        raise AssertionError("difference collision must retain distinct sums")
    print("PASS: an individual Delta-only pair profile loses the S coordinate")

    trigamma = sp.polygamma(1, sp.Rational(5, 4))
    alpha = 1 / sp.sqrt(2)
    c = sp.log(2)
    b_constant = 4 - trigamma / 4 - alpha * c**2 / (1 - alpha) ** 2
    positive_remainder = trigamma / 4 + (4 + 3 * sp.sqrt(2)) * c**2
    _assert_zero("cross-Bezoutian origin remainder", 4 - b_constant - positive_remainder)
    if sp.N(positive_remainder, 40) <= 0:
        raise AssertionError("cross-Bezoutian origin remainder must be positive")
    print("PASS: naive cross-Bezoutian cutoffs have positive divergent coefficient")


def main() -> None:
    theta_component_checks()
    mellin_fourier_checks()
    horizon_and_pair_checks()
    anisotropic_collision_checks()
    print(
        "Component-lift finite algebra passed; convergence and divergence "
        "topologies remain governed by the receipt, and no parity positivity, "
        "T-001, Stieltjes bridge, or RH follows."
    )


if __name__ == "__main__":
    main()
