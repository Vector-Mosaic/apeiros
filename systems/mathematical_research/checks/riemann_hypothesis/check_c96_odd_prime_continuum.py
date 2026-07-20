"""Exact and directed-interval reproducibility checks for C-96.

This checker verifies the odd gamma/polar split, the polar/Dirichlet kernel
algebra, the f=1 continuous-prime-surrogate normalization, the
reflection-shell falsifier, and the two directed scalar certificates used in
C-96.  The arbitrary-f prime-continuum cancellation remains a written-proof
obligation in the C-96 receipt.  The 20,000-cell interval computation is proof evidence for the stated
finite Schur certificate because every rational integrand is enclosed on
every cell; it is not an ordinary floating-point spectral experiment.

The checker does not prove a sign for the von-Mangoldt discrepancy, odd Weil
positivity, either Hankel channel, T-001, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp
from mpmath import iv


def _require(label: str, condition: object) -> None:
    if not bool(condition):
        raise AssertionError(label)


def check_gamma_and_continuum_algebra() -> None:
    t = sp.symbols("t", positive=True)
    rho = (
        -sp.exp(t / 2)
        - sp.exp(-t / 2)
        + sp.exp(-t / 2) / (1 - sp.exp(-2 * t))
        - 1 / (2 * t)
    )
    gamma_0 = sp.exp(-t / 2) / (1 - sp.exp(-2 * t)) - 1 / (2 * t)
    assert sp.simplify(rho + 2 * sp.cosh(t / 2) - gamma_0) == 0
    assert sp.limit(gamma_0, t, 0, dir="+") == sp.Rational(1, 4)

    c, x, y, r = sp.symbols("c x y r", positive=True)
    polar = 2 * (sp.cosh(c * (x + y)) - sp.cosh(c * (x - y)))
    assert sp.simplify(polar - 4 * sp.sinh(c * x) * sp.sinh(c * y)) == 0

    d_kernel = sp.exp(-c * (x - y)) - sp.exp(-c * (x + y))
    d_gram = 2 * c * sp.integrate(
        sp.exp(-c * (x - r)) * sp.exp(-c * (y - r)), (r, 0, y)
    )
    assert sp.simplify(d_kernel - d_gram) == 0

    g_kernel = sp.exp(c * (x + y)) - sp.exp(c * (x - y))
    assert sp.trigsimp(sp.expand_trig((g_kernel - d_kernel - polar).rewrite(sp.exp))) == 0


def check_constant_continuum_normalization() -> None:
    a, s = sp.symbols("a s", positive=True)
    odd_shift_constant = sp.Piecewise((2 - 3 * s, s < 1), (s - 2, True))
    continuous = -a * (
        sp.integrate(sp.exp(a * s / 2) * odd_shift_constant.args[0][0], (s, 0, 1))
        + sp.integrate(sp.exp(a * s / 2) * odd_shift_constant.args[1][0], (s, 1, 2))
    )
    expected = 4 * (a - 4 * sp.exp(a / 2) + sp.exp(a) + 3) / a
    assert sp.simplify(continuous - expected) == 0

    # At the first activation a=log(2)/2, the n=2 atom is at s=2 and
    # contributes zero, while the polar functional on f=1 is nonzero.
    assert sp.simplify(odd_shift_constant.args[1][0].subs(s, 2)) == 0
    polar_functional = sp.integrate(sp.sinh(a * sp.Symbol("x") / 2), (sp.Symbol("x"), 0, 1))
    assert sp.simplify(polar_functional - 2 * (sp.cosh(a / 2) - 1) / a) == 0


def check_reflection_shell_falsifier() -> None:
    reflection = sp.Matrix([[0, 1], [1, 0]])
    symmetric = sp.Matrix([1, 1])
    antisymmetric = sp.Matrix([1, -1])
    assert (symmetric.T * reflection * symmetric)[0] == 2
    assert (antisymmetric.T * reflection * antisymmetric)[0] == -2
    # The plus-shell square vanishes on the antisymmetric vector even though
    # the harmful odd shift has positive quadratic value after the C-95 sign.
    assert sum(antisymmetric) == 0


def check_digamma_multiplier_bound() -> None:
    constant = iv.euler + iv.pi / 2 + 2 * iv.log(2)
    eta_critical = (iv.sqrt(2) - 1) / 2
    f1_max = (
        iv.log(eta_critical)
        + constant
        - 16 * eta_critical**2 / (1 + 4 * eta_critical**2)
    )
    f2_at_one = constant - iv.log(5) / 2 - iv.mpf(8) / 5
    _require("small-eta majorant is below 11/8", f1_max < iv.mpf(11) / 8)
    _require("large-eta majorant is below 11/8", f2_at_one < iv.mpf(11) / 8)


def _schur_integrals(cells: int = 20_000) -> dict[str, object]:
    totals = {
        key: iv.mpf(0)
        for key in ("h2", "v0", "v1", "i00", "i01", "i11")
    }
    width = iv.mpf(1) / cells
    for index in range(cells):
        left = iv.mpf(index) / cells
        right = iv.mpf(index + 1) / cells
        cell = iv.mpf([left.a, right.b])
        u = cell - iv.mpf(1) / 2
        r = iv.mpf(4) / 5 + 2 * u**2 + 4 * u**4
        h = 1 / (cell + iv.mpf(1) / 2)
        e1 = iv.sqrt(12) * u
        values = {
            "h2": h**2 / r,
            "v0": h / r,
            "v1": e1 * h / r,
            "i00": 1 / r,
            "i01": e1 / r,
            "i11": e1**2 / r,
        }
        for key, value in values.items():
            totals[key] += width * value
    return totals


def check_logarithmic_form_schur_certificate() -> None:
    values = _schur_integrals()
    denominator = 1 + values["h2"] / 2
    q00 = values["i00"] - values["v0"] ** 2 / (2 * denominator)
    q01 = values["i01"] - values["v0"] * values["v1"] / (2 * denominator)
    q11 = values["i11"] - values["v1"] ** 2 / (2 * denominator)

    m00 = iv.mpf(3) * q00 / 2
    m01 = iv.sqrt(iv.mpf(3) / 4) * q01
    m11 = q11 / 2
    determinant = (1 - m00) * (1 - m11) - m01**2
    _require("first Schur diagonal is positive", 1 - m00 > 0)
    _require("second Schur diagonal is positive", 1 - m11 > 0)
    _require("Schur determinant is positive", determinant > 0)

    # This is the final arithmetic margin in
    # L_- - a Gamma_a^- >= (log(2)-27/40) I.
    _require("uniform analytic reserve is positive", iv.log(2) > iv.mpf(27) / 40)


def check_local_potential_gate() -> None:
    # a=1/10 lies below the first prime threshold and above
    # exp(-gamma_E)/(2*pi).  At x=0 the graph-square local potential is
    # -(log(2*pi*a)+gamma_E), hence strictly negative on a neighborhood by
    # continuity.
    a = iv.mpf(1) / 10
    _require("chosen horizon has no prime atom", a < iv.log(2) / 2)
    _require(
        "local graph potential is negative at the origin",
        iv.log(2 * iv.pi * a) + iv.euler > 0,
    )
    _require(
        "constant-reserve discrepancy repair is already overdrawn",
        iv.log(2 * iv.pi * a) + iv.euler > iv.log(2) - iv.mpf(27) / 40,
    )


def main() -> None:
    check_gamma_and_continuum_algebra()
    check_constant_continuum_normalization()
    check_reflection_shell_falsifier()
    check_digamma_multiplier_bound()
    check_logarithmic_form_schur_certificate()
    check_local_potential_gate()
    print("C-96 odd polar/Dirichlet, f=1 continuum, and interval checks passed")


if __name__ == "__main__":
    main()
