"""Finite reproducibility checks for C-95.

This checker verifies only finite exact analogues of the ground-compression
Gram identity, the minimum/trace/maximum hierarchy, ground-compressed
commutator cancellation, affine spectral-bottom concavity, and the first
oriented one-sided ``log 4`` and ``log 6`` bulk path-collision algebra.  It
does not test commutation of the complete self-adjoint finite-interval prime
operators, whose mixed-orientation boundary terms can survive.  It does not prove Suzuki's
infinite-dimensional form covariance or domain statements, a source-relative
trace bound, odd-sector positivity, energy-space zero-mode regularity, either
Hankel sign, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

from fractions import Fraction


Matrix = list[list[Fraction]]


def _transpose(matrix: Matrix) -> Matrix:
    return [list(row) for row in zip(*matrix)]


def _matmul(left: Matrix, right: Matrix) -> Matrix:
    right_t = _transpose(right)
    return [
        [sum((a * b for a, b in zip(row, column)), Fraction(0)) for column in right_t]
        for row in left
    ]


def _add(left: Matrix, right: Matrix) -> Matrix:
    return [
        [left[i][j] + right[i][j] for j in range(len(left[0]))]
        for i in range(len(left))
    ]


def _sub(left: Matrix, right: Matrix) -> Matrix:
    return [
        [left[i][j] - right[i][j] for j in range(len(left[0]))]
        for i in range(len(left))
    ]


def _scale(value: Fraction, matrix: Matrix) -> Matrix:
    return [[value * entry for entry in row] for row in matrix]


def _diag(*entries: Fraction) -> Matrix:
    return [
        [entry if i == j else Fraction(0) for j in range(len(entries))]
        for i, entry in enumerate(entries)
    ]


def _identity(size: int) -> Matrix:
    return _diag(*(Fraction(1) for _ in range(size)))


def _trace(matrix: Matrix) -> Fraction:
    return sum((matrix[i][i] for i in range(len(matrix))), Fraction(0))


def check_ground_compression_gram() -> None:
    lam = Fraction(1)
    a_b = _diag(lam, lam, Fraction(4), Fraction(7))
    # Two rational rotations mix each ground direction with a different
    # excited direction.  A finite unitary models the exact isometry algebra.
    w = [
        [Fraction(3, 5), Fraction(0), Fraction(-4, 5), Fraction(0)],
        [Fraction(0), Fraction(5, 13), Fraction(0), Fraction(-12, 13)],
        [Fraction(4, 5), Fraction(0), Fraction(3, 5), Fraction(0)],
        [Fraction(0), Fraction(12, 13), Fraction(0), Fraction(5, 13)],
    ]
    assert _matmul(_transpose(w), w) == _identity(4)

    a_a = _matmul(_transpose(w), _matmul(a_b, w))
    d = _sub(a_a, a_b)
    p = _diag(Fraction(1), Fraction(1), Fraction(0), Fraction(0))
    k = _matmul(p, _matmul(d, p))
    excited = _sub(a_b, _scale(lam, _identity(4)))
    gram = _matmul(p, _matmul(_transpose(w), _matmul(excited, _matmul(w, p))))
    assert k == gram

    eigenvalues = [k[0][0], k[1][1]]
    assert eigenvalues == [Fraction(48, 25), Fraction(864, 169)]
    normalized_trace = _trace(k) / 2
    assert min(eigenvalues) <= normalized_trace <= max(eigenvalues)

    # The trace is the Hilbert--Schmidt square of the two ground-to-excited
    # columns; here that statement is the diagonal sum of the Gram matrix.
    assert _trace(k) == sum(eigenvalues, Fraction(0))


def check_ground_commutator_boundary() -> None:
    a = _diag(Fraction(2), Fraction(2), Fraction(9))
    p = _diag(Fraction(1), Fraction(1), Fraction(0))
    x = [
        [Fraction(1), Fraction(3), Fraction(5)],
        [Fraction(3), Fraction(-2), Fraction(7)],
        [Fraction(5), Fraction(7), Fraction(4)],
    ]
    commutator = _sub(_matmul(a, x), _matmul(x, a))
    assert _matmul(p, _matmul(commutator, p)) == [
        [Fraction(0), Fraction(0), Fraction(0)],
        [Fraction(0), Fraction(0), Fraction(0)],
        [Fraction(0), Fraction(0), Fraction(0)],
    ]

    # A reduced-resolvent-style skew matrix can reproduce an arbitrary real
    # symmetric ground/excited off-diagonal block, but not the ground block.
    d = [
        [Fraction(4), Fraction(1), Fraction(5)],
        [Fraction(1), Fraction(6), Fraction(-3)],
        [Fraction(5), Fraction(-3), Fraction(8)],
    ]
    y = [
        [Fraction(0), Fraction(0), Fraction(5, 7)],
        [Fraction(0), Fraction(0), Fraction(-3, 7)],
        [Fraction(-5, 7), Fraction(3, 7), Fraction(0)],
    ]
    off_diagonal_from_commutator = _scale(
        Fraction(-1), _sub(_matmul(a, y), _matmul(y, a))
    )
    expected_off_diagonal = [
        [Fraction(0), Fraction(0), Fraction(5)],
        [Fraction(0), Fraction(0), Fraction(-3)],
        [Fraction(5), Fraction(-3), Fraction(0)],
    ]
    assert off_diagonal_from_commutator == expected_off_diagonal
    assert _matmul(p, _matmul(off_diagonal_from_commutator, p)) != _matmul(
        p, _matmul(d, p)
    )


def check_affine_bottom_concavity() -> None:
    # The lower envelope of the two affine eigenvalue branches is concave.
    def bottom(s: Fraction) -> Fraction:
        return min(3 * s, Fraction(2) - s)

    assert bottom(Fraction(0)) == Fraction(0)
    assert bottom(Fraction(1, 2)) == Fraction(3, 2)
    assert bottom(Fraction(1)) == Fraction(1)
    assert bottom(Fraction(1, 2)) >= (
        bottom(Fraction(0)) + bottom(Fraction(1))
    ) / 2
    # At the crossing, the right derivative is the minimum cluster slope and
    # the left derivative is the maximum cluster slope.
    assert min(Fraction(3), Fraction(-1)) == Fraction(-1)
    assert max(Fraction(3), Fraction(-1)) == Fraction(3)


def check_collision_algebra() -> None:
    # These are oriented one-sided bulk shifts.  They are not finite-interval
    # self-adjoint prime operators S_s + S_s^*, whose boundary cross terms
    # generally prevent commutation.
    zero = Fraction(0)
    one = Fraction(1)
    x_2 = [
        [zero, zero, zero, zero],
        [one, zero, zero, zero],
        [zero, zero, zero, zero],
        [zero, zero, one, zero],
    ]
    x_3 = [
        [zero, zero, zero, zero],
        [zero, zero, zero, zero],
        [one, zero, zero, zero],
        [zero, one, zero, zero],
    ]
    path_23 = _matmul(x_2, x_3)
    path_32 = _matmul(x_3, x_2)
    assert path_23 == path_32
    assert _sub(path_23, path_32) == _scale(zero, _identity(4))
    assert _add(path_23, path_32) == _scale(Fraction(2), path_23)
    assert path_23[3][0] == one

    # At log 4 an oriented direct two-step edge and the iterated one-sided
    # log-2 bulk path reinforce.
    shift = [
        [zero, zero, zero],
        [one, zero, zero],
        [zero, one, zero],
    ]
    direct = [
        [zero, zero, zero],
        [zero, zero, zero],
        [one, zero, zero],
    ]
    coefficient_2 = _add(direct, _matmul(shift, shift))
    assert coefficient_2[2][0] == Fraction(2)


def check_reflection_indefiniteness() -> None:
    reflection = [
        [Fraction(0), Fraction(1)],
        [Fraction(1), Fraction(0)],
    ]
    symmetric = [[Fraction(1)], [Fraction(1)]]
    antisymmetric = [[Fraction(1)], [Fraction(-1)]]
    sym_value = _matmul(_transpose(symmetric), _matmul(reflection, symmetric))[0][0]
    anti_value = _matmul(
        _transpose(antisymmetric), _matmul(reflection, antisymmetric)
    )[0][0]
    assert sym_value == Fraction(2)
    assert anti_value == Fraction(-2)


def main() -> None:
    check_ground_compression_gram()
    check_ground_commutator_boundary()
    check_affine_bottom_concavity()
    check_collision_algebra()
    check_reflection_indefiniteness()
    print("C-95 Suzuki ground-cluster finite checks passed")


if __name__ == "__main__":
    main()
