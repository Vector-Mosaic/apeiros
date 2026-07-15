"""Exact finite checks retained from the RH-NATIVE-017 serial refinement.

The L1/distributional class, origin asymptotics, Poisson legality, and campaign
disposition remain written proofs in the audited receipt. This module checks
only the Gaussian Fourier algebra, scaling, Gamma coefficients, and the
finite-horizon coordinate substitutions. Passing it proves no kernel or
operator sign, no nonfactorwise theta identity, and no Riemann Hypothesis
conclusion.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def self_fourier_and_scaling_checks() -> None:
    """Check the Hermite-Gaussian self-Fourier and dilation formulas."""
    xi = sp.symbols("xi", real=True)
    gaussian_transform = sp.exp(-sp.pi * xi**2)
    transform_u2 = -sp.diff(gaussian_transform, xi, 2) / (4 * sp.pi**2)
    transform_u4 = sp.diff(gaussian_transform, xi, 4) / (16 * sp.pi**4)
    transformed = 2 * sp.pi**2 * transform_u4 - 3 * sp.pi * transform_u2
    target = sp.pi * xi**2 * (2 * sp.pi * xi**2 - 3) * gaussian_transform
    _assert_zero("campaign-017 Hermite Gaussian is self-Fourier", transformed - target)

    u, t = sp.symbols("u t", real=True)
    base = lambda x: sp.pi * x**2 * (2 * sp.pi * x**2 - 3) * sp.exp(-sp.pi * x**2)
    theta_continuation = (
        sp.pi
        * u**2
        * sp.exp(5 * t)
        * (2 * sp.pi * u**2 * sp.exp(4 * t) - 3)
        * sp.exp(-sp.pi * u**2 * sp.exp(4 * t))
    )
    _assert_zero(
        "campaign-017 continuous theta scaling",
        theta_continuation - sp.exp(t) * base(sp.exp(2 * t) * u),
    )


def origin_coefficient_checks() -> None:
    """Check the exact Gamma and diagonal origin constants."""
    theta = sp.symbols("theta", real=True)
    coefficient = (
        4 * theta * sp.gamma(sp.Rational(9, 2))
        - 6 * sp.gamma(sp.Rational(7, 2))
        + 9 * sp.gamma(sp.Rational(5, 2))
    )
    target = 3 * sp.sqrt(sp.pi) * (35 * theta - 6) / 4
    _assert_zero("campaign-017 angular logarithmic coefficient", coefficient - target)
    _assert_zero(
        "campaign-017 diagonal logarithmic coefficient",
        coefficient.subs(theta, sp.Rational(1, 4)) - 33 * sp.sqrt(sp.pi) / 16,
    )

    normalized = sp.simplify(
        sp.Rational(1, 4)
        * sp.Rational(1, 16)
        * sp.Rational(1, 2)
        * coefficient.subs(theta, sp.Rational(1, 4))
        / sp.sqrt(2 * sp.pi)
    )
    _assert_zero(
        "campaign-017 E00 diagonal prefactor",
        normalized - 33 / (2048 * sp.sqrt(2)),
    )

    x = sp.symbols("x", positive=True)
    base = sp.pi * x**2 * (2 * sp.pi * x**2 - 3) * sp.exp(-sp.pi * x**2)
    overlap = sp.integrate(base**2, (x, 0, sp.oo))
    _assert_zero(
        "campaign-017 self-Fourier overlap",
        overlap - 33 * sp.sqrt(2) / 256,
    )


def tail_coordinate_checks() -> None:
    """Check the affine and radial factors in the exact tail substitution."""
    a, c, z, x = sp.symbols("a c z x", real=True)
    u_scale, v_scale = sp.symbols("U V", positive=True)
    total = u_scale + v_scale
    theta = u_scale * v_scale / total**2
    y = total * x

    _assert_zero(
        "campaign-017 product polynomial rescaling",
        (
            4 * u_scale * v_scale * x**2
            - 6 * total * x
            + 9
            - (4 * theta * y**2 - 6 * y + 9)
        ),
    )
    _assert_zero(
        "campaign-017 logarithmic coordinate",
        (sp.log(x) / 2 + a + c)
        - sp.log(sp.exp(2 * (a + c)) * y / total) / 2,
    )
    _assert_zero(
        "campaign-017 source-horizon radial coordinate",
        2 * z - sp.log(sp.exp(2 * z)),
    )


def main() -> None:
    self_fourier_and_scaling_checks()
    origin_coefficient_checks()
    tail_coordinate_checks()
    print(
        "RH-NATIVE-017 exact finite checks passed; no nonfactorwise transform, "
        "kernel sign, Hankel sign, T-001, Stieltjes bridge, or RH conclusion "
        "is certified."
    )


if __name__ == "__main__":
    main()
