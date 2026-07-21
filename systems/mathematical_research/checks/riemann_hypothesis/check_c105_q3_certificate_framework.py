"""Rigorous finite checks for the C-105 Q=3 certificate framework.

The Arb portion certifies an explicit rational polynomial ``p`` satisfying

    ||p(K) - P_Sonin|| < 6e-23,
    ||p(K) - P_Sonin||_1 < 6e-23,

for the even ``c=2*pi`` pair-of-projections operator.  It includes the
finite-mode leakage caused by using rational roots rather than the unknown
exact prolate eigenvalues.  The exact portion checks the compact-interior
filter identity and the support, transform-zero, norm, and prime-sample
algebra of the selected six-bump test.

The primary-source pair-of-projections decomposition, the Riesz-projection
rank argument, the physical-to-spectral unitary bridge, and the general
finite-Gram trace theorem remain written mathematics.  This checker proves no
Q=3 defect sign, semilocal domination or obstruction, Weil positivity, Hankel
sign, Stieltjes bridge, or RH conclusion.
"""

from __future__ import annotations

import math
from fractions import Fraction

import sympy as sp
from flint import acb_mat, arb, arb_mat, ctx


ORDER = 26
PRECISION = 640
FILTER_ROOTS = (
    Fraction(999942753354104712363843803844165476569998774118185824476992, 10**60),
    Fraction(959390345447920192584678518131177629403484925124189335191022, 10**60),
    Fraction(274666026625413596728602546362981624888295871250328071229039, 10**60),
    Fraction(3478238071584583894310029750314803376450508383518116449183, 10**60),
    Fraction(7465620360493005354067154401853266393289735943022689768, 10**60),
    Fraction(5820371501359668069584140519490107061964833421907103, 10**60),
)


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def symmetric_error(radius: arb) -> arb:
    """Return a zero-centered ball containing plus or minus ``radius``."""

    return arb(0, radius.upper())


def even_double_factorial(value: int) -> int:
    answer = 1
    for factor in range(value, 0, -2):
        answer *= factor
    return answer


def odd_double_factorial(value: int) -> int:
    answer = 1
    for factor in range(value, 0, -2):
        answer *= factor
    return answer


def legendre_moment(m: int, k: int) -> arb:
    """Return integral e_m(x)x^(2k) dx for normalized even Legendre e_m."""

    if m > k:
        return arb(0)
    numerator = 2 * math.factorial(2 * k)
    denominator = even_double_factorial(2 * k - 2 * m)
    denominator *= odd_double_factorial(2 * k + 2 * m + 1)
    normalization = (arb(4 * m + 1) / 2).sqrt()
    return normalization * numerator / denominator


def cosine_coefficient(k: int) -> arb:
    value = (2 * arb.pi()) ** (2 * k) / math.factorial(2 * k)
    return value if k % 2 == 0 else -value


def finite_rank_fourier_matrix(order: int) -> arb_mat:
    """Matrix of the signed rank-one Taylor truncation of cos(2*pi*x*y)."""

    moments = [
        [legendre_moment(m, k) for k in range(order)] for m in range(order)
    ]
    entries: list[arb] = []
    for m in range(order):
        for n in range(order):
            value = arb(0)
            for k in range(max(m, n), order):
                value += cosine_coefficient(k) * moments[m][k] * moments[n][k]
            entries.append(value)
    return arb_mat(order, order, entries)


def nuclear_tail(first_omitted: int) -> arb:
    """Bound the omitted signed rank-one operators in nuclear norm."""

    require((arb.pi() ** 2).upper() < 10, "pi^2 < 10 was not certified")
    k = first_omitted
    first = (2 * arb.pi()) ** (2 * k) / math.factorial(2 * k)
    first *= arb(2) / (4 * k + 1)
    # Every later term ratio is at most this rational number: pi^2 < 10,
    # (4k+1)/(4k+5) < 1, and the factorial denominator increases with k.
    ratio = arb(40) / ((2 * k + 2) * (2 * k + 1))
    require(ratio.upper() < 1, "Taylor nuclear-tail ratio is not below one")
    return first / (1 - ratio)


def rational_ball(value: Fraction) -> arb:
    return arb(value.numerator) / value.denominator


def filter_value(value: arb) -> arb:
    answer = value
    for root in FILTER_ROOTS:
        root_ball = rational_ball(root)
        answer *= (value - root_ball) / (1 - root_ball)
    return answer


def source_prolate_bound(n: int) -> arb:
    """Primary-source rapid-decay bound in half-integer-free form."""

    numerator = 2 ** (6 * n + 2) * math.factorial(2 * n) ** 2
    numerator *= math.factorial(2 * n + 1)
    denominator = math.factorial(4 * n) * math.factorial(4 * n + 2)
    return arb(numerator) * arb.pi() ** (2 * n) / denominator


def source_ratio_upper(n: int) -> Fraction:
    """Rational upper bound for beta_(n+1)/beta_n using pi^2 < 10."""

    a = (2 * n + 2) * (2 * n + 1)
    denominator = 1
    for value in range(4 * n + 1, 4 * n + 5):
        denominator *= value
    denominator *= (4 * n + 3) * (4 * n + 5)
    return Fraction(160 * a * a, denominator)


def verify_source_ratio_monotonicity() -> None:
    n = sp.symbols("n", integer=True, nonnegative=True)
    a = (2 * n + 2) * (2 * n + 1)
    denominator = sp.prod(4 * n + j for j in range(1, 5))
    denominator *= (4 * n + 3) * (4 * n + 5)
    ratio = sp.cancel(160 * a**2 / denominator)
    difference = sp.factor(ratio - ratio.subs(n, n + 1))
    numerator = sp.Poly(sp.together(difference).as_numer_denom()[0], n)
    require(
        all(coefficient > 0 for coefficient in numerator.all_coeffs()),
        "source rapid-decay ratio is not certified decreasing",
    )
    require(source_ratio_upper(6) < 1, "source tail ratio is not below one")


def certify_rational_sonin_filter() -> None:
    """Enclose the leading spectrum and every rational-filter residual."""

    ctx.prec = PRECISION
    matrix = finite_rank_fourier_matrix(ORDER)
    finite = acb_mat(matrix).eig(algorithm="rump")
    require(len(finite) == ORDER, "unexpected finite eigenvalue count")
    require(
        all(value.imag.contains(0) for value in finite),
        "a real-symmetric eigenvalue enclosure lost the real axis",
    )

    tail = nuclear_tail(ORDER)
    perturbation = symmetric_error(tail)
    finite.sort(key=lambda value: abs(float(value.real.mid())), reverse=True)
    lambdas = [value.real + perturbation for value in finite]
    expected_signs = (1, -1, 1, -1, 1, -1, 1)
    for index, sign in enumerate(expected_signs):
        if sign > 0:
            require(lambdas[index].lower() > 0, f"lambda_{index} sign is not positive")
        else:
            require(lambdas[index].upper() < 0, f"lambda_{index} sign is not negative")

    mus = [value * value for value in lambdas]
    for index in range(6):
        require(
            mus[index].lower() > mus[index + 1].upper(),
            f"squared prolate order failed at index {index}",
        )
    for value in lambdas[7:]:
        require(
            (value * value).upper() < mus[6].lower(),
            "an omitted finite mode can reach mu_6",
        )
    require(tail * tail < mus[6].lower(), "the infinite zero block can reach mu_6")

    # Disjoint tail-enlarged intervals keep their Riesz ranks equal to the
    # simple finite ranks along T_M+t(T-T_M).  Check every boundary gap used by
    # that written perturbation argument, including the infinite zero block.
    centers = [float(value.real.mid()) for value in finite]
    require(
        min(abs(value) for value in centers[:7]) > 2 * float(tail.upper()),
        "a leading eigenball is not separated from the infinite zero block",
    )
    for i, first in enumerate(centers[:7]):
        for second in centers[i + 1 :]:
            require(
                abs(first - second) > 2 * float(tail.upper()),
                "a leading eigenvalue isolation interval overlaps the remainder",
            )

    head_residuals = [abs(filter_value(value)).upper() for value in mus[:6]]
    constant = arb(1)
    for root in FILTER_ROOTS:
        root_ball = rational_ball(root)
        constant *= root_ball / (1 - root_ball)
    require(
        mus[6].upper() < rational_ball(FILTER_ROOTS[-1]),
        "the first tail mode is not below the smallest rational root",
    )

    verify_source_ratio_monotonicity()
    ratio = rational_ball(source_ratio_upper(6))
    beta6 = source_prolate_bound(6)
    squared_tail = beta6 * beta6 / (1 - ratio * ratio)
    filter_tail = constant * squared_tail
    operator_error = max(head_residuals + [filter_tail.upper()], key=float)
    trace_error = sum(head_residuals, arb(0)) + filter_tail
    require(operator_error < arb("6e-23"), "rational filter operator error is too large")
    require(trace_error.upper() < arb("6e-23"), "rational filter trace error is too large")

    print(f"prolate truncation nuclear tail <= {tail}")
    print(f"rational filter operator error <= {operator_error}")
    print(f"rational filter trace error <= {trace_error}")


def matrix_polynomial(matrix: sp.Matrix, polynomial: sp.Poly) -> sp.Matrix:
    identity = sp.eye(matrix.rows)
    answer = sp.zeros(matrix.rows)
    for coefficient in polynomial.all_coeffs():
        answer = answer * matrix + coefficient * identity
    return sp.simplify(answer)


def verify_compact_filter_identity() -> None:
    """Check q(K)=I+C*[(q(Q)-1)/(1-Q)]C in exact matrices."""

    c = sp.Matrix(
        [
            [sp.Rational(1, 3), sp.Rational(1, 4), 0],
            [0, sp.Rational(1, 5), sp.Rational(1, 6)],
        ]
    )
    k = sp.eye(3) - c.T * c
    q_op = sp.eye(2) - c * c.T
    t = sp.symbols("t")
    polynomial = sp.Poly(t * (t - sp.Rational(1, 3)) / sp.Rational(2, 3), t)
    quotient = sp.Poly(sp.cancel((polynomial.as_expr() - 1) / (1 - t)), t)
    left = matrix_polynomial(k, polynomial)
    right = sp.eye(3) + c.T * matrix_polynomial(q_op, quotient) * c
    require(sp.simplify(left - right) == sp.zeros(3), "compact filter identity failed")
    print("exact compact-interior polynomial-filter identity verified")


def verify_finite_gram_orientation() -> None:
    """Catch the inverse-Gram and positive-trace orientations exactly."""

    z_full = sp.Matrix(
        [
            [1, 0, 0],
            [0, 1, 0],
            [1, 1, 1],
            [0, 1, 1],
        ]
    )
    z = z_full[:, :2]
    gamma = z.T * z
    finite_projection = sp.simplify(z * gamma.inv() * z.T)
    full_projection = sp.simplify(z_full * (z_full.T * z_full).inv() * z_full.T)
    require(
        sp.simplify(finite_projection**2 - finite_projection) == sp.zeros(4),
        "finite inverse-Gram expression is not a projection",
    )
    require(
        sp.simplify(full_projection * finite_projection - finite_projection)
        == sp.zeros(4),
        "finite Gram range is not contained in the full range",
    )
    f = sp.diag(2, 3, 5, 7)
    h = z.T * f * z
    finite_trace = sp.trace(gamma.inv() * h)
    positive_trace = sp.trace(finite_projection * f)
    require(
        sp.simplify(finite_trace - positive_trace) == 0,
        "finite-Gram trace orientation failed",
    )
    require(
        bool(sp.trace(full_projection * f) >= positive_trace),
        "finite projection did not give a trace lower bound",
    )
    print("exact inverse-Gram positive-trace orientation verified")


def verify_six_bump_legality() -> None:
    """Check the exact selected test without evaluating its unresolved sign."""

    require(2**139 < 3**88, "six-bump support is not strictly inside Q=3")
    require(sp.Rational(2, 11) > sp.Rational(1, 8), "six bump supports overlap")

    q = sp.symbols("q", positive=True)
    u3 = sp.Integer(1)
    u5 = sp.Rational(3, 8)
    u8 = -(
        q**3 - q ** (-3) + u5 * (q**5 - q ** (-5))
    ) / (q**8 - q ** (-8))
    transform_constraint = (
        u3 * (q**3 - q ** (-3))
        + u5 * (q**5 - q ** (-5))
        + u8 * (q**8 - q ** (-8))
    )
    require(sp.cancel(transform_constraint) == 0, "six-bump half-frequency zero failed")

    coefficients = {
        3: u3,
        -3: -u3,
        5: u5,
        -5: -u5,
        8: u8,
        -8: -u8,
    }
    norm_coefficient = sp.expand(sum(value**2 for value in coefficients.values()))
    require(
        sp.simplify(norm_coefficient - 2 * (u3**2 + u5**2 + u8**2)) == 0,
        "six-bump norm coefficient failed",
    )

    lag_coefficients: dict[int, sp.Expr] = {}
    for first_center, first_coefficient in coefficients.items():
        for second_center, second_coefficient in coefficients.items():
            separation = first_center - second_center
            offset = 11 - separation
            if abs(offset) < sp.Rational(11, 8):
                lag_coefficients[offset] = lag_coefficients.get(offset, 0) + (
                    first_coefficient * second_coefficient
                )
    require(
        sp.simplify(lag_coefficients.get(0, 0) + 2 * u8) == 0,
        "six-bump exact log(2) overlap coefficient failed",
    )
    require(
        sp.simplify(lag_coefficients.get(1, 0) + sp.Rational(9, 64)) == 0,
        "six-bump near log(2) overlap coefficient failed",
    )
    require(set(lag_coefficients) == {0, 1}, "unexpected six-bump prime overlap survived")
    print("exact six-bump support, transform zeros, norm, and prime ledger verified")


def main() -> None:
    certify_rational_sonin_filter()
    verify_compact_filter_identity()
    verify_finite_gram_orientation()
    verify_six_bump_legality()
    print(
        "C-105 framework checks passed. No Q=3 sign, semilocal domination, "
        "Hankel, Stieltjes, or RH conclusion is licensed."
    )


if __name__ == "__main__":
    main()
