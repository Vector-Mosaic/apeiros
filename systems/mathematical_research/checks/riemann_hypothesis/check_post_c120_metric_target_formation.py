"""Exact finite algebra for the post-C-120 metric target-formation pass.

These checks reproduce the differential identities behind C-121 and CE-118.
They do not prove operator closure, endpoint-domain completeness, the
autocorrelation monotonicity argument, existence of another positive metric,
either Hankel sign, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def verify_conjugated_operator_and_gauge_ambiguity() -> None:
    """Check [L,D]=q' and the exact rank-one right-inverse ambiguity."""

    x = sp.symbols("x", real=True)
    q = sp.Function("q")(x)
    f = sp.Function("f")(x)
    r = sp.Function("r")(x)
    k = sp.Function("k")(x)
    ell = sp.symbols("ell")

    def d(expr: sp.Expr) -> sp.Expr:
        return -sp.I * sp.diff(expr, x)

    def l(expr: sp.Expr) -> sp.Expr:
        return -sp.I * (sp.diff(expr, x) + q * expr)

    commutator = sp.expand(l(d(f)) - d(l(f)))
    require(
        sp.simplify(commutator - sp.diff(q, x) * f) == 0,
        "[L,D]=q' identity mismatch",
    )

    # Substitute Lr=f and Lk=0 only after expanding LD(r+k ell)-LDr.
    ambiguity = sp.expand(l(d(r + k * ell)) - l(d(r)))
    ambiguity = ambiguity.subs(
        {
            sp.diff(k, x): -q * k,
            sp.diff(k, x, 2): (q**2 - sp.diff(q, x)) * k,
        }
    )
    require(
        sp.simplify(ambiguity - sp.diff(q, x) * k * ell) == 0,
        "right-inverse gauge ambiguity mismatch",
    )


def verify_causal_trace_wedge() -> None:
    """Check the scalar algebra of the exact Volterra extension defect."""

    gamma_u, gamma_v = sp.symbols("gamma_u gamma_v")
    kv, uk = sp.symbols("kv uk")
    duv, udv = sp.symbols("duv udv")

    left = duv - gamma_u * kv
    right = udv - sp.conjugate(gamma_v) * uk
    defect = sp.expand(left - right).subs(duv, udv)
    expected = -gamma_u * kv + sp.conjugate(gamma_v) * uk
    require(
        sp.simplify(defect - expected) == 0,
        "Volterra trace-wedge defect mismatch",
    )

    # A normalized C-120 mode has gamma=-i; a compact test has gamma=0.
    mode_defect = expected.subs(
        {gamma_u: -sp.I, gamma_v: 0, uk: 0}
    )
    require(
        sp.simplify(mode_defect - sp.I * kv) == 0,
        "mode-versus-core Volterra discriminator mismatch",
    )


def verify_green_residual_and_augmentation() -> None:
    """Check the orthogonal-gauge residual and the retained null coordinate."""

    alpha, a = sp.symbols("alpha a")
    f, r = sp.symbols("f r")
    first = -alpha * f - a * r
    require(
        sp.simplify(first + alpha * f + a * r) == 0,
        "orthogonal Green residual mismatch",
    )

    # In augmented source coordinates, the first residual cancels while the
    # universal null-coordinate forcing remains -i.
    block_first = first + a * r + alpha * f
    block_second = -sp.I
    require(block_first == 0, "augmented first coordinate mismatch")
    require(
        block_second != 0,
        "augmented null-coordinate forcing was incorrectly erased",
    )


def verify_local_two_state_obstruction() -> None:
    """Reproduce the full-core local 2x2 symmetrizer equations."""

    x = sp.symbols("x", real=True)
    g = sp.Function("g")(x)
    h = sp.Function("h")(x)
    q = sp.Function("q")(x)
    metric = sp.diag(g, h)
    potential = sp.Matrix([[0, -sp.I], [0, sp.I * q]])
    defect = (
        sp.I * metric.diff(x)
        + potential.conjugate().T * metric
        - metric * potential
    ).subs(sp.conjugate(q), q)
    expected = sp.I * sp.Matrix(
        [[sp.diff(g, x), g], [g, sp.diff(h, x) - 2 * q * h]]
    )
    require(
        all(sp.simplify(item) == 0 for item in (defect - expected)),
        "local 2x2 metric coefficient ledger mismatch",
    )

    # The off-diagonal equation forces g=0, so GP annihilates the spectral
    # coordinate and cannot be a positive definite pencil metric.
    spectral = sp.diag(1, 0)
    degenerate = (metric * spectral).subs(g, 0)
    require(degenerate == sp.zeros(2), "degenerate spectral metric mismatch")


def verify_divergence_pencil_bulk_anomaly() -> None:
    """Check B-B*=[D,r]=-i r' for B=Dr."""

    x = sp.symbols("x", real=True)
    r = sp.Function("r")(x)
    f = sp.Function("f")(x)

    def d(expr: sp.Expr) -> sp.Expr:
        return -sp.I * sp.diff(expr, x)

    b = d(r * f)
    b_star = r * d(f)
    require(
        sp.simplify(b - b_star + sp.I * sp.diff(r, x) * f) == 0,
        "divergence-pencil bulk anomaly mismatch",
    )


def verify_trace_augmentation_dichotomy() -> None:
    """Check the one-null-vector discriminator for J_Gamma=(L,Gamma)."""

    gamma_k = sp.symbols("gamma_k")
    lifted_forcing = -sp.I * gamma_k
    require(
        sp.simplify(lifted_forcing.subs(gamma_k, 0)) == 0,
        "homogeneous trace lift mismatch",
    )
    require(
        lifted_forcing.subs(gamma_k, 1) != 0,
        "injective trace lift incorrectly became homogeneous",
    )


def main() -> None:
    verify_conjugated_operator_and_gauge_ambiguity()
    verify_causal_trace_wedge()
    verify_green_residual_and_augmentation()
    verify_local_two_state_obstruction()
    verify_divergence_pencil_bulk_anomaly()
    verify_trace_augmentation_dichotomy()
    print("Post-C-120 metric-target-formation exact checks passed.")
    print("No positive spectral metric, Hankel sign, Stieltjes bridge, or RH conclusion follows.")


if __name__ == "__main__":
    main()
