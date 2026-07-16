"""Exact algebra for the aggregate odd-Jacobi reflection refinement.

This checker guards the differentiated odd-lattice Poisson constants, the
aggregate reflection/all-pass identities, the pointwise involution metric, and
the finite-cell reflection-only obstruction.  Convergence, Poisson summation,
operator-domain passage, and smoothing of the bounded-symbol witness remain
written mathematics in the audit receipt.

Passing this module proves no parity sign, T-001, Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def differentiated_poisson_checks() -> None:
    """Guard the odd-lattice differential operator and every scale factor."""
    a, n = sp.symbols("a n", positive=True, real=True)
    pi = sp.pi
    gaussian = sp.exp(-pi * a * n**2)
    operator_value = a ** sp.Rational(5, 4) * (
        2 * a * sp.diff(gaussian, a, 2) + 3 * sp.diff(gaussian, a)
    )
    expected = (
        pi
        * n**2
        * a ** sp.Rational(5, 4)
        * (2 * pi * a * n**2 - 3)
        * gaussian
    )
    _assert_zero("primal theta differential", operator_value - expected)

    lam = sp.symbols("lambda", nonnegative=True, real=True)
    dual_gaussian = a ** (-sp.Rational(1, 2)) * sp.exp(-lam / a)
    dual_value = 2 * a * sp.diff(dual_gaussian, a, 2) + 3 * sp.diff(
        dual_gaussian, a
    )
    dual_expected = (
        lam
        * a ** (-sp.Rational(5, 2))
        * (2 * lam / a - 3)
        * sp.exp(-lam / a)
    )
    _assert_zero("dual theta differential", dual_value - dual_expected)

    zero_mode = 2 * a * sp.diff(a ** (-sp.Rational(1, 2)), a, 2) + 3 * sp.diff(
        a ** (-sp.Rational(1, 2)), a
    )
    _assert_zero("dual zero mode annihilation", zero_mode)

    k = sp.symbols("k", positive=True, real=True)
    alpha = 1 / sp.sqrt(2)
    dual_pair = (
        pi
        * k**2
        / 4
        * a ** (-sp.Rational(5, 4))
        * (pi * k**2 / (2 * a) - 3)
        * sp.exp(-pi * k**2 / (4 * a))
    )
    shifted_phi = (
        2
        * pi
        * k**2
        * 2 ** (-sp.Rational(5, 2))
        * a ** (-sp.Rational(5, 4))
        * (pi * k**2 / (2 * a) - 3)
        * sp.exp(-pi * k**2 / (4 * a))
    )
    _assert_zero(
        "dual pair versus shifted theta summand", dual_pair - alpha * shifted_phi
    )


def aggregate_reflection_checks() -> None:
    """Show that the summed odd-character reflection is C-52 plus evenness."""
    alpha = 1 / sp.sqrt(2)
    phi_x, phi_shift = sp.symbols("phi_x phi_shift")
    g_x = phi_x - alpha * phi_shift
    reflected_shifted_g = phi_shift - alpha * phi_x
    reflected_character = alpha * (phi_shift - 2 * reflected_shifted_g)
    _assert_zero(
        "aggregate odd-character reflection duplicates C-52",
        reflected_character - g_x,
    )

    u = sp.symbols("U", nonzero=True)
    q = (1 - alpha / u) / (1 - alpha * u)
    q_reflected = q.subs(u, 1 / u)
    _assert_zero("all-pass reflection involution", q * q_reflected - 1)

    # With U=exp(i*c*xi), differentiation is i*c*U*d/dU.  On the
    # real axis conjugation sends U to U^-1, so this also checks that the
    # displayed lambda is real and reflection invariant.
    c = sp.symbols("c", positive=True, real=True)
    q_prime = sp.I * c * u * sp.diff(q, u)
    lambda_from_log = -sp.I * q_prime / q
    m = 1 / (1 - alpha * u)
    m_reflected = 1 / (1 - alpha / u)
    lambda_expected = alpha * c * (u * m + m_reflected / u)
    _assert_zero(
        "all-pass logarithmic derivative",
        lambda_from_log - lambda_expected,
    )
    _assert_zero(
        "logarithmic derivative reflection symmetry",
        lambda_expected - lambda_expected.subs(u, 1 / u),
    )


def derivative_involution_checks() -> None:
    """Guard the reflected derivative state and its generic positive metric."""
    lam = sp.symbols("lambda", real=True)
    reflection = sp.Matrix([[1, 0], [lam, -1]])
    identity = sp.eye(2)
    if sp.simplify(reflection**2 - identity) != sp.zeros(2):
        raise AssertionError("derivative reflection must be an involution")
    print("PASS: derivative reflection involution")

    shear = sp.Matrix([[1, 0], [lam / 2, 1]])
    signature = sp.diag(1, -1)
    _matrix_assert_zero(
        "reflection shear diagonalization",
        reflection - shear * signature * shear.inv(),
    )
    metric = sp.simplify(shear.inv().T * shear.inv())
    expected_metric = sp.Matrix(
        [[1 + lam**2 / 4, -lam / 2], [-lam / 2, 1]]
    )
    _matrix_assert_zero("reflection invariant metric", metric - expected_metric)
    _matrix_assert_zero(
        "metric invariance under reflection",
        reflection.T * metric * reflection - metric,
    )
    _assert_zero("reflection metric determinant", metric.det() - 1)


def _matrix_assert_zero(label: str, matrix: sp.Matrix) -> None:
    reduced = matrix.applyfunc(sp.simplify)
    if reduced != sp.zeros(*matrix.shape):
        raise AssertionError(f"{label}: expected zero matrix, got {reduced}")
    print(f"PASS: {label}")


def reflection_only_obstruction_checks() -> None:
    """Reproduce the exact first-cell negative sectors for an even symbol."""
    a, c, sigma, epsilon = sp.symbols(
        "a c sigma epsilon", real=True, nonzero=True
    )

    # A three-cell co-shift is exact at the top-left compression.  The far
    # truncation boundary is irrelevant to the first-cell witness.
    shift = sp.Matrix([[0, 1, 0], [0, 0, 1], [0, 0, 0]])
    shift_star = shift.T
    first_cell = sp.diag(1, 0, 0)
    reflection_cell = epsilon * first_cell

    t_a = sp.eye(3) + a * (shift + shift_star) / 2
    t_b = a * c * (shift_star - shift) / 2
    gamma_a = a * reflection_cell / 2
    gamma_b = -a * c * reflection_cell / 2

    commutator = t_b * t_a - t_a * t_b
    anticommutator = gamma_b * t_a + t_a * gamma_b
    mixed = t_b * gamma_a - gamma_a * t_b
    operator = -commutator + sigma * (anticommutator + mixed) / 2
    first_value = sp.simplify(operator[0, 0])
    expected = c * (a**2 - sigma * a * epsilon) / 2
    _assert_zero("reflection-only first-cell operator", first_value - expected)

    for channel, sector in ((1, 1), (-1, -1)):
        value = sp.simplify(
            expected.subs({a: sp.Rational(1, 2), sigma: channel, epsilon: sector})
        )
        _assert_zero(
            f"negative first-cell sector sigma={channel}", value + c / 8
        )


def main() -> None:
    differentiated_poisson_checks()
    aggregate_reflection_checks()
    derivative_involution_checks()
    reflection_only_obstruction_checks()
    print(
        "Odd-Jacobi reflection algebra passed; the aggregate transform is "
        "generic and proves no parity positivity, T-001, Stieltjes, or RH."
    )


if __name__ == "__main__":
    main()
