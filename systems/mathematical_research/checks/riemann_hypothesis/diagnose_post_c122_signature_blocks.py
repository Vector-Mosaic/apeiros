"""Reproduce finite actual-theta signature-block diagnostics for C-123.

This script begins with directed Arb moment balls but intentionally converts
their midpoints to ``mpmath`` before matrix inversion and eigendecomposition.
Every reported spectrum is therefore diagnostic only. It is not interval
proof evidence and must not be used to promote an all-order sign statement.
"""

from __future__ import annotations

import mpmath as mp
from flint import arb, ctx

import check_c90_mellin_loewner_obstruction as theta_moments


ctx.dps = 170
theta_moments.N_THETA = 24
theta_moments.REL_TOL = arb("1e-135")
theta_moments.ABS_TOL = arb("1e-190")
mp.mp.dps = 125


def midpoint(value: arb) -> mp.mpf:
    """Discard an Arb radius explicitly for a diagnostic calculation."""

    return mp.mpf(str(value).split()[0].lstrip("["))


def q_binomial(n: int, j: int, q: mp.mpf) -> mp.mpf:
    """Evaluate a Gaussian binomial coefficient numerically."""

    if j < 0 or j > n:
        return mp.mpf("0")
    result = mp.mpf("1")
    for step in range(1, j + 1):
        result *= (1 - q ** (n - j + step)) / (1 - q**step)
    return result


def symmetric_eigenvalues(matrix: mp.matrix) -> list[mp.mpf]:
    """Return eigenvalues after removing roundoff asymmetry."""

    return list(mp.eigsy((matrix + matrix.T) / 2, eigvals_only=True))


def actual_coefficient_logs(maximum_index: int) -> tuple[dict[int, mp.mpf], dict[int, mp.mpf]]:
    """Return midpoint ordinary-coefficient values and logarithms."""

    coefficients: dict[int, mp.mpf] = {}
    logarithms: dict[int, mp.mpf] = {}
    for index in range(maximum_index + 1):
        moment, _ = theta_moments.moment_ball(2 * index, 0)
        coefficients[index] = midpoint(moment) / mp.factorial(2 * index)
        logarithms[index] = mp.log(coefficients[index])
    return coefficients, logarithms


def signature_diagnostics(
    order: int,
    center: int,
    coefficients: dict[int, mp.mpf],
    logarithms: dict[int, mp.mpf],
) -> dict[str, list[mp.mpf]]:
    """Construct the C-123 whitening and its two parity Schur pivots."""

    if order < 2 or center < order - 1:
        raise ValueError("diagnostic requires a legal interior block")

    degree = order - 1
    q = mp.exp(
        logarithms[center - 1]
        + logarithms[center + 1]
        - 2 * logarithms[center]
    )
    log_rho = logarithms[center + 1] - logarithms[center]
    tau = -mp.log(q)

    toeplitz = mp.matrix(order, order)
    reversed_block = mp.matrix(order, order)
    for i in range(order):
        for j in range(order):
            toeplitz[i, j] = coefficients[center + j - i]
            reversed_block[i, j] = coefficients[center + degree - i - j]
    expected_reversal = (-1) ** (order * (order - 1) // 2)
    if not mp.almosteq(mp.det(toeplitz), expected_reversal * mp.det(reversed_block)):
        raise RuntimeError("direct Toeplitz/reversal orientation mismatch")

    lower = mp.matrix(order, order)
    vandermonde = mp.matrix(order, order)
    pivots: list[mp.mpf] = []
    for i in range(order):
        for j in range(order):
            lower[i, j] = q_binomial(i, j, q) if i >= j else 0
            vandermonde[i, j] = q ** (i * j)
        pivot = mp.mpf("1")
        for h in range(i):
            pivot *= q**i - q**h
        pivots.append(pivot)

    defects: dict[int, mp.mpf] = {}
    for offset in range(-degree, degree + 1):
        defects[offset] = (
            logarithms[center + offset]
            - logarithms[center]
            - offset * log_rho
            + tau * offset * (offset - 1) / 2
        )

    nonlinear_remainder = mp.matrix(order, order)
    for i in range(order):
        for j in range(order):
            offset = degree - i - j
            nonlinear_remainder[i, j] = (
                vandermonde[i, j] * mp.expm1(defects[offset])
            )

    whitening = mp.diag([1 / mp.sqrt(abs(value)) for value in pivots]) * (
        lower**-1
    )
    perturbation = whitening * nonlinear_remainder * whitening.T
    signature = mp.diag([(-1) ** i for i in range(order)])

    plus = [i for i in range(order) if i % 2 == 0]
    minus = [i for i in range(order) if i % 2 == 1]
    same_plus = mp.matrix([[perturbation[i, j] for j in plus] for i in plus])
    same_minus = mp.matrix([[perturbation[i, j] for j in minus] for i in minus])
    cross = mp.matrix([[perturbation[i, j] for j in minus] for i in plus])
    positive_pivot = mp.eye(len(plus)) + same_plus
    negative_pivot = mp.eye(len(minus)) - same_minus
    positive_schur = (
        positive_pivot
        + cross * (negative_pivot**-1) * cross.T
    )
    negative_schur = (
        negative_pivot
        + cross.T * (positive_pivot**-1) * cross
    )

    return {
        "positive_pivot": symmetric_eigenvalues(positive_pivot),
        "negative_pivot": symmetric_eigenvalues(negative_pivot),
        "positive_schur": symmetric_eigenvalues(positive_schur),
        "negative_schur": symmetric_eigenvalues(negative_schur),
        "complete": symmetric_eigenvalues(signature + perturbation),
    }


def main() -> None:
    coefficients, logarithms = actual_coefficient_logs(14)
    for order in (5, 6, 7):
        center = order - 1
        result = signature_diagnostics(order, center, coefficients, logarithms)
        print(f"r={order} k={center}")
        for name, values in result.items():
            rendered = ", ".join(mp.nstr(value, 20) for value in values)
            print(f"  {name}: {rendered}")
    print(
        "DIAGNOSTIC ONLY: midpoint matrix spectra do not certify any finite "
        "or all-order sign statement."
    )


if __name__ == "__main__":
    main()
