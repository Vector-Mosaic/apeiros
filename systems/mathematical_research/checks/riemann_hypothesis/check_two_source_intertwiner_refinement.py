"""Exact finite checks for the post-Campaign-018 two-source refinement.

This checker guards algebraic normalizations only.  The analytic source
decay, Fubini passages, primitive-core limits, theta monotonicity, operator
domains, positivity, and RH-facing claims are established (or left open) in
the accompanying audit receipt, not by this script.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"PASS: {message}")


def check_ray_boundary_identity() -> None:
    z, t = sp.symbols("z t", real=True)
    u, v = sp.Function("u"), sp.Function("v")
    s_ord = (z + t) * u(z) * v(t) / 4
    four_d = sp.expand(4 * sp.diff(s_ord, z, t))
    ray_boundary = sp.diff(u(z) * v(t), z) + sp.diff(
        u(z) * v(t), t
    )
    tail = (z + t) * sp.diff(u(z), z) * sp.diff(v(t), t)
    require(
        sp.simplify(four_d - ray_boundary - tail) == 0,
        "ordered mixed density equals ray derivative plus derivative tail",
    )


def check_physical_allocation_ledger() -> None:
    js, jr, bs, br, sigma = sp.symbols("J_s J_r B_s B_r sigma")
    physical = js + sigma * jr - bs - sigma * br
    allocation = js + sigma * jr - (1 + sigma) * bs
    require(
        sp.expand(physical - allocation - sigma * (bs - br)) == 0,
        "literal physical pair differs from C-56 allocation by sigma(B_s-B_r)",
    )
    require(
        sp.expand(physical.subs(br, bs) - allocation.subs(br, bs)) == 0,
        "reflected-boundary defect cancels for an even aggregate",
    )
    even_fold = (js - bs) + (br - jr)
    odd_fold = (js - bs) - (br - jr)
    require(
        sp.expand(even_fold - physical.subs(sigma, -1)) == 0
        and sp.expand(odd_fold - physical.subs(sigma, 1)) == 0,
        "two-sheet eigenblocks reproduce both physical parity signs",
    )


def check_hermitian_shear() -> None:
    c, sigma = sp.symbols("c sigma", real=True)
    # Exact rational matrices model the order-sensitive bounded operators.
    tc = sp.Matrix([[1, 2], [0, -1]])
    gc = sp.Matrix([[2, -1], [-1, 3]])
    raw = -c * sigma * tc * gc
    herm = sp.simplify((raw + raw.T) / 2)
    expected = -c * sigma * (tc * gc + gc * tc.T) / 2
    require(
        sp.simplify(herm - expected) == sp.zeros(2),
        "Hermitianized C-63 shear retains the adjoint order and factor one-half",
    )
    require(
        sp.simplify(expected.subs(sigma, 1) + expected.subs(sigma, -1))
        == sp.zeros(2),
        "isolated Hermitianized shear remains pure in the parity sign",
    )


def check_shifted_source_discriminators() -> None:
    d, e, f = sp.symbols("D E F", real=True)
    reflected_average = d - (e + f) / 2
    asymmetry_square = -(e + f - 2 * d) / 2
    require(
        sp.expand(reflected_average - asymmetry_square) == 0,
        "ordinary reflected average is the negative source-asymmetry square",
    )

    nd, ne, c, sigma = sp.symbols("N_d N_e c sigma", real=True)
    physical_connection = -c * (nd + sigma * ne)
    require(
        sp.expand(
            physical_connection.subs(sigma, 1)
            + physical_connection.subs(sigma, -1)
            + 2 * c * nd
        )
        == 0,
        "physical two-sheet connection retains a parity-independent direct term",
    )

    cdir, cex = sp.symbols("C_dir C_ex", real=True)
    direct_minus_exchange = cdir - cex
    direct_plus_exchange = cdir + cex
    require(
        sp.expand(direct_minus_exchange + direct_plus_exchange - 2 * cdir)
        == 0,
        "N=1 face/corner parity ledger retains the direct contribution",
    )


def check_disjoint_sheet_gate() -> None:
    js = bs = jr = sp.Integer(0)
    br = sp.Rational(1, 2)
    physical_even = js - jr - bs + br
    physical_odd = js + jr - bs - br
    require(
        physical_even == sp.Rational(1, 2)
        and physical_odd == -sp.Rational(1, 2),
        "disjoint-sheet source pair fixes opposite reflected parity values",
    )


def main() -> None:
    check_ray_boundary_identity()
    check_physical_allocation_ledger()
    check_hermitian_shear()
    check_shifted_source_discriminators()
    check_disjoint_sheet_gate()
    print(
        "NOTE: these are finite algebra checks only; they do not prove analytic "
        "intertwining, either Hankel sign, T-001, Stieltjes, or RH"
    )


if __name__ == "__main__":
    main()
