"""Rigorous theta Jensen-backstep obstruction at degree three.

The written C-100 derivation defines

    gamma_n = n! [x^n]h(x) = u_n / (1/2)_n,
    r_n = gamma_n / gamma_(n+1),

and the diagonal backstep B_n(X^j)=r_(n+j)X^j.  Coefficientwise,
B_n J_(d,n+1)=J_(d,n).  If every actual-theta ratio tail were a
Polya--Schur multiplier sequence, those backsteps would propagate the known
fixed-degree eventual Jensen hyperbolicity to every shift.

This checker reuses C-90's rigorous Arb theta-moment enclosures and certifies
that the first multiplier-test cubic R_(3,0) has negative discriminant.  It
also checks the exact degree-two discriminant algebra for the positive theta
dilation average; strict Cauchy--Schwarz supplies the written negative sign.
It also checks C-101's finite score-matrix collapse and shift congruence.
It therefore excludes only the universal diagonal ratio-tail multiplier and
scalar dilation-average mechanisms.  C-101's congruence is not a matrix
stability-preserver theorem and does not recover its missing j=0 boundary.
The checker proves no weaker preservation on the special Jensen family,
either Hankel sign, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp
from flint import arb

from check_c90_mellin_loewner_obstruction import moment_ball


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def verify_backstep_normalization() -> None:
    """Check representative exact coefficientwise backstep algebra."""

    x = sp.symbols("x")
    degree = 7
    gamma = sp.symbols(f"g0:{degree + 2}", nonzero=True)
    j_next = sum(
        sp.binomial(degree, j) * gamma[j + 1] * x**j
        for j in range(degree + 1)
    )
    stepped = sum(
        sp.Poly(j_next, x).nth(j) * gamma[j] / gamma[j + 1] * x**j
        for j in range(degree + 1)
    )
    expected = sum(
        sp.binomial(degree, j) * gamma[j] * x**j
        for j in range(degree + 1)
    )
    require(sp.cancel(stepped - expected) == 0, "Jensen backstep mismatch")
    print("representative exact Jensen backstep normalization verified")


def verify_dilation_average_discriminant() -> None:
    """Check the exact CE-092 degree-two discriminant reduction."""

    x = sp.symbols("x")
    u0, u1, u2 = sp.symbols("u0 u1 u2", positive=True)
    image = u0 + 2 * u1 * x + u2 * x**2
    discriminant = sp.discriminant(image, x)
    require(
        sp.expand(discriminant - 4 * (u1**2 - u0 * u2)) == 0,
        "theta dilation-average discriminant mismatch",
    )
    print("exact CE-092 dilation-average discriminant reduction verified")


def verify_score_matrix_shift_congruence() -> None:
    """Check C-101's exact two-component collapse and shift algebra."""

    j = sp.symbols("j", integer=True, nonnegative=True)
    gamma, q = sp.symbols("gamma q", nonnegative=True)

    def p(index: sp.Expr) -> sp.Matrix:
        return sp.Matrix([[1, 0], [2 * index, 1]])

    diagonal = sp.diag(gamma, q)
    matrix_moment = p(j) * diagonal * p(j).T
    expected = sp.Matrix(
        [[gamma, 2 * j * gamma], [2 * j * gamma, q + 4 * j**2 * gamma]]
    )
    require(
        all(sp.expand(entry) == 0 for entry in matrix_moment - expected),
        "theta score-matrix collapse mismatch",
    )

    shift = sp.Matrix([[1, 0], [-2, 1]])
    shifted = shift * (p(j + 1) * diagonal * p(j + 1).T) * shift.T
    require(
        all(sp.expand(entry) == 0 for entry in shifted - matrix_moment),
        "theta score-matrix shift congruence mismatch",
    )
    print("exact C-101 theta score-matrix collapse and shift verified")


def certify_ratio_symbol_obstruction() -> None:
    """Certify that the actual-theta R_(3,0) cubic is nonhyperbolic."""

    moments = {s: moment_ball(s, 0)[0] for s in (0, 2, 4, 6, 8)}
    for s, value in moments.items():
        require(value.lower() > 0, f"U({s}) is not certified positive")

    ratios = [
        arb(2 * n + 1) * moments[2 * n] / (2 * moments[2 * n + 2])
        for n in range(4)
    ]
    for n, value in enumerate(ratios):
        print(f"r_{n} = {value}")

    # R_(3,0)(X)=D+C X+B X^2+A X^3.  The standard cubic
    # discriminant is positive exactly for three distinct real roots,
    # zero for a repeated root, and negative for one real root plus a
    # nonreal conjugate pair.
    a = ratios[3]
    b = 3 * ratios[2]
    c = 3 * ratios[1]
    d = ratios[0]
    discriminant = (
        18 * a * b * c * d
        - 4 * b**3 * d
        + b**2 * c**2
        - 4 * a * c**3
        - 27 * a**2 * d**2
    )
    print(f"Delta(R_(3,0)) = {discriminant}")
    print(f"Delta upper endpoint = {discriminant.upper()}")
    require(
        discriminant.upper() < 0,
        "R_(3,0) discriminant is not certified negative",
    )
    print(
        "RIGOROUS SCOPED RESULT: the actual-theta diagonal coefficient-ratio "
        "tail is not a universal multiplier sequence."
    )


def main() -> None:
    verify_backstep_normalization()
    verify_dilation_average_discriminant()
    verify_score_matrix_shift_congruence()
    certify_ratio_symbol_obstruction()
    print(
        "No boundary-complete matrix stability backstep, Hankel sign, "
        "Stieltjes property, or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
