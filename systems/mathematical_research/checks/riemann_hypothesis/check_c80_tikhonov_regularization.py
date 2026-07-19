"""Exact finite algebra for the post-C-80 Tikhonov diagnostic.

The checker guards the bounded quotient/residual split, scalar Tikhonov
identities, nonlinear derivative formulas, mixed-Bezoutian decomposition,
simple-zero leading sign, two-channel Lyapunov block, the origin-zero Hankel
determinant shadow, residual two-point determinant limit, and shifted shear.
The scalar least-squares check removes the common factor ``i`` from the purely
imaginary quantities ``B``, ``m_epsilon``, and ``r_epsilon`` and verifies their
real amplitudes.  It proves no analytic zero theorem, operator convergence,
parity positivity, T-001, Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, value: sp.Expr | sp.MatrixBase) -> None:
    if isinstance(value, sp.MatrixBase):
        reduced = value.applyfunc(sp.simplify)
        if reduced != sp.zeros(*value.shape):
            raise AssertionError(f"{label}: {reduced}")
    elif sp.simplify(value) != 0:
        raise AssertionError(f"{label}: {sp.simplify(value)}")
    print(f"PASS: {label}")


def _require(label: str, condition: bool) -> None:
    if not condition:
        raise AssertionError(label)
    print(f"PASS: {label}")


def check_tikhonov_scalar_identities() -> None:
    a, b = sp.symbols("A B", real=True, nonzero=True)
    epsilon = sp.symbols("epsilon", positive=True)
    denominator = a**2 + epsilon
    attenuation = a**2 / denominator
    residual_mask = epsilon / denominator
    multiplier = b * a / denominator
    residual = b - multiplier * a

    _assert_zero(
        "attenuation and residual masks partition one",
        attenuation + residual_mask - 1,
    )
    _assert_zero(
        "bounded quotient is attenuated maximal quotient",
        multiplier * a - attenuation * b,
    )
    _assert_zero(
        "exact residual is complementary source moment",
        residual - residual_mask * b,
    )
    _assert_zero("Tikhonov normal equation", a * residual - epsilon * multiplier)
    _assert_zero(
        "Tikhonov minimum-energy identity",
        residual**2 + epsilon * multiplier**2 - epsilon * b**2 / denominator,
    )

    u = sp.symbols("u", real=True)
    objective = (b - u * a) ** 2 + epsilon * u**2
    stationary = sp.solve(sp.diff(objective, u), u)[0]
    _assert_zero("Tikhonov stationary minimizer", stationary - multiplier)
    _require(
        "Tikhonov objective is strictly convex",
        sp.simplify(sp.diff(objective, u, 2)).is_positive is True,
    )


def check_logarithmic_and_arctangent_derivatives() -> None:
    x = sp.symbols("x", real=True)
    epsilon = sp.symbols("epsilon", positive=True)
    a = sp.Function("A")(x)
    aprime = sp.diff(a, x)

    multiplier = sp.I * a * aprime / (a**2 + epsilon)
    residual = sp.I * epsilon * aprime / (a**2 + epsilon)
    _assert_zero(
        "logarithmic derivative regularization",
        multiplier - sp.I * sp.diff(sp.log(a**2 + epsilon), x) / 2,
    )
    _assert_zero(
        "arctangent residual derivative",
        residual
        - sp.I
        * sp.sqrt(epsilon)
        * sp.diff(sp.atan(a / sp.sqrt(epsilon)), x),
    )

    f = a - sp.sqrt(epsilon) * sp.atan(a / sp.sqrt(epsilon))
    g = sp.sqrt(epsilon) * sp.atan(a / sp.sqrt(epsilon))
    _assert_zero("nonlinear potentials partition A", f + g - a)
    _assert_zero(
        "transported moment is nonlinear-potential derivative",
        multiplier * a - sp.I * sp.diff(f, x),
    )
    _assert_zero(
        "residual moment is complementary-potential derivative",
        residual - sp.I * sp.diff(g, x),
    )


def check_mixed_bezoutian_split() -> None:
    aa, ab, apa, apb, epsilon = sp.symbols(
        "A_alpha A_beta Ap_alpha Ap_beta epsilon", real=True, nonzero=True
    )
    da = aa**2 + epsilon
    db = ab**2 + epsilon
    la = aa**2 / da
    lb = ab**2 / db
    mua = epsilon / da
    mub = epsilon / db

    transport_numerator = la * apa * ab - lb * aa * apb
    residual_numerator = mua * apa * ab - mub * aa * apb
    target_numerator = apa * ab - aa * apb
    beta_minus_alpha = sp.symbols(
        "beta_minus_alpha", real=True, nonzero=True
    )
    transport_kernel = transport_numerator / (
        sp.pi * beta_minus_alpha
    )
    residual_kernel = residual_numerator / (
        sp.pi * beta_minus_alpha
    )
    target_kernel = target_numerator / (sp.pi * beta_minus_alpha)
    _assert_zero(
        "mixed Bezoutian transport plus residual equals target",
        transport_numerator + residual_numerator - target_numerator,
    )
    _assert_zero(
        "signed one-over-pi mixed kernels reconstruct target",
        transport_kernel + residual_kernel - target_kernel,
    )

    factor_transport = aa**2 * ab * apa / da - aa * ab**2 * apb / db
    factor_residual = epsilon * apa * ab / da - epsilon * aa * apb / db
    _assert_zero(
        "H-alpha H-beta times Z_F factorization",
        factor_transport - transport_numerator,
    )
    _assert_zero(
        "F-alpha F-beta times Z_H factorization",
        factor_residual - residual_numerator,
    )


def check_simple_zero_transport_sign() -> None:
    t = sp.symbols("t", real=True)
    slope, epsilon, gamma = sp.symbols(
        "slope epsilon gamma", positive=True
    )
    a = slope * t
    aprime = slope
    attenuation = a**2 / (a**2 + epsilon)
    p = attenuation * aprime
    diagonal = sp.simplify(p * aprime - a * sp.diff(p, t))
    reflected_cross = sp.simplify(-p * a / (gamma + t))

    _assert_zero(
        "simple-zero transport diagonal has negative quadratic leading term",
        sp.limit(diagonal / t**2, t, 0) + slope**4 / epsilon,
    )
    _assert_zero(
        "reflected simple-zero cross term is higher order",
        sp.limit(reflected_cross / t**2, t, 0),
    )


def check_two_channel_lyapunov_block() -> None:
    toeplitz, hankel = sp.symbols("T H", real=True)
    transport = sp.Matrix(
        [[toeplitz, -hankel], [-hankel, toeplitz]]
    )
    transport_adjoint = sp.Matrix(
        [[-toeplitz, -hankel], [-hankel, -toeplitz]]
    )

    for sigma in (-1, 1):
        parity = sp.Matrix(
            [[1, sp.Rational(sigma, 2)], [sp.Rational(sigma, 2), 0]]
        )
        lyapunov = transport_adjoint * parity + parity * transport
        expected = sp.Matrix(
            [[-sigma * hankel, -hankel], [-hankel, -sigma * hankel]]
        )
        _assert_zero(
            f"regularized Lyapunov opposite-Hankel block sigma={sigma}",
            lyapunov - expected,
        )

    g1, g2 = sp.symbols("g1 g2", real=True)
    even_vector = sp.Matrix([g1, -g1])
    odd_vector = sp.Matrix([g2, g2])
    even_block = sp.Matrix([[hankel, -hankel], [-hankel, hankel]])
    odd_block = sp.Matrix([[-hankel, -hankel], [-hankel, -hankel]])
    _assert_zero(
        "even channel reads positive Hankel direction",
        (even_vector.T * even_block * even_vector)[0] - 4 * hankel * g1**2,
    )
    _assert_zero(
        "odd channel reads negative Hankel direction",
        (odd_vector.T * odd_block * odd_vector)[0] + 4 * hankel * g2**2,
    )


def check_origin_zero_hankel_shadow() -> None:
    off_diagonal, diagonal = sp.symbols(
        "off_diagonal diagonal", real=True, nonzero=True
    )
    boundary_shadow = sp.Matrix(
        [[0, off_diagonal], [off_diagonal, diagonal]]
    )
    _assert_zero(
        "origin-zero two-point Hankel determinant is negative",
        boundary_shadow.det() + off_diagonal**2,
    )
    _require(
        "origin-zero determinant excludes either semidefinite sign",
        sp.simplify(boundary_shadow.det()).is_negative is True,
    )


def check_residual_two_point_limit() -> None:
    slope, amplitude, gamma, critical, lobe = sp.symbols(
        "slope amplitude gamma critical lobe", positive=True
    )
    mu = sp.symbols("mu", nonnegative=True)
    first_diagonal = slope**2
    second_diagonal = mu * lobe
    even_cross = 2 * gamma * slope * amplitude / (critical**2 - gamma**2)
    odd_cross = 2 * critical * slope * amplitude / (critical**2 - gamma**2)
    even_determinant = first_diagonal * second_diagonal - even_cross**2
    odd_determinant = first_diagonal * second_diagonal - odd_cross**2

    _assert_zero(
        "residual even two-point determinant has negative small-mask limit",
        sp.limit(even_determinant, mu, 0) + even_cross**2,
    )
    _assert_zero(
        "residual odd two-point determinant has negative small-mask limit",
        sp.limit(odd_determinant, mu, 0) + odd_cross**2,
    )


def check_shifted_shear_split() -> None:
    a, b, c, alpha, epsilon = sp.symbols(
        "A B c alpha epsilon", positive=True
    )
    q = sp.symbols("q", nonzero=True)
    delta = epsilon / alpha**2
    denominator = a**2 + delta
    multiplier_delta = b * a / denominator
    attenuation_delta = a**2 / denominator
    residual_delta = delta * b / denominator
    residual_mask_delta = delta / denominator

    shifted_multiplier = (b - c * a) * a / denominator
    shifted_residual = q * (
        b - c * a - shifted_multiplier * a
    )
    _assert_zero(
        "shifted regularized multiplier carries attenuated shear",
        shifted_multiplier - (multiplier_delta - c * attenuation_delta),
    )
    _assert_zero(
        "shifted residual carries complementary shear",
        shifted_residual
        - q * (residual_delta - c * residual_mask_delta * a),
    )
    _assert_zero(
        "transport and residual exactly restore shifted first moment",
        q * shifted_multiplier * a + shifted_residual - q * (b - c * a),
    )

    # A scalar Hermitian-form shadow guards the common q factor in both signed
    # defects.  With qbar*q=alpha^2, O(qA,q*mu*A) scales by alpha^2; omitting
    # q from the second slot leaves a frequency-dependent phase.
    qbar, mu, base_form = sp.symbols(
        "qbar mu base_form", nonzero=True
    )
    correct_form_slot = qbar * q * mu * base_form
    omitted_q_slot = qbar * mu * base_form
    transport_shear_defect = c * correct_form_slot
    residual_shear_defect = -c * correct_form_slot
    _require(
        "omitting q from shifted form slot changes the symbolic form",
        sp.simplify(correct_form_slot - omitted_q_slot) != 0,
    )
    _assert_zero(
        "opposite signed shifted form defects cancel",
        transport_shear_defect + residual_shear_defect,
    )


def main() -> None:
    check_tikhonov_scalar_identities()
    check_logarithmic_and_arctangent_derivatives()
    check_mixed_bezoutian_split()
    check_simple_zero_transport_sign()
    check_two_channel_lyapunov_block()
    check_origin_zero_hankel_shadow()
    check_residual_two_point_limit()
    check_shifted_shear_split()
    print(
        "Post-C-80 Tikhonov finite algebra passed; no analytic zero theorem, "
        "operator-limit theorem, parity sign, T-001, Stieltjes bridge, or RH "
        "conclusion is licensed by this checker alone."
    )


if __name__ == "__main__":
    main()
