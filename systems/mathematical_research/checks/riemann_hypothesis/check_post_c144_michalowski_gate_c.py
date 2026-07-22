"""Exact checks for the corrected post-C-144 Michalowski Gate C audit.

The accompanying receipt contains the general proof of C-145.  This checker
verifies the centered polynomial algebra, corrected normalization orientation,
model congruence and reversal parity, CE-133's two scope discriminators, and
directed scalar bounds for the nonlinear majorant.

It does not prove the unbounded complementary coefficient region, all
Toeplitz minors, either logarithmic Hankel ladder, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp
from flint import arb, ctx


ctx.dps = 80


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def verify_centered_expansion() -> None:
    """Check the exact odd/even centered Taylor formula generically."""

    s = sp.symbols("s")
    for degree_limit in range(3, 11):
        coefficients = sp.symbols(f"b0:{degree_limit + 1}")

        def polynomial(value: sp.Expr) -> sp.Expr:
            return sum(
                coefficients[degree] * value**degree
                for degree in range(degree_limit + 1)
            )

        tau = -(polynomial(1) + polynomial(-1) - 2 * polynomial(0))
        remainder = sp.expand(
            polynomial(s)
            - polynomial(0)
            - s * (polynomial(1) - polynomial(0))
            + tau * s * (s - 1) / 2
        )
        expected = sum(
            coefficients[degree]
            * (s**degree - (s if degree % 2 else s**2))
            for degree in range(3, degree_limit + 1)
        )
        require(
            sp.expand(remainder - expected) == 0,
            f"centered expansion failed through degree {degree_limit}",
        )
        for anchor in (-1, 0, 1):
            require(
                sp.expand(remainder.subs(s, anchor)) == 0,
                f"centered anchor failed at s={anchor}",
            )

    print("exact centered odd/even Taylor expansion verified")


def verify_gate_c_scope_discriminators() -> None:
    """Check the finite arithmetic behind CE-133's two missing domains."""

    # Under only k>=10^9 and r>=2, the printed centered lemma permits an
    # offset outside Re(z)>-1/2, the defining Mellin half-plane.
    k = 10**9
    order = k + 2
    offset = -(order - 1)
    require(k + offset == -1, "centered-domain witness index changed")
    require(abs(offset) == order - 1, "centered-domain witness left the table")

    # The unrestricted response-calculus reading also fails.  For tau=1,
    # q=e^-1, r=100, and phi(s)=s, the (0,0) whitened entry is r-1=99,
    # whereas the algebra norm is w=4*sqrt(r/tau)=40.
    response_lower_bound = sp.Integer(99)
    algebra_norm = 4 * sp.sqrt(100)
    require(
        response_lower_bound > algebra_norm,
        "response-calculus missing-hypothesis witness failed",
    )

    print("CE-133 centered-domain and response-calculus discriminators verified")


def verify_model_congruence_and_signs() -> None:
    """Check the exponent identity and determinant reversal parity exactly."""

    for order in range(2, 13):
        d = order - 1
        for i in range(order):
            for j in range(order):
                source_offset = d - i - j
                lhs = sp.binomial(source_offset, 2) - sp.binomial(d, 2)
                rhs = (
                    sp.binomial(i + 1, 2)
                    - d * i
                    + sp.binomial(j + 1, 2)
                    - d * j
                    + i * j
                )
                require(
                    sp.simplify(lhs - rhs) == 0,
                    f"model exponent congruence failed at r={order},i={i},j={j}",
                )

        require(
            (order // 2 - sp.binomial(order, 2)) % 2 == 0,
            f"column-reversal sign parity failed at r={order}",
        )

    print("exact model diagonal congruence and reversal parity verified")


def verify_normalization_orientation() -> None:
    """Check the corrected rho orientation and reject the printed direction."""

    rho = sp.Integer(2)
    q = sp.Rational(1, 2)
    normalized = sp.Matrix([[1, 1], [1, q]])
    inverse_scale = sp.diag(1, rho**-1)
    positive_scale = sp.diag(1, rho)
    actual = rho * inverse_scale * normalized * inverse_scale

    require(
        positive_scale * actual * positive_scale / rho == normalized,
        "corrected positive diagonal normalization failed",
    )
    require(
        inverse_scale * actual * inverse_scale / rho != normalized,
        "printed inverse normalization unexpectedly succeeded",
    )
    require(
        actual == sp.Matrix([[2, 1], [1, sp.Rational(1, 4)]]),
        "normalization witness matrix changed",
    )

    print("corrected rho normalization orientation verified")


def verify_nonlinear_majorant() -> None:
    """Certify the complete coarse wedge envelope with directed balls."""

    constant = arb(10) ** 18
    root_constant = constant.sqrt()
    t_max = arb(4) / root_constant
    tau_max = arb(1) / (2 * constant)

    main = (
        arb(4)
        * arb(320) ** 3
        / root_constant
        / (1 - arb(320) / root_constant)
    )
    odd = (
        2
        * t_max
        * arb(80) ** 3
        * tau_max
        / (1 - (arb(80) * tau_max) ** 2)
    )
    even = (
        2
        * t_max**2
        * arb(80) ** 4
        * tau_max
        / (1 - (arb(80) * tau_max) ** 2)
    )
    total = main + odd + even
    exponential = total.exp() - 1

    require(main.upper() < arb("0.13107205").lower(), "main envelope failed")
    # The source's literal 2.048e-21 rounding is microscopically too small
    # for this inclusive coarse envelope; the corrected upward rounding passes.
    require(odd.upper() < arb("2.049e-21").lower(), "odd envelope failed")
    require(even.upper() < arb("6.554e-28").lower(), "even envelope failed")
    require(total.upper() < arb("0.1310721").lower(), "total envelope failed")
    require(
        exponential.upper() < arb("0.14005").lower(),
        "exponential envelope failed",
    )

    print(f"main envelope = {main}")
    print(f"odd envelope = {odd}")
    print(f"even envelope = {even}")
    print(f"total envelope = {total}")
    print(f"exp(total)-1 = {exponential}")
    print("directed nonlinear wedge majorant verified")


def main() -> None:
    verify_centered_expansion()
    verify_gate_c_scope_discriminators()
    verify_model_congruence_and_signs()
    verify_normalization_orientation()
    verify_nonlinear_majorant()
    print(
        "PASS: corrected Michalowski Gate C and cubic coefficient-tail algebra. "
        "The critical prefix, full total positivity, Hankel ladders, "
        "Stieltjes bridge, and RH remain outside this checker's authority."
    )


if __name__ == "__main__":
    main()
