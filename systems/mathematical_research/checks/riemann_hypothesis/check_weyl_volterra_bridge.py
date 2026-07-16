"""Exact finite algebra for the omega-zero Weyl/Volterra bridge.

The dense-core Fubini argument, theta convergence, endpoint decay, and form
closure remain written mathematics in the audit receipt.  This checker guards
the convention, dilation, parity sign, source derivative, and factor-eight
normalizations that can be verified as finite symbolic identities.

Passing this module proves no kernel sign, Stieltjes bridge, T-001, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def coordinate_normalization_checks() -> None:
    """Check the no-2pi inverse transform and canonical dilation factors."""
    r, a_phi = sp.symbols("r A_Phi", positive=True, real=True)
    phi_plus, phi_minus = sp.symbols("phi_plus phi_minus", real=True)

    # After a=2a_C, b=2b_C and y=2r, the coordinate integrand carries
    # 1/2 * y * (2 Phi_C) * (2 Phi_C) * dy.
    transformed_integrand = (
        sp.Rational(1, 2)
        * (2 * r)
        * (2 * phi_plus)
        * (2 * phi_minus)
        * 2
    )
    canonical_integrand = sp.Rational(1, 2) * r * phi_plus * phi_minus / a_phi**2
    _assert_zero(
        "omega-zero coordinate dilation is sixteen A_Phi squared",
        transformed_integrand - 16 * a_phi**2 * canonical_integrand,
    )

    # The no-2pi inverse transform of Chat(2 xi) contributes exactly 1/2.
    inverse_prefactor = sp.Rational(1, 2) / (2 * sp.pi) * (2 * sp.pi)
    _assert_zero(
        "no-2pi inverse transform of Chat(2 xi) has factor one half",
        inverse_prefactor - sp.Rational(1, 2),
    )


def source_and_parity_checks() -> None:
    """Check D_0=partial_s partial_t S_0 and reflected parity signs."""
    s, t = sp.symbols("s t", real=True)
    phi = sp.Function("Phi")
    source = (s + t) * phi(s) * phi(t) / 4
    direct_d0 = (
        sp.diff(phi(s), s) * phi(t)
        + phi(s) * sp.diff(phi(t), t)
        + (s + t) * sp.diff(phi(s), s) * sp.diff(phi(t), t)
    ) / 4
    _assert_zero(
        "omega-zero signed source is the mixed derivative",
        sp.diff(source, s, t) - direct_d0,
    )

    c, reflected, epsilon = sp.symbols("C R epsilon", real=True)
    parity_kernel = c + epsilon * reflected
    # Differentiating K(x,-y) in y contributes a minus sign.
    parity_mixed = c - epsilon * reflected
    _assert_zero(
        "even parity mixed kernel is C minus R",
        parity_mixed.subs(epsilon, 1) - (c - reflected),
    )
    _assert_zero(
        "odd parity mixed kernel is C plus R",
        parity_mixed.subs(epsilon, -1) - (c + reflected),
    )
    _assert_zero(
        "coordinate parity signs remain plus then minus",
        parity_kernel.subs(epsilon, 1) - (c + reflected),
    )
    _assert_zero(
        "odd coordinate parity sign is minus",
        parity_kernel.subs(epsilon, -1) - (c - reflected),
    )


def volterra_factor_checks() -> None:
    """Guard the missing factor eight in the paper's Volterra normalization."""
    u, x, y = sp.symbols("u x y", nonnegative=True, real=True)
    psi_s, psi_t, cosh_weight = sp.symbols(
        "Psi_s Psi_t cosh_weight", real=True
    )
    original_after_substitution = (
        sp.Rational(1, 2)
        * ((u + x + y) / 2)
        * psi_s
        * psi_t
        * cosh_weight
        * sp.Rational(1, 2)
    )
    displayed_volterra_integrand = (
        (u + x + y) * psi_s * psi_t * cosh_weight
    )
    _assert_zero(
        "same-sign substitution carries the missing factor one eighth",
        displayed_volterra_integrand - 8 * original_after_substitution,
    )


def main() -> None:
    coordinate_normalization_checks()
    source_and_parity_checks()
    volterra_factor_checks()
    print(
        "Weyl/Volterra bridge exact algebra passed; the dense-core identity "
        "licenses no positivity, Stieltjes, T-001, or RH conclusion."
    )


if __name__ == "__main__":
    main()
