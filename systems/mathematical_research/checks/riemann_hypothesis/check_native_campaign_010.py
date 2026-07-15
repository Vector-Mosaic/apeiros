"""Exact finite algebra retained from RH-NATIVE-010.

This module checks selected finite identities from the Campaign 010 closeout.
The weighted-space contraction, all-horizon growth, operator domains, (IR),
total variation, B0, B1, T-001, and RH remain written mathematics outside
this script.
"""

from __future__ import annotations

from fractions import Fraction
from math import ceil, comb

import sympy as sp


def _assert_zero(label: str, expression: sp.Expr) -> None:
    reduced = sp.factor(sp.cancel(sp.expand(sp.simplify(expression))))
    if reduced != 0:
        raise AssertionError(f"{label}: expected zero, got {reduced}")
    print(f"PASS: {label}")


def signed_continuous_resolvent_checks() -> None:
    z, c = sp.symbols("z c", nonzero=True, real=True)
    shifted = z + 4 * c
    _assert_zero(
        "campaign-010 signed continuous inverse",
        (1 + 4 * c / z) * (1 - 4 * c / shifted) - 1,
    )
    _assert_zero(
        "campaign-010 shifted fundamental",
        (1 - 4 * c / shifted) / z - 1 / shifted,
    )


def _valuation(n: int, p: int) -> int:
    value = 0
    while n % p == 0:
        n //= p
        value += 1
    return value


def _a(x: Fraction) -> int:
    return ceil(x) - 1


def interface_count_checks() -> None:
    for p in (2, 3, 5, 7):
        for x in (
            Fraction(2, 1),
            Fraction(11, 3),
            Fraction(8, 1),
            Fraction(41, 4),
            Fraction(37, 2),
        ):
            direct = sum(
                1
                for n in range(1, ceil(x))
                if _valuation(n, p) != 1
            )
            formula = _a(x) - _a(x / p) + _a(x / (p * p))
            if direct != formula:
                raise AssertionError(
                    f"interface count p={p}, X={x}: {direct} != {formula}"
                )
    print("PASS: campaign-010 exact retained-interface count")


def retained_gap_checks() -> None:
    for p in (2, 3, 5, 7, 11):
        retained = [n for n in range(1, 400) if _valuation(n, p) != 1]
        gaps = [right - left for left, right in zip(retained, retained[1:])]
        if not set(gaps) <= {1, 2}:
            raise AssertionError(f"retained gaps p={p}: {sorted(set(gaps))}")
    print("PASS: campaign-010 finite retained-interface gaps")


def word_origin_and_weight_checks() -> None:
    n_1, n_2, n_3 = sp.symbols("n_1 n_2 n_3", positive=True)
    delay_sum = (sp.log(n_1) + sp.log(n_2) + sp.log(n_3)) / 2
    product_delay = sp.log(n_1 * n_2 * n_3) / 2
    _assert_zero(
        "campaign-010 ordered word origin",
        sp.expand_log(product_delay, force=True) - delay_sum,
    )

    l_1, l_2, l_3 = sp.symbols("l_1 l_2 l_3", real=True)
    operator_weight = 2**3 * l_1 * l_2 * l_3 / sp.sqrt(n_1 * n_2 * n_3)
    factored_weight = (
        (2 * l_1 / sp.sqrt(n_1))
        * (2 * l_2 / sp.sqrt(n_2))
        * (2 * l_3 / sp.sqrt(n_3))
    )
    _assert_zero(
        "campaign-010 operator word factor",
        sp.powdenest(operator_weight - factored_weight, force=True),
    )


def _factorization(n: int) -> dict[int, int]:
    factors: dict[int, int] = {}
    divisor = 2
    while divisor * divisor <= n:
        while n % divisor == 0:
            factors[divisor] = factors.get(divisor, 0) + 1
            n //= divisor
        divisor += 1
    if n > 1:
        factors[n] = factors.get(n, 0) + 1
    return factors


def _composition_count(q: int, deleted_p: int, exponent: int, parts: int) -> int:
    if exponent == 0 and parts == 0:
        return 1
    if q != deleted_p and exponent >= 1 and 1 <= parts <= exponent:
        return comb(exponent - 1, parts - 1)
    if q == deleted_p and parts >= 1 and exponent >= 2 * parts:
        return comb(exponent - parts - 1, parts - 1)
    return 0


def _formula_multiplicity_numerator(n: int, depth: int, deleted_p: int) -> sp.Expr:
    if n == 1:
        return sp.Integer(1 if depth == 0 else 0)
    factors = list(_factorization(n).items())
    symbols = {q: sp.Symbol(f"L{q}") for q, _ in factors}

    def visit(index: int, remaining: int) -> sp.Expr:
        if index == len(factors):
            return sp.Integer(1 if remaining == 0 else 0)
        q, exponent = factors[index]
        total = sp.Integer(0)
        for parts in range(remaining + 1):
            count = _composition_count(q, deleted_p, exponent, parts)
            if count:
                total += (
                    sp.Rational(count, sp.factorial(parts))
                    * symbols[q] ** parts
                    * visit(index + 1, remaining - parts)
                )
        return total

    return sp.expand(sp.factorial(depth) * visit(0, depth))


def _direct_multiplicity_numerator(n: int, depth: int, deleted_p: int) -> sp.Expr:
    symbols = {q: sp.Symbol(f"L{q}") for q in _factorization(n)}

    def words(product_left: int, letters_left: int) -> sp.Expr:
        if letters_left == 0:
            return sp.Integer(1 if product_left == 1 else 0)
        total = sp.Integer(0)
        for q, exponent_limit in _factorization(product_left).items():
            for exponent in range(1, exponent_limit + 1):
                if q == deleted_p and exponent == 1:
                    continue
                letter = q**exponent
                total += symbols[q] * words(product_left // letter, letters_left - 1)
        return total

    return sp.expand(words(n, depth))


def aggregate_multiplicity_checks() -> None:
    for deleted_p in (2, 3, 5):
        for n in range(1, 49):
            for depth in range(0, 6):
                direct = _direct_multiplicity_numerator(n, depth, deleted_p)
                formula = _formula_multiplicity_numerator(n, depth, deleted_p)
                if sp.expand(direct - formula) != 0:
                    raise AssertionError(
                        "aggregate multiplicity "
                        f"p={deleted_p}, N={n}, j={depth}: "
                        f"{direct} != {formula}"
                    )
    print("PASS: campaign-010 finite aggregate word multiplicities")


def main() -> None:
    signed_continuous_resolvent_checks()
    interface_count_checks()
    retained_gap_checks()
    word_origin_and_weight_checks()
    aggregate_multiplicity_checks()
    print(
        "RH-NATIVE-010 exact finite checks passed; weighted-space bounds, "
        "horizon growth, (IR), total variation, B0, B1, T-001, and RH "
        "remain outside this script."
    )


if __name__ == "__main__":
    main()
