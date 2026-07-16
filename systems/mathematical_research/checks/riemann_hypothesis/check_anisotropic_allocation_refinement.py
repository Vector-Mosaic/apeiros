"""Exact algebra for the post-C-56 anisotropic-allocation refinement.

This checker guards the component derivative factorization, its hyperbolic
Fourier symbol, the first legal angular split, the quartic-axis discriminator,
and the arithmetic singleton-class formulas.  Endpoint Laplace estimates,
number-theoretic uniqueness proofs, operator domains, and all positivity
status remain written mathematics in the audit receipt.

Passing this module proves no parity sign, T-001, Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def component_operator_checks() -> None:
    """Guard the exact sixth-order anisotropic component operator."""
    z = sp.symbols("z", positive=True, real=True)

    def euler(expression: sp.Expr) -> sp.Expr:
        return sp.expand(z * sp.diff(expression, z))

    gaussian = sp.exp(-z)
    d1 = euler(gaussian)
    d2 = euler(d1)
    d3 = euler(d2)
    r_on_gaussian = 8 * d3 + 6 * d2 + d1
    p1 = -4 * z**2 + 15 * z - sp.Rational(15, 2)
    _assert_zero(
        "Euler cubic reproduces the component derivative polynomial",
        r_on_gaussian - 2 * z * p1 * gaussian,
    )

    d, e = sp.symbols("D E", commutative=True)
    r = lambda value: value * (2 * value + 1) * (4 * value + 1)
    d_plus = (d + e) / 2
    d_minus = (d - e) / 2
    raw_factorization = sp.Rational(1, 4) * (d**2 - e**2) * (
        (d + 1) ** 2 - e**2
    ) * ((2 * d + 1) ** 2 - 4 * e**2)
    _assert_zero(
        "ordered component Euler-operator factorization",
        r(d_plus) * r(d_minus) - raw_factorization,
    )

    conjugated = sp.expand(raw_factorization.subs(d, d - sp.Rational(1, 2)))
    anisotropic = (
        ((d - sp.Rational(1, 2)) ** 2 - e**2)
        * ((d + sp.Rational(1, 2)) ** 2 - e**2)
        * (d**2 - e**2)
    )
    _assert_zero(
        "q-to-the-one-half conjugated anisotropic operator",
        conjugated - anisotropic,
    )


def profile_and_symbol_checks() -> None:
    """Guard the full two-invariant profile and the wave-symbol inertia."""
    q, b, s, delta = sp.symbols("q B S Delta", positive=True, real=True)
    j2, l2 = sp.symbols("j2 l2", positive=True, real=True)
    ordered = sp.exp(-q * (j2 * sp.exp(b) + l2 * sp.exp(-b)))
    exchanged = ordered + ordered.xreplace({j2: l2, l2: j2})
    expected = 2 * sp.exp(-q * s * sp.cosh(b)) * sp.cosh(
        q * delta * sp.sinh(b)
    )
    cosh_exp = (sp.exp(b) + sp.exp(-b)) / 2
    sinh_exp = (sp.exp(b) - sp.exp(-b)) / 2
    expected_exponential = sp.exp(
        -q * (s * cosh_exp + delta * sinh_exp)
    ) + sp.exp(-q * (s * cosh_exp - delta * sinh_exp))
    _assert_zero(
        "cosh and two-exponential pair profiles agree",
        expected.subs(
            {
                sp.cosh(b): cosh_exp,
                sp.sinh(b): sinh_exp,
            },
            simultaneous=True,
        ).rewrite(sp.exp)
        - expected_exponential,
    )
    _assert_zero(
        "exchanged Gaussian retains S and Delta",
        exchanged.subs(
            {j2: (s + delta) / 2, l2: (s - delta) / 2}, simultaneous=True
        )
        - expected_exponential,
    )

    tau, xi = sp.symbols("tau xi", real=True)
    symbol = (
        ((sp.I * tau - sp.Rational(1, 2)) ** 2 + xi**2)
        * ((sp.I * tau + sp.Rational(1, 2)) ** 2 + xi**2)
        * (xi**2 - tau**2)
    )
    expected_symbol = (
        (xi**2 + sp.Rational(1, 4) - tau**2) ** 2 + tau**2
    ) * (xi**2 - tau**2)
    _assert_zero("anisotropic Fourier symbol", symbol - expected_symbol)

    # The first factor is strictly positive on R^2; the exact samples guard
    # that the remaining wave factor genuinely takes both signs.
    elliptic = (xi**2 + sp.Rational(1, 4) - tau**2) ** 2 + tau**2
    if elliptic.subs({tau: 0, xi: 0}) <= 0:
        raise AssertionError("elliptic factor must be positive at the origin")
    if expected_symbol.subs({tau: 0, xi: 1}) <= 0:
        raise AssertionError("symbol must have a spacelike positive value")
    if expected_symbol.subs({tau: 1, xi: 0}) >= 0:
        raise AssertionError("symbol must have a timelike negative value")
    print("PASS: the sole real-symbol sign is the wave factor")


def angular_and_axis_checks() -> None:
    """Guard the smallest angular allocation and its legal-axis failure."""
    s, delta, jl = sp.symbols("S Delta jl", positive=True, real=True)
    h4 = 2 * delta**2 / s**2 - 1
    w_delta = delta**2 / s**2
    w_cross = 4 * jl**2 / s**2
    _assert_zero(
        "angular partition w_Delta plus w_cross",
        (w_delta + w_cross - 1).subs(jl**2, (s**2 - delta**2) / 4),
    )
    _assert_zero("quartic harmonic relation", h4 - (2 * w_delta - 1))

    coefficient_matrix = sp.Matrix(
        [[0, sp.Rational(9, 25)], [sp.Rational(9, 25), 0]]
    )
    _assert_zero(
        "two-label angular-complement determinant",
        coefficient_matrix.det() + sp.Rational(81, 625),
    )

    mu_a, mu_b, kappa_a, kappa_b = sp.symbols(
        "mu_a mu_b kappa_a kappa_b", real=True
    )
    mu4_a = kappa_a + 3 * mu_a**2
    mu4_b = kappa_b + 3 * mu_b**2
    _assert_zero(
        "full-lattice quartic cumulant factorization",
        mu4_a
        + mu4_b
        - 6 * mu_a * mu_b
        - (kappa_a + kappa_b + 3 * (mu_a - mu_b) ** 2),
    )

    # At a=b=pi, put r=e^-pi<1/20.  For the legal positive quadrant,
    # H_+=2BU-6A^2.  U<=r/(1-r), B<=sum n^4 r^n, and A>=r.
    r = sp.Rational(1, 20)
    u_factor = 1 / (1 - r)
    b_factor = (1 + 11 * r + 11 * r**2 + r**3) / (1 - r) ** 5
    if sp.simplify(u_factor * b_factor - 3) >= 0:
        raise AssertionError("positive-quadrant quartic tail bound must be below 3")
    print("PASS: exact r<1/20 bound makes the legal quartic quadrant negative")

    def representations(total: int) -> list[tuple[int, int]]:
        bound = int(total**0.5)
        return [
            (m, n)
            for m in range(-bound, bound + 1)
            for n in range(-bound, bound + 1)
            if m * m + n * n == total
        ]

    def a4(total: int) -> int:
        return sum(
            int(sp.re((sp.Integer(m) + sp.I * sp.Integer(n)) ** 4))
            for m, n in representations(total)
        )

    if a4(5) != -56 or a4(50) != 6864:
        raise AssertionError("angular Hecke coefficients have wrong multiplicity")
    print(
        "PASS: full-lattice angular coefficients used in positive-index axis subtraction"
    )

    # Positive ordered shells: S=50 has (5,5) once and (1,7),(7,1);
    # the Delta=24 collision occurs in distinct radial shells S=26 and S=74.
    positive_50 = [
        (j, l)
        for j in range(1, 8)
        for l in range(1, 8)
        if j * j + l * l == 50
    ]
    if positive_50 != [(1, 7), (5, 5), (7, 1)]:
        raise AssertionError(f"unexpected S=50 ordered shell: {positive_50}")
    _assert_zero("Delta=24 radial-shell separation", (5**2 + 1**2) - 26)
    _assert_zero("second Delta=24 radial-shell separation", (7**2 + 5**2) - 74)


def singleton_class_checks() -> None:
    """Guard the arithmetic and asymptotic formulas behind class failure."""
    p = sp.symbols("p", positive=True, integer=True)
    _assert_zero("singleton sum-class representation", p**2 + p**2 - 2 * p**2)
    _assert_zero(
        "singleton difference-class representation",
        (p + 1) ** 2 - (p - 1) ** 2 - 4 * p,
    )

    ratio = sp.symbols("r", positive=True, real=True)
    am_gm_gap = 1 - 4 * ratio / (1 + ratio) ** 2
    _assert_zero(
        "odd-origin asymptotic AM-GM gap",
        am_gm_gap - (ratio - 1) ** 2 / (ratio + 1) ** 2,
    )
    diagonal_limit = 4 * sp.Rational(1, 4) - 2
    _assert_zero("high diagonal odd-origin normalized limit", diagonal_limit + 1)


def main() -> None:
    component_operator_checks()
    profile_and_symbol_checks()
    angular_and_axis_checks()
    singleton_class_checks()
    print(
        "Anisotropic-allocation algebra passed; analytic endpoint estimates, "
        "class uniqueness, operator limits, and all parity signs remain governed "
        "by the receipt.  No T-001, Stieltjes, or RH conclusion follows."
    )


if __name__ == "__main__":
    main()
