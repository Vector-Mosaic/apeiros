"""Exact algebra checks for the post-C-72 color/level intertwiner audit.

These checks guard finite symbolic identities and finite character sums only.
They do not prove a Hankel sign, an infinite-dimensional intertwiner, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, value: sp.Expr | sp.MatrixBase) -> None:
    if isinstance(value, sp.MatrixBase):
        reduced = value.applyfunc(sp.factor)
        if reduced != sp.zeros(*value.shape):
            raise AssertionError(f"{label}: {reduced}")
    elif sp.factor(value) != 0:
        raise AssertionError(f"{label}: {sp.factor(value)}")
    print(f"PASS: {label}")


def sector_and_pick_checks() -> None:
    """Guard the exact sum/difference scattering and its qualification."""
    u, v, alpha = sp.symbols("U V alpha")
    identity = sp.eye(2)
    p_sum = sp.Matrix([[1, 1], [1, 1]]) / 2
    p_diff = sp.Matrix([[1, -1], [-1, 1]]) / 2
    q_plus = sp.diag(1, 0)

    _assert_zero("sum projection", p_sum * p_sum - p_sum)
    _assert_zero("difference projection", p_diff * p_diff - p_diff)
    _assert_zero("orthogonal color sectors", p_sum * p_diff)
    _assert_zero("complete color sectors", p_sum + p_diff - identity)

    def blaschke(z: sp.Expr) -> sp.Expr:
        return z**2 * (z - alpha) / (1 - alpha * z)

    b_u = blaschke(u)
    b_v = blaschke(v)
    scattering_u = p_sum + b_u * p_diff
    scattering_v_star = p_sum + b_v * p_diff
    pick = (1 - b_u * b_v) / (1 - u * v)
    _assert_zero(
        "matrix Pick defect is difference-sector only",
        (identity - scattering_u * scattering_v_star) / (1 - u * v)
        - pick * p_diff,
    )
    _assert_zero("defect annihilates the theta sum sector", p_sum * pick * p_diff)
    _assert_zero(
        "physical residue selection can synthetically rotate the defect",
        p_sum * q_plus * (pick * p_diff) * q_plus * p_sum - pick * p_sum / 4,
    )

    _assert_zero("Blaschke reciprocal identity", b_u * blaschke(1 / u) - 1)
    x_u = 1 + b_u
    _assert_zero(
        "formal sum-to-difference twisted multiplier",
        x_u - b_u * (1 + blaschke(1 / u)),
    )


def level_filter_checks() -> None:
    """Guard the component coefficients of a separable dyadic filter."""
    alpha = sp.symbols("alpha", nonzero=True)
    coefficients = sp.symbols("f0:6")
    weights = [
        sum(coefficients[j] * alpha ** (-j) for j in range(v + 1))
        for v in range(len(coefficients))
    ]
    solution = sp.solve(
        [weight - 1 for weight in weights], coefficients, dict=True
    )
    expected = [{coefficients[0]: 1, **{item: 0 for item in coefficients[1:]}}]
    if solution != expected:
        raise AssertionError(f"level-filter uniqueness: {solution}")
    print("PASS: exact theta-label matching forces the identity level filter")


def color_mixture_checks() -> None:
    """Guard the first three logarithmic coefficients of a color mixture."""
    x, q = sp.symbols("x q")
    p0, p1, p2, n0, n1, n2 = sp.symbols("p0 p1 p2 n0 n1 n2")

    def h_series(m0: sp.Expr, m1: sp.Expr, m2: sp.Expr) -> sp.Expr:
        return (
            1
            + m0 * x
            + (m0**2 - m1) * x**2 / 2
            + (m0**3 - 3 * m0 * m1 + 2 * m2) * x**3 / 6
        )

    h_plus = h_series(p0, p1, p2)
    h_minus = h_series(n0, n1, n2)
    h_total = sp.expand(q * h_plus + (1 - q) * h_minus)
    logarithmic = sp.series(sp.diff(h_total, x) / h_total, x, 0, 3).removeO()
    observed = (
        sp.expand(logarithmic).coeff(x, 0),
        -sp.expand(logarithmic).coeff(x, 1),
        sp.expand(logarithmic).coeff(x, 2),
    )
    delta0 = p0 - n0
    delta1 = p1 - n1
    expected = (
        q * p0 + (1 - q) * n0,
        q * p1 + (1 - q) * n1 - q * (1 - q) * delta0**2,
        q * p2
        + (1 - q) * n2
        - sp.Rational(3, 2) * q * (1 - q) * delta0 * delta1
        + sp.Rational(1, 2)
        * q
        * (1 - q)
        * (1 - 2 * q)
        * delta0**3,
    )
    for index, (left, right) in enumerate(zip(observed, expected, strict=True)):
        _assert_zero(f"color-mixture logarithmic coefficient m_{index}", left - right)

    r1, r2 = sp.symbols("r1 r2")
    bare_ratio_kernel = sp.Matrix(
        [[1 - r1**2, 1 - r1 * r2], [1 - r2 * r1, 1 - r2**2]]
    )
    _assert_zero(
        "bare ratio kernel has the negative two-point determinant",
        bare_ratio_kernel.det() + (r1 - r2) ** 2,
    )


def boundary_cocycle_checks() -> None:
    """Guard the positive-half-line even-extension correction."""
    alpha = sp.symbols("alpha")
    p0, p1, p2, p3, n2, n3 = sp.symbols("P0 P1 P2 P3 N2 N3")
    psi = p0 - alpha * p1
    signed_relation = p0 - alpha * p1 - n3 + alpha * n2
    reflected_substitution = {n3: psi + alpha * n2}
    _assert_zero(
        "signed companion cross-multiplied relation",
        signed_relation.subs(reflected_substitution),
    )

    # D=E(Psi)-Psi vanishes at s and s+c. At the two reflected points,
    # E(Psi) takes the positive values P3 and P2, while Psi takes N3 and N2.
    d_residual = -(p3 - n3) + alpha * (p2 - n2)
    expected_cocycle = psi - p3 + alpha * p2
    _assert_zero(
        "even-extension defect produces the boundary cocycle",
        d_residual.subs(reflected_substitution) - expected_cocycle,
    )
    even_residual = p0 - alpha * p1 - p3 + alpha * p2
    _assert_zero(
        "direct even-source residual agrees with the defect calculation",
        even_residual - expected_cocycle,
    )


def higher_character_checks() -> None:
    """Guard the higher-degree defect algebra and the mod-16 tensor hook."""
    u, v, alpha = sp.symbols("U V alpha")
    for conductor_exponent in (3, 4, 5):
        degree = conductor_exponent
        b_u = u ** (degree - 1) * (u - alpha) / (1 - alpha * u)
        b_v = v ** (degree - 1) * (v - alpha) / (1 - alpha * v)
        observed = (1 - b_u * b_v) / (1 - u * v)
        expected = sum((u * v) ** j for j in range(degree - 1)) + (
            (1 - alpha**2)
            * (u * v) ** (degree - 1)
            / ((1 - alpha * u) * (1 - alpha * v))
        )
        _assert_zero(f"degree-{degree} character Pick Gram identity", observed - expected)

    phase = sp.symbols("epsilon", nonzero=True)
    pair_involution = sp.Matrix([[0, phase], [1 / phase, 0]])
    _assert_zero(
        "conjugate-character phase block is an involution",
        pair_involution**2 - sp.eye(2),
    )
    degree = 4
    beta_u = u ** (degree - 1) * (u - alpha) / (1 - alpha * u)
    beta_v = v ** (degree - 1) * (v - alpha) / (1 - alpha * v)
    scalar_pick = (1 - beta_u * beta_v) / (1 - u * v)
    pair_defect = (
        sp.eye(2) - (beta_u * pair_involution) * (beta_v * pair_involution)
    ) / (1 - u * v)
    _assert_zero(
        "complex conjugate-pair defect is the scalar Pick kernel times I2",
        pair_defect - scalar_pick * sp.eye(2),
    )

    eta_values = {
        1: sp.Integer(1),
        3: -sp.I,
        5: sp.I,
        7: -sp.Integer(1),
        9: -sp.Integer(1),
        11: sp.I,
        13: -sp.I,
        15: sp.Integer(1),
    }

    def eta(value: int) -> sp.Expr:
        return eta_values.get(value % 16, sp.Integer(0))

    def chi8(value: int) -> int:
        residue = value % 8
        if residue in (1, 7):
            return 1
        if residue in (3, 5):
            return -1
        return 0

    for residue in range(16):
        if sp.factor(eta(residue) ** 2 - chi8(residue)) != 0:
            raise AssertionError(f"eta squared at residue {residue}")
        principal_convolution = sum(
            sp.conjugate(eta(item)) * eta(residue - item) for item in range(16)
        )
        expected_principal = 8 if residue == 0 else (-8 if residue == 8 else 0)
        if sp.factor(principal_convolution - expected_principal) != 0:
            raise AssertionError(f"principal convolution at residue {residue}")
        chi_convolution = sum(
            sp.conjugate(eta(item)) * sp.conjugate(eta(residue - item))
            for item in range(16)
        )
        expected_chi = 4 * (1 + sp.I) * chi8(residue // 2) if residue % 2 == 0 else 0
        if sp.factor(chi_convolution - expected_chi) != 0:
            raise AssertionError(f"chi8 convolution at residue {residue}")
    print("PASS: eta squared gives chi8 on every mod-16 residue")
    print("PASS: mod-16 conjugate convolution gives the principal Ramanujan sum")
    print("PASS: mod-16 same-conjugate convolution gives the signed chi8 allocation")


def main() -> None:
    sector_and_pick_checks()
    level_filter_checks()
    color_mixture_checks()
    boundary_cocycle_checks()
    higher_character_checks()
    print(
        "Color/level intertwiner algebra passed; source-level analytic convergence, "
        "a positive boundary cocycle, either Hankel ladder, T-001, Stieltjes, and RH "
        "remain unproved."
    )


if __name__ == "__main__":
    main()
