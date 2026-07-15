"""Exact finite algebra retained from RH-NATIVE-014.

This checker reproduces selected first-difference, radial, graph-face,
collision, and quantifier bookkeeping from the Campaign 014 closeout. It does
not prove an eventual base-exposure bound, exponential phase growth, either
Hankel channel, T-001, or RH.
"""

from __future__ import annotations

from fractions import Fraction

import sympy as sp


def source_difference_and_depth_checks() -> None:
    for depth in range(1, 13):
        lhs = [0] * (depth + 1)
        lhs[0], lhs[depth] = 1, -1
        rhs = [0] * (depth + 1)
        for index in range(depth):
            rhs[index] += 1
            rhs[index + 1] -= 1
        if lhs != rhs:
            raise AssertionError(f"campaign-014 difference factor at {depth=}")

    def omega(value: int) -> int:
        count = 0
        divisor = 2
        while divisor * divisor <= value:
            while value % divisor == 0:
                value //= divisor
                count += 1
            divisor += 1
        return count + (1 if value > 1 else 0)

    # The package cutoff is strict: N < exp(2T) <= 4. Every eligible N is
    # therefore in {2,3} and has depth one, while the first depth-two value 4
    # lies exactly on the excluded boundary.
    if any(omega(value) > 1 for value in range(2, 4)):
        raise AssertionError("campaign-014 eligible depth-one range")
    if omega(4) != 2:
        raise AssertionError("campaign-014 first excluded depth-two boundary")
    print("PASS: campaign-014 source first-difference and depth-one algebra")


def scalar_energy_limitation_checks() -> None:
    a0 = Fraction(-1, 20)
    a1 = Fraction(7, 10)
    a2 = Fraction(7, 20)
    if a0 + a1 + a2 != 1 or a0 >= 0:
        raise AssertionError("campaign-014 degree-two limitation coefficients")

    # Derive the boundary modulus from the coefficients. With
    # x=cos^2(theta/2), cos(theta)=2x-1 and
    # cos(2theta)=2cos(theta)^2-1.
    x = sp.symbols("x", real=True)
    cosine = 2 * x - 1
    cosine_two = 2 * cosine**2 - 1
    modulus_sq = (
        sp.Rational(a0.numerator, a0.denominator) ** 2
        + sp.Rational(a1.numerator, a1.denominator) ** 2
        + sp.Rational(a2.numerator, a2.denominator) ** 2
        + 2 * sp.Rational(a0.numerator, a0.denominator)
        * sp.Rational(a1.numerator, a1.denominator)
        * cosine
        + 2 * sp.Rational(a1.numerator, a1.denominator)
        * sp.Rational(a2.numerator, a2.denominator)
        * cosine
        + 2 * sp.Rational(a0.numerator, a0.denominator)
        * sp.Rational(a2.numerator, a2.denominator)
        * cosine_two
    )
    expected = (4 + 28 * x - 7 * x**2) / 25
    if sp.simplify(modulus_sq - expected) != 0:
        raise AssertionError("campaign-014 derived degree-two boundary modulus")
    if sp.simplify(expected.subs(x, 1) - 1) != 0:
        raise AssertionError("campaign-014 degree-two endpoint modulus")
    derivative = sp.diff(expected, x)
    if sp.simplify(derivative - (28 - 14 * x) / 25) != 0:
        raise AssertionError("campaign-014 exact boundary-modulus derivative")
    if sp.diff(derivative, x) >= 0 or derivative.subs(x, 1) <= 0:
        raise AssertionError("campaign-014 degree-two disk bound")
    print("PASS: campaign-014 exact scalar degree-two limitation")


def radial_and_collision_checks() -> None:
    r = sp.symbols("r", real=True)
    c0, c1, c2, c3 = sp.symbols("c0 c1 c2 c3")
    polynomial = c0 + c1 * r + c2 * r**2 + c3 * r**3
    reconstructed = (
        polynomial.subs(r, 1)
        - sp.diff(polynomial, r).subs(r, 1)
        + sp.integrate(r * sp.diff(polynomial, r, 2), (r, 0, 1))
    )
    if sp.simplify(reconstructed - polynomial.subs(r, 0)) != 0:
        raise AssertionError("campaign-014 radial Taylor reconstruction")

    delta = sp.symbols("delta", positive=True)
    alpha = (1 - delta) / (1 + delta)
    if sp.simplify((1 - alpha) / (1 + alpha) - delta) != 0:
        raise AssertionError("campaign-014 Julia horodisk threshold")

    l2, l3, base = sp.symbols("L2 L3 base", commutative=False)
    exact_sum = l2 * l3 * base + l3 * l2 * base
    from_second = 2 * l3 * l2 * base + (l2 * l3 - l3 * l2) * base
    from_first = 2 * l2 * l3 * base - (l2 * l3 - l3 * l2) * base
    if sp.expand(exact_sum - from_second) != 0:
        raise AssertionError("campaign-014 positive commutator representative")
    if sp.expand(exact_sum - from_first) != 0:
        raise AssertionError("campaign-014 negative commutator representative")
    print("PASS: campaign-014 radial and ordered-collision algebra")


def finite_graph_face_check() -> None:
    # Finite-dimensional exact model of ||F||_1 + ||rF||_infinity.
    f = (Fraction(2), Fraction(-1))
    base = (Fraction(3), Fraction(4))
    r_weight = (Fraction(1), Fraction(2))
    l1_norm = sum(abs(value) for value in f)
    graph_values = tuple(r_weight[i] * f[i] for i in range(2))
    graph_norm = max(abs(value) for value in graph_values)

    forced_l1_phase = (Fraction(1), Fraction(-1))
    l1_base = sum(forced_l1_phase[i] * base[i] for i in range(2))
    peak_alignments = tuple(
        (Fraction(1) if graph_values[i] > 0 else Fraction(-1))
        * r_weight[i]
        * base[i]
        for i in range(2)
        if abs(graph_values[i]) == graph_norm
    )
    support = max(peak_alignments)

    if l1_norm + graph_norm != 5:
        raise AssertionError("campaign-014 finite graph norm")
    if l1_base != -1 or support != 3 or l1_base + support != 2:
        raise AssertionError("campaign-014 finite graph-face support")
    print("PASS: campaign-014 finite common graph-face selector")


def diagonal_quantifier_check() -> None:
    # The diagonal threshold is stronger than any fixed eventual threshold
    # once k dominates c, rho, and T0.
    for k in range(1, 9):
        horizon = Fraction(k)
        diagonal = Fraction(1, k) * sp.exp(-k * horizon)
        fixed = Fraction(1, max(1, k - 1)) * sp.exp(-(k - 1) * horizon)
        if k >= 2 and not bool(diagonal <= fixed):
            raise AssertionError("campaign-014 diagonal threshold ordering")
    print("PASS: campaign-014 finite diagonal-threshold bookkeeping")


def main() -> None:
    source_difference_and_depth_checks()
    scalar_energy_limitation_checks()
    radial_and_collision_checks()
    finite_graph_face_check()
    diagonal_quantifier_check()
    print(
        "RH-NATIVE-014 exact finite checks passed; eventual exposure, "
        "exponential phase growth, B0, B1, T-001, and RH remain outside "
        "this script."
    )


if __name__ == "__main__":
    main()
