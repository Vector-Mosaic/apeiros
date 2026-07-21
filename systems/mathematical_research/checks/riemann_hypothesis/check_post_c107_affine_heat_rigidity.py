"""Exact checks for the post-C-107 affine heat-rigidity screen.

This checker verifies the finite algebra and rigorous theta-moment witnesses
used by C-108, CE-101, and CE-102:

* the residual sequence for a coherent affine-in-index diagonal gauge;
* the double-pole coefficient that drives the affine rigidity argument;
* the Kummer coefficient recurrence forced by common zero-scale velocity;
* the normalized cross-channel moment recurrence and its minimal obstruction;
* an Arb certificate that ``dot(p_1)>0`` at the canonical theta source; and
* an Arb certificate excluding the scalar ``m_0**(-2)`` block repair at N=1.

The checker does not prove the analytic Hamburger/Cauchy-transform step, the
entire-function order comparison, the cited de Bruijn--Newman literature, a
general N-dependent or non-diagonal no-go, either Hankel sign, the Stieltjes
bridge, or RH.  Those boundaries remain written-proof obligations.
"""

from __future__ import annotations

import sympy as sp
from flint import arb

from check_post_c107_orthogonal_source_synthesis import theta_m_sequence


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def verify_affine_residual() -> None:
    """Check the coherent affine diagonal residual in both parity grades."""

    i, j, epsilon = sp.symbols("i j epsilon", integer=True, nonnegative=True)
    p, b, m_n, m_dot = sp.symbols("p b m_n m_dot", real=True)
    n = i + j + epsilon
    q = 2 * b - p * epsilon

    matrix_weight = (p * i + b) + (p * j + b)
    sequence_weight = p * n + q
    require(
        sp.simplify(matrix_weight - sequence_weight) == 0,
        "affine diagonal residual weight mismatch",
    )
    require(
        sp.simplify(matrix_weight * m_n - m_dot - (sequence_weight * m_n - m_dot))
        == 0,
        "affine residual is not Hankel in the claimed sequence",
    )
    print("exact affine residual verified: s_n=(p*n+2*b-p*epsilon)*m_n-dot(m_n)")


def verify_double_pole_coefficient() -> None:
    """Check the local pole coefficient used in the C-108 rigidity proof."""

    z, r, r_dot, p, q = sp.symbols("z r r_dot p q", nonzero=True)
    atom = r / (1 - r * z)
    atom_dot = r_dot / (1 - r * z) ** 2
    residual = p * z * sp.diff(atom, z) + q * atom - atom_dot
    regularized = sp.cancel((1 - r * z) ** 2 * residual)
    coefficient = sp.simplify(regularized.subs(z, 1 / r))
    require(
        sp.simplify(coefficient - (p * r - r_dot)) == 0,
        "double-pole coefficient mismatch",
    )

    # The shifted ladder uses (S(z)-s_0)/z.  Subtracting a regular constant
    # cannot change the double pole, and division by z is nonzero at z=1/r.
    shifted_coefficient = sp.simplify((regularized / z).subs(z, 1 / r))
    require(
        sp.simplify(shifted_coefficient - r * (p * r - r_dot)) == 0,
        "shifted-ladder double-pole coefficient mismatch",
    )
    print("exact pole discriminator verified: double pole vanishes iff dot(r)/r=p")


def verify_kummer_recurrence() -> None:
    """Check the analytic coefficient recurrence for the forced Kummer ODE."""

    x = sp.symbols("x")
    p, m_zero = sp.symbols("p m_0", nonzero=True)
    degree = 7
    coefficients = sp.symbols(f"c_0:{degree + 1}")
    jet = sum(coefficients[n] * x**n for n in range(degree + 1))
    ode = sp.expand(
        x * sp.diff(jet, x, 2)
        + (sp.Rational(1, 2) - p * x) * sp.diff(jet, x)
        - m_zero * jet / 2
    )

    for n in range(degree):
        expected = (
            (n + 1) * (n + sp.Rational(1, 2)) * coefficients[n + 1]
            - (p * n + m_zero / 2) * coefficients[n]
        )
        require(
            sp.simplify(ode.coeff(x, n) - expected) == 0,
            f"Kummer coefficient recurrence mismatch at degree {n}",
        )
    print(
        "exact Kummer recurrence verified: "
        "(n+1)*(n+1/2)*c_(n+1)=(p*n+m_0/2)*c_n"
    )


def verify_normalized_cross_channel_recurrence() -> None:
    """Derive the exact recurrence for p_n=m_n/m_0^(n+1)."""

    m_zero = sp.symbols("m_0", nonzero=True)
    max_n = 5
    normalized = sp.symbols(f"p_0:{max_n + 2}")
    require(normalized[0] != 0, "symbol construction failed")
    m_zero_dot = m_zero**2 * (1 - sp.Rational(3, 2) * normalized[1])

    for n in range(max_n + 1):
        convolution = sum(
            normalized[a] * normalized[n - a] for a in range(n + 1)
        )
        direct = (n + 1) * m_zero * (
            convolution
            - (n + sp.Rational(3, 2)) * normalized[n + 1]
        ) - (n + 1) * normalized[n] * m_zero_dot / m_zero
        expected = (n + 1) * m_zero * (
            convolution
            - (n + sp.Rational(3, 2)) * normalized[n + 1]
            - (1 - sp.Rational(3, 2) * normalized[1]) * normalized[n]
        )
        require(
            sp.simplify(direct - expected) == 0,
            f"normalized recurrence mismatch at degree {n}",
        )

    d = sp.symbols("dot_p_1", real=True)
    derivative_block = sp.Matrix([[0, d], [d, d]])
    require(
        sp.factor(derivative_block.det()) == -d**2,
        "N=0 normalized block determinant mismatch",
    )
    print("exact normalized recurrence and det(dot(K_0))=-dot(p_1)^2 verified")


def m_dots(moments: list[arb], max_n: int) -> list[arb]:
    """Evaluate C-70's exact moment recurrence with Arb balls."""

    values: list[arb] = []
    for n in range(max_n + 1):
        convolution = sum(
            (moments[a] * moments[n - a] for a in range(n + 1)), arb(0)
        )
        values.append(
            arb(n + 1)
            * (convolution - (arb(n) + arb(3) / 2) * moments[n + 1])
        )
    return values


def normalized_moments_and_dots(max_n: int) -> tuple[list[arb], list[arb], arb, arb]:
    """Return p_n, dot(p_n), m_0, and dot(m_0) at lambda=0."""

    moments, _ = theta_m_sequence(max_n + 1)
    dots = m_dots(moments, max_n)
    m_zero = moments[0]
    m_zero_dot = dots[0]
    normalized: list[arb] = []
    normalized_dots: list[arb] = []
    for n in range(max_n + 1):
        scale = m_zero ** (n + 1)
        normalized.append(moments[n] / scale)
        normalized_dots.append(
            dots[n] / scale
            - arb(n + 1) * moments[n] * m_zero_dot / (m_zero ** (n + 2))
        )
    return normalized, normalized_dots, m_zero, m_zero_dot


def block_matrix(values: list[arb], size: int) -> list[list[arb]]:
    """Build K_N=[[X,Y],[Y,Y]] from a normalized moment sequence."""

    x_block = [[values[i + j] for j in range(size)] for i in range(size)]
    y_block = [[values[i + j + 1] for j in range(size)] for i in range(size)]
    return [
        [
            x_block[i][j] if i < size and j < size
            else y_block[i % size][j % size]
            for j in range(2 * size)
        ]
        if i < size
        else [y_block[i - size][j % size] for j in range(2 * size)]
        for i in range(2 * size)
    ]


def quadratic(matrix: list[list[arb]], vector: tuple[int, ...]) -> arb:
    """Evaluate an integer-vector quadratic against an Arb matrix."""

    return sum(
        (
            arb(vector[i]) * matrix[i][j] * arb(vector[j])
            for i in range(len(vector))
            for j in range(len(vector))
        ),
        arb(0),
    )


def verify_rigorous_cross_channel_obstructions() -> None:
    """Certify CE-102's N=0 and scalar-repair N=1 obstructions."""

    normalized, normalized_dots, m_zero, m_zero_dot = (
        normalized_moments_and_dots(3)
    )
    print(f"rigorous p_1 = {normalized[1]}")
    print(f"rigorous dot(p_1) = {normalized_dots[1]}")
    require(
        normalized_dots[1].lower() > arb(0),
        "dot(p_1) is not certified strictly positive",
    )

    k_one = block_matrix(normalized, 2)
    k_one_dot = block_matrix(normalized_dots, 2)
    scalar_rate = 2 * m_zero_dot / m_zero
    repaired = [
        [k_one_dot[i][j] - scalar_rate * k_one[i][j] for j in range(4)]
        for i in range(4)
    ]
    witness = (-15, 812, 257, 524)
    value = quadratic(repaired, witness)
    print(f"scalar-repair witness q = {witness}")
    print(f"q^T*(dot(K_1)-2*dot(m_0)/m_0*K_1)*q = {value}")
    require(
        value.lower() > arb(0),
        "N=1 scalar-repair quadratic is not certified strictly positive",
    )
    print(
        "RIGOROUS RESULT: raw normalized block monotonicity and the exact "
        "m_0^(-2) scalar repair both fail for the canonical theta source."
    )


def main() -> None:
    verify_affine_residual()
    verify_double_pole_coefficient()
    verify_kummer_recurrence()
    verify_normalized_cross_channel_recurrence()
    verify_rigorous_cross_channel_obstructions()
    print(
        "LIMITATION: finite algebra and Arb witnesses do not prove the "
        "Hamburger/pole/order argument, exclude broader heat invariants, "
        "prove either Hankel ladder, the Stieltjes bridge, or RH."
    )


if __name__ == "__main__":
    main()
