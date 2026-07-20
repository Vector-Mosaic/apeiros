"""Exact finite checks for the post-C-98 strategic synthesis.

This checker guards only the CE-089 rational PF-infinity positive-sum
counterexample and the algebraic C-22 midpoint normalization.  It proves no
theta-kernel positivity, Lee--Yang approximation, Hankel sign, Stieltjes
bridge, or RH conclusion.
"""

from __future__ import annotations

from fractions import Fraction

import sympy as sp


def check_pf_positive_sum_counterexample() -> None:
    # f_0(x)=1 and f_1(x)=2^x each generate a rank-one translation matrix:
    # f_0(x-y)=1*1 and f_1(x-y)=2^x*2^(-y).  Hence every minor of order
    # at least two vanishes for either summand.
    f_zero_determinant = Fraction(1) ** 2 - Fraction(1) * Fraction(1)
    f_one_determinant = Fraction(1) ** 2 - Fraction(1, 2) * Fraction(2)
    assert f_zero_determinant == 0
    assert f_one_determinant == 0

    h_zero = Fraction(2, 1)
    h_minus_one = Fraction(3, 2)
    h_plus_one = Fraction(3, 1)
    determinant = h_zero**2 - h_minus_one * h_plus_one
    assert determinant == Fraction(-1, 2)
    assert determinant < 0


def check_c22_midpoint_identity() -> None:
    mp, mq, dmp, dmq, dsum = sp.symbols(
        "m_p m_q dm_p dm_q dm_sum", nonzero=True
    )
    p, q = sp.symbols("p q", nonzero=True)

    target = (dmp * mq + mp * dmq) / (p + q)
    positive_reference = 2 * dsum / (p + q)
    covariance_derivative = 2 * dsum - dmp * mq - mp * dmq
    midpoint_defect = covariance_derivative / (p + q)
    assert sp.simplify(target - (positive_reference - midpoint_defect)) == 0

    # C-68 uses M=2m.  Its displayed 1/4 normalization reduces exactly to
    # the normalized target above.
    big_m_p = 2 * mp
    big_m_q = 2 * mq
    big_dm_p = 2 * dmp
    big_dm_q = 2 * dmq
    c68 = (
        big_dm_p * big_m_q + big_m_p * big_dm_q
    ) / (4 * (p + q))
    assert sp.simplify(c68 - target) == 0


def main() -> None:
    check_pf_positive_sum_counterexample()
    check_c22_midpoint_identity()
    print("Post-C-98 strategic synthesis exact finite checks: PASS")
    print("No theta-kernel sign, Lee-Yang model, Stieltjes, or RH conclusion is licensed.")


if __name__ == "__main__":
    main()
