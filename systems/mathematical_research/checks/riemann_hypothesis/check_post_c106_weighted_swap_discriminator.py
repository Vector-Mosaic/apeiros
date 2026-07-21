"""Exact algebra checks for the post-C-106 weighted-swap discriminator.

This checker verifies only finite symbolic consequences of C-106's two-point
orbit algebra and C-21's lowest polynomial features:

* the orbit conditional expectation and its Dirichlet form;
* the exact relations between ``I-C``, ``C``, and the weighted-unitary
  parity sectors;
* the source-defined anti-orbit isometric carrier;
* the unavoidable ``K**2/4`` reserve in the first affine correction;
* locality of assignment-diagonal feature compressions; and
* the constant and ``Q=x`` feature normalizations used by CE-098.

It does not derive the BES(3) path law, certify the strict off-diagonal theta
kernel inequalities, construct a C-22 compression, prove either Hankel sign,
or prove the Stieltjes bridge or RH.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce an exact checker gate even under ``python -O``."""

    if not condition:
        raise RuntimeError(message)


def verify_orbit_projection_and_unitary_bridge() -> None:
    """Verify the two-point C/U matrices and their weighted bridge."""

    lam = sp.symbols("lam", positive=True)
    root = sp.sqrt(lam)
    metric = sp.diag(1, lam)
    identity = sp.eye(2)
    swap_unitary = sp.Matrix([[0, root], [1 / root, 0]])
    conditional = sp.Matrix(
        [
            [1 / (1 + lam), lam / (1 + lam)],
            [1 / (1 + lam), lam / (1 + lam)],
        ]
    )
    odd_projection = (identity - swap_unitary) / 2
    even_projection = (identity + swap_unitary) / 2

    # On the two orbit points, a_-(z)^2=2 lam/(1+lam) and
    # a_-(tau z)^2=2/(1+lam).
    a_minus = sp.diag(
        sp.sqrt(2 * lam / (1 + lam)),
        sp.sqrt(2 / (1 + lam)),
    )
    bridged = sp.simplify(a_minus * odd_projection * a_minus)
    require(
        sp.simplify(bridged - (identity - conditional)) == sp.zeros(2),
        "I-C is not the weighted compression of the U-odd sector",
    )

    # On the two orbit points, a_+(z)^2=2/(1+lam) and
    # a_+(tau z)^2=2 lam/(1+lam).
    a_plus = sp.diag(
        sp.sqrt(2 / (1 + lam)),
        sp.sqrt(2 * lam / (1 + lam)),
    )
    even_bridged = sp.simplify(a_plus * even_projection * a_plus)
    require(
        sp.simplify(even_bridged - conditional) == sp.zeros(2),
        "C is not the weighted compression of the U-even sector",
    )

    x, y = sp.symbols("x y", real=True)
    vector = sp.Matrix([x, y])
    energy = sp.factor(
        (vector.T * metric * (identity - conditional) * vector)[0]
    )
    require(
        sp.simplify(energy - lam * (x - y) ** 2 / (1 + lam)) == 0,
        "orbit Dirichlet energy mismatch",
    )
    print("exact C/U weighted-orbit bridge verified")


def verify_source_anti_orbit_carrier() -> None:
    """Verify the source-only carrier R h=o sqrt(Lambda) h."""

    lam = sp.symbols("lam", positive=True)
    metric = sp.diag(1, lam)
    conditional = sp.Matrix(
        [
            [1 / (1 + lam), lam / (1 + lam)],
            [1 / (1 + lam), lam / (1 + lam)],
        ]
    )
    carrier = sp.Matrix([sp.sqrt(lam), -1 / sp.sqrt(lam)])
    constant = sp.Matrix([1, 1])

    require(
        sp.simplify(conditional * carrier) == sp.zeros(2, 1),
        "source anti-orbit carrier is not in ker(C)",
    )
    carrier_norm = sp.simplify((carrier.T * metric * carrier)[0])
    constant_norm = sp.simplify((constant.T * metric * constant)[0])
    require(
        sp.simplify(carrier_norm - constant_norm) == 0,
        "source anti-orbit carrier is not orbitwise isometric",
    )
    print("exact source anti-orbit isometric carrier verified")


def verify_affine_reserve_and_scalar_gram_boundary() -> None:
    """Check the first affine correction and its scalar-Gram lower reserve."""

    k = sp.symbols("k", real=True)
    affine_square = sp.expand((1 - k / 2) ** 2)
    require(
        sp.simplify(affine_square - (1 - k + k**2 / 4)) == 0,
        "affine weighted-swap reserve mismatch",
    )

    gamma = sp.symbols("gamma", real=True)
    gram = sp.Matrix([[1, -sp.Rational(1, 2)], [-sp.Rational(1, 2), gamma]])
    require(
        sp.simplify(gram.det() - (gamma - sp.Rational(1, 4))) == 0,
        "two-feature scalar-Gram determinant mismatch",
    )
    print("exact affine K^2/4 reserve and scalar-Gram boundary verified")


def verify_assignment_diagonal_locality() -> None:
    """A finite model confirms that decomposable contrasts cannot mix x cells."""

    d_1, d_2, w = sp.symbols("d_1 d_2 w", real=True)
    contrast = sp.diag(d_1, d_2)
    compressed = sp.expand(w * contrast.T * contrast)
    require(compressed[0, 1] == 0, "decomposable lift mixed distinct x cells")
    require(compressed[1, 0] == 0, "decomposable lift mixed distinct x cells")
    print("assignment-diagonal compression locality verified")


def verify_lowest_feature_gates() -> None:
    """Check the exact endpoint identities behind the constant and Q=x gates."""

    a = sp.symbols("a", real=True)
    k = sp.symbols("k", integer=True)
    endpoint_match = sp.expand_trig(sp.cos(2 * sp.pi * k - a))
    require(
        sp.simplify(endpoint_match - sp.cos(a)) == 0,
        "tagged-lattice endpoint cosine mismatch",
    )

    t, s = sp.symbols("t s", real=True)
    zero_mode = -sp.sqrt(2) * (t**2 - s**2)
    require(
        sp.simplify(zero_mode / -sp.sqrt(2) - (t**2 - s**2)) == 0,
        "Q=x zero-mode normalization mismatch",
    )

    u, big_u = sp.symbols("u U", positive=True)
    atom = sp.Rational(8, 3) * big_u
    defect = 4 * (big_u - u**2)
    target = sp.simplify(atom - defect)
    require(
        target == 4 * u**2 - sp.Rational(4, 3) * big_u,
        "Q=x C-22 residual normalization mismatch",
    )
    print("constant and Q=x feature gates verified")


def main() -> None:
    verify_orbit_projection_and_unitary_bridge()
    verify_source_anti_orbit_carrier()
    verify_affine_reserve_and_scalar_gram_boundary()
    verify_assignment_diagonal_locality()
    verify_lowest_feature_gates()
    print(
        "No C-22 compression, Hankel sign, Stieltjes property, or RH "
        "conclusion is licensed."
    )


if __name__ == "__main__":
    main()
