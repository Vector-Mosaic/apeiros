"""Exact checks for the post-C-109 orthogonal target-formation pass.

This checker reproduces only the finite algebra used by C-110 and CE-104:

* the second-order Jensen defect in the componentwise Thorin lift;
* the positive-source counterexample showing that a normalized moment kernel
  does not control the first shifted logarithmic moment;
* the finite-prefix counterexample to every-fixed-order asymptotic PF
  backstepping; and
* the parity and interior normalization of the finite Suzuki Weyl ratio.

The GGC/Stieltjes equivalence, operator domains, Herglotz property, literature
audit, large-horizon limit, both Hankel signs, the Stieltjes bridge, and RH are
written mathematics and are not certified by this symbolic checker.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def log_derivative_moments(h: sp.Expr, x: sp.Symbol, count: int) -> list[sp.Expr]:
    """Return m_n=(-1)^n[x^n]h'/h for n below ``count``."""

    series = sp.series(sp.diff(h, x) / h, x, 0, count).removeO().expand()
    return [sp.simplify((-1) ** n * series.coeff(x, n)) for n in range(count)]


def verify_jensen_thorin_defect() -> None:
    """Check the exact second-order component-averaging defect."""

    x, mu2, mu4 = sp.symbols("x mu2 mu4", real=True)
    log_mean_cosh = mu2 * x / 2 + (mu4 / 24 - mu2**2 / 8) * x**2
    mean_log_cosh = mu2 * x / 2 - mu4 * x**2 / 12
    gap = sp.expand(log_mean_cosh - mean_log_cosh)
    require(
        sp.simplify(gap - (mu4 - mu2**2) * x**2 / 8) == 0,
        "Jensen gap coefficient mismatch",
    )
    gap_prime = sp.diff(gap, x)
    require(
        sp.simplify(gap_prime - (mu4 - mu2**2) * x / 4) == 0,
        "Jensen gap derivative mismatch",
    )


def verify_generic_positive_source_gate() -> None:
    """Reproduce CE-002's smallest shifted-Hankel obstruction."""

    x = sp.symbols("x")
    h = (
        sp.Rational(9, 10) * sp.cosh(sp.sqrt(x))
        + sp.Rational(1, 10) * sp.cosh(4 * sp.sqrt(x))
    )
    moments = log_derivative_moments(h, x, 3)
    require(moments[1] == -sp.Rational(31, 48), "CE-002 m_1 mismatch")


def verify_asymptotic_pf_prefix_gate() -> None:
    """Check the order-one-half finite-prefix counterexample."""

    x = sp.symbols("x")
    h = (2 + sp.cosh(sp.sqrt(x))) / 3
    moments = log_derivative_moments(h, x, 4)
    require(moments[1] == 0, "finite-prefix m_1 mismatch")
    require(moments[2] == -sp.Rational(1, 1080), "finite-prefix m_2 mismatch")
    for n in range(1, 8):
        coefficient = sp.expand(sp.series(h, x, 0, n + 1).removeO()).coeff(x, n)
        require(
            coefficient == sp.Rational(1, 3) / sp.factorial(2 * n),
            f"cosh tail mismatch at n={n}",
        )


def verify_parity_weyl_normalization() -> None:
    """Check W_0 odd, W_pi even, and m_a(i)=i formally."""

    z = sp.symbols("z")
    coefficients = sp.symbols("f0:7")
    f = sum(coefficients[n] * z**n for n in range(len(coefficients)))
    f_minus = f.subs(z, -z)
    w_zero = sp.expand((z - sp.I) * f + (z + sp.I) * f_minus)
    w_pi = sp.expand((z - sp.I) * f - (z + sp.I) * f_minus)
    require(sp.expand(w_zero.subs(z, -z) + w_zero) == 0, "W_0 is not odd")
    require(sp.expand(w_pi.subs(z, -z) - w_pi) == 0, "W_pi is not even")
    require(
        sp.simplify(w_pi.subs(z, sp.I) + w_zero.subs(z, sp.I)) == 0,
        "deficiency-point normalization mismatch",
    )
    require(
        sp.simplify(-sp.I * w_pi.subs(z, sp.I) / w_zero.subs(z, sp.I))
        == sp.I,
        "m_a(i) normalization mismatch",
    )

    a, b = sp.symbols("A B", nonzero=True)
    w_zero_at_2i = sp.I * a + 3 * sp.I * b
    w_pi_at_2i = sp.I * a - 3 * sp.I * b
    value_at_2i = sp.simplify(-sp.I * w_pi_at_2i / w_zero_at_2i)
    require(
        sp.simplify(value_at_2i + sp.I * (a - 3 * b) / (a + 3 * b)) == 0,
        "m_a(2i) scalar discriminator mismatch",
    )


def main() -> None:
    verify_jensen_thorin_defect()
    verify_generic_positive_source_gate()
    verify_asymptotic_pf_prefix_gate()
    verify_parity_weyl_normalization()
    print("Post-C-109 orthogonal target-formation exact checks passed.")


if __name__ == "__main__":
    main()
