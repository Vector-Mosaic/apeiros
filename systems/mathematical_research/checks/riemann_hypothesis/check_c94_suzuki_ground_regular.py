"""Finite reproducibility checks for C-94 and CE-085.

This checker verifies only one finite-dimensional instance of the finite-rank
spectral-lift algebra and sampled elementary asymptotic scale comparisons.  It
does not prove compactness, operator-domain statements,
Fourier-tail tightness, packet separation, a source commutator identity, either
Hankel sign, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import math
from fractions import Fraction


def _dot(left: list[Fraction], right: list[Fraction]) -> Fraction:
    return sum((a * b for a, b in zip(left, right)), Fraction(0))


def _matvec(
    matrix: list[list[Fraction]], vector: list[Fraction]
) -> list[Fraction]:
    return [_dot(row, vector) for row in matrix]


def _outer(left: list[Fraction], right: list[Fraction]) -> list[list[Fraction]]:
    return [[a * b for b in right] for a in left]


def _add(*matrices: list[list[Fraction]]) -> list[list[Fraction]]:
    return [
        [sum((matrix[i][j] for matrix in matrices), Fraction(0)) for j in range(3)]
        for i in range(3)
    ]


def check_rank_one_ground_state_algebra() -> None:
    # A nontrivial finite exact instance of
    # B=f tensor u+u tensor f-<f,u>u tensor u.
    t = [
        [Fraction(1), Fraction(0), Fraction(0)],
        [Fraction(0), Fraction(3), Fraction(0)],
        [Fraction(0), Fraction(0), Fraction(7)],
    ]
    u = [Fraction(3, 5), Fraction(4, 5), Fraction(0)]
    v = [Fraction(-4, 5), Fraction(3, 5), Fraction(0)]
    target = Fraction(3)
    assert _dot(u, u) == _dot(v, v) == Fraction(1)
    assert _dot(u, v) == Fraction(0)
    tu = _matvec(t, u)
    f = [target * ui - ti for ui, ti in zip(u, tu)]
    fu = _dot(f, u)
    b = _add(
        _outer(f, u),
        _outer(u, f),
        [[-fu * value for value in row] for row in _outer(u, u)],
    )
    a = _add(t, b)
    assert _matvec(a, u) == [target * value for value in u]
    assert b == [list(row) for row in zip(*b)]

    # Here v spans the spectral subspace in u-perp at or below target.  Add the
    # finite-rank lift M(v tensor v); u stays fixed and v moves above target.
    v_value = _dot(v, _matvec(a, v))
    assert _matvec(a, v) == [v_value * value for value in v]
    assert v_value <= target < a[2][2]
    m = Fraction(2)
    p_minus = _outer(v, v)
    lifted = _add(a, [[m * value for value in row] for row in p_minus])
    assert _matvec(lifted, u) == [target * value for value in u]
    lifted_v_value = _dot(v, _matvec(lifted, v))
    assert lifted_v_value == v_value + m > target
    assert lifted[2][2] > target


def check_finite_log_hierarchy_scales() -> None:
    # For every fixed finite exponent R, (log N)^(-R) dominates N^(-1).
    for exponent in range(0, 9):
        r_star = max(1, exponent)
        previous = 0.0
        for power in (20, 40, 80):
            log_n = power * math.log(2.0)
            ratio = math.exp(log_n) / (log_n**r_star)
            assert ratio > previous
            previous = ratio
        assert previous > 1.0

    # The low-frequency term used in the direct correlation split is little-o
    # of 1/log(1/h), whereas no inverse logarithmic power is O(h).
    for power in (20, 40, 80, 160):
        h = math.exp(-power)
        assert math.sqrt(h) * power < 1.0
        assert (power**-4) / h > 1.0


def check_first_zero_sign_logic() -> None:
    lambda_a = Fraction(3, 5)
    lambda_b = Fraction(0)
    defect = Fraction(7, 10)
    assert defect >= lambda_a > lambda_b
    multiplicative_right_side = Fraction(0) * lambda_b
    assert defect > multiplicative_right_side


def main() -> None:
    check_rank_one_ground_state_algebra()
    check_finite_log_hierarchy_scales()
    check_first_zero_sign_logic()
    print("C-94 Suzuki ground-eigenspace finite checks passed")


if __name__ == "__main__":
    main()
