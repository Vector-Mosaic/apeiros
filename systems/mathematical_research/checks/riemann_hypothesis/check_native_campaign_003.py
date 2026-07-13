"""Exact finite checks retained from RH-NATIVE-003.

The campaign's convergence arguments, Green-boundary limits, signed-Volterra
no-go theorem, and finite-propagation density identity remain written proofs
in the audited closeout receipt.  This module reproduces only exact symbolic
algebra.  Passing it proves neither operator positivity, an all-order
intertwining, nor the Riemann Hypothesis.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def mellin_score_checks() -> None:
    """Check the exact centered score and expose its target normalization."""
    mu, f_q, t_q = sp.symbols("mu F_Q T_Q", positive=True)

    raw_centered_observable = 2 * (t_q - mu * f_q)
    target_scaled_observable = -raw_centered_observable / (2 * sp.sqrt(mu))
    palm_contrast = sp.sqrt(mu) * f_q - t_q / sp.sqrt(mu)
    _assert_zero(
        "centered Mellin score equals Palm contrast only after target scaling",
        target_scaled_observable - palm_contrast,
    )

    scale = sp.symbols("c", real=True)
    r0, r1, r2 = sp.symbols("R0 R1 R2", positive=True)
    score_x = 8 * scale * (r2 - r1**2 / r0)
    contrast_x = -4 * (r2 - r1**2 / r0) / sp.sqrt(mu)
    forced_scale = sp.solve(sp.Eq(score_x, contrast_x), scale)[0]
    _assert_zero(
        "linear Palm gate forces Mellin scale",
        forced_scale + 1 / (2 * sp.sqrt(mu)),
    )


def q_descent_checks() -> None:
    """Check the source-coordinate PDE and normalized q-shift leakage."""
    q, y = sp.symbols("q y", nonnegative=True)
    mu = sp.Function("mu")(q)
    rho = sp.Function("rho")
    source = rho(q + y)
    midpoint = (mu + q + y) * source / sp.sqrt(mu)
    contrast = (mu - q - y) * source / sp.sqrt(mu)
    _assert_zero(
        "midpoint source-shift PDE",
        sp.diff(midpoint, q)
        - sp.diff(midpoint, y)
        - sp.diff(mu, q) * contrast / (2 * mu),
    )

    a, mu_q, mu_qa, rho_shift = sp.symbols(
        "a mu_q mu_qa rho_qay", positive=True
    )
    midpoint_y_plus_a = (mu_q + q + y + a) * rho_shift / sp.sqrt(mu_q)
    shifted_midpoint = (mu_qa + q + y + a) * rho_shift / sp.sqrt(mu_qa)
    normalized_shift = sp.sqrt(mu_qa / mu_q) * shifted_midpoint
    leakage = (mu_q - mu_qa) * rho_shift / sp.sqrt(mu_q)
    _assert_zero(
        "normalized q-shift leakage",
        midpoint_y_plus_a - normalized_shift - leakage,
    )

    mu_prime = sp.symbols("mu_prime", positive=True)
    generator_multiplier = mu_prime / (2 * mu_q)
    descended = (2 * mu_q / mu_prime) * (-generator_multiplier)
    _assert_zero("normalized q-shift candidate reduces to minus identity", descended + 1)


def green_transfer_checks() -> None:
    """Check the two-variable Lagrange identity and parity matrices."""
    q, s = sp.symbols("q s", real=True)
    source = sp.Function("S")(q, s)
    test = sp.Function("V")(q, s)

    def d_q(expr: sp.Expr) -> sp.Expr:
        return sp.diff(expr, q, 2) - expr

    def d_s(expr: sp.Expr) -> sp.Expr:
        return sp.diff(expr, s, 2) - expr

    flux_q = sp.diff(d_s(source), q) * test - d_s(source) * sp.diff(test, q)
    flux_s = sp.diff(source, s) * d_q(test) - source * sp.diff(d_q(test), s)
    _assert_zero(
        "two-variable Green-Lagrange divergence",
        d_q(d_s(source)) * test
        - source * d_q(d_s(test))
        - sp.diff(flux_q, q)
        - sp.diff(flux_s, s),
    )

    x, r, t = sp.symbols("x r t", real=True)

    def image(poly: sp.Expr) -> sp.Expr:
        return sp.expand(4 * sp.diff(poly, x, 2) - poly)

    def endpoint(left: sp.Expr, right: sp.Expr) -> sp.Expr:
        left_image = image(left)
        right_image = image(right)
        return sp.expand(
            2
            * (
                left.subs(x, 0) * sp.diff(right_image, x).subs(x, 2 * r)
                + right.subs(x, 0) * sp.diff(left_image, x).subs(x, 2 * r)
                - sp.diff(left, x).subs(x, 0) * right_image.subs(x, 2 * r)
                - sp.diff(right, x).subs(x, 0) * left_image.subs(x, 2 * r)
            )
        )

    even = (sp.Integer(1), x**2)
    odd = (x, x**3)
    even_endpoint = sp.Matrix(
        [[endpoint(left, right) for right in even] for left in even]
    )
    odd_endpoint = sp.Matrix(
        [[endpoint(left, right) for right in odd] for left in odd]
    )
    expected_even = sp.Matrix([[0, -8 * r], [-8 * r, 0]])
    expected_odd = sp.Matrix(
        [[8 * r, 16 * r * (r**2 - 6)], [16 * r * (r**2 - 6), 0]]
    )
    for row in range(2):
        for column in range(2):
            _assert_zero(
                f"even endpoint matrix {row},{column}",
                even_endpoint[row, column] - expected_even[row, column],
            )
            _assert_zero(
                f"odd endpoint matrix {row},{column}",
                odd_endpoint[row, column] - expected_odd[row, column],
            )

    def interior(left: sp.Expr, right: sp.Expr) -> sp.Expr:
        left_s = left.subs(x, 2 * s)
        left_t = left.subs(x, 2 * t)
        right_s = right.subs(x, 2 * s)
        right_t = right.subs(x, 2 * t)
        left_prime_s = sp.diff(left, x).subs(x, 2 * s)
        left_prime_t = sp.diff(left, x).subs(x, 2 * t)
        right_prime_s = sp.diff(right, x).subs(x, 2 * s)
        right_prime_t = sp.diff(right, x).subs(x, 2 * t)
        return sp.expand(
            8 * (left_prime_s * right_prime_t + right_prime_s * left_prime_t)
            + 2 * (left_s * right_t + right_s * left_t)
        )

    even_interior = sp.Matrix(
        [[interior(left, right) for right in even] for left in even]
    )
    odd_interior = sp.Matrix(
        [[interior(left, right) for right in odd] for left in odd]
    )
    expected_even_interior = sp.Matrix(
        [
            [4, 8 * (s**2 + t**2)],
            [8 * (s**2 + t**2), 64 * s * t * (s * t + 4)],
        ]
    )
    expected_odd_interior = sp.Matrix(
        [
            [16 * (s * t + 1), 32 * (s**2 + t**2) * (s * t + 3)],
            [
                32 * (s**2 + t**2) * (s * t + 3),
                256 * s**2 * t**2 * (s * t + 9),
            ],
        ]
    )
    for row in range(2):
        for column in range(2):
            _assert_zero(
                f"even interior matrix {row},{column}",
                even_interior[row, column]
                - expected_even_interior[row, column],
            )
            _assert_zero(
                f"odd interior matrix {row},{column}",
                odd_interior[row, column] - expected_odd_interior[row, column],
            )


def signed_kernel_profile_checks() -> None:
    """Check the constant, linear, and quadratic Palm profile algebra."""
    q, beta1, beta2, beta3, s0 = sp.symbols(
        "q beta1 beta2 beta3 s0", positive=True
    )
    mu = q + beta1
    beta = (sp.Integer(1), beta1, beta2, beta3)

    def midpoint_profile(degree: int) -> sp.Expr:
        return (
            2 ** (degree + 1)
            * s0
            / sp.sqrt(mu)
            * ((2 * q + beta1) * beta[degree] + beta[degree + 1])
        )

    def contrast_profile(degree: int) -> sp.Expr:
        return (
            2 ** (degree + 1)
            * s0
            / sp.sqrt(mu)
            * (beta1 * beta[degree] - beta[degree + 1])
        )

    m0 = midpoint_profile(0)
    d0 = contrast_profile(0)
    _assert_zero("signed-kernel constant midpoint", m0 - 4 * s0 * sp.sqrt(mu))
    _assert_zero("signed-kernel constant contrast", d0)

    variance = beta2 - beta1**2
    covariance = beta3 - beta1 * beta2
    _assert_zero(
        "signed-kernel linear contrast ratio",
        contrast_profile(1) / m0 + variance / mu,
    )
    _assert_zero(
        "signed-kernel quadratic contrast ratio",
        contrast_profile(2) / m0 + 2 * covariance / mu,
    )


def main() -> None:
    mellin_score_checks()
    q_descent_checks()
    green_transfer_checks()
    signed_kernel_profile_checks()
    print(
        "RH-NATIVE-003 exact finite checks passed; analytic no-go theorems, "
        "operator signs, Hankel positivity, and RH remain outside this script."
    )


if __name__ == "__main__":
    main()
