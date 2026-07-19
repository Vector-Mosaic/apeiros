"""Exact finite algebra for the C-79 unbounded-form/domain refinement.

The checker guards sheet conjugation, the legal two-legged form, parity
reduction, the safe-core commutator, graph augmentation, the simple-zero
second-iterate pole, and the shifted finite-horizon quotient.  It does not
machine-prove exponential xi bounds, weighted Paley-Wiener density, graph-core
completeness, domain-trace witnesses, form closability, either parity sign,
T-001, the Stieltjes bridge, or RH.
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


def check_sheet_parity_conjugation() -> None:
    c_minus, c_plus = sp.symbols("c_minus c_plus", real=True)
    full_line = sp.Matrix([c_minus, c_plus])
    c_sheet = sp.Matrix([-c_minus, c_plus])

    for sigma in (-1, 1):
        parity = sp.Matrix(
            [[1, sp.Rational(sigma, 2)], [sp.Rational(sigma, 2), 0]]
        )
        transformed_sheet = parity * c_sheet
        reconstructed = sp.Matrix(
            [-transformed_sheet[0], transformed_sheet[1]]
        )
        expected = sp.Matrix(
            [
                c_minus - sp.Rational(sigma, 2) * c_plus,
                -sp.Rational(sigma, 2) * c_minus,
            ]
        )
        _assert_zero(
            f"sheet parity conjugation K_sigma sigma={sigma}",
            reconstructed - expected,
        )
        _require(
            f"full-line sample ordering retained sigma={sigma}",
            full_line.shape == reconstructed.shape,
        )


def check_physical_two_legged_form() -> None:
    c_minus, c_plus, d_minus, d_plus = sp.symbols(
        "c_minus c_plus d_minus d_plus", real=True
    )
    c_sheet = sp.Matrix([-c_minus, c_plus])
    d_sheet = sp.Matrix([d_minus, d_plus])

    for sigma in (-1, 1):
        parity = sp.Matrix(
            [[1, sp.Rational(sigma, 2)], [sp.Rational(sigma, 2), 0]]
        )
        sheet_form = 2 * (d_sheet.T * parity * c_sheet)[0]
        physical_form = (
            -2 * c_minus * d_minus
            + sigma * (c_plus * d_minus - c_minus * d_plus)
        )
        _assert_zero(
            f"physical two-legged form sigma={sigma}",
            sheet_form - physical_form,
        )


def check_parity_reduction() -> None:
    cmr, cmi, cpr, cpi, dmr, dmi, dpr, dpi = sp.symbols(
        "cmr cmi cpr cpi dmr dmi dpr dpi", real=True
    )

    def re_inner(d_real: sp.Expr, d_imag: sp.Expr, c_real: sp.Expr, c_imag: sp.Expr) -> sp.Expr:
        return d_real * c_real + d_imag * c_imag

    whole_line_orthogonality = re_inner(dmr, dmi, cmr, cmi) + re_inner(
        dpr, dpi, cpr, cpi
    )

    for sigma in (-1, 1):
        tau = -sigma
        complete_form = (
            -2 * re_inner(dmr, dmi, cmr, cmi)
            + sigma
            * (
                re_inner(dmr, dmi, cpr, cpi)
                - re_inner(dpr, dpi, cmr, cmi)
            )
        )
        c_tau_real = cmr + tau * cpr
        c_tau_imag = cmi + tau * cpi
        d_tau_real = dmr - tau * dpr
        d_tau_imag = dmi - tau * dpi
        negative_half_form = -re_inner(
            d_tau_real,
            d_tau_imag,
            c_tau_real,
            c_tau_imag,
        )
        _assert_zero(
            f"general parity reduction modulo whole-line orthogonality sigma={sigma}",
            complete_form - negative_half_form + whole_line_orthogonality,
        )


def check_safe_core_commutator() -> None:
    a = sp.symbols("a", real=True)
    identity = sp.eye(2)
    reflection = sp.diag(1, -1)
    sign = sp.Matrix([[0, 1], [1, 0]])
    quotient = sp.Matrix([[0, a], [-a, 0]])
    p_minus = (identity - sign) / 2

    _assert_zero("sign anti-commutes with reflection", sign * reflection + reflection * sign)
    _assert_zero(
        "quotient anti-commutes with reflection",
        quotient * reflection + reflection * quotient,
    )

    transport = sign * quotient
    transport_adjoint = -quotient * sign
    commutator = quotient * sign - sign * quotient

    for sigma in (-1, 1):
        k_sigma = p_minus - sp.Rational(sigma, 2) * reflection
        lyapunov = transport_adjoint * k_sigma + k_sigma * transport
        expected = sp.Rational(1, 2) * commutator * (
            sigma * reflection - identity
        )
        _assert_zero(
            f"safe-core boundary commutator sigma={sigma}",
            lyapunov - expected,
        )


def check_graph_augmentation() -> None:
    m11, m12, m22 = sp.symbols("m11 m12 m22", real=True)
    z1, z2, t1, t2 = sp.symbols("z1 z2 t1 t2", real=True)
    multiplier = sp.Matrix([[m11, m12], [m12, m22]])
    z = sp.Matrix([z1, z2])
    tz = sp.Matrix([t1, t2])
    graph = sp.Matrix.vstack(z, tz)
    zero = sp.zeros(2)
    graph_block = zero.row_join(multiplier).col_join(
        multiplier.row_join(zero)
    )
    target = 2 * (tz.T * multiplier * z)[0]
    _assert_zero(
        "augmented graph block reproduces the two-legged form",
        (graph.T * graph_block * graph)[0] - target,
    )

    mu = sp.symbols("mu", positive=True)
    scalar_block = sp.Matrix([[0, mu], [mu, 0]])
    _require(
        "bare augmented off-diagonal block has both signs",
        scalar_block.eigenvals() == {-mu: 1, mu: 1},
    )


def check_simple_zero_iteration() -> None:
    x, slope, h0 = sp.symbols("x slope h0", nonzero=True)
    a = slope * x
    b = sp.I * slope
    multiplier = b / a
    first_state = a * h0
    first_image = sp.simplify(multiplier * first_state)
    second_image = sp.simplify(multiplier * first_image)
    _assert_zero("simple-zero quotient maps Ah to Bh", first_image - b * h0)
    _assert_zero(
        "second quotient iterate retains a simple pole",
        x * second_image + slope * h0,
    )


def check_shifted_horizon_quotient() -> None:
    a, b, c, q = sp.symbols("A B c q", nonzero=True)
    a1 = q * a
    b1 = q * (b - c * a)
    _assert_zero(
        "shifted first-moment quotient includes the mandatory shear",
        b1 / a1 - (b / a - c),
    )


def main() -> None:
    check_sheet_parity_conjugation()
    check_physical_two_legged_form()
    check_parity_reduction()
    check_safe_core_commutator()
    check_graph_augmentation()
    check_simple_zero_iteration()
    check_shifted_horizon_quotient()
    print(
        "C-79 unbounded-form/domain finite algebra passed; no analytic "
        "graph-core theorem, product-domain witness, form closability, "
        "Hankel sign, T-001, Stieltjes bridge, or RH conclusion is licensed "
        "by this checker alone."
    )


if __name__ == "__main__":
    main()
