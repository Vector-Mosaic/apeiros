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
It also checks C-101's finite score-matrix collapse and shift congruence and
C-102's exact principal congruence and boundary-complete raising identity.
The latter has its own degree-two universal-preserver obstruction.
It therefore excludes only the universal diagonal ratio-tail multiplier,
scalar dilation-average, and canonical universal boundary-preserver
mechanisms.  C-101's congruence is not a matrix stability-preserver theorem.
C-102 repairs the j=0 boundary algebraically, but CE-093 excludes its
canonical universal real-stability interpretations.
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


def verify_boundary_complete_score_action() -> None:
    """Check both of C-102's exact fixed-degree boundary completions."""

    x = sp.symbols("x")
    degree = 5
    gamma = sp.symbols(f"g0:{degree + 2}", positive=True)
    q = sp.symbols(f"q0:{degree + 2}", positive=True)
    shift = sp.Matrix([[1, 0], [-2, 1]])
    shift_inverse = shift.inv()

    def p(index: int) -> sp.Matrix:
        return sp.Matrix([[1, 0], [2 * index, 1]])

    # Principal coefficientwise congruence.  Write the positive square-root
    # ratios as a and b, so the current diagonal is obtained from the next
    # diagonal by H diag(g,q) H^T.
    symbolic_j = sp.symbols("j", integer=True, nonnegative=True)
    a, b, next_gamma, next_q = sp.symbols(
        "a b next_gamma next_q", positive=True
    )
    symbolic_p = sp.Matrix([[1, 0], [2 * symbolic_j, 1]])
    h = sp.diag(a, b)
    principal_action = symbolic_p * h * symbolic_p.inv()
    next_coefficient = (
        symbolic_p * sp.diag(next_gamma, next_q) * symbolic_p.T
    )
    current_coefficient = (
        symbolic_p
        * sp.diag(a**2 * next_gamma, b**2 * next_q)
        * symbolic_p.T
    )
    principal_reconstruction = (
        principal_action * next_coefficient * principal_action.T
    )
    require(
        all(
            sp.expand(entry) == 0
            for entry in principal_reconstruction - current_coefficient
        ),
        "theta score-matrix principal congruence mismatch",
    )

    z0, z1, z2 = sp.symbols("z0 z1 z2")
    symmetric_state = sp.Matrix([[z0, z1], [z1, z2]])
    induced_state = (
        principal_action * symmetric_state * principal_action.T
    )
    require(
        sp.expand(induced_state[0, 0] - a**2 * z0) == 0,
        "principal congruence does not recover the scalar ratio coordinate",
    )

    def matrix_lift(offset: int) -> sp.Matrix:
        total = sp.zeros(2)
        for j in range(degree + 1):
            total += (
                sp.binomial(degree, j)
                * p(j)
                * sp.diag(gamma[offset + j], q[offset + j])
                * p(j).T
                * x**j
            )
        return total

    def raising(poly: sp.Expr) -> sp.Expr:
        result = 0
        expanded = sp.Poly(sp.expand(poly), x)
        for j in range(degree):
            result += (
                expanded.nth(j)
                * sp.Rational(degree - j, j + 1)
                * x ** (j + 1)
            )
        return sp.expand(result)

    current = matrix_lift(0)
    following = matrix_lift(1)
    raised = following.applyfunc(raising)
    boundary = sp.diag(gamma[0], q[0])
    reconstructed = boundary + shift_inverse * raised * shift_inverse.T
    require(
        all(sp.expand(entry) == 0 for entry in current - reconstructed),
        "theta score-matrix boundary completion mismatch",
    )

    first_compression = sp.expand(current[0, 0])
    scalar_reconstruction = sp.expand(
        gamma[0] + raising(following[0, 0])
    )
    require(
        sp.expand(first_compression - scalar_reconstruction) == 0,
        "boundary action does not recover the scalar Jensen backstep",
    )
    print("exact C-102 principal and boundary-complete score actions verified")


def certify_boundary_preserver_obstruction() -> None:
    """Certify CE-093's smallest canonical boundary-action witness."""

    x, r = sp.symbols("x r", real=True)
    input_polynomial = (1 + x) ** 2
    # For d=2, I_d(X^j)=(2-j)X^(j+1)/(j+1).
    raised = 2 * x + x**2
    output_polynomial = sp.expand(r * input_polynomial.subs(x, 0) + raised)
    discriminant = sp.factor(sp.discriminant(output_polynomial, x))
    require(
        sp.expand(discriminant - 4 * (1 - r)) == 0,
        "boundary discriminant mismatch",
    )

    moment0 = moment_ball(0, 0)[0]
    moment2 = moment_ball(2, 0)[0]
    r0 = moment0 / (2 * moment2)
    require(r0.lower() > 1, "r_0 is not certified above one")
    print(f"boundary-action r_0 = {r0}")
    print("exact d=2 boundary discriminant = 4(1-r_0) < 0")
    print(
        "RIGOROUS SCOPED RESULT: the canonical C-102 shift-boundary "
        "completion is not a universal real-stability preserver."
    )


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
    verify_boundary_complete_score_action()
    certify_boundary_preserver_obstruction()
    certify_ratio_symbol_obstruction()
    print(
        "No invariant theta-specific matrix stability cone, Hankel sign, "
        "Stieltjes property, or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
