"""Exact finite checks for the C-77 feature-composition refinement.

The checker guards the C-50 channel split, the universal C-77 feature
parametrization, the canonical Volterra completion, the Fisher split, and the
finite-dimensional shadow of the bounded two-parity transport cone.  The
analytic source, range, horizon, convergence, and domain arguments remain in
the audit receipt.  No Hankel sign, T-001, Stieltjes bridge, or RH conclusion
is licensed.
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


def check_channel_split() -> None:
    j_s, j_r, boundary = sp.symbols("J_s J_r B", real=True)
    central = (j_s - boundary) / 4
    contrast = (boundary - j_r) / 4
    even = (j_s - j_r) / 4
    odd = (j_s + j_r - 2 * boundary) / 4

    _assert_zero("C-50 even channel is central plus contrast", central + contrast - even)
    _assert_zero("C-50 odd channel is central minus contrast", central - contrast - odd)

    block = sp.Matrix([[central, contrast], [contrast, central]])
    hadamard = sp.Matrix([[1, 1], [1, -1]])
    _assert_zero(
        "Hadamard diagonalization returns the two parity channels",
        hadamard.T * block * hadamard / 2 - sp.diag(even, odd),
    )


def check_universal_feature_parametrization() -> None:
    complex_structure = sp.Matrix([[0, -1], [1, 0]])
    _assert_zero("feature complex structure is skew", complex_structure.T + complex_structure)
    _assert_zero("feature complex structure squares to minus identity", complex_structure**2 + sp.eye(2))

    f_plus = sp.Matrix(sp.symbols("fp0:2", real=True))
    f_minus = sp.Matrix(sp.symbols("fm0:2", real=True))
    u = (f_plus + f_minus) / 2
    v = complex_structure * (f_minus - f_plus) / 2
    _assert_zero("C-77 inverse map recovers the plus feature", u + complex_structure * v - f_plus)
    _assert_zero("C-77 inverse map recovers the minus feature", u - complex_structure * v - f_minus)

    diagonal = (u.T * u)[0] + (v.T * v)[0]
    cross = (u.T * complex_structure * v)[0] - (v.T * complex_structure * u)[0]
    _assert_zero("C-77 plus Gram is diagonal plus cross", diagonal + cross - (f_plus.T * f_plus)[0])
    _assert_zero("C-77 minus Gram is diagonal minus cross", diagonal - cross - (f_minus.T * f_minus)[0])


def check_volterra_completion() -> None:
    d = sp.Matrix(sp.symbols("d0:2", real=True))
    c = sp.Matrix(sp.symbols("c0:2", real=True))
    lam = sp.symbols("lambda", real=True)
    smallest_square = (3 - 2 * sp.sqrt(2)) / 4
    largest_square = (3 + 2 * sp.sqrt(2)) / 4

    for sigma in (-1, 1):
        multiplier = sp.Matrix([[1, sp.Rational(sigma, 2)], [sp.Rational(sigma, 2), 0]])
        target = 2 * (d.T * multiplier * c)[0]
        gram = ((d + multiplier * c).T * (d + multiplier * c))[0]
        reserve = (d.T * d)[0] + (multiplier * c).dot(multiplier * c)
        _assert_zero(
            f"Volterra sigma={sigma} completion is target plus positive reserve",
            gram - target - reserve,
        )
        characteristic = sp.factor((multiplier.T * multiplier - lam * sp.eye(2)).det())
        expected = sp.expand((lam - smallest_square) * (lam - largest_square))
        _assert_zero(f"Volterra sigma={sigma} singular-value polynomial", characteristic - expected)

    k, phi_prime = sp.symbols("k phi_prime", nonzero=True, real=True)
    origin_d = sp.Matrix([k, k])
    origin_c = sp.Matrix([phi_prime, phi_prime])
    even_multiplier = sp.Matrix([[1, -sp.Rational(1, 2)], [-sp.Rational(1, 2), 0]])
    _assert_zero(
        "even Volterra target vanishes at the origin",
        2 * (origin_d.T * even_multiplier * origin_c)[0],
    )
    origin_gram = ((origin_d + even_multiplier * origin_c).T * (origin_d + even_multiplier * origin_c))[0]
    _require("uncentered even Volterra Gram is positive at the origin", sp.simplify(origin_gram) == 2 * k**2 + phi_prime**2 / 2)


def check_fisher_split() -> None:
    exposure, x = sp.symbols("E x", positive=True)
    left = -exposure
    right = x * exposure
    central = (left + right) / 2
    contrast = (left - right) / 2
    _assert_zero("Fisher central contribution", central - (x - 1) * exposure / 2)
    _assert_zero("Fisher contrast contribution", contrast + (x + 1) * exposure / 2)
    _require("Fisher central contribution is negative at x=0", central.subs(x, 0) == -exposure / 2)


def check_two_parity_transport_cone() -> None:
    a, b, c, d = sp.symbols("a b c d", real=True)
    transport = sp.Matrix([[a, b], [c, d]])

    for sigma in (-1, 1):
        multiplier = sp.Matrix([[1, sp.Rational(sigma, 2)], [sp.Rational(sigma, 2), 0]])
        lyapunov = sp.simplify(transport.T * multiplier + multiplier * transport)
        expected = sp.Matrix(
            [
                [2 * a + sigma * c, b + sigma * (a + d) / 2],
                [b + sigma * (a + d) / 2, sigma * b],
            ]
        )
        _assert_zero(f"two-parity Lyapunov block sigma={sigma}", lyapunov - expected)

        reduced = lyapunov.subs({b: 0, d: -a})
        _assert_zero(
            f"admissible transport cone sigma={sigma}",
            reduced - sp.diag(2 * a + sigma * c, 0),
        )


def main() -> None:
    check_channel_split()
    check_universal_feature_parametrization()
    check_volterra_completion()
    check_fisher_split()
    check_two_parity_transport_cone()
    print(
        "C-77 feature-composition algebra passed; no source transport, "
        "Hankel sign, T-001, Stieltjes bridge, or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
