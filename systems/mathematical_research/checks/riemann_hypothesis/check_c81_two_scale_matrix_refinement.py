"""Exact finite algebra for the post-C-81 two-scale matrix refinement.

The checker guards the generic dyadic polyphase/Hadamard reflection, its
Fourier jet lift and invariant metric, the exact base/tail state frame,
classification of pointwise color transports, the Tikhonov color residual,
and the factorwise two-body/collision discriminators.  It does not prove the
analytic theta identities, operator-domain passage, finite-horizon limits,
either parity sign, T-001, the Stieltjes bridge, or RH.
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


def check_generic_polyphase_reflection() -> None:
    alpha = sp.sqrt(2) / 2
    j = alpha * sp.Matrix([[-1, 1], [1, 1]])
    _assert_zero("Hadamard involution", j**2 - sp.eye(2))
    _assert_zero("Hadamard orthogonality", j.T * j - sp.eye(2))

    phi_x, phi_xc = sp.symbols("phi_x phi_xc", real=True)
    current = sp.Matrix([phi_x - alpha * phi_xc, alpha * phi_xc])
    reflected = sp.Matrix([phi_xc - alpha * phi_x, alpha * phi_x])
    _assert_zero(
        "polyphase reflection follows from evenness and the filter",
        current - j * reflected,
    )

    tensor = sp.kronecker_product(j, j)
    expected = sp.Rational(1, 2) * sp.Matrix(
        [
            [1, -1, -1, 1],
            [-1, -1, 1, 1],
            [-1, 1, -1, 1],
            [1, 1, 1, 1],
        ]
    )
    _assert_zero("two-body lift is factorwise Hadamard tensor", tensor - expected)
    _assert_zero("two-body lift remains orthogonal", tensor.T * tensor - sp.eye(4))


def check_fourier_base_tail_frame() -> None:
    a, b, c, q = sp.symbols("A B c q", nonzero=True)
    v = sp.Matrix([1 - q, q])
    e = sp.Matrix([1, -1])
    s = sp.Matrix([1, 1])

    color_a = v * a
    color_b = v * b + c * q * e * a
    _assert_zero("base-tail values compress to A", (s.T * color_a)[0] - a)
    _assert_zero("base-tail moments compress to B", (s.T * color_b)[0] - b)

    frame = sp.Matrix(
        [
            [color_a[0], color_a[1]],
            [color_b[0], color_b[1]],
        ]
    )
    _assert_zero("base-tail frame determinant", frame.det() + c * q * a**2)
    _assert_zero(
        "base-tail Wronskian is the fixed shear",
        color_a[0] * color_b[1] - color_a[1] * color_b[0] + c * q * a**2,
    )

    tail_state = sp.Matrix([q * a, q * (b - c * a)])
    base_state = sp.Matrix([(1 - q) * a, (1 - q) * b + c * q * a])
    triangular = sp.Matrix(
        [[1 / q - 1, 0], [c / q, 1 / q - 1]]
    )
    _assert_zero("exact triangular tail-to-base state map", triangular * tail_state - base_state)


def check_pointwise_transport_family() -> None:
    a, b, c, q, u, w = sp.symbols("A B c q u w", nonzero=True)
    m = b / a
    v = sp.Matrix([1 - q, q])
    e = sp.Matrix([1, -1])
    s = sp.Matrix([1, 1])
    n = sp.Matrix([q, q - 1])
    basis = sp.Matrix.hstack(v, e)
    inverse = sp.Matrix.vstack(s.T, n.T)
    _assert_zero("total-contrast basis inverse", inverse * basis - sp.eye(2))

    transport = basis * sp.Matrix([[m, u], [c * q, w]]) * inverse
    color_a = v * a
    color_b = v * b + c * q * e * a
    _assert_zero("general pointwise color family maps the physical line", transport * color_a - color_b)
    _assert_zero("off-range entries do not affect physical input", n.T * color_a)
    _assert_zero("transport compression recovers singular quotient", (s.T * transport * v)[0] - m)

    natural = m * sp.eye(2) + c * q * e * s.T
    _assert_zero("natural Jordan color extension", natural * color_a - color_b)
    nilpotent = e * s.T
    _assert_zero("color shear is nilpotent", nilpotent**2)

    zero_input = color_a.subs(a, 0)
    zero_output = color_b.subs(a, 0)
    _assert_zero("simple-zero color input vanishes", zero_input)
    _require(
        "simple-zero color moment remains nonzero",
        zero_output != sp.zeros(2, 1),
    )


def check_tikhonov_color_split() -> None:
    a, b, c, q = sp.symbols("A B c q", nonzero=True)
    lam, mu = sp.symbols("lambda mu", real=True)
    v = sp.Matrix([1 - q, q])
    e = sp.Matrix([1, -1])
    s = sp.Matrix([1, 1])
    color_a = v * a
    color_b = v * b + c * q * e * a
    m_epsilon = lam * b / a
    transport = m_epsilon * sp.eye(2) + c * q * lam * e * s.T
    _assert_zero("global Tikhonov color map is attenuated target", transport * color_a - lam * color_b)

    # Impose the exact partition explicitly so the checker does not assume it.
    residual = (color_b - transport * color_a).subs(lam, 1 - mu)
    _assert_zero("Tikhonov masks leave mu times both colors", residual - mu * color_b)
    origin_residual = residual.subs(b, 0)
    _assert_zero(
        "origin residual retains the opposite shear",
        origin_residual - mu * c * q * e * a,
    )


def check_reflection_jet_metric_and_pick_defect() -> None:
    c, u, vbar = sp.symbols("c U Vbar", real=True)
    alpha = sp.sqrt(2) / 2
    j = alpha * sp.Matrix([[-1, 1], [1, 1]])
    scattering_u = u * j
    scattering_v_star = vbar * j.T
    _assert_zero(
        "matrix Pick defect is the identity kernel",
        sp.eye(2) - scattering_u * scattering_v_star - (1 - u * vbar) * sp.eye(2),
    )

    moment_involution = sp.Matrix([[1, 0], [-c, -1]])
    metric = sp.Matrix(
        [[1 + c**2 / 4, c / 2], [c / 2, 1]]
    )
    _assert_zero("jet metric has determinant one", metric.det() - 1)
    _assert_zero(
        "jet involution preserves the positive metric",
        moment_involution.T * metric * moment_involution - metric,
    )

    jet_involution = sp.kronecker_product(moment_involution, j)
    jet_metric = sp.kronecker_product(metric, sp.eye(2))
    _assert_zero(
        "four-state Hadamard jet preserves the tensor metric",
        jet_involution.T * jet_metric * jet_involution - jet_metric,
    )


def check_collision_discriminators() -> None:
    _require("S=50 collision", 1**2 + 7**2 == 5**2 + 5**2)
    _require(
        "S=50 collision retains different Delta",
        abs(1**2 - 7**2) != abs(5**2 - 5**2),
    )
    _require("Delta=24 collision", abs(5**2 - 1**2) == abs(7**2 - 5**2))
    _require(
        "Delta=24 collision retains different S",
        5**2 + 1**2 != 7**2 + 5**2,
    )
    _require(
        "all collision labels occupy the odd-odd polyphase cell",
        all(index % 2 == 1 for index in (1, 5, 7)),
    )


def main() -> None:
    check_generic_polyphase_reflection()
    check_fourier_base_tail_frame()
    check_pointwise_transport_family()
    check_tikhonov_color_split()
    check_reflection_jet_metric_and_pick_defect()
    check_collision_discriminators()
    print(
        "Exact C-82 finite algebra passed; no theta sign, all-order theorem, "
        "Stieltjes bridge, or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
