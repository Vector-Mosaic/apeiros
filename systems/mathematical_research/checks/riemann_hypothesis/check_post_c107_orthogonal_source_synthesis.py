"""Exact and rigorous checks for the post-C-107 heat-flow source lane.

This checker deliberately verifies only the following bounded statements:

* the normalized de Bruijn--Newman heat evolution of ``h`` and ``L=h'/h``;
* the induced coefficient recurrence for ``m_n=(-1)^n[x^n]L``;
* the identity ``dot(m_0)=2 Var(u^2)`` for the normalized theta law;
* the exact residual left by the natural diagonal endpoint gauge; and
* a rigorous theta-source quadratic witness showing that this particular
  gauge residual is not positive semidefinite in the B1, N=2 block.

The interval calculation reuses ``moment_ball`` from the promoted C-90
checker without changing or refactoring its quadrature and tail bounds.  A
passing run does not prove either Hankel ladder, the Stieltjes bridge, RH, or
a class-wide obstruction to heat-flow arguments.  It only refutes the raw
backward Loewner monotonicity and the exact diagonal gauge tested here.
"""

from __future__ import annotations

import math

import sympy as sp
from flint import arb

from check_c90_mellin_loewner_obstruction import moment_ball


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def verify_normalized_h_and_log_derivative_flow() -> None:
    """Verify the normalized h-flow and its logarithmic derivative flow."""

    x = sp.symbols("x")
    m_zero = sp.symbols("m_0")
    ell = sp.Function("L")(x)

    # From G_lambda(x)=H_lambda(2*i*sqrt(x)) one has
    # dot(G)=x*G''+G'/2.  Dividing by G_lambda(0) subtracts m_0*h/2.
    log_h_flow = x * (sp.diff(ell, x) + ell**2) + (ell - m_zero) / 2
    expected_l_flow = (
        x * sp.diff(ell, x, 2)
        + sp.Rational(3, 2) * sp.diff(ell, x)
        + ell**2
        + 2 * x * ell * sp.diff(ell, x)
    )
    require(
        sp.simplify(sp.diff(log_h_flow, x) - expected_l_flow) == 0,
        "normalized logarithmic-derivative heat flow mismatch",
    )

    # Independently check the coefficient action of
    # dot(h)=x*h''+h'/2-m_0*h/2 on a generic finite jet.
    degree = 7
    a = sp.symbols(f"a_0:{degree + 1}")
    h_jet = sum(a[n] * x**n for n in range(degree + 1))
    h_flow = sp.expand(
        x * sp.diff(h_jet, x, 2)
        + sp.diff(h_jet, x) / 2
        - m_zero * h_jet / 2
    )
    for n in range(degree):
        expected = (
            (n + 1) * (sp.Rational(2 * n + 1, 2)) * a[n + 1]
            - m_zero * a[n] / 2
        )
        require(
            sp.simplify(h_flow.coeff(x, n) - expected) == 0,
            f"normalized h coefficient flow mismatch at degree {n}",
        )

    print("exact normalized h and logarithmic-derivative flows verified")


def verify_m_recurrence() -> None:
    """Extract and check the all-order m recurrence on a generic jet."""

    x = sp.symbols("x")
    max_n = 6
    moments = sp.symbols(f"m_0:{max_n + 2}")
    ell_jet = sum((-1) ** n * moments[n] * x**n for n in range(max_n + 2))
    ell_flow = sp.expand(
        x * sp.diff(ell_jet, x, 2)
        + sp.Rational(3, 2) * sp.diff(ell_jet, x)
        + ell_jet**2
        + 2 * x * ell_jet * sp.diff(ell_jet, x)
    )

    for n in range(max_n + 1):
        convolution = sum(moments[a] * moments[n - a] for a in range(n + 1))
        expected_m_dot = (n + 1) * (
            convolution - (sp.Rational(2 * n + 3, 2)) * moments[n + 1]
        )
        actual_m_dot = (-1) ** n * ell_flow.coeff(x, n)
        require(
            sp.simplify(actual_m_dot - expected_m_dot) == 0,
            f"m recurrence mismatch at degree {n}",
        )

    print(
        "exact m recurrence verified: "
        "dot(m_n)=(n+1)*(sum_{a+b=n}m_a*m_b-(n+3/2)*m_{n+1})"
    )


def verify_raw_m0_variance_identity() -> None:
    """Verify symbolically that raw backward monotonicity fails at B0,N=0."""

    mu_two, mu_four = sp.symbols("mu_2 mu_4", real=True)
    m_zero = 2 * mu_two
    m_one = 4 * mu_two**2 - sp.Rational(4, 3) * mu_four
    m_zero_dot = sp.expand(m_zero**2 - sp.Rational(3, 2) * m_one)
    expected = 2 * (mu_four - mu_two**2)
    require(
        sp.simplify(m_zero_dot - expected) == 0,
        "dot(m_0)=2 Var(u^2) identity mismatch",
    )
    print("exact raw obstruction verified: dot(m_0)=2*(mu_4-mu_2^2)")


def verify_diagonal_gauge_residual_identity() -> None:
    """Verify the residual for the natural endpoint-cancelling gauge."""

    i, j, epsilon = sp.symbols("i j epsilon", integer=True, nonnegative=True)
    n = i + j + epsilon
    require(
        sp.simplify(
            (2 * i + epsilon + 1) + (2 * j + epsilon + 1) - 2 * (n + 1)
        )
        == 0,
        "diagonal gauge entry weight mismatch",
    )

    n_symbol = sp.symbols("n", integer=True, nonnegative=True)
    m_zero, m_n, m_next, convolution = sp.symbols(
        "m_0 m_n m_next convolution"
    )
    m_dot = (n_symbol + 1) * (
        convolution - (n_symbol + sp.Rational(3, 2)) * m_next
    )
    residual = sp.expand(2 * (n_symbol + 1) * m_zero * m_n - m_dot)
    expected = (n_symbol + 1) * (
        2 * m_zero * m_n
        - convolution
        + (n_symbol + sp.Rational(3, 2)) * m_next
    )
    require(
        sp.simplify(residual - expected) == 0,
        "diagonal gauge residual identity mismatch",
    )
    print(
        "exact diagonal-gauge residual verified: "
        "R_n=2*(n+1)*m_0*m_n-dot(m_n)"
    )


def theta_m_sequence(max_n: int) -> tuple[list[arb], dict[int, arb]]:
    """Build m_0,...,m_max_n solely from the rigorous C-90 moment balls."""

    source_moments = {
        2 * n: moment_ball(2 * n, 0)[0] for n in range(max_n + 2)
    }
    require(source_moments[0].lower() > 0, "U(0) is not certified positive")

    # h_lambda(x)=sum a_n x^n with
    # a_n=4^n U_lambda(2n)/((2n)! U_lambda(0)); here lambda=0.
    h_coefficients = [arb(1)]
    for n in range(1, max_n + 2):
        h_coefficients.append(
            arb(4) ** n
            / arb(math.factorial(2 * n))
            * (source_moments[2 * n] / source_moments[0])
        )

    # h'=Lh recursively determines the logarithmic-derivative coefficients.
    ell_coefficients: list[arb] = []
    for n in range(max_n + 1):
        value = arb(n + 1) * h_coefficients[n + 1]
        value -= sum(
            (
                h_coefficients[k] * ell_coefficients[n - k]
                for k in range(1, n + 1)
            ),
            arb(0),
        )
        ell_coefficients.append(value)

    moments = [((-1) ** n) * value for n, value in enumerate(ell_coefficients)]
    return moments, source_moments


def arb_from_rational(value: sp.Rational) -> arb:
    """Convert an exact SymPy rational to an Arb value without decimal loss."""

    return arb(int(value.p)) / arb(int(value.q))


def verify_rigorous_b1_negative_quadratic() -> None:
    """Certify failure of the diagonal gauge in the B1, N=2 block."""

    moments, source_moments = theta_m_sequence(6)

    raw_m_zero_dot = 2 * (
        source_moments[4] / source_moments[0]
        - (source_moments[2] / source_moments[0]) ** 2
    )
    print(f"rigorous dot(m_0)=2 Var(u^2) = {raw_m_zero_dot}")
    require(
        raw_m_zero_dot.lower() > arb(0),
        "raw B0,N=0 heat derivative is not certified positive",
    )

    residuals: list[arb] = []
    for n in range(6):
        convolution = sum(
            (moments[a] * moments[n - a] for a in range(n + 1)), arb(0)
        )
        m_dot = arb(n + 1) * (
            convolution - (arb(n) + arb(3) / 2) * moments[n + 1]
        )
        residuals.append(2 * arb(n + 1) * moments[0] * moments[n] - m_dot)

    q_exact = (
        sp.Rational(1, 150000),
        -sp.Rational(7, 1000),
        sp.Rational(1),
    )
    q = tuple(arb_from_rational(value) for value in q_exact)
    quadratic = sum(
        (
            q[i] * residuals[i + j + 1] * q[j]
            for i in range(3)
            for j in range(3)
        ),
        arb(0),
    )

    print(f"exact B1,N=2 witness q = {q_exact}")
    print(f"q^T (R_(i+j+1)) q = {quadratic}")
    require(
        quadratic.upper() < arb(0),
        "B1,N=2 diagonal-gauge quadratic is not certified strictly negative",
    )
    print(
        "RIGOROUS RESULT: the exact diagonal endpoint gauge is indefinite "
        "for the canonical theta source at lambda=0."
    )


def main() -> None:
    verify_normalized_h_and_log_derivative_flow()
    verify_m_recurrence()
    verify_raw_m0_variance_identity()
    verify_diagonal_gauge_residual_identity()
    verify_rigorous_b1_negative_quadratic()
    print(
        "LIMITATION: this checker inherits the audited C-90 moment-ball "
        "quadrature and tail bounds.  It proves no class-wide heat-flow "
        "no-go, Hankel positivity, Stieltjes bridge, or RH conclusion."
    )


if __name__ == "__main__":
    main()
