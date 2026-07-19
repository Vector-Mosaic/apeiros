"""Exact algebra for the post-C-85 gamma-boundary refinement.

The checker guards the completed-gamma partial fractions, directed Levy
weights, half-line parity rotation, gamma-fold Gram signs, component-limit
anomalies, and the shifted-mask coefficient inside the cutoff/convolution
intertwiner defect.  It does
not prove the inverse-Fourier distribution in S', Carleman boundedness,
noncompactness, graph-domain convergence, theta component limits, either
parity sign, T-001, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def _assert_zero(label: str, value: sp.Expr | sp.MatrixBase) -> None:
    if isinstance(value, sp.MatrixBase):
        reduced = value.applyfunc(sp.simplify)
        if reduced != sp.zeros(*value.shape):
            raise AssertionError(f"{label}: {reduced}")
    elif sp.simplify(value) != 0:
        raise AssertionError(f"{label}: {sp.simplify(value)}")
    print(f"PASS: {label}")


def _require(label: str, condition: bool) -> None:
    if not condition:
        raise AssertionError(label)
    print(f"PASS: {label}")


def check_pole_and_levy_algebra() -> None:
    s, xi, lam = sp.symbols("s xi lambda", real=True, positive=True)

    # With s=1/2-i xi, the positive-ray pole is s=1 and the negative
    # gamma train lambda_n=2n+5/2 is s=-2,-4,... .
    xi_from_s = sp.I * (s - sp.Rational(1, 2))
    _assert_zero(
        "positive-ray exponential is the s=1 pole",
        (-1 / (sp.Rational(1, 2) + sp.I * xi)).subs(xi, xi_from_s)
        - 1 / (s - 1),
    )

    n = sp.symbols("n", integer=True, nonnegative=True)
    lambda_n = 2 * n + sp.Rational(5, 2)
    _assert_zero(
        "negative-ray gamma train is s=-2,-4,...",
        (lambda_n - sp.I * xi).subs(xi, xi_from_s) - (s + 2 * n + 2),
    )

    tail_increment = 1 / lam - 1 / (lam - sp.I * xi)
    pole_increment = 1 / lam - 1 / (lam + sp.I * xi)
    _assert_zero(
        "tail increment has negative imaginary atom",
        sp.im(tail_increment) + xi / (lam**2 + xi**2),
    )
    _assert_zero(
        "s=1 increment has positive imaginary atom",
        sp.im(pole_increment) - xi / (lam**2 + xi**2),
    )

    t = sp.symbols("t", positive=True)
    a = sp.exp(-sp.Rational(5, 2) * t) / (1 - sp.exp(-2 * t))
    b = sp.exp(-t / 2)
    _assert_zero(
        "directed weights combine to the positive Dirichlet weight",
        a + b - sp.exp(-t / 2) / (1 - sp.exp(-2 * t)),
    )


def check_half_line_parity_rotation() -> None:
    g, r = sp.symbols("g r", nonnegative=True, real=True)
    ray_current = sp.Matrix([[0, g], [-r, 0]])
    parity_to_rays = sp.Matrix([[1, -1], [1, 1]]) / sp.sqrt(2)
    parity_current = sp.simplify(parity_to_rays.T * ray_current * parity_to_rays)
    d = g - r
    total = g + r
    _assert_zero(
        "unitary even-odd boundary matrix",
        2 * parity_current - sp.Matrix([[d, total], [-total, -d]]),
    )
    _assert_zero(
        "ordinary Hermitianization retains the indefinite difference",
        (parity_current + parity_current.T) / 2
        - sp.diag(d / 2, -d / 2),
    )

    rotation = sp.Matrix([[0, -1], [1, 0]])
    completed = rotation * (2 * parity_current)
    _assert_zero(
        "skew parity rotation produces the positive block",
        completed - sp.Matrix([[total, d], [d, total]]),
    )

    hadamard = sp.Matrix([[1, 1], [1, -1]]) / sp.sqrt(2)
    _assert_zero(
        "positive block folds are twice tail and pole Grams",
        hadamard.T * completed * hadamard - sp.diag(2 * g, 2 * r),
    )


def check_same_parity_indefiniteness() -> None:
    q_half = sp.pi**2 / 8 - 2
    q_five_halves = sp.pi**2 / 8 - sp.Rational(11, 9)

    # Rational bounds keep the sign checks independent of floating arithmetic.
    _require(
        "p=1/2 same-parity profile is negative",
        bool(q_half < sp.Rational(10, 8) - 2),
    )
    pi_lower = sp.Rational(333, 106)
    _require("selected rational lower bound for pi is valid", bool(sp.pi > pi_lower))
    _require(
        "p=5/2 same-parity profile is positive",
        bool(pi_lower**2 / 8 - sp.Rational(11, 9) > 0),
    )
    _require(
        "symbolic positive witness agrees with its exact value",
        bool(q_five_halves > 0),
    )

    c = sp.log(2)
    dyadic_tail = sp.exp(-5 * c) / (1 - sp.exp(-4 * c))
    dyadic_pole = sp.exp(-c)
    _assert_zero(
        "N=1 dyadic diagonal exposes the negative unrotated difference",
        dyadic_tail - dyadic_pole + sp.Rational(7, 15),
    )


def check_gamma_fold_gram_atoms() -> None:
    x, y, lam = sp.symbols("x y lambda", positive=True, real=True)
    atom = lambda z: z / (z**2 + lam**2)
    divided = (atom(y) - atom(x)) / (y - x)
    reflected = (atom(x) + atom(y)) / (x + y)
    denominator = (x**2 + lam**2) * (y**2 + lam**2)

    _assert_zero(
        "even fold of one kappa atom is a lambda-feature Gram",
        divided + reflected - 2 * lam**2 / denominator,
    )
    _assert_zero(
        "odd fold of one kappa atom is a frequency-feature Gram",
        divided - reflected + 2 * x * y / denominator,
    )


def check_component_limit_anomalies() -> None:
    x, phi, r1, r2, e, e2 = sp.symbols("x Phi R1 R2 E E2")
    k_chi_phi, k_chi_r1, k_chi_e = sp.symbols(
        "KchiPhi KchiR1 KchiE"
    )

    raw_commutator_limit = x * phi + r1 - k_chi_phi
    completed_commutator = x * phi + r1 - e - k_chi_phi
    _assert_zero(
        "component completion adds exactly the first continuum anomaly",
        raw_commutator_limit - completed_commutator - e,
    )

    raw_log_commutator_limit = x * r1 + r2 - k_chi_r1
    completed_log_commutator = (
        x * (r1 - e) + (r2 - e2) - (k_chi_r1 - k_chi_e)
    )
    second_defect = x * e + e2 - k_chi_e
    _assert_zero(
        "second label level retains E2 and the masked K(E) term",
        raw_log_commutator_limit - completed_log_commutator - second_defect,
    )


def check_cutoff_convolution_intertwiner_defect() -> None:
    # For q=delta_r, (chi f)*q-chi(f*q) equals
    # [chi(x-r)-chi(x)]f(x-r).  The interval and point below make it nonzero.
    x = sp.Rational(1, 2)
    r = sp.Integer(1)

    def chi(value: sp.Rational) -> int:
        return int(bool((value >= 0) & (value <= 2)))

    coefficient = chi(x - r) - chi(x)
    _require("shifted-mask coefficient in the intertwiner defect is nonzero", coefficient == -1)


def main() -> None:
    check_pole_and_levy_algebra()
    check_half_line_parity_rotation()
    check_same_parity_indefiniteness()
    check_gamma_fold_gram_atoms()
    check_component_limit_anomalies()
    check_cutoff_convolution_intertwiner_defect()
    print("PASS: post-C-85 gamma-boundary refinement exact checks")


if __name__ == "__main__":
    main()
