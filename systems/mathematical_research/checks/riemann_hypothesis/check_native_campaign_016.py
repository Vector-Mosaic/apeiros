"""Exact finite checks retained from the RH-NATIVE-016 serial refinement.

The signed full-line change of variables and the interval-allocation no-go
remain written proofs in the audited receipt. This module checks only their
finite algebra: parity factors, coordinate substitutions, the signed-segment
involution, the exponential-tilt derivative, and the theta-summand derivative
polynomials. Passing it proves neither full-line kernel positivity, either
Hankel channel, T-001, nor the Riemann Hypothesis.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def parity_and_coordinate_checks() -> None:
    """Check the block restrictions and all affine coordinate factors."""
    b, h, sigma, integral = sp.symbols("b h sigma I", real=True)
    full_line = 2 * integral * (b + sigma * h)
    positive_half_line = 4 * integral * (b + sigma * h)
    _assert_zero(
        "positive-half residual is twice the full-line parity form",
        positive_half_line - 2 * full_line,
    )
    _assert_zero("even restriction is b+h", (b + sigma * h).subs(sigma, 1) - b - h)
    _assert_zero("odd restriction is b-h", (b + sigma * h).subs(sigma, -1) - b + h)

    a, c, z = sp.symbols("a c z", real=True)
    s = (a + c) / 2
    d = (a - c) / 2
    r = z + s
    _assert_zero("midpoint coefficient", 2 * z + a + c - 2 * r)
    _assert_zero("first midpoint source argument", z + a - (r + d))
    _assert_zero("second midpoint source argument", z + c - (r - d))

    q, positive_a, positive_c = sp.symbols(
        "q positive_a positive_c", positive=True
    )
    cross_z = q + positive_c
    _assert_zero(
        "cross-quadrant coefficient",
        2 * cross_z
        + positive_a
        - positive_c
        - (2 * q + positive_a + positive_c),
    )
    _assert_zero(
        "cross-quadrant first source argument",
        cross_z + positive_a - (q + positive_a + positive_c),
    )
    _assert_zero(
        "cross-quadrant second source argument",
        cross_z - positive_c - q,
    )


def signed_segment_and_tilt_checks() -> None:
    """Check the involution behind the signed translation formula."""
    a, c, z = sp.symbols("a c z", real=True)
    reflected_z = -a - c - z
    coefficient = 2 * z + a + c
    _assert_zero(
        "signed-segment coefficient reverses",
        (2 * reflected_z + a + c) + coefficient,
    )
    _assert_zero(
        "signed-segment first argument reflects the second",
        reflected_z + a + (z + c),
    )
    _assert_zero(
        "signed-segment second argument reflects the first",
        reflected_z + c + (z + a),
    )

    lam = sp.symbols("lambda", real=True)
    tilted_product = sp.exp(lam * coefficient)
    _assert_zero(
        "exponential-tilt Gram derivative gives four K",
        sp.diff(tilted_product, lam).subs(lam, 0) - coefficient,
    )


def theta_tail_derivative_checks() -> None:
    """Check the exact theta-summand derivatives and explicit tail signs."""
    x, capital_n = sp.symbols("x N", positive=True)
    radial = capital_n * sp.exp(4 * x)
    summand = capital_n * sp.exp(5 * x) * (2 * radial - 3) * sp.exp(-radial)
    first_polynomial = -8 * radial**2 + 30 * radial - 15
    _assert_zero(
        "theta summand first derivative",
        sp.diff(summand, x)
        - capital_n * sp.exp(5 * x) * first_polynomial * sp.exp(-radial),
    )
    _assert_zero(
        "theta x-summand derivative",
        sp.diff(x * summand, x)
        - capital_n
        * sp.exp(5 * x)
        * ((2 * radial - 3) + x * first_polynomial)
        * sp.exp(-radial),
    )

    r = sp.symbols("r", real=True)
    p1 = -8 * r**2 + 30 * r - 15
    p2 = -8 * r**2 + 32 * r - 18
    _assert_zero("x>=1 comparison polynomial", (2 * r - 3) + p1 - p2)
    if not (p1.subs(r, 48) < 0 and sp.diff(p1, r).subs(r, 48) < 0):
        raise AssertionError("first derivative polynomial is not decreasing-negative at 48")
    print("PASS: first derivative polynomial is negative for r>=48")
    if not (p2.subs(r, 48) < 0 and sp.diff(p2, r).subs(r, 48) < 0):
        raise AssertionError("x-summand comparison is not decreasing-negative at 48")
    print("PASS: x-summand derivative comparison is negative for r>=48")


def main() -> None:
    parity_and_coordinate_checks()
    signed_segment_and_tilt_checks()
    theta_tail_derivative_checks()
    print(
        "RH-NATIVE-016 exact finite checks passed; no kernel positivity, "
        "Hankel sign, T-001, Stieltjes bridge, or RH conclusion is certified."
    )


if __name__ == "__main__":
    main()
