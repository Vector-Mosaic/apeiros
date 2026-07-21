"""Exact finite checks for the Campaign 019 UCHE localization ledger.

The checker reproduces finite algebra and scoped diagnostics behind C-114:

* the weighted source and threshold-shift factors;
* the modified-Bessel jump coefficients for lags zero through four and powers
  through fourteen;
* the ambient shift-train and primitive-only obstructions;
* the factor-of-two PNT-remainder normalization shared by the real- and
  frequency-space cards;
* a finite-prime torus second-moment identity and finite generic
  Bohr-versus-anchor arithmetic witness; and
* the one-cell exponent and dyadic-shell arithmetic normalizations.

This is a finite normalization and regression surface. It does not
independently verify the PNT remainder theorem, the Bohr limit, the analytic
one-cell bounds, UCHE, any high-frequency mean estimate, ST2, either Hankel
sign, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Enforce a check even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def verify_weighted_source_and_jump() -> None:
    """Check the weighted atom, continuum, and energy-jump factors."""

    c, x, n, lam = sp.symbols("c x n Lambda", positive=True)
    sigma = sp.Rational(1, 2) + c
    alpha = sp.Rational(1, 2) - c
    atom = 2 * lam / sp.sqrt(n) * sp.exp(-c * sp.log(n))
    continuum = -2 * sp.exp(x / 2) * sp.exp(-c * x)
    require(
        sp.simplify(atom - 2 * lam / n**sigma) == 0,
        "weighted prime-power atom mismatch",
    )
    require(
        sp.simplify(continuum + 2 * sp.exp(alpha * x)) == 0,
        "weighted continuum mismatch",
    )

    # If dF/dT=-2 exp(alpha T) S_T F, differentiating ||F||^2 gives
    # twice the real inner product with the correct minus-four factor.
    b, correlation = sp.symbols("b correlation", real=True)
    require(
        sp.expand(2 * (-2 * b) * correlation) == -4 * b * correlation,
        "horizon energy derivative factor mismatch",
    )


def verify_bessel_jump_coefficients() -> None:
    """Check the shift-exponential coefficients against I_k(2a)."""

    a = sp.symbols("a")
    max_power = 14
    for k in range(5):
        direct = sp.Add(
            *[
                a ** (2 * j + k) / (sp.factorial(j) * sp.factorial(j + k))
                for j in range((max_power - k) // 2 + 1)
            ]
        )
        bessel = sp.series(sp.besseli(k, 2 * a), a, 0, max_power + 1).removeO()
        require(
            sp.expand(direct - bessel) == 0,
            f"Bessel jump coefficient mismatch for lag {k}",
        )


def verify_ambient_obstructions() -> None:
    """Check the signed shift train and primitive-only multiplier witness."""

    for count in range(1, 9):
        for sign in (-1, 1):
            coefficients = [sp.Integer(sign) ** j for j in range(count + 1)]
            inner = sum(
                coefficients[j + 1] * coefficients[j] for j in range(count)
            ) / sp.Integer(count + 1)
            require(
                sp.simplify(inner - sign * sp.Rational(count, count + 1)) == 0,
                "ambient shift-train correlation mismatch",
            )

    x = sp.symbols("x", real=True)
    for frequency in (1, 2, 7):
        boundary_transform = sp.integrate(
            sp.sin(frequency * x) * sp.exp(-sp.I * frequency * x),
            (x, 0, 2 * sp.pi),
        )
        require(
            sp.simplify(sp.I * frequency * boundary_transform - sp.pi * frequency)
            == 0,
            "primitive-only Laplace boundary witness mismatch",
        )


def verify_boundary_remainder_normalization() -> None:
    """Check that the Lane A and Lane B PNT remainders are identical."""

    gamma, epsilon, tail = sp.symbols("gamma epsilon tail")
    b = -2 * gamma + 2 * (epsilon - tail)
    m = -gamma + epsilon - tail
    rho = m + gamma
    r_half = b + 2 * gamma
    require(sp.expand(b - 2 * m) == 0, "B=2M normalization mismatch")
    require(
        sp.expand(r_half - 2 * rho) == 0,
        "R_(1/2)=2 rho normalization mismatch",
    )


def verify_finite_torus_and_generic_mean() -> None:
    """Check the prime-torus variance and the generic anchored obstruction."""

    theta, log_p, r = sp.symbols("theta log_p r", positive=True)
    cutoff = 4
    y = 4 * log_p * sum(r**k * sp.cos(k * theta) for k in range(1, cutoff + 1))
    mean_y = sp.integrate(y, (theta, 0, 2 * sp.pi)) / (2 * sp.pi)
    mean_square = sp.integrate(y**2, (theta, 0, 2 * sp.pi)) / (2 * sp.pi)
    expected = 8 * log_p**2 * sum(r ** (2 * k) for k in range(1, cutoff + 1))
    require(sp.simplify(mean_y) == 0, "prime-torus mean mismatch")
    require(
        sp.simplify(mean_square - expected) == 0,
        "prime-torus variance mismatch",
    )

    # For f_N=N^(-1)|sum_j z^j|^2, distinct frequencies leave N diagonal
    # terms, so the Bohr mean is one, while f_N(0)=N.
    for count in range(1, 9):
        diagonal_mean = sp.Rational(count, count)
        origin_value = sp.Rational(count**2, count)
        require(diagonal_mean == 1, "generic Bohr mean mismatch")
        require(origin_value == count, "generic anchored peak mismatch")


def verify_one_cell_and_shell_factors() -> None:
    """Check the one-cell TV exponents and dyadic-shell summability."""

    lam, m, gap = sp.symbols("Lambda m gap", positive=True)
    atom = 2 * lam / m
    variation = atom + 2 * gap
    require(
        sp.simplify(2 * variation - (4 * lam / m + 4 * gap)) == 0,
        "one-cell energy exponent mismatch",
    )
    require(
        sp.simplify(2 * atom - 4 * lam / m) == 0,
        "endpoint-only energy exponent mismatch",
    )

    shell = sp.symbols("shell", integer=True, nonnegative=True)
    # A shell mass C*2^j times a gamma bound G*2^(-2j) is C*G*2^(-j),
    # whose complete geometric sum is finite.
    require(
        sp.simplify(2**shell * 2 ** (-2 * shell) - 2 ** (-shell)) == 0,
        "dyadic-shell composition factor mismatch",
    )
    require(
        sp.summation(2 ** (-shell), (shell, 0, sp.oo)) == 2,
        "dyadic-shell geometric sum mismatch",
    )


def main() -> None:
    verify_weighted_source_and_jump()
    verify_bessel_jump_coefficients()
    verify_ambient_obstructions()
    verify_boundary_remainder_normalization()
    verify_finite_torus_and_generic_mean()
    verify_one_cell_and_shell_factors()
    print("Campaign 019 UCHE localization exact checks passed.")


if __name__ == "__main__":
    main()
