"""Exact finite checks for the post-C-122 coefficient critical-wedge closeout.

This checker verifies only finite algebra behind C-123 and CE-119:

* representative exact instances of the centered-remainder telescopes;
* the fixed-center q-Pascal LDL decomposition;
* the signature-block Schur congruence;
* the exact legal interior order-three determinant formula; and
* CE-119's Hausdorff-completely-monotone scalar counterexample.

It does not prove an actual-theta complete-monotonicity theorem, an all-order
source factorization, any unproved Nuttall sign-regularity statement, the
coefficient boundary, PF-infinity, either Hankel ladder, the Stieltjes bridge,
or RH.
"""

from __future__ import annotations

from functools import lru_cache

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def verify_centered_remainder_telescopes() -> None:
    """Check C-123's positive/negative offset telescopes exactly."""

    center = 7
    values = sp.symbols("f0:16")

    def delta(index: int) -> sp.Expr:
        return values[index - 1] - 2 * values[index] + values[index + 1]

    def nu(index: int) -> sp.Expr:
        return delta(index + 1) - delta(index)

    def h(offset: int) -> sp.Expr:
        return sp.expand(
            values[center + offset]
            - values[center]
            - offset * (values[center + 1] - values[center])
            - sp.binomial(offset, 2) * delta(center)
        )

    for offset in range(2, 7):
        curvature_form = sum(
            (offset - step) * (delta(center + step) - delta(center))
            for step in range(1, offset)
        )
        third_difference_form = sum(
            sp.binomial(offset - step, 2) * nu(center + step)
            for step in range(0, offset - 1)
        )
        require(
            sp.expand(h(offset) - curvature_form) == 0,
            f"positive curvature telescope failed at offset {offset}",
        )
        require(
            sp.expand(h(offset) - third_difference_form) == 0,
            f"positive third-difference telescope failed at offset {offset}",
        )

    for magnitude in range(2, 7):
        curvature_form = sum(
            (magnitude - step) * (delta(center - step) - delta(center))
            for step in range(1, magnitude)
        )
        third_difference_form = -sum(
            sp.binomial(magnitude - step + 1, 2) * nu(center - step)
            for step in range(1, magnitude)
        )
        require(
            sp.expand(h(-magnitude) - curvature_form) == 0,
            f"negative curvature telescope failed at offset {-magnitude}",
        )
        require(
            sp.expand(h(-magnitude) - third_difference_form) == 0,
            f"negative third-difference telescope failed at offset {-magnitude}",
        )

    for offset in range(-5, 5):
        recurrence = (
            h(offset + 2)
            - 3 * h(offset + 1)
            + 3 * h(offset)
            - h(offset - 1)
        )
        require(
            sp.expand(recurrence - nu(center + offset)) == 0,
            f"offset recurrence failed at {offset}",
        )

    print("exact centered-remainder telescopes and offset recurrence verified")


@lru_cache(maxsize=None)
def q_binomial(n: int, k: int, q: sp.Rational) -> sp.Expr:
    """Return a Gaussian binomial coefficient exactly."""

    if k < 0 or k > n:
        return sp.Integer(0)
    if k == 0 or k == n:
        return sp.Integer(1)
    return sp.cancel(
        q_binomial(n - 1, k, q)
        + q ** (n - k) * q_binomial(n - 1, k - 1, q)
    )


def verify_q_pascal_ldl() -> None:
    """Check the exact fixed-center Vandermonde q-Pascal factorization."""

    order = 6
    q = sp.Rational(2, 3)
    vandermonde = sp.Matrix(order, order, lambda i, j: q ** (i * j))
    lower = sp.Matrix(
        order,
        order,
        lambda i, j: q_binomial(i, j, q) if i >= j else 0,
    )
    pivots = sp.diag(
        *[
            sp.prod(q**i - q**h for h in range(i))
            for i in range(order)
        ]
    )
    require(
        vandermonde == lower * pivots * lower.T,
        "fixed-center q-Pascal LDL factorization mismatch",
    )
    require(
        all(sp.sign(pivots[i, i]) == (-1) ** i for i in range(order)),
        "q-Pascal pivot signature mismatch",
    )
    print("exact fixed-center q-Pascal LDL and alternating signature verified")


def verify_signature_schur_congruence() -> None:
    """Check the positive cross-block Schur correction exactly."""

    a11, a12, a22, b1, b2, c = sp.symbols(
        "a11 a12 a22 b1 b2 c", nonzero=True
    )
    positive_block = sp.Matrix([[a11, a12], [a12, a22]])
    cross = sp.Matrix([[b1], [b2]])
    negative_pivot = sp.Matrix([[c]])
    full = positive_block.row_join(cross).col_join(
        cross.T.row_join(-negative_pivot)
    )
    transform = sp.eye(3)
    transform[2, 0] = b1 / c
    transform[2, 1] = b2 / c
    schur = positive_block + cross * negative_pivot.inv() * cross.T
    expected = schur.row_join(sp.zeros(2, 1)).col_join(
        sp.zeros(1, 2).row_join(-negative_pivot)
    )
    require(
        sp.simplify(transform.T * full * transform - expected) == sp.zeros(3),
        "signature-aware Schur congruence mismatch",
    )

    x, y = sp.symbols("x y", real=True)
    pure_cross = sp.Matrix([[1, x, y], [x, -1, 0], [y, 0, -1]])
    require(
        sp.factor(pure_cross.det()) == 1 + x**2 + y**2,
        "pure cross-signature determinant identity mismatch",
    )
    print("exact signature-block Schur and pure-cross identities verified")


def normalized_order_three_minor(x: sp.Expr, y: sp.Expr, z: sp.Expr) -> sp.Expr:
    """Build the legal k=2 order-three minor from adjacent q ratios."""

    coefficients = {0: sp.Integer(1), 1: sp.Integer(1)}
    for index, ratio in ((1, x), (2, y), (3, z)):
        coefficients[index + 1] = sp.cancel(
            ratio * coefficients[index] ** 2 / coefficients[index - 1]
        )
    block = sp.Matrix(
        3,
        3,
        lambda i, j: coefficients[2 + j - i],
    )
    return sp.cancel(block.det() / coefficients[2] ** 3)


def verify_order_three_formula_and_ce119() -> None:
    """Verify the generic formula and CE-119's exact negative witness."""

    x, y, z = sp.symbols("x y z", positive=True)
    generic = normalized_order_three_minor(x, y, z)
    expected_generic = 1 - 2 * y + y**2 * (x + z - x * z)
    require(
        sp.expand(generic - expected_generic) == 0,
        "legal interior order-three determinant formula mismatch",
    )

    n = sp.symbols("n", integer=True, nonnegative=True)
    for order in range(0, 9):
        difference = sum(
            (-1) ** (order - j)
            * sp.binomial(order, j)
            / (n + j + 1)
            for j in range(order + 1)
        )
        hausdorff = (
            (-1) ** order
            * sp.factorial(order)
            / sp.prod(n + j + 1 for j in range(order + 1))
        )
        require(
            sp.cancel(difference - hausdorff) == 0,
            f"Hausdorff complete-monotonicity formula failed at order {order}",
        )

    p = sp.Rational(99, 100)
    witness = normalized_order_three_minor(p**6, p**4, p**3)
    expected_witness = 1 - 2 * p**4 + p**11 + p**14 - p**17
    expected_numerator = -511463562321301649734077641699
    expected_denominator = 10**34
    require(
        sp.cancel(witness - expected_witness) == 0,
        "CE-119 determinant expression mismatch",
    )
    require(
        sp.numer(witness) == expected_numerator
        and sp.denom(witness) == expected_denominator,
        "CE-119 exact rational value mismatch",
    )
    require(witness < 0, "CE-119 witness is not negative")
    print("exact CE-119 Hausdorff-CM scalar counterexample verified")


def main() -> None:
    verify_centered_remainder_telescopes()
    verify_q_pascal_ldl()
    verify_signature_schur_congruence()
    verify_order_three_formula_and_ce119()
    print(
        "No actual-theta CM theorem, all-order factorization, Nuttall "
        "sign-regularity result, PF-infinity, Hankel sign, Stieltjes "
        "property, or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
