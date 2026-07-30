"""Exact calibrations for the Campaign 020 semigroup discriminators.

The written Campaign 020 closeout receipt owns the infinite-dimensional
operator proofs, domain statements, and route dispositions.  This checker
calibrates:

* the C-159 component logarithmic derivative and its strict heat monotonicity;
* the nonconstant two-mode derivative ratio used by C-161;
* the A/B forward heat rays and C fixed-product counterflow;
* the finite-dimensional compression-leakage identity used by C-162; and
* the smallest unequal-assignment color-leakage coefficient.

Passing these checks constructs no C-22 endpoint semigroup and proves no
operator sign, Hankel ladder, Stieltjes bridge, or Riemann Hypothesis result.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Raise a stable verification failure instead of relying on ``assert``."""

    if not condition:
        raise RuntimeError(message)


def verify_component_heat_cocycle_algebra() -> None:
    """Calibrate the mode derivative and no-homogenization ratio."""

    tau = sp.symbols("tau", positive=True, finite=True)
    n = sp.symbols("n", integer=True, positive=True)
    coefficient = n**2 * (2 * tau * n**2 - 3) * sp.exp(-tau * n**2)
    log_derivative = sp.factor(sp.diff(sp.log(coefficient), tau))
    expected = n**2 * (5 - 2 * tau * n**2) / (2 * tau * n**2 - 3)
    require(
        sp.simplify(log_derivative - expected) == 0,
        "component logarithmic derivative mismatch",
    )

    derivative_one = sp.factor(log_derivative.subs(n, 1))
    derivative_two = sp.factor(log_derivative.subs(n, 2))
    ratio = sp.factor(derivative_two / derivative_one)
    expected_ratio = (
        4
        * (2 * tau - 3)
        * (8 * tau - 5)
        / ((2 * tau - 5) * (8 * tau - 3))
    )
    require(
        sp.simplify(ratio - expected_ratio) == 0,
        "two-mode logarithmic-derivative ratio mismatch",
    )
    expected_ratio_derivative = (
        -48
        * (16 * tau**2 - 15)
        / ((2 * tau - 5) ** 2 * (8 * tau - 3) ** 2)
    )
    require(
        sp.simplify(sp.diff(ratio, tau) - expected_ratio_derivative) == 0,
        "two-mode ratio derivative mismatch",
    )


def verify_physical_heat_orientations() -> None:
    """Calibrate the exact A/B forward rays and C counterflow."""

    q, s, x, y = sp.symbols(
        "q s x y", nonnegative=True, finite=True
    )
    a_one = sp.pi * sp.exp(4 * (s + q))
    a_two = sp.pi * sp.exp(4 * q)
    b_one = sp.pi * sp.exp(4 * q + 2 * x)
    b_two = sp.pi * sp.exp(4 * q + 2 * y)
    c_one = sp.pi * sp.exp(4 * (s - q))
    c_two = sp.pi * sp.exp(4 * q)

    for value, label in (
        (a_one, "A first"),
        (a_two, "A second"),
        (b_one, "B first"),
        (b_two, "B second"),
        (c_two, "C second"),
    ):
        require(
            sp.simplify(sp.diff(value, q) - 4 * value) == 0,
            f"{label} heat time does not increase at the expected rate",
        )
    require(
        sp.simplify(sp.diff(c_one, q) + 4 * c_one) == 0,
        "C first heat time does not decrease at the expected rate",
    )
    require(
        sp.simplify(c_one * c_two - sp.pi**2 * sp.exp(4 * s)) == 0,
        "C heat-time product is not constant",
    )


def verify_compression_leakage() -> None:
    """Calibrate the exact fixed-compression defect on a generic 2x2 block."""

    a, b, d = sp.symbols("a b d", real=True, finite=True)
    operator = sp.Matrix([[a, b], [b, d]])
    embedding = sp.Matrix([[1], [0]])
    projection = embedding * embedding.T
    compressed = (embedding.T * operator * embedding)[0]
    defect = sp.simplify(
        (embedding.T * operator**2 * embedding)[0] - compressed**2
    )
    leakage = sp.simplify(
        (
            embedding.T
            * operator
            * (sp.eye(2) - projection)
            * operator
            * embedding
        )[0]
    )
    require(
        sp.simplify(defect - leakage) == 0 and leakage == b**2,
        "fixed-compression leakage identity mismatch",
    )


def verify_unequal_assignment_witness() -> None:
    """Calibrate the n=1,m=2 raw-heat color leakage."""

    v, u_plus, u_minus = sp.symbols(
        "v u_plus u_minus", real=True, finite=True
    )
    n, m = 1, 2
    anisotropy = sp.simplify(v * (n**2 - m**2))
    require(anisotropy == -3 * v, "unequal-assignment anisotropy mismatch")

    # In the physical/orthogonal color basis an exchange-symmetric repair is
    # diagonal, while the unequal assignment is the off-diagonal anisotropy.
    generator = sp.Matrix([[u_plus, anisotropy], [anisotropy, u_minus]])
    short_time_leakage = sp.simplify(
        (generator**2)[0, 0] - generator[0, 0] ** 2
    )
    require(
        short_time_leakage == 9 * v**2,
        "smallest color-leakage coefficient mismatch",
    )


def main() -> None:
    verify_component_heat_cocycle_algebra()
    verify_physical_heat_orientations()
    verify_compression_leakage()
    verify_unequal_assignment_witness()
    print("Campaign 020 semigroup-discriminator checks: PASS")


if __name__ == "__main__":
    main()
