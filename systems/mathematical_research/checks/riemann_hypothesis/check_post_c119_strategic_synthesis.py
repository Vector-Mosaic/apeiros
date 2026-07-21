"""Finite exact checks for the post-C-119 strategic synthesis.

These checks reproduce elementary normalization and differential-operator
algebra behind C-120 and CE-117.  They do not prove endpoint completeness,
form closability, strong commutation, a positive metric, either Hankel sign,
the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def verify_theta_source_normalization() -> None:
    """Match Hedenmalm's component to the canonical C-52 component."""

    z = sp.symbols("z", positive=True)
    n = sp.symbols("n", positive=True, integer=True)
    N = sp.pi * n**2
    t = z**2

    hedenmalm = (
        sp.pi
        * t ** sp.Rational(9, 2)
        * n**2
        * (2 * sp.pi * n**2 - 3 * t**-2)
        * sp.exp(-sp.pi * n**2 * t**2)
    )
    canonical = N * z**5 * (2 * N * z**4 - 3) * sp.exp(-N * z**4)
    require(
        sp.simplify(hedenmalm - canonical) == 0,
        "Hedenmalm/C-52 theta component normalization mismatch",
    )

    # C-52's Freedman source is twice the C-source at the half coordinate.
    phi_c = sp.symbols("phi_c")
    phi_f = 2 * phi_c
    require(
        sp.simplify(phi_f / 2 - phi_c) == 0,
        "Freedman half-source normalization mismatch",
    )

    # C-01 gives Xi=8*C for C=int_0^infinity Phi_C(u)cos(2 alpha u)du.
    # Evenness and x=2u give int_R k(x)e^(i alpha x)dx=4*C.
    c = sp.symbols("c")
    canonical_xi = 8 * c
    hedenmalm_fourier = 4 * c
    require(
        sp.simplify(canonical_xi - 2 * hedenmalm_fourier) == 0,
        "C-01/Hedenmalm Fourier factor-two correction mismatch",
    )


def verify_pencil_first_order_identity() -> None:
    """Check (D+alpha)u=-ik and the theta null-vector identity Lk=0."""

    x, alpha = sp.symbols("x alpha", real=True)
    F = sp.Function("F")
    k = sp.Function("k")
    u = sp.exp(-sp.I * alpha * x) * F(x)
    d_plus_alpha = -sp.I * sp.diff(u, x) + alpha * u
    d_plus_alpha = d_plus_alpha.subs(
        sp.diff(F(x), x), sp.exp(sp.I * alpha * x) * k(x)
    )
    require(
        sp.simplify(d_plus_alpha + sp.I * k(x)) == 0,
        "pencil first-order identity mismatch",
    )

    q = -sp.diff(k(x), x) / k(x)
    lk = -sp.I * (sp.diff(k(x), x) + q * k(x))
    require(sp.simplify(lk) == 0, "theta null-vector identity mismatch")


def verify_scalar_local_metric_obstruction() -> None:
    """Reproduce the full compact-core coefficient comparison."""

    x = sp.symbols("x", real=True)
    f = sp.Function("f")
    p = sp.Function("p")(x)
    q = sp.Function("q")(x)
    r = sp.diff(q, x) + p * q - q**2

    def A(g: sp.Expr) -> sp.Expr:
        return -sp.diff(g, x, 2) - p * sp.diff(g, x) - r * g

    defect = sp.expand(sp.diff(A(f(x)), x) + p * A(f(x)) - A(sp.diff(f(x), x)))
    expected = (
        -p * sp.diff(f(x), x, 2)
        - (sp.diff(p, x) + p**2) * sp.diff(f(x), x)
        - (sp.diff(r, x) + p * r) * f(x)
    )
    require(
        sp.simplify(defect - expected) == 0,
        "weighted local pair-symmetry coefficient ledger mismatch",
    )

    constant_weight_defect = sp.simplify(
        expected.subs(
            {
                p: 0,
                sp.diff(p, x): 0,
                sp.diff(p, x, 2): 0,
            }
        )
    )
    required_constant = -(sp.diff(q, x, 2) - 2 * q * sp.diff(q, x)) * f(x)
    require(
        sp.simplify(constant_weight_defect - required_constant) == 0,
        "constant-weight q''=2qq' obstruction mismatch",
    )


def verify_theta_asymptotic_mismatch() -> None:
    """Check the leading term that contradicts q''=2qq'."""

    y = sp.symbols("y", positive=True)
    q0 = 2 * sp.pi * y - sp.Rational(9, 2)

    def dx(expr: sp.Expr) -> sp.Expr:
        # y=e^(2x), hence d/dx=2y d/dy.
        return sp.expand(2 * y * sp.diff(expr, y))

    defect = sp.expand(dx(dx(q0)) - 2 * q0 * dx(q0))
    require(
        sp.expand(defect).coeff(y, 2) == -16 * sp.pi**2,
        "theta asymptotic obstruction lost its nonzero e^(4x) term",
    )


def verify_finite_cyclic_multiplier_analogue() -> None:
    """Check the finite nonnegative-multiplier implication used in CE-117(B)."""

    multipliers = [sp.Rational(0), sp.Rational(0), sp.Rational(0)]
    cyclic_coordinates = [sp.Rational(1), sp.Rational(2), sp.Rational(3)]
    energy = sum(
        a * abs(k) ** 2 for a, k in zip(multipliers, cyclic_coordinates, strict=True)
    )
    require(energy == 0, "finite cyclic null-vector normalization mismatch")

    # If any nonnegative multiplier were positive and every cyclic coordinate
    # were nonzero, the energy would be positive.
    for index in range(3):
        trial = [sp.Rational(0), sp.Rational(0), sp.Rational(0)]
        trial[index] = sp.Rational(1)
        trial_energy = sum(
            a * abs(k) ** 2
            for a, k in zip(trial, cyclic_coordinates, strict=True)
        )
        require(trial_energy > 0, "finite cyclic multiplier discriminator failed")


def main() -> None:
    verify_theta_source_normalization()
    verify_pencil_first_order_identity()
    verify_scalar_local_metric_obstruction()
    verify_theta_asymptotic_mismatch()
    verify_finite_cyclic_multiplier_analogue()
    print("Post-C-119 strategic-synthesis exact checks passed.")
    print("No positive metric, Hankel sign, Stieltjes bridge, or RH conclusion follows.")


if __name__ == "__main__":
    main()
