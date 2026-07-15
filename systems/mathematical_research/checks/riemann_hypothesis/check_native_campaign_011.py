"""Exact finite algebra retained from RH-NATIVE-011.

This module checks selected combinatorial and operator identities from the
Campaign 011 closeout.  It does not verify the Bielecki-space arguments, the
Gamma-kernel asymptotics, the infinite family of continuation witnesses,
exponential horizon growth, B0, B1, T-001, or RH.
"""

from __future__ import annotations

from functools import lru_cache
import sympy as sp


def _valuation(n: int, p: int) -> int:
    value = 0
    while n % p == 0:
        n //= p
        value += 1
    return value


def _prime_power_base(n: int) -> int | None:
    for q in range(2, n + 1):
        if not sp.isprime(q):
            continue
        value = q
        while value < n:
            value *= q
        if value == n:
            return q
    return None


def _retained_letters(n: int, deleted_p: int) -> list[int]:
    return [
        divisor
        for divisor in range(2, n + 1)
        if n % divisor == 0
        and _prime_power_base(divisor) is not None
        and divisor != deleted_p
    ]


def retained_gap_family_checks() -> None:
    for m in range(1, 200):
        for n in (4 * m, 4 * m + 3):
            if _valuation(n, 2) == 1 or _valuation(n + 1, 2) == 1:
                raise AssertionError(f"campaign-011 nonretained endpoint N={n}")
    print("PASS: campaign-011 two retained consecutive-gap families")


def gamma_cumulative_algebra_checks() -> None:
    u, delta, c = sp.symbols("u delta c", positive=True)
    integrated = sp.exp(-c * u) * delta**u / (u * sp.gamma(u))
    transformed = sp.exp(-(c + sp.log(1 / delta)) * u) / sp.gamma(u + 1)
    difference = sp.simplify(
        sp.expand_power_base(integrated - transformed, force=True)
    )
    if difference != 0:
        raise AssertionError(f"campaign-011 Gamma cumulative identity: {difference}")
    print("PASS: campaign-011 Gamma cumulative integrand identity")


def _letter_weight(letter: int) -> sp.Expr:
    q = _prime_power_base(letter)
    if q is None:
        raise AssertionError(f"not a prime-power letter: {letter}")
    return 2 * sp.Symbol(f"L{q}") / sp.sqrt(letter)


@lru_cache(maxsize=None)
def _package_terms(deleted_p: int, n: int) -> tuple[tuple[tuple[int, ...], sp.Expr], ...]:
    if n == 1:
        return (((), sp.Integer(1)),)
    terms: list[tuple[tuple[int, ...], sp.Expr]] = []
    for letter in _retained_letters(n, deleted_p):
        for tail, tail_weight in _package_terms(deleted_p, n // letter):
            terms.append(((letter, *tail), sp.expand(_letter_weight(letter) * tail_weight)))
    return tuple(terms)


def package_recurrence_checks() -> None:
    for deleted_p in (2, 3, 5, 7):
        for n in range(1, 81):
            terms = dict(_package_terms(deleted_p, n))
            expected_empty = _valuation(n, deleted_p) == 1
            if (not terms) != expected_empty:
                raise AssertionError(
                    f"campaign-011 package support p={deleted_p}, N={n}"
                )
            if n == 1 and terms != {(): sp.Integer(1)}:
                raise AssertionError("campaign-011 base forcing is not unique")

            if n == 1:
                continue

            reconstructed: dict[tuple[int, ...], sp.Expr] = {}
            for letter in _retained_letters(n, deleted_p):
                for tail, tail_weight in _package_terms(
                    deleted_p, n // letter
                ):
                    word = (letter, *tail)
                    reconstructed[word] = sp.expand(
                        _letter_weight(letter) * tail_weight
                    )
            if set(terms) != set(reconstructed):
                raise AssertionError(
                    f"campaign-011 recurrence words p={deleted_p}, N={n}"
                )
            for word, weight in terms.items():
                if sp.simplify(weight - reconstructed.get(word, weight)) != 0:
                    raise AssertionError(
                        f"campaign-011 recurrence weight p={deleted_p}, "
                        f"N={n}, word={word}"
                    )
    print("PASS: campaign-011 finite product-package recurrence")


def first_package_checks() -> None:
    l2, l3, l5 = sp.symbols("L2 L3 L5")
    six = dict(_package_terms(5, 6))
    expected_six = 4 * l2 * l3 / sp.sqrt(6)
    if set(six) != {(2, 3), (3, 2)}:
        raise AssertionError(f"campaign-011 N=6 words: {set(six)}")
    for weight in six.values():
        if sp.simplify(weight - expected_six) != 0:
            raise AssertionError(f"campaign-011 N=6 weight: {weight}")

    twenty_five = dict(_package_terms(2, 25))
    if sp.simplify(twenty_five[(25,)] - 2 * l5 / 5) != 0:
        raise AssertionError("campaign-011 q^2 single-letter factor")
    if sp.simplify(twenty_five[(5, 5)] - 4 * l5**2 / 5) != 0:
        raise AssertionError("campaign-011 q^2 two-letter factor")
    deleted = dict(_package_terms(5, 25))
    if set(deleted) != {(25,)}:
        raise AssertionError(f"campaign-011 deleted q^2 package: {set(deleted)}")
    print("PASS: campaign-011 first mixed-order and same-prime packages")


def finite_commutator_checks() -> None:
    size = 5
    shift = sp.zeros(size)
    for row in range(1, size):
        shift[row, row - 1] = 1
    source_convolution = sp.eye(size) + 2 * shift + shift**2
    p_convolution = 3 * sp.eye(size) - shift + 2 * shift**3
    values = [sp.Integer(value) for value in (2, 5, 11, 19, 31)]
    multiplier = sp.diag(*values)
    delta_values = [sp.Integer(0)] + [
        values[index] - values[index - 1] for index in range(1, size)
    ]
    delta_multiplier = sp.diag(*delta_values)
    q_operator = (
        4 * source_convolution * multiplier
        + 4 * source_convolution * p_convolution
    )
    identity = sp.eye(size)
    resolvent = (identity + q_operator).inv()

    q_commutator = q_operator * shift - shift * q_operator
    q_expected = 4 * source_convolution * delta_multiplier * shift
    if sp.simplify(q_commutator - q_expected) != sp.zeros(size):
        raise AssertionError("campaign-011 Q/translation commutator")

    r_commutator = resolvent * shift - shift * resolvent
    r_expected = (
        -4
        * resolvent
        * source_convolution
        * delta_multiplier
        * shift
        * resolvent
    )
    if sp.simplify(r_commutator - r_expected) != sp.zeros(size):
        raise AssertionError("campaign-011 resolvent/translation commutator")
    print("PASS: campaign-011 finite causal commutator order and sign")


def main() -> None:
    retained_gap_family_checks()
    gamma_cumulative_algebra_checks()
    package_recurrence_checks()
    first_package_checks()
    finite_commutator_checks()
    print(
        "RH-NATIVE-011 exact finite checks passed; analytic continuation "
        "bounds, exponential growth, B0, B1, T-001, and RH remain outside "
        "this script."
    )


if __name__ == "__main__":
    main()
