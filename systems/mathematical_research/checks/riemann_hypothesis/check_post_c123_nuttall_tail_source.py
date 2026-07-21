"""Exact finite checks for the post-C-123 Nuttall tail-source pass.

This checker verifies finite algebra and directed interval witnesses behind
C-124 through C-126 and CE-120 through CE-122:

* the normalized one-component first-tail Wronskians through order five;
* the polynomial inequalities used to prove one-component RR5;
* the even-origin factorization of the complete first-tail Wronskians;
* a directed-Arb witness that the bare theta kernel is not RR5;
* a directed-Arb witness against a positive symmetrized component expansion;
* the arithmetic inequality used to prove positivity of the Laplace density;
  and
* the negative jump limit for the rejected scalar multiplicative-TP closure.

It does not prove RR5 for the complete theta tail, the mixed J_p inequality,
an all-order coefficient theorem, either Hankel ladder, the Stieltjes bridge,
or RH.
"""

from __future__ import annotations

import itertools

import sympy as sp
from flint import arb, arb_mat, ctx


ctx.dps = 110


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


Q = sp.symbols("q", positive=True)
R = sp.symbols("R", positive=True)
X = sp.symbols("x", nonnegative=True)


def derivative_polynomials(maximum_order: int) -> list[sp.Expr]:
    """Return P_j with Phi_n^(j)=B_n P_j(q)."""

    values = [2 * Q - 3]
    for _ in range(maximum_order):
        previous = values[-1]
        values.append(
            sp.expand((5 - 4 * Q) * previous + 4 * Q * sp.diff(previous, Q))
        )
    return values


P = derivative_polynomials(8)


def shifted_coefficients(expression: sp.Expr) -> list[sp.Expr]:
    """Return coefficients after the exact substitution q=x+3."""

    polynomial = sp.Poly(sp.expand(expression.subs(Q, X + 3)), X)
    return polynomial.all_coeffs()


def require_positive_shift_coefficients(expression: sp.Expr, label: str) -> None:
    """Certify positivity for q>=3 by nonnegative shifted coefficients."""

    coefficients = shifted_coefficients(expression)
    require(all(value > 0 for value in coefficients), f"{label} shift is not positive")


def verify_single_component_rr5_algebra() -> None:
    """Verify the exact normalized determinant formulas and their signs."""

    entries = [sp.Rational(1, 2) - R / 8]
    entries.extend(-P[k - 1] / Q**k for k in range(1, 9))

    determinants = {}
    for order in range(1, 6):
        matrix = sp.Matrix(order, order, lambda i, j: entries[i + j])
        epsilon = (-1) ** (order * (order - 1) // 2)
        determinants[order] = sp.factor(
            epsilon * matrix.det() * Q ** (order * (order - 1) // 2)
        )

    a2 = 8 * Q**2 - 30 * Q + 15
    a3 = 64 * Q**4 - 480 * Q**3 + 1380 * Q**2 - 1380 * Q + 675
    a4 = (
        512 * Q**6
        - 5760 * Q**5
        + 30240 * Q**4
        - 85560 * Q**3
        + 127980 * Q**2
        - 125550 * Q
        + 61425
    )
    a5 = (
        4096 * Q**8
        - 61440 * Q**7
        + 468480 * Q**6
        - 2208000 * Q**5
        + 6667920 * Q**4
        - 13258080 * Q**3
        + 19542600 * Q**2
        - 19164600 * Q
        + 9398025
    )
    b3 = -64 * Q**3 - 48 * Q**2 - 864 * Q + 540
    b4 = (
        -512 * Q**5
        + 5632 * Q**4
        - 16416 * Q**3
        + 64464 * Q**2
        - 78600 * Q
        + 49140
    )
    b5 = (
        -4096 * Q**7
        + 60416 * Q**6
        - 452352 * Q**5
        + 1684800 * Q**4
        - 5512704 * Q**3
        + 9848160 * Q**2
        - 11990160 * Q
        + 7518420
    )
    expected = {
        1: (4 - R) / 8,
        2: (a2 * R + 24 * Q + 12) / (8 * Q),
        3: -2 * (a3 * R + b3) / Q**2,
        4: 1024 * (a4 * R + b4) / Q**3,
        5: -25165824 * (a5 * R + b5) / Q**4,
    }
    for order in range(1, 6):
        require(
            sp.cancel(determinants[order] - expected[order]) == 0,
            f"normalized component determinant formula failed at order {order}",
        )

    s1 = 1 / Q + sp.Rational(1, 4) / Q**2
    s2 = s1 - sp.Rational(3, 16) / Q**3
    s3 = s2 + sp.Rational(21, 64) / Q**4

    # The scaled incomplete gamma term satisfies S2 < R < S3 and R < S1.
    # The following exact shifted-polynomial checks are the sign comparisons
    # used in the written proof for every q>=pi>3.
    require_positive_shift_coefficients(
        sp.together(a2 * s1 + 24 * Q + 12).as_numer_denom()[0],
        "order-two negative-coefficient branch",
    )
    require_positive_shift_coefficients(a3, "order-three R coefficient")
    require_positive_shift_coefficients(
        -sp.together(a3 * s1 + b3).as_numer_denom()[0],
        "order-three upper comparison",
    )
    require_positive_shift_coefficients(
        sp.together(a4 * s1 + b4).as_numer_denom()[0],
        "order-four negative-coefficient branch",
    )
    require_positive_shift_coefficients(
        sp.together(a4 * s2 + b4).as_numer_denom()[0],
        "order-four positive-coefficient branch",
    )
    require_positive_shift_coefficients(a5, "order-five R coefficient")
    require_positive_shift_coefficients(
        -sp.together(a5 * s3 + b5).as_numer_denom()[0],
        "order-five upper comparison",
    )
    print("exact one-component first-tail RR5 algebra verified")


def verify_even_origin_factorization() -> None:
    """Verify the complete first-tail endpoint square identities."""

    tail, phi0, phi2, phi4, phi6 = sp.symbols("T phi0 phi2 phi4 phi6")
    derivatives = [tail, -phi0, 0, -phi2, 0, -phi4, 0, -phi6, 0]
    expected = {
        2: -phi0**2,
        3: -tail * phi2**2,
        4: (phi0 * phi4 - phi2**2) ** 2,
        5: tail * (phi2 * phi6 - phi4**2) ** 2,
    }
    for order, target in expected.items():
        matrix = sp.Matrix(order, order, lambda i, j: derivatives[i + j])
        require(
            sp.expand(matrix.det() - target) == 0,
            f"even-origin factorization failed at order {order}",
        )
    print("exact complete-tail even-origin Wronskian factorization verified")


def arb_poly_eval(polynomial: sp.Expr, value: arb) -> arb:
    """Evaluate an integer polynomial at an Arb ball."""

    coefficients = [int(item) for item in sp.Poly(polynomial, Q).all_coeffs()]
    result = arb(0)
    for coefficient in coefficients:
        result = result * value + coefficient
    return result


def symmetric_error(radius: arb) -> arb:
    """Return a zero-centered Arb ball with the supplied upper radius."""

    return arb(0, radius.upper())


def gaussian_tail_bound(q: arb, order: int, first_n: int) -> arb:
    """Bound the omitted normalized Phi derivative components at q=pi."""

    coefficient_sum = sum(
        abs(int(item)) for item in sp.Poly(P[order], Q).all_coeffs()
    )
    degree = 2 * order + 4
    n = first_n
    first = (
        coefficient_sum
        * q
        * arb(n) ** degree
        * (-arb(n * n - 1) * q).exp()
    )
    ratio = (
        (arb(n + 1) / n) ** degree
        * (-arb(2 * n + 1) * q).exp()
    )
    require(ratio.upper() < 1, "Gaussian derivative-tail ratio is not below one")
    return first / (1 - ratio)


def verify_bare_kernel_order_five_failure() -> None:
    """Certify W_5[Phi](0)<0 with explicit omitted theta-tail bounds."""

    q = arb.pi()
    retained = 8
    derivatives: list[arb] = []
    for order in range(9):
        value = arb(0)
        for n in range(1, retained + 1):
            n2 = n * n
            value += (
                n2
                * (-arb(n2 - 1) * q).exp()
                * arb_poly_eval(P[order], n2 * q)
                / q**order
            )
        value += symmetric_error(
            gaussian_tail_bound(q, order, retained + 1)
        )
        derivatives.append(value)

    matrix = arb_mat(
        [[derivatives[i + j] for j in range(5)] for i in range(5)]
    )
    witness = matrix.det()
    require(witness.upper() < 0, "bare theta order-five witness is not negative")
    print(f"directed-Arb bare-kernel W5(0) witness = {witness}")


def component_tail_vector(n: int, q: arb) -> list[arb]:
    """Return the normalized first-tail derivative vector through order eight."""

    n2 = n * n
    argument = n2 * q
    damping = (-arb(n2 - 1) * q).exp()
    scaled_gamma = (
        argument.exp()
        * argument.gamma_upper(arb(5) / 4)
        / argument ** (arb(5) / 4)
    )
    values = [n2 * damping * (arb(1) / 2 - scaled_gamma / 8)]
    for order in range(1, 9):
        values.append(
            -n2
            * damping
            * arb_poly_eval(P[order - 1], argument)
            / q**order
        )
    return values


def verify_negative_symmetrized_component_package() -> None:
    """Certify the first n=1/n=2 homogeneous mixed package is negative."""

    components = [component_tail_vector(n, arb.pi()) for n in (1, 2)]
    coefficient = arb(0)
    for labels in itertools.product((0, 1), repeat=5):
        if sum(labels) != 1:
            continue
        matrix = arb_mat(
            [
                [components[labels[j]][i + j] for j in range(5)]
                for i in range(5)
            ]
        )
        coefficient += matrix.det()
    require(coefficient.upper() < 0, "mixed component coefficient is not negative")
    print(f"directed-Arb first mixed component coefficient = {coefficient}")


def verify_density_inequality_and_jump_obstruction() -> None:
    """Check the exact algebra used for density positivity and scalar-TP failure."""

    root_n = sp.symbols("root_n", positive=True)
    n = root_n**2
    right_gap = sp.factor(
        root_n
        + 1 / (2 * root_n)
        - (2 * n + 1) / (n + 1)
    )
    target_gap = (2 * n + 1) * (root_n - 1) ** 2 / (
        2 * root_n * (n + 1)
    )
    require(
        sp.cancel(right_gap - target_gap) == 0,
        "arithmetic density-gap identity failed",
    )
    require(
        sp.expand((2 * n + 1) ** 2 - 4 * n * (n + 1)) == 1,
        "strict arithmetic density comparison failed",
    )
    require(
        sp.cancel(
            2 * n * root_n / (n + 1)
            - (2 * root_n - 1)
            - (root_n - 1) ** 2 / (n + 1)
        )
        == 0,
        "density integral-bound gap failed",
    )

    left_value, jump = sp.symbols("L jump", positive=True)
    toeplitz_limit = left_value**2 - left_value * (left_value + jump)
    require(
        sp.expand(toeplitz_limit + left_value * jump) == 0,
        "scalar multiplicative-TP jump limit failed",
    )

    z = sp.symbols("z", positive=True)
    mixture = sp.exp(-z) + sp.exp(4 - 5 * z)
    first_log_derivative = z * sp.diff(mixture, z)
    second_log_derivative = z * sp.diff(first_log_derivative, z)
    curvature_at_one = sp.simplify(
        (
            mixture * second_log_derivative - first_log_derivative**2
        ).subs(z, 1)
        / mixture.subs(z, 1) ** 2
    )
    require(
        curvature_at_one == 1,
        "positive two-atom Laplace log-coordinate witness failed",
    )
    print("exact Laplace-density positivity and scalar-jump obstruction algebra verified")


def main() -> None:
    verify_single_component_rr5_algebra()
    verify_even_origin_factorization()
    verify_bare_kernel_order_five_failure()
    verify_negative_symmetrized_component_package()
    verify_density_inequality_and_jump_obstruction()
    print(
        "Post-C-123 Nuttall tail-source checks passed. No complete-theta "
        "RR5, all-order, Hankel, Stieltjes, or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
