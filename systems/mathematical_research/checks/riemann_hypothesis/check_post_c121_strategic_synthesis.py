"""Exact finite checks for the post-C-121 strategic synthesis.

This checker verifies only the project-side algebra in C-122:

* the positive rescaling from Michalowski's ordinary xi coefficients to the
  canonical coefficients of h;
* the fixed-center q-Pascal bidiagonal identity in one representative exact
  rational block;
* the first centered-model defect h_2 = log(q_(k+1)/q_k); and
* a rigorous actual-theta enclosure showing h_2(1) is nonzero.

It does not reproduce the paper's missing ancillary certificate suite, prove
its uniform tail theorem, propagate positivity toward the critical wedge,
prove either Hankel ladder, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

from functools import lru_cache

import sympy as sp
from flint import arb, ctx

from check_c90_mellin_loewner_obstruction import moment_ball


ctx.dps = 70


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def verify_canonical_toeplitz_normalization() -> None:
    """Check the canonical determinant scaling on an exact generic block."""

    order = 4
    center = 3
    a = sp.symbols("a0:7")
    a0 = sp.symbols("A0", positive=True)

    paper = sp.Matrix(
        order,
        order,
        lambda i, j: a[center + j - i],
    )
    canonical = sp.Matrix(
        order,
        order,
        lambda i, j: 4 ** (center + j - i) * a[center + j - i] / a0,
    )
    expected = a0 ** (-order) * 4 ** (order * center) * paper.det()
    require(
        sp.expand(canonical.det() - expected) == 0,
        "canonical Toeplitz determinant scaling mismatch",
    )
    print("exact canonical coefficient and Toeplitz-minor scaling verified")


@lru_cache(maxsize=None)
def q_binomial(n: int, k: int, q: sp.Rational) -> sp.Expr:
    """Return the Gaussian binomial coefficient exactly."""

    if k < 0 or k > n:
        return sp.Integer(0)
    if k == 0 or k == n:
        return sp.Integer(1)
    return sp.cancel(
        q_binomial(n - 1, k, q)
        + q ** (n - k) * q_binomial(n - 1, k - 1, q)
    )


def verify_fixed_center_q_pascal_step() -> None:
    """Check the paper's fixed-q bidiagonal dilation in exact arithmetic."""

    order = 6
    q = sp.Rational(2, 3)
    lower = sp.Matrix(
        order,
        order,
        lambda i, j: q_binomial(i, j, q) if i >= j else 0,
    )
    dilation = sp.diag(*[q**i for i in range(order)])
    response = lower.inv() * dilation * lower

    expected = sp.zeros(order)
    for i in range(order):
        expected[i, i] = q**i
        if i:
            expected[i, i - 1] = -q ** (i - 1) * (1 - q**i)
    require(response == expected, "fixed-center q-Pascal bidiagonal step mismatch")
    print("representative exact fixed-center q-Pascal dilation verified")


def verify_centered_defect_algebra() -> None:
    """Derive h_2 and its C-100 ratio representation exactly."""

    f_minus, f0, f1, f2 = sp.symbols("f_minus f0 f1 f2")
    tau = 2 * f0 - f_minus - f1
    h2 = f2 - f0 - 2 * (f1 - f0) + tau
    third_difference = f2 - 3 * f1 + 3 * f0 - f_minus
    require(sp.expand(h2 - third_difference) == 0, "centered h_2 identity mismatch")

    k = sp.symbols("k", positive=True, integer=True)
    r_minus, r0, r_plus = sp.symbols("r_minus r0 r_plus", positive=True)
    q_current = k * r_minus / ((k + 1) * r0)
    q_next = (k + 1) * r0 / ((k + 2) * r_plus)
    expected = (k + 1) ** 2 * r0**2 / (k * (k + 2) * r_minus * r_plus)
    require(
        sp.cancel(q_next / q_current - expected) == 0,
        "C-100 ratio expression for exp(h_2) mismatch",
    )
    print("exact h_2 = Delta^3 f = log(q_(k+1)/q_k) bridge verified")


def certify_actual_theta_first_defect() -> None:
    """Certify that the bare fixed-q model already differs at k=1."""

    moments = {s: moment_ball(s, 0)[0] for s in (0, 2, 4, 6)}
    for s, value in moments.items():
        require(value.lower() > 0, f"U({s}) is not certified positive")

    # If c_n is proportional to 4^n U(2n)/(2n)!, then
    # exp(h_2(1))=c_3 c_1^3/(c_2^3 c_0).
    exp_h2 = arb(12) * moments[6] * moments[2] ** 3 / (
        5 * moments[4] ** 3 * moments[0]
    )
    h2 = exp_h2.log()
    print(f"exp(h_2(1)) = {exp_h2}")
    print(f"h_2(1) = {h2}")
    require(h2.lower() > 0, "actual-theta h_2(1) is not certified positive")
    print(
        "RIGOROUS SCOPED RESULT: the actual coefficient block is not the "
        "bare fixed-q log-quadratic model at its first nontrivial offset."
    )


def main() -> None:
    verify_canonical_toeplitz_normalization()
    verify_fixed_center_q_pascal_step()
    verify_centered_defect_algebra()
    certify_actual_theta_first_defect()
    print(
        "No paper-level analytic certificate, critical-wedge transport, "
        "Hankel sign, Stieltjes property, or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
