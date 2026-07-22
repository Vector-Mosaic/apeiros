"""Exact and directed checks for the post-C-148 reserve-ensemble audit.

The written receipt owns C-149's arbitrary-order exterior estimate and C-150's
all-order color decomposition.  This checker calibrates the finite algebra,
normalizations, and CE-137's directed one-``n=2`` witness.  It does not prove
the heterogeneous mixed-color estimate, either Hankel ladder, the Stieltjes
bridge, or RH.
"""

from __future__ import annotations

import itertools
import math
from collections import Counter

import sympy as sp
from flint import arb, ctx


ctx.dps = max(ctx.dps, 160)


def require(condition: bool, message: str) -> None:
    """Raise a stable verification failure instead of relying on ``assert``."""

    if not condition:
        raise RuntimeError(message)


def epsilon(order: int) -> int:
    """Return the canonical reverse-sign orientation."""

    return (-1) ** (order * (order - 1) // 2)


def delta(values: tuple[sp.Expr, ...]) -> sp.Expr:
    """Return the increasing-orientation Vandermonde."""

    return sp.prod(
        values[right] - values[left]
        for left in range(len(values))
        for right in range(left + 1, len(values))
    )


def verify_beta_convolution() -> None:
    """Calibrate the no-wall incomplete-beta kernel on its full-beta branch."""

    u, w = sp.symbols("u w", positive=True)
    for left in (3, 5, 7):
        for right in (3, 5, 7):
            j_left = (
                u ** (left - 2) / sp.factorial(left - 2)
                - u ** (left - 1) / sp.factorial(left - 1)
            )
            i_right = (w - u) ** (right - 1) / sp.factorial(right - 1)
            convolution = sp.integrate(j_left * i_right, (u, 0, w))
            expected = (
                w ** (left + right - 2) / sp.factorial(left + right - 2)
                - w ** (left + right - 1) / sp.factorial(left + right - 1)
            )
            require(
                sp.factor(convolution - expected) == 0,
                f"full-beta J convolution changed at ({left},{right})",
            )

    print("C-149 beta-convolution and hard-wall normalization calibrated")


def verify_hciz_leading_constant() -> None:
    """Check the normalized HCIZ Vandermonde constant through order three."""

    lam = sp.symbols("lam")
    for order in range(1, 4):
        xs = sp.symbols(f"x0:{order}")
        ys = sp.symbols(f"y0:{order}")
        degree = order * (order - 1) // 2
        truncated = sp.Matrix(
            order,
            order,
            lambda row, column: sum(
                (lam * xs[row] * ys[column]) ** power / sp.factorial(power)
                for power in range(degree + 1)
            ),
        )
        coefficient = sp.expand(truncated.det()).coeff(lam, degree)
        factorial = math.prod(math.factorial(index) for index in range(1, order))
        expected = delta(xs) * delta(ys) / factorial
        require(
            sp.factor(coefficient - expected) == 0,
            f"HCIZ leading normalization changed at order {order}",
        )

    print("C-149 normalized-Haar HCIZ constant calibrated")


def verify_multiset_grouping() -> None:
    """Check that the multiplicity divisor retains every assignment once."""

    for order in range(1, 7):
        assignments = list(itertools.product((1, 2, 3), repeat=order))
        recovered: Counter[tuple[int, ...]] = Counter()
        multisets = sorted({tuple(sorted(item)) for item in assignments})
        for multiset in multisets:
            multiplicities = Counter(multiset)
            divisor = math.prod(math.factorial(value) for value in multiplicities.values())
            for permutation in itertools.permutations(multiset):
                recovered[permutation] += 1
            for permutation in list(recovered):
                if tuple(sorted(permutation)) == multiset:
                    require(
                        recovered[permutation] % divisor == 0,
                        "multiset permutation divisor lost integrality",
                    )
                    recovered[permutation] //= divisor

        require(
            all(recovered[item] == 1 for item in assignments),
            f"multiset grouping changed at order {order}",
        )

    print("C-150 collision-safe multiset multiplicities calibrated")


def verify_equal_color_shift() -> None:
    """Check the exact component translation and shifted-I comparison algebra."""

    t = sp.symbols("t", real=True)
    n = sp.symbols("n", positive=True)
    shifted = sp.Rational(1, 2) * sp.log(n)
    b_n = sp.pi * n**2 * sp.exp(5 * t - sp.pi * n**2 * sp.exp(4 * t))
    b_one_shifted = n ** sp.Rational(-1, 2) * sp.pi * sp.exp(
        5 * (t + shifted) - sp.pi * sp.exp(4 * (t + shifted))
    )
    require(sp.simplify(b_n - b_one_shifted) == 0, "B_n translation changed")

    w1, w2, d, c = sp.symbols("w1 w2 d c", positive=True)
    shifted_ratio = (
        ((w1 - d) * (w2 - d) / (w1 * w2)) ** c
        * ((w2 - d) ** 2 - (w1 - d) ** 2) / (w2**2 - w1**2)
    )
    expected = (
        ((w1 - d) * (w2 - d) / (w1 * w2)) ** c
        * (w1 + w2 - 2 * d) / (w1 + w2)
    )
    require(
        sp.simplify(shifted_ratio - expected) == 0,
        "shifted I-alternant ratio changed",
    )

    print("C-150 equal-color translation and I-alternant comparison calibrated")


Q = sp.symbols("q", positive=True)


def derivative_polynomials(maximum_order: int) -> list[sp.Expr]:
    """Return the canonical derivative polynomials from C-148."""

    values = [sp.Integer(1)]
    for _ in range(maximum_order):
        previous = values[-1]
        values.append(
            sp.expand((5 - 4 * Q) * previous + 4 * Q * sp.diff(previous, Q))
        )
    return values


def verify_one_color_laguerre_coefficient() -> None:
    """Check the exact one-``n=2`` grouped confluent coefficient."""

    z = sp.symbols("z")
    polynomials = derivative_polynomials(10)
    for order in range(1, 6):
        base = sp.Matrix(
            order,
            order,
            lambda row, column: polynomials[row + column],
        )
        color_two = sp.Matrix(
            order,
            order,
            lambda row, column: polynomials[row + column].subs(Q, 4 * Q),
        )
        determinant = sp.expand((base + z * color_two).det())
        coefficient = determinant.coeff(z, 1) / base.det()
        expected = sum(
            4**index * sp.laguerre(index, 9 * Q / 4)
            for index in range(order)
        )
        require(
            sp.factor(coefficient - expected) == 0,
            f"one-n=2 Laguerre coefficient changed at order {order}",
        )

        hankel_expected = (
            (-16 * Q) ** (order * (order - 1) // 2)
            * math.prod(math.factorial(index) for index in range(order))
        )
        require(
            sp.factor(base.det() - hankel_expected) == 0,
            f"signed-Charlier determinant changed at order {order}",
        )

    print("C-150 one-n=2 Charlier-Laguerre coefficient calibrated")


def verify_ce137() -> None:
    """Certify CE-137's order-eight interior grouped-sector witness."""

    order = 8
    q_value = sp.Rational(19, 4)
    finite_sum = sp.factor(
        sum(
            4**index * sp.laguerre(index, 9 * q_value / 4)
            for index in range(order)
        )
    )
    expected = -sp.Rational(6809939759999, 9175040)
    require(finite_sum == expected, "CE-137 exact Laguerre sum changed")

    coefficient = (
        arb(4)
        * (-arb(3) * arb(19) / 4).exp()
        * arb(int(expected.p))
        / int(expected.q)
    )
    require(coefficient.upper() < arb("-1.92"), f"CE-137 lost magnitude: {coefficient}")
    require(coefficient.lower() > arb("-1.93"), f"CE-137 magnitude drifted: {coefficient}")
    require(epsilon(order) == 1, "CE-137 order-eight orientation changed")

    # q=pi*exp(4t)=19/4 has t>0 because 19>4*pi.
    require((arb(19) - 4 * arb.pi()).lower() > 0, "CE-137 source point is not positive")
    print(f"CE-137 directed one-n=2 confluent quotient = {coefficient}")


def main() -> None:
    """Run all exact and directed post-C-148 checks."""

    verify_beta_convolution()
    verify_hciz_leading_constant()
    verify_multiset_grouping()
    verify_equal_color_shift()
    verify_one_color_laguerre_coefficient()
    verify_ce137()
    print(
        "PASS: post-C-148 reserve-ensemble, exterior, and mixed-color algebra. "
        "The heterogeneous reserve-weighted estimate, complete slab, Hankel "
        "ladders, Stieltjes bridge, and RH remain open."
    )


if __name__ == "__main__":
    main()
