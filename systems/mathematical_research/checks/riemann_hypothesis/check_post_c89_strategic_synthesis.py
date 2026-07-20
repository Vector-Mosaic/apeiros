"""Check the post-C-89 Mellin-ratio normalization and telescoping only."""

from __future__ import annotations

import sympy as sp


def main() -> None:
    moments = [sp.Integer(1), *sp.symbols("U1:9", nonzero=True)]
    coefficients = [
        sp.Integer(4) ** n * moments[n] / sp.factorial(2 * n)
        for n in range(len(moments))
    ]

    psi_values: list[sp.Expr] = []
    for n in range(1, len(moments)):
        phi_from_moments = (
            sp.Rational(2 * n - 1, 2) * moments[n - 1] / moments[n]
        )
        phi_from_coefficients = coefficients[n - 1] / (n * coefficients[n])
        assert sp.simplify(phi_from_moments - phi_from_coefficients) == 0
        psi_values.append(sp.simplify(n * phi_from_moments))

        product = sp.prod(psi_values)
        expected = 1 / coefficients[n]
        assert sp.simplify(product - expected) == 0

    assert coefficients[0] == 1
    print("Post-C-89 strategic-synthesis normalization and telescoping: PASS")
    print("No Bernstein, Pick, separation, Hankel-sign, or RH conclusion is licensed.")


if __name__ == "__main__":
    main()
