"""Exact finite algebra for the C-78 transport-obstruction refinement.

The checker guards sheet reconstruction, the positive-tail first-moment split,
the C-78 first-row implication, simple-zero packet scaling, the formal source
quotient, and the finite-horizon residual identity.  Positivity of the actual
theta source, Conrey's theorem, analytic multiplier domains, weak-operator
limits, either Hankel sign, T-001, the Stieltjes bridge, and RH remain outside
this finite checker.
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


def check_sheet_reconstruction() -> None:
    c_minus, c_plus, d_minus, d_plus = sp.symbols(
        "c_minus c_plus d_minus d_plus", real=True
    )
    c_state = sp.Matrix([-c_minus, c_plus])
    d_state = sp.Matrix([d_minus, d_plus])

    # U_C and U_D reconstruct the negative and positive full-line samples.
    reconstructed_c = sp.Matrix([-c_state[0], c_state[1]])
    reconstructed_d = sp.Matrix([d_state[0], d_state[1]])
    _assert_zero(
        "C-sheet unitary reconstructs the full-line samples",
        reconstructed_c - sp.Matrix([c_minus, c_plus]),
    )
    _assert_zero(
        "D-sheet unitary reconstructs the full-line samples",
        reconstructed_d - sp.Matrix([d_minus, d_plus]),
    )
    _assert_zero(
        "C-sheet squared norm is the full-line squared norm",
        c_state.dot(c_state) - c_minus**2 - c_plus**2,
    )
    _assert_zero(
        "D-sheet squared norm is the full-line squared norm",
        d_state.dot(d_state) - d_minus**2 - d_plus**2,
    )


def check_source_position_split() -> None:
    r, y = sp.symbols("r y", nonnegative=True)
    x1, x2, w1, w2 = sp.symbols("x1 x2 w1 w2", positive=True)
    h0 = w1 + w2
    h1 = (r + x1) * w1 + (r + x2) * w2

    _assert_zero(
        "first theta moment is output position plus source position",
        h1 - r * h0 - (x1 * w1 + x2 * w2),
    )
    _assert_zero(
        "tail lower-bound remainder retains every positive weight",
        h1 - y * h0 - (r * h0 + (x1 - y) * w1 + (x2 - y) * w2),
    )


def check_c78_first_row() -> None:
    a, c = sp.symbols("a c", real=True)
    h0, c_minus, h1, d_minus = sp.symbols(
        "h0 c_minus h1 d_minus", real=True
    )
    transport = sp.Matrix([[a, 0], [c, -a]])
    c_state = sp.Matrix([-h0, c_minus])
    d_state = sp.Matrix([-h1, d_minus])
    defect = d_state - transport * c_state
    _assert_zero(
        "C-78 zero upper-right block forces the positive-tail first row",
        defect[0] + h1 - a * h0,
    )


def check_simple_zero_packet_scaling() -> None:
    r, a, moment_0, moment_2 = sp.symbols(
        "R a M0 M2", positive=True
    )
    c_norm_squared = a**2 * moment_2 / r**2
    d_norm_squared = a**2 * moment_0
    ratio_squared = sp.simplify(d_norm_squared / c_norm_squared)
    _assert_zero(
        "simple-zero packet ratio grows quadratically in scale",
        ratio_squared - r**2 * moment_0 / moment_2,
    )


def check_formal_source_quotient() -> None:
    a, a_prime, h = sp.symbols("A A_prime h", nonzero=True)
    b = sp.I * a_prime
    multiplier = b / a
    _assert_zero("source quotient maps Ah to Bh", multiplier * (a * h) - b * h)
    _require(
        "source quotient is purely imaginary for real nonzero A and A prime",
        sp.simplify(sp.conjugate(multiplier) + multiplier) == 0,
    )


def check_signed_horizon_residual() -> None:
    a, b, c, d, e1, e2, x1, x2 = sp.symbols(
        "a b c d e1 e2 x1 x2", real=True
    )
    transport = sp.Matrix([[a, b], [c, d]])
    state = sp.Matrix([x1, x2])
    residual = sp.Matrix([e1, e2])

    for sigma in (-1, 1):
        multiplier = sp.Matrix(
            [[1, sp.Rational(sigma, 2)], [sp.Rational(sigma, 2), 0]]
        )
        first_moment = transport * state + residual
        target = 2 * (first_moment.T * multiplier * state)[0]
        lyapunov = transport.T * multiplier + multiplier * transport
        split = (state.T * lyapunov * state)[0] + 2 * (
            residual.T * multiplier * state
        )[0]
        _assert_zero(
            f"finite-horizon signed residual identity sigma={sigma}",
            target - split,
        )


def main() -> None:
    check_sheet_reconstruction()
    check_source_position_split()
    check_c78_first_row()
    check_simple_zero_packet_scaling()
    check_formal_source_quotient()
    check_signed_horizon_residual()
    print(
        "C-78 transport-obstruction finite algebra passed; no analytic "
        "boundedness theorem, unbounded cone, Hankel sign, T-001, Stieltjes "
        "bridge, or RH conclusion is licensed by this checker alone."
    )


if __name__ == "__main__":
    main()
