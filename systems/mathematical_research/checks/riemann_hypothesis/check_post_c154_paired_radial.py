"""Exact finite checks for C-155 and CE-139.

The written receipt owns the arbitrary-order chamber unfolding, collision
integration, hard-wall divergence, and conditional virial argument.  This
checker calibrates the paired-orientation factors, Euler degrees, radial
Bernstein reduction, low-rank signs, failed real-root shortcut, collision
power, and balanced separated pointwise stress.

It does not prove the all-r Catalan/Pluecker derivative inequality.  Therefore
it proves no lower bound for Lambda, no verdict on C-154's integrated orbital
gap, no Hankel sign, no Stieltjes bridge, and no RH conclusion.
"""

from __future__ import annotations

import itertools
import math
from collections import Counter

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Raise a stable verification failure instead of relying on ``assert``."""

    if not condition:
        raise RuntimeError(message)


def signature(permutation: tuple[int, ...]) -> int:
    """Return the sign of a finite permutation."""

    inversions = sum(
        permutation[left] > permutation[right]
        for left in range(len(permutation))
        for right in range(left + 1, len(permutation))
    )
    return -1 if inversions % 2 else 1


def inverse(permutation: tuple[int, ...]) -> tuple[int, ...]:
    """Return the inverse permutation."""

    result = [0] * len(permutation)
    for index, value in enumerate(permutation):
        result[value] = index
    return tuple(result)


def compose(
    left: tuple[int, ...], right: tuple[int, ...]
) -> tuple[int, ...]:
    """Return ``left`` after ``right``."""

    return tuple(left[right[index]] for index in range(len(left)))


def verify_paired_chamber_count_and_orientation() -> None:
    """Check the single factorial and relative orientation in the cube law."""

    for order in range(2, 7):
        permutations = list(itertools.permutations(range(order)))
        counts: Counter[tuple[int, ...]] = Counter()
        for u_order in permutations:
            for v_order in permutations:
                relative = compose(inverse(u_order), v_order)
                counts[relative] += 1
                require(
                    signature(u_order) * signature(v_order)
                    == signature(relative),
                    f"relative paired orientation changed at order {order}",
                )
        require(
            set(counts.values()) == {math.factorial(order)},
            f"paired cube should contribute exactly one r! at order {order}",
        )

    print("C-155 paired cube factor and orientation calibrated")


def verify_euler_and_collision_ledgers() -> None:
    """Check exact homogeneous degrees and collision exponents."""

    r, k = sp.symbols("r k", integer=True, positive=True)
    c = k - r + sp.Rational(1, 2)
    n_pairs = r * (r - 1) / 2
    i_degree = r * c + 2 * n_pairs

    require(
        sp.simplify(r + i_degree - r * (k + sp.Rational(1, 2))) == 0,
        "v-Euler degree changed",
    )
    require(
        sp.simplify(r * c + 2 * n_pairs - r * (k - sp.Rational(1, 2)))
        == 0,
        "u-Euler radial degree changed",
    )
    require(
        sp.simplify(2 * n_pairs + 2 * r - 2 - (r**2 + r - 2)) == 0,
        "paired collision power changed",
    )

    for order in (100, 101, 250):
        exponent = (
            50 * order**2
            - 50 * (order**2 + order - 2)
        )
        require(
            exponent == -50 * order + 100,
            "selected paired collision exponent changed",
        )
        require(
            -50 * order + 100 <= -49 * order,
            "selected paired collision simplification changed",
        )

    print("C-155 Euler degrees and paired collision power calibrated")


def bernstein_basis(n: int, m: int, z: sp.Symbol) -> sp.Expr:
    """Return the degree-n Bernstein basis polynomial."""

    return sp.binomial(n, m) * z**m * (1 - z) ** (n - m)


def h_ratio(n: int, m: int, q: int) -> sp.Expr:
    """Return binomial(m,q)/binomial(n,q), with zero below support."""

    if m < q or q < 0 or q > n:
        return sp.Integer(0)
    return sp.binomial(m, q) / sp.binomial(n, q)


def bernstein_coefficient(
    n: int,
    m: int,
    j: int,
    c: sp.Symbol,
    t: sp.Symbol,
) -> sp.Expr:
    """Return C-155's normalized Pascal/Bernstein coefficient."""

    q = 2 * j
    return (
        (c + q) * h_ratio(n, m, q)
        - c * (1 - t) * h_ratio(n, m, q + 1)
    )


def verify_bernstein_reconstruction() -> None:
    """Check the all-column Bernstein coefficient formula at finite ranks."""

    z, c, t = sp.symbols("z c t")
    for order in range(1, 6):
        n = 2 * order - 1
        for j in range(order):
            reconstructed = sum(
                bernstein_coefficient(n, m, j, c, t)
                * bernstein_basis(n, m, z)
                for m in range(n + 1)
            )
            expected = z ** (2 * j) * (
                c + 2 * j - c * (1 - t) * z
            )
            require(
                sp.expand(reconstructed - expected) == 0,
                f"Bernstein reconstruction changed at r={order}, j={j}",
            )

    print("C-155 Bernstein/Pascal reconstruction calibrated")


def verify_finite_pluecker_diagnostics() -> None:
    """Certify the bounded-r diagnostics without promoting an all-r sign."""

    c, t = sp.symbols("c t")
    catalan_nonzero = []
    for order in range(1, 6):
        n = 2 * order - 1
        nonzero = 0
        for rows in itertools.combinations(range(n + 1), order):
            matrix = sp.Matrix(
                order,
                order,
                lambda row, column: bernstein_coefficient(
                    n, rows[row], column, c, t
                ),
            )
            derivative = sp.Poly(
                sp.expand(sp.diff(matrix.det(), t).subs(t, 0)),
                c,
            )
            if derivative.as_expr() != 0:
                nonzero += 1
                require(
                    all(coefficient >= 0 for coefficient in derivative.all_coeffs()),
                    f"finite Pluecker diagnostic changed at r={order}, I={rows}",
                )
        catalan_nonzero.append(nonzero)

    require(
        catalan_nonzero == [1, 4, 13, 41, 131],
        "nonminimal Catalan derivative-minor count changed",
    )
    print(
        "C-155 finite Pluecker diagnostics calibrated through r=5; "
        "all-r sign remains unproved"
    )


def verify_low_rank_radial_signs_and_root_obstruction() -> None:
    """Check r=1,2 radial signs and the complex-root shortcut obstruction."""

    c, t = sp.symbols("c t", positive=True)
    u = sp.symbols("u", positive=True)
    rank_one = c - (1 - t) * u
    require(
        sp.diff(rank_one, t).subs(t, 0) == u,
        "rank-one radial sign changed",
    )

    u1, u2 = sp.symbols("u1 u2", positive=True)
    nodes = (u1, u2)
    matrix = sp.Matrix(
        2,
        2,
        lambda row, column: nodes[row] ** (2 * column)
        * (
            c
            + 2 * column
            - (1 - t) * nodes[row]
        ),
    )
    determinant = sp.expand(matrix.det())
    euler = sp.expand(
        u1 * sp.diff(determinant.subs(t, 0), u1)
        + u2 * sp.diff(determinant.subs(t, 0), u2)
    )
    require(
        sp.expand(
            sp.diff(determinant, t).subs(t, 0)
            - 2 * determinant.subs(t, 0)
            + euler
        )
        == 0,
        "rank-two radial derivative identity changed",
    )
    x, d, y = sp.symbols("x d y", positive=True)
    gap_form = sp.expand(
        sp.diff(determinant, t)
        .subs(t, 0)
        .subs({u1: x, u2: x + d, c: x + d + y})
    )
    positive_gap_form = d * (
        2 * x**2 * d
        + 4 * x**2 * y
        + 2 * x**2
        + 3 * x * d**2
        + 4 * x * d * y
        + 2 * x * d
        + d**3
        + d**2 * y
    )
    require(
        sp.expand(gap_form - positive_gap_form) == 0,
        "rank-two positive gap polynomial changed",
    )

    specialized = sp.factor(
        determinant.subs(
            {
                c: 3,
                u1: sp.Rational(3, 4),
                u2: sp.Rational(3, 2),
            }
        )
    )
    expected = sp.Rational(27, 128) * (9 * t**2 + 44 * t + 67)
    require(
        sp.expand(specialized - expected) == 0,
        "rank-two radial polynomial calibration changed",
    )
    require(
        sp.discriminant(specialized, t) < 0,
        "real-root shortcut obstruction changed",
    )

    print("C-155 low-rank radial signs and complex-root obstruction calibrated")


def verify_balanced_separated_stress() -> None:
    """Check CE-139's exact spacing, Vandermonde, and positive rate."""

    for order in range(2, 10):
        z = [sp.Rational(order + index, order) for index in range(1, order + 1)]
        vandermonde = sp.prod(
            z[right] - z[left]
            for left in range(order)
            for right in range(left + 1, order)
        )
        factorial_product = sp.prod(
            sp.factorial(index) for index in range(1, order)
        )
        require(
            sp.simplify(vandermonde - factorial_product / order ** (order * (order - 1) // 2))
            == 0,
            f"balanced Vandermonde formula changed at order {order}",
        )
        # The written proof uses log(1+x)>=x/(1+x), hence
        # spacing_i >= 1/[4(r+i+1)] >= 1/(8r).
        require(
            all(
                sp.Rational(1, 4 * (order + index + 1))
                >= sp.Rational(1, 8 * order)
                for index in range(1, order)
            ),
            f"balanced adjacent-spacing budget changed at order {order}",
        )

    x = sp.symbols("x", positive=True)
    barnes_rate = -sp.integrate((1 - x) * sp.log(x), (x, 0, 1))
    require(barnes_rate == sp.Rational(3, 4), "factorial-product rate changed")
    limiting_rate = sp.Rational(3, 4) - sp.log(sp.pi) / 2
    require(
        float(limiting_rate.evalf(30)) > 0.17,
        "balanced pointwise stress rate lost positivity",
    )

    print("CE-139 balanced separated pointwise stress calibrated")


def verify_conditional_rate_arithmetic() -> None:
    """Check only the arithmetic after the explicitly unproved radial premise."""

    for order in (100, 200, 1000):
        log_order = math.log(order)
        require(
            math.log(order / log_order / math.pi) >= log_order / 3,
            "conditional entropy split threshold changed",
        )
        collision_log = (1 - 49 * order) * log_order
        half_main_log = math.log(order / 2) - 192 * order / log_order
        require(
            collision_log <= half_main_log,
            "conditional collision subtraction budget changed",
        )

    print(
        "C-155 conditional virial arithmetic calibrated; "
        "the radial premise remains unproved"
    )


def main() -> None:
    """Run all exact finite post-C-154 checks."""

    verify_paired_chamber_count_and_orientation()
    verify_euler_and_collision_ledgers()
    verify_bernstein_reconstruction()
    verify_finite_pluecker_diagnostics()
    verify_low_rank_radial_signs_and_root_obstruction()
    verify_balanced_separated_stress()
    verify_conditional_rate_arithmetic()
    print(
        "Post-C-154 paired/radial checks passed; the all-r Pluecker sign, "
        "integrated orbital gap, Hankel ladders, Stieltjes bridge, and RH "
        "remain unproved."
    )


if __name__ == "__main__":
    main()
