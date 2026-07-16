"""Numerically compare the omega-zero Weyl and signed-Volterra forms.

This is a diagnostic, not a positivity proof.  The two matrices are assembled
from independent formulas:

* the original coordinate Weyl kernels ``K(x,y) +/- K(x,-y)``;
* the mixed source kernels ``C(x,y) -/+ R(x,y)`` applied to primitives.

The analytic test family is ``exp(-x) x**j`` on the half-line.  Increasing
Gauss-Legendre orders and cutoffs must drive the relative matrix discrepancy
toward zero in both parity sectors before the Weyl/Volterra bridge is used as
research evidence.
"""

from __future__ import annotations

import argparse
import math
from dataclasses import dataclass

import numpy as np
from numpy.polynomial.legendre import leggauss


@dataclass(frozen=True)
class DiagnosticRow:
    order: int
    outer_cutoff: float
    ray_cutoff: float
    even_relative_error: float
    odd_relative_error: float


def _legendre_interval(order: int, right: float) -> tuple[np.ndarray, np.ndarray]:
    nodes, weights = leggauss(order)
    return right * (nodes + 1.0) / 2.0, right * weights / 2.0


def _phi_freedman(x: np.ndarray, terms: int) -> np.ndarray:
    """The even Riemann kernel in the audited preprint normalization."""
    ax = np.abs(np.asarray(x, dtype=float))
    total = np.zeros_like(ax)
    for n in range(1, terms + 1):
        capital_n = math.pi * n * n
        r = capital_n * np.exp(2.0 * ax)
        total += (
            2.0
            * capital_n
            * np.exp(2.5 * ax - r)
            * (2.0 * r - 3.0)
        )
    return total


def _phi_freedman_prime(x: np.ndarray, terms: int) -> np.ndarray:
    """Derivative of the even kernel, with the exact origin value imposed."""
    values = np.asarray(x, dtype=float)
    ax = np.abs(values)
    positive_derivative = np.zeros_like(ax)
    for n in range(1, terms + 1):
        capital_n = math.pi * n * n
        r = capital_n * np.exp(2.0 * ax)
        positive_derivative += (
            capital_n
            * np.exp(2.5 * ax - r)
            * (-8.0 * r * r + 30.0 * r - 15.0)
        )
    derivative = np.sign(values) * positive_derivative
    return np.where(values == 0.0, 0.0, derivative)


def _source_d0(s: np.ndarray, t: np.ndarray, terms: int) -> np.ndarray:
    """D_0=partial_s partial_t[((s+t)/4) Phi(s) Phi(t)]."""
    phi_s = _phi_freedman(s, terms)
    phi_t = _phi_freedman(t, terms)
    prime_s = _phi_freedman_prime(s, terms)
    prime_t = _phi_freedman_prime(t, terms)
    return (
        prime_s * phi_t
        + phi_s * prime_t
        + (s + t) * prime_s * prime_t
    ) / 4.0


def _coordinate_parity_kernels(
    nodes: np.ndarray,
    ray_nodes: np.ndarray,
    ray_weights: np.ndarray,
    terms: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Assemble K(x,y)+/-K(x,-y) directly from the coordinate kernel."""
    x = nodes[:, None, None]
    y = nodes[None, :, None]
    r = ray_nodes[None, None, :]
    wr = ray_weights[None, None, :]

    same_integrand = (
        (x + y + 2.0 * r)
        * _phi_freedman(x + r, terms)
        * _phi_freedman(y + r, terms)
        / 4.0
    )
    same = np.sum(wr * same_integrand, axis=2)

    maximum = np.maximum(x, y)
    minimum = np.minimum(x, y)
    reflected_integrand = (
        (maximum - minimum + 2.0 * r)
        * _phi_freedman(maximum + r, terms)
        * _phi_freedman(r - minimum, terms)
        / 4.0
    )
    reflected = np.sum(wr * reflected_integrand, axis=2)
    return same + reflected, same - reflected


def _mixed_parity_kernels(
    nodes: np.ndarray,
    ray_nodes: np.ndarray,
    ray_weights: np.ndarray,
    terms: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Assemble H_even=C-R and H_odd=C+R from the signed source."""
    x = nodes[:, None, None]
    y = nodes[None, :, None]
    r = ray_nodes[None, None, :]
    wr = ray_weights[None, None, :]

    same = np.sum(wr * _source_d0(x + r, y + r, terms), axis=2)
    maximum = np.maximum(x, y)
    minimum = np.minimum(x, y)
    reflected = np.sum(
        wr * _source_d0(maximum + r, r - minimum, terms),
        axis=2,
    )
    return same - reflected, same + reflected


def _analytic_tests(nodes: np.ndarray, dimension: int) -> tuple[np.ndarray, np.ndarray]:
    """Return f_j(x)=e^-x x^j and I f_j for j=0,...,dimension-1."""
    tests = []
    primitives = []
    exponential = np.exp(-nodes)
    for degree in range(dimension):
        tests.append(exponential * nodes**degree)
        truncated_exponential = np.zeros_like(nodes)
        for power in range(degree + 1):
            truncated_exponential += nodes**power / math.factorial(power)
        primitives.append(
            math.factorial(degree)
            * (1.0 - exponential * truncated_exponential)
        )
    return np.asarray(tests), np.asarray(primitives)


def _form_matrix(
    basis: np.ndarray,
    weights: np.ndarray,
    kernel: np.ndarray,
) -> np.ndarray:
    weighted_basis = basis * weights[None, :]
    return weighted_basis @ kernel @ weighted_basis.T


def _relative_error(left: np.ndarray, right: np.ndarray) -> float:
    scale = max(np.linalg.norm(left), np.linalg.norm(right), np.finfo(float).tiny)
    return float(np.linalg.norm(left - right) / scale)


def run_row(
    *,
    order: int,
    outer_cutoff: float,
    ray_cutoff: float,
    dimension: int,
    theta_terms: int,
) -> DiagnosticRow:
    nodes, weights = _legendre_interval(order, outer_cutoff)
    ray_nodes, ray_weights = _legendre_interval(order, ray_cutoff)
    tests, primitives = _analytic_tests(nodes, dimension)

    coordinate_even, coordinate_odd = _coordinate_parity_kernels(
        nodes, ray_nodes, ray_weights, theta_terms
    )
    mixed_even, mixed_odd = _mixed_parity_kernels(
        nodes, ray_nodes, ray_weights, theta_terms
    )

    coordinate_even_matrix = _form_matrix(tests, weights, coordinate_even)
    coordinate_odd_matrix = _form_matrix(tests, weights, coordinate_odd)
    mixed_even_matrix = _form_matrix(primitives, weights, mixed_even)
    mixed_odd_matrix = _form_matrix(primitives, weights, mixed_odd)

    return DiagnosticRow(
        order=order,
        outer_cutoff=outer_cutoff,
        ray_cutoff=ray_cutoff,
        even_relative_error=_relative_error(
            coordinate_even_matrix, mixed_even_matrix
        ),
        odd_relative_error=_relative_error(
            coordinate_odd_matrix, mixed_odd_matrix
        ),
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--orders", default="24,36,52,72")
    parser.add_argument("--outer-cutoff", type=float, default=7.0)
    parser.add_argument("--ray-cutoff", type=float, default=7.0)
    parser.add_argument("--dimension", type=int, default=4)
    parser.add_argument("--theta-terms", type=int, default=8)
    parser.add_argument("--require-final-below", type=float, default=1.0e-9)
    args = parser.parse_args()

    orders = [int(item) for item in args.orders.split(",") if item.strip()]
    rows = [
        run_row(
            order=order,
            outer_cutoff=args.outer_cutoff,
            ray_cutoff=args.ray_cutoff,
            dimension=args.dimension,
            theta_terms=args.theta_terms,
        )
        for order in orders
    ]

    print("omega-zero Weyl/Volterra analytic-basis comparison")
    print(
        "  basis=exp(-x)*x^j, "
        f"j=0..{args.dimension - 1}, theta_terms={args.theta_terms}"
    )
    print(
        f"  outer_cutoff={args.outer_cutoff:g}, "
        f"ray_cutoff={args.ray_cutoff:g}"
    )
    for row in rows:
        print(
            f"  order={row.order:3d} "
            f"even_rel={row.even_relative_error:.6e} "
            f"odd_rel={row.odd_relative_error:.6e}"
        )

    final = rows[-1]
    if max(final.even_relative_error, final.odd_relative_error) >= args.require_final_below:
        raise SystemExit(
            "final analytic-basis discrepancy exceeds the diagnostic threshold"
        )
    if len(rows) >= 2 and not (
        final.even_relative_error < rows[0].even_relative_error
        and final.odd_relative_error < rows[0].odd_relative_error
    ):
        raise SystemExit("analytic-basis discrepancies did not decrease")
    print("  PASS: both parity discrepancies converge toward zero")
    print("  No positivity, Stieltjes, T-001, or RH conclusion is licensed.")


if __name__ == "__main__":
    main()
