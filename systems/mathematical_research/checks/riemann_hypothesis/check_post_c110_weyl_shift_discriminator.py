"""Exact checks for the post-C-110 Weyl shift discriminator.

This checker verifies only finite algebra promoted by C-111 and CE-105:

* the even/odd resolvent reduction at ``z=2i``;
* the exact discrepancy between two scalar shifts;
* the normalized odd-Herglotz positive-defect identity; and
* the one-parameter counterexample to target identification from
  ``m(i)=i``.

It does not certify any large-horizon limit, source-specific cancellation,
Hankel sign, Stieltjes bridge, or RH conclusion.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def verify_parity_resolvent_reduction() -> None:
    """Check the ``F(+-2i)`` and Weyl-ratio formulas."""

    even, odd = sp.symbols("E O")
    f_plus = even - odd
    f_minus = even + odd
    ratio = sp.simplify(-(f_plus - 3 * f_minus) / (f_plus + 3 * f_minus))
    require(
        sp.simplify(ratio - (even + 2 * odd) / (2 * even + odd)) == 0,
        "parity-resolvent ratio mismatch",
    )
    defect = sp.simplify(ratio - sp.Rational(1, 2))
    require(
        sp.simplify(defect - 3 * odd / (2 * (2 * even + odd))) == 0,
        "parity-resolvent defect mismatch",
    )


def verify_shift_discrepancy() -> None:
    """Check the exact two-shift cross-parity numerator."""

    e_sigma, o_sigma, e_zero, o_zero = sp.symbols("Es Os E0 O0")
    r_sigma = (e_sigma + 2 * o_sigma) / (2 * e_sigma + o_sigma)
    r_zero = (e_zero + 2 * o_zero) / (2 * e_zero + o_zero)
    expected = 3 * (e_zero * o_sigma - e_sigma * o_zero) / (
        (2 * e_sigma + o_sigma) * (2 * e_zero + o_zero)
    )
    require(
        sp.simplify(r_sigma - r_zero - expected) == 0,
        "two-shift Weyl discrepancy mismatch",
    )


def verify_odd_herglotz_defect() -> None:
    """Check the Nevanlinna weights at ``i`` and ``2i``."""

    alpha, atom, t = sp.symbols("alpha atom t", nonnegative=True)
    normalization_weight = 2 / (t**2 + 1)
    value_weight = 4 / (t**2 + 4)
    require(
        sp.simplify(
            value_weight - normalization_weight / 2
            - 3 * t**2 / ((t**2 + 1) * (t**2 + 4))
        )
        == 0,
        "continuous Herglotz defect weight mismatch",
    )
    scalar_defect = sp.expand(
        (2 * alpha + atom / 2) - (alpha + atom) / 2
    )
    require(scalar_defect == 3 * alpha / 2, "atomic defect mismatch")

    ratio_of_weights = sp.simplify(value_weight / normalization_weight)
    require(
        sp.simplify(ratio_of_weights - 2 * (t**2 + 1) / (t**2 + 4)) == 0,
        "Herglotz weight-ratio mismatch",
    )
    lower_gap = sp.simplify(ratio_of_weights - sp.Rational(1, 2))
    upper_gap = sp.simplify(2 - ratio_of_weights)
    require(
        sp.simplify(lower_gap - 3 * t**2 / (2 * (t**2 + 4))) == 0,
        "Herglotz lower-bound weight mismatch",
    )
    require(
        sp.simplify(upper_gap - 6 / (t**2 + 4)) == 0,
        "Herglotz upper-bound weight mismatch",
    )
    require(lower_gap.is_nonnegative is True, "Herglotz lower gap is not certified")
    require(upper_gap.is_positive is True, "Herglotz upper gap is not certified")


def verify_normalization_counterexample() -> None:
    """Check CE-105's normalized odd Herglotz family."""

    z = sp.symbols("z")
    x, y, u, v = sp.symbols("x y u v", positive=True)
    theta = u / (u + v)
    one_minus_theta = sp.simplify(1 - theta)
    require(theta.is_positive is True, "theta is not certified positive")
    require(one_minus_theta.is_positive is True, "1-theta is not certified positive")

    m = theta * z - one_minus_theta / z
    require(sp.simplify(m.subs(z, sp.I) - sp.I) == 0, "m(i) mismatch")
    require(
        sp.simplify(
            m.subs(z, 2 * sp.I)
            - sp.I * (sp.Rational(1, 2) + 3 * theta / 2)
        )
        == 0,
        "m(2i) family mismatch",
    )

    upper_half_plane_z = x + sp.I * y
    imaginary_part = sp.simplify(sp.im(sp.expand_complex(m.subs(z, upper_half_plane_z))))
    expected_imaginary_part = sp.simplify(
        y * (u * (x**2 + y**2) + v)
        / ((u + v) * (x**2 + y**2))
    )
    require(
        sp.simplify(imaginary_part - expected_imaginary_part) == 0,
        "counterexample Herglotz-imaginary-part mismatch",
    )
    require(
        expected_imaginary_part.is_positive is True,
        "counterexample is not certified Herglotz",
    )

    w_zero = z
    w_pi = sp.I * (theta * z**2 - one_minus_theta)
    require(sp.simplify(-sp.I * w_pi / w_zero - m) == 0, "parity ratio mismatch")
    require(w_zero.subs(z, -z) == -w_zero, "W_0 is not odd")
    require(w_pi.subs(z, -z) == w_pi, "W_pi is not even")

    positive_root = sp.sqrt(v / u)
    require(positive_root.is_positive is True, "positive parity root is not positive")
    require(
        sp.simplify(w_pi.subs(z, positive_root)) == 0,
        "positive parity root mismatch",
    )
    require(
        sp.simplify(w_pi.subs(z, -positive_root)) == 0,
        "negative parity root mismatch",
    )
    require(w_zero.subs(z, 0) == 0, "central parity root mismatch")


def main() -> None:
    verify_parity_resolvent_reduction()
    verify_shift_discrepancy()
    verify_odd_herglotz_defect()
    verify_normalization_counterexample()
    print("Post-C-110 Weyl shift-discriminator exact checks passed.")


if __name__ == "__main__":
    main()
