"""Exact finite algebra retained from RH-NATIVE-012.

This checker reproduces selected Gamma, package-weight, Haar, phase, and
collision algebra from the Campaign 012 closeout.  It does not prove the
arbitrary-horizon maximum principle, the base-response exponential theorem,
support-edge asymptotics, an exponential phase/energy bound, B0, B1, T-001,
or RH.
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


def _letter_weight(letter: int) -> sp.Expr:
    q = _prime_power_base(letter)
    if q is None:
        raise AssertionError(f"not a prime-power letter: {letter}")
    return 2 * sp.Symbol(f"L{q}") / sp.sqrt(letter)


def _sigma_two_letter_weight(letter: int) -> sp.Expr:
    return sp.simplify(_letter_weight(letter) / letter**2)


@lru_cache(maxsize=None)
def _package_terms(
    deleted_p: int, n: int
) -> tuple[tuple[tuple[int, ...], sp.Expr], ...]:
    if n == 1:
        return (((), sp.Integer(1)),)
    terms: list[tuple[tuple[int, ...], sp.Expr]] = []
    for letter in _retained_letters(n, deleted_p):
        for tail, tail_weight in _package_terms(deleted_p, n // letter):
            terms.append(
                ((letter, *tail), sp.expand(_letter_weight(letter) * tail_weight))
            )
    return tuple(terms)


@lru_cache(maxsize=None)
def _sigma_two_terms(
    deleted_p: int, n: int
) -> tuple[tuple[tuple[int, ...], sp.Expr], ...]:
    if n == 1:
        return (((), sp.Integer(1)),)
    terms: list[tuple[tuple[int, ...], sp.Expr]] = []
    for letter in _retained_letters(n, deleted_p):
        for tail, tail_weight in _sigma_two_terms(deleted_p, n // letter):
            terms.append(
                (
                    (letter, *tail),
                    sp.expand(_sigma_two_letter_weight(letter) * tail_weight),
                )
            )
    return tuple(terms)


def gamma_base_algebra_checks() -> None:
    a, c, delta = sp.symbols("a c delta", positive=True)
    integrated = sp.exp(-c * a) * delta**a / (a * sp.gamma(a))
    cumulative = sp.exp(-c * a) * delta**a / sp.gamma(a + 1)
    if sp.simplify(integrated - cumulative) != 0:
        raise AssertionError("campaign-012 Gamma cumulative normalization")

    k, y, large_l = sp.symbols("k y large_l", positive=True)
    leading_integral = sp.gamma(k + 1) / large_l ** (k + 1)
    expected = k / (y * large_l ** (k + 1))
    if sp.simplify(leading_integral / (sp.gamma(k) * y) - expected) != 0:
        raise AssertionError("campaign-012 convolution-power edge coefficient")
    print("PASS: campaign-012 Gamma cumulative and edge-leading algebra")


def sigma_two_package_checks() -> None:
    for deleted_p in (2, 3, 5, 7):
        for n in range(1, 81):
            original = dict(_package_terms(deleted_p, n))
            weighted = dict(_sigma_two_terms(deleted_p, n))
            if set(original) != set(weighted):
                raise AssertionError(
                    f"campaign-012 weighted support p={deleted_p}, N={n}"
                )
            for word, weight in original.items():
                if sp.simplify(weight / n**2 - weighted[word]) != 0:
                    raise AssertionError(
                        f"campaign-012 sigma-two recurrence p={deleted_p}, "
                        f"N={n}, word={word}"
                    )

    six = dict(_sigma_two_terms(5, 6))
    l2, l3 = sp.symbols("L2 L3")
    expected = 4 * l2 * l3 / 6 ** sp.Rational(5, 2)
    if set(six) != {(2, 3), (3, 2)}:
        raise AssertionError(f"campaign-012 N=6 weighted words: {set(six)}")
    if any(sp.simplify(weight - expected) != 0 for weight in six.values()):
        raise AssertionError(f"campaign-012 N=6 weighted factors: {six}")
    print("PASS: campaign-012 sigma-two package recurrence")


def scalar_mass_certificate_checks() -> None:
    upper = sp.Rational(1, 4) + sp.Rational(41, 63)
    if upper != sp.Rational(227, 252) or not bool(upper < 1):
        raise AssertionError(f"campaign-012 scalar mass certificate: {upper}")

    x = sp.symbols("x", positive=True)
    integral = sp.integrate(sp.log(x) / x ** sp.Rational(5, 2), (x, 2, sp.oo))
    expected = 2 ** sp.Rational(-3, 2) * (
        sp.Rational(2, 3) * sp.log(2) + sp.Rational(4, 9)
    )
    if sp.simplify(integral - expected) != 0:
        raise AssertionError("campaign-012 logarithmic integral comparison")
    print("PASS: campaign-012 strict scalar arithmetic-mass certificate")


def finite_haar_and_phase_checks() -> None:
    c1, c2, c3, c6 = sp.symbols("c1 c2 c3 c6", real=True)
    total = sp.Integer(0)
    for z2 in (-1, 1):
        for z3 in (-1, 1):
            value = c1 + z2 * c2 + z3 * c3 + z2 * z3 * c6
            total += sp.expand(value**2)
    mean = sp.expand(total / 4)
    expected = c1**2 + c2**2 + c3**2 + c6**2
    if sp.simplify(mean - expected) != 0:
        raise AssertionError("campaign-012 finite Haar Parseval identity")

    z2, z3 = sp.symbols("z2 z3", nonzero=True)
    chi6 = z2 ** _valuation(6, 2) * z3 ** _valuation(6, 3)
    if sp.simplify(chi6 - z2 * z3) != 0:
        raise AssertionError("campaign-012 complete multiplicativity at N=6")
    if (sp.Integer(1), sp.Integer(1), sp.Integer(-1)) == (
        sp.Integer(1),
        sp.Integer(1),
        sp.Integer(1) * sp.Integer(1),
    ):
        raise AssertionError("campaign-012 free phase contradiction not detected")
    print("PASS: campaign-012 finite Haar and phase-admissibility algebra")


def collision_closure_checks() -> None:
    u, v = sp.symbols("u v", positive=True)
    cross = sp.expand((u + v) ** 2 - u**2 - v**2)
    if sp.simplify(cross - 2 * u * v) != 0 or not bool(cross.subs({u: 1, v: 1}) > 0):
        raise AssertionError("campaign-012 N=6 collision cross term")

    l2, l3, b = sp.symbols("L2 L3 b", commutative=False)
    if sp.expand(l2 * l3 * b + l3 * l2 * b - 2 * l2 * l3 * b) == 0:
        raise AssertionError("campaign-012 noncommuting order was erased")
    print("PASS: campaign-012 N=6 diagonal-closure obstruction algebra")


def main() -> None:
    gamma_base_algebra_checks()
    sigma_two_package_checks()
    scalar_mass_certificate_checks()
    finite_haar_and_phase_checks()
    collision_closure_checks()
    print(
        "RH-NATIVE-012 exact finite checks passed; the analytic base theorem, "
        "exponential phase growth, B0, B1, T-001, and RH remain outside this "
        "script."
    )


if __name__ == "__main__":
    main()
