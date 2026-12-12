"""Generate a level-90 Taylor input for staged weighted sums.

The input is the normalized weight-2 form attached to [1,-1,0,-24,18].
The bounds cover evaluation of each row on the stated disk. They make
no assertion about any outer quadrature or the sign of a derivative.
"""

from __future__ import annotations

from fractions import Fraction
from functools import cache
from math import ceil, factorial, gcd, isqrt, prod
from typing import NamedTuple

from flint import acb, acb_poly, arb, ctx

LEVEL = 90
DIVISORS = tuple(d for d in range(1, LEVEL + 1) if LEVEL % d == 0)
STURM = 36


def _curve_prefix() -> tuple[int, ...]:
    """Count affine points directly, including the singular reductions."""
    result = [0, 1]
    for n in range(2, STURM + 1):
        p = next(d for d in range(2, n + 1) if n % d == 0)
        if p == n:
            affine = sum(
                (y*y + x*y - x**3 + x*x + 24*x - 18) % p == 0
                for x in range(p) for y in range(p)
            )
            result.append(p - affine)
        else:
            value = result[p] * result[n // p]
            if n % (p * p) == 0 and LEVEL % p:
                value -= p * result[n // (p * p)]
            result.append(value)
    return tuple(result[1:])


def _eta_prefix(exponents: tuple[int, ...]) -> tuple[int, ...]:
    """Check weight, both congruences, trivial character and every cusp."""
    if len(exponents) != len(DIVISORS) or sum(exponents) != 4:
        raise ValueError("eta quotient weight")
    terms = [(d, e) for d, e in zip(DIVISORS, exponents) if e]
    order = sum(d * e for d, e in terms)
    if order % 24 or sum((LEVEL // d) * e for d, e in terms) % 24:
        raise ValueError("eta quotient character congruence")
    square = prod(d ** abs(e) for d, e in terms)
    if isqrt(square) ** 2 != square:
        raise ValueError("eta quotient character")
    for c in DIVISORS:
        numerator = sum(e * gcd(c, d)**2 * (LEVEL // d) for d, e in terms)
        denominator = 24 * c * gcd(c, LEVEL // c)
        if numerator <= 0 or numerator % denominator:
            raise ValueError("eta quotient cusp order")
    # Multiplication and division by 1 - q^k are triangular in opposite orders.
    coeffs = [int(i == order // 24) for i in range(STURM + 1)]
    for d, e in terms:
        for k in range(d, STURM + 1, d):
            for _ in range(abs(e)):
                if e > 0:
                    for i in range(STURM, k - 1, -1):
                        coeffs[i] -= coeffs[i-k]
                else:
                    for i in range(k, STURM + 1):
                        coeffs[i] += coeffs[i-k]
    return tuple(coeffs[1:])


# Exponents in ascending divisor order. Enumerating weight-two quotients
# and matching pairs of q series yields this sparse sum. All four terms
# have coefficient +1. Recheck it at import, independently of the search.
ETA_EXPONENTS = (
    (-1, 1, 1, 1, 1, 1, 0, 0, -1, 0, 0, 1),
    (1, 0, 0, -1, 0, 0, 1, 1, 1, 1, 1, -1),
    (0, 1, 0, 1, 0, 1, -1, 1, 0, 1, -1, 1),
    (1, -1, 1, 0, 1, -1, 1, 0, 1, 0, 1, 0),
)


_QUOTIENTS = tuple(
    (tuple(i for i, e in enumerate(row) for _ in range(e)),
     tuple(i for i, e in enumerate(row) for _ in range(-e)))
    for row in ETA_EXPONENTS
)


def _check_form(exponents: tuple[tuple[int, ...], ...]) -> None:
    # Given the conductor-90 curve and modularity, the weight-two Sturm
    # bound is 2 * [SL2(Z):Gamma0(90)] / 12 = 36.
    series = [_eta_prefix(row) for row in exponents]
    if tuple(map(sum, zip(*series))) != _curve_prefix():
        raise ArithmeticError("level-90 form fails exact point-count comparison")


PRECISION = 320
# Coprime fixture parameter for the downstream character weights only.
ODDFAC = 1_000_000_007
L = 8 * 6391
DIVISORS_M = (1, 7, 11, 77, 83, 581, 913, 6391)
FIRST = {m: sum(L // d for d in DIVISORS_M if d < m) for m in DIVISORS_M}
# An interior cell of the row starting at .866 * 5/4, identity sheet.
X0, Y0 = Fraction(1, 8), Fraction(433, 500) * Fraction(5, 4) * Fraction(9, 8)
ORDER = 105
Matrix = tuple[int, int, int, int]
Center = tuple[Fraction, Fraction]
CenterInput = tuple[int | Fraction, int | Fraction] | list[int | Fraction]


def validate_center(center: CenterInput) -> Center:
    """Require an exact rational point x + i y in the upper half plane."""
    if (type(center) not in (tuple, list) or len(center) != 2
            or any(type(value) not in (int, Fraction) for value in center)
            or center[1] <= 0):
        raise ValueError("expected exact rational center (x, y) with y > 0")
    return Fraction(center[0]), Fraction(center[1])


class Recipe(NamedTuple):
    samples: int
    degree: int
    radius: Fraction
    outer: Fraction
    image: Fraction
    transport: Fraction
    budget: str


BASELINE = Recipe(1024, 320, Fraction(4, 5), Fraction(".95"),
                  Fraction(".68"), Fraction(5, 16), "1.623e-38")
COMPACT = Recipe(180, 179, Fraction(1, 2), Fraction(".995"),
                 Fraction(".528"), Fraction(1, 4), "1.93e-39")
MODEL_ERROR = COMPACT.budget
FACTORIAL = tuple(factorial(k) for k in range(max(COMPACT.degree, BASELINE.degree) + 2))


def _check_bound(recipe: Recipe) -> Fraction:
    """Uniform model error, separate from the arithmetic ball radii.

    For g the elliptic curve form, |a_n| <= tau(n)*sqrt(n) <= 2n,
    hence |g(x+iy)| <= 1/(2 pi^2 y^2) by the geometric series.
    Reduce into the usual SL2(Z) domain. On each sheet choose the
    representative below, with bottom row (c,d), 0 <= c,d <= 90,
    and period h=90/gcd(90,c^2) <= 90. Then c*h <= 90. On y=1/2
    and |x| <= h/2 one has |cz+d| <= 180. Apply the Fourier bound
    there to the transformed point, including the weight-2 factor.
    At greater heights the cusp disk maximum principle gains the
    factor exp(-2 pi (y-1/2)/h). Since the maximum of
    y exp(-2 pi (y-1/2)/h) is <= 1/2 + h/(2 pi e), this gives the
    conservative invariant bound y |g(z)| <= 90^3 at every point.

    On the chart disk R the normalized form is thus bounded by
    90^3/(1-R). Cauchy bounds its j-th coefficient by that bound
    times R^(-j). A degree-d DFT approximant on radius r misses
    terms j>d and aliases j+tN into j with multiplier r^(tN).
    On the disk p this costs the geometric sums below, even when
    p>r. Only R must exceed both p and r, and N must exceed d.

    The grid verifies |beta|^2 <= 2/81 and |lambda| <= 10/9 exactly.
    Also |mu| <= 1 by the imaginary part of C z0+D. On |s| <= rho
    this bounds the transformed argument by
    sqrt(2)/9 + (10/9) rho/(1-rho), and the prefactor by
    (10/9)/(1-rho)^2. Each of the first 106 error coefficients
    therefore costs at most the transported error times rho^(-j).
    Their weighted sum only needs a finite geometric factor, even
    when rho is exactly 1/4. The separate taylor_tail bound applies to
    the omitted terms of the actual form, independently of this chart.
    """
    n, degree, r, R, p, rho, budget = recipe
    if not (0 <= degree < n and 0 < r < R < 1 and 0 < p < R and 0 < rho < 1):
        raise ValueError("invalid Cauchy parameters")
    scale = Fraction(10, 9)
    clearance = p - scale*rho/(1-rho)
    if clearance <= 0 or clearance**2 < Fraction(2, 81):
        raise ArithmeticError("chart image radius too small")
    alias = (r / R) ** n
    error = LEVEL**3 / ((1 - R) * (1 - p / R)) * (
        (p / R) ** (degree + 1) + alias / (1 - alias)
    )
    weight = sum((1 / (4*rho))**j for j in range(ORDER + 1))
    transported = error * scale / (1-rho)**2 * weight
    if transported >= Fraction(budget):
        raise ArithmeticError("chart truncation or alias budget exceeded")
    return transported


def taylor_tail(radius: int | Fraction = 1) -> Fraction:
    """Bound the sum of |a_j v^j| for j > ORDER and |4v| <= radius.

    Here J(v) = Y0 (g|_2 alpha)(z0 + Y0 v) = sum a_j v^j is the
    actual analytic form for one HNF row, with Im(z0) = Y0 > 0.
    For real alpha of positive determinant, the weight-two slash
    gives Im(z) |(g|_2 alpha)(z)| = Im(alpha z) |g(alpha z)|.
    Use the invariant 90^3 bound established in _check_bound. On
    |v| <= R < 1 the argument of the slash has height >= Y0 (1-R),
    so |J| <= 90^3/(1-R). Cauchy bounds |a_j| by that times R^(-j).
    Take R = 106/107 to minimize the bound on the first omitted
    coefficient, then sum the geometric majorant exactly.

    This excludes the finite jet's MODEL_ERROR and arithmetic radii.
    It concerns values only, before applying weights or summing rows.
    """
    if type(radius) not in (int, Fraction) or not 0 <= radius <= 1:
        raise ValueError("expected exact rational |4v| bound in [0, 1]")
    R = Fraction(ORDER + 1, ORDER + 2)
    ratio = radius / (4 * R)
    return LEVEL**3 / (1 - R) * ratio**(ORDER + 1) / (1 - ratio)


TAYLOR_TAIL = taylor_tail()
TAIL_ERROR = "4.3e-56"
if TAYLOR_TAIL > Fraction(TAIL_ERROR):
    raise ArithmeticError("Taylor tail exceeds stated budget")


def _real(x: Fraction) -> arb:
    return arb(x.numerator) / x.denominator


def _newform(z: acb) -> acb:
    """Evaluate g on the upper half plane by its checked eta expansion."""
    values = [(d * z).modular_eta() for d in DIVISORS]
    result = acb(0)
    for numerator, denominator in _QUOTIENTS:
        result += prod(values[i] for i in numerator) / prod(values[i] for i in denominator)
    return result


def _reduce(m: int, k: int, center: Center) -> tuple[Matrix, Fraction, Fraction]:
    """SL2(Z) reduction at the actual row, using exact rational coordinates."""
    x0, y0 = center
    x, y = (m * x0 + k) / (L // m), m * y0 / (L // m)
    a, b, c, d = 1, 0, 0, 1
    while True:
        shift = round(x)
        x -= shift
        a, b = a - shift*c, b - shift*d
        modulus = x*x + y*y
        if modulus >= 1:
            return (a, b, c, d), x, y
        x, y = -x / modulus, y / modulus
        a, b, c, d = -c, -d, a, b


@cache
def _representative(c: int, d: int) -> Matrix:
    """Representative of the left coset with projective bottom row (c,d)."""
    if not c:
        return 1, 0, 0, 1
    g = gcd(c, LEVEL)
    h = min(
        u*d % LEVEL for u in range(1, LEVEL)
        if gcd(u, LEVEL) == 1 and u*c % LEVEL == g
    )
    a = pow(h, -1, g)
    return a, (a*h - 1) // g, g, h


def _chart_center(x: Fraction, y: Fraction) -> tuple[Fraction, Fraction]:
    bottom = Fraction(433, 500)
    while bottom * 5/4 <= y:
        bottom *= Fraction(5, 4)
    count = ceil(4 / bottom)
    col = min(count - 1, (x + Fraction(1, 2)) * count // 1)
    cx, cy = Fraction(2 * col + 1 - count, 2 * count), bottom * Fraction(9, 8)
    if (x-cx)**2 + (y-cy)**2 > 2*cy**2/81 or y > cy*10/9:
        raise ArithmeticError("uncertified chart geometry")
    return cx, cy


@cache
def _samples(recipe: Recipe) -> tuple[acb, ...]:
    r = _real(recipe.radius)
    n = recipe.samples
    return tuple(r * acb(arb(2*i)/n).exp_pi_i() for i in range(n))


@cache
def _weights(recipe: Recipe) -> tuple[arb, ...]:
    inverse = _real(1 / recipe.radius)
    return tuple(
        FACTORIAL[j] * inverse**j / recipe.samples
        for j in range(recipe.degree + 1)
    )


@cache
def _chart(recipe: Recipe, sheet: Matrix, x: Fraction, y: Fraction) -> acb_poly:
    """DFT table in reverse order with factorial weights for rapid shifting."""
    a, b, c, d = sheet
    height = _real(y)
    center = acb(_real(x), height)
    values = []
    for step in _samples(recipe):
        z = center + height*step
        denominator = c*z + d
        values.append(height * _newform((a*z + b)/denominator) / denominator**2)
    spectrum = acb.dft(values)
    weights = _weights(recipe)
    return acb_poly([
        spectrum[j] * weights[j] for j in range(recipe.degree, -1, -1)
    ])


def _exponential(x: acb, degree: int) -> acb_poly:
    terms = [acb(1)]
    for k in range(1, degree + 1):
        terms.append(terms[-1] * x / k)
    return acb_poly(terms)


def _transport(m: int, k: int, recipe: Recipe, center: Center) -> list[acb]:
    # For alpha=[[m,k],[0,L/m]], write g|alpha=(g|sheet)|(r alpha).
    (a, b, c, d), x, y = _reduce(m, k, center)
    sheet = _representative(-c % LEVEL, a % LEVEL)
    if a*d - b*c != 1 or (a*sheet[2] + c*sheet[3]) % LEVEL:
        raise ArithmeticError("inconsistent sheet")
    cx, cy = _chart_center(x, y)
    table = _chart(recipe, sheet, cx, cy)
    x0, y0 = center
    C, D = c*m, c*k + d*(L // m)
    # Cancel a possibly very large horizontal translation exactly before
    # entering ball arithmetic, including when the reduced image is tiny.
    denominator = acb(_real(C*x0 + D), _real(C*y0))
    mu = denominator.imag / denominator
    lam = _real(L*y0/cy) / denominator**2
    beta = acb(_real((x - cx) / cy), _real((y - cy) / cy))
    # Two convolutions implement lam/(1+mu*s)^2 P(beta+lam*s/(1+mu*s)).
    # After the first shift the coefficients still carry j! weights.
    shift = table * _exponential(beta, recipe.degree)
    vec = []
    power = acb(1)
    for j in range(ORDER + 1):
        vec.append(shift[recipe.degree-j] * power / (FACTORIAL[j] * FACTORIAL[j+1]))
        power *= lam
    transformed = acb_poly(vec) * _exponential(-mu, ORDER)
    jet_values = [lam * FACTORIAL[j+1] * transformed[j] for j in range(ORDER + 1)]
    if not all(value.abs_upper() < ((2 * LEVEL**3) << j) for j, value in enumerate(jet_values)):
        raise ArithmeticError("nonfinite or out-of-bounds coefficient")
    return jet_values


def jet(row_index: int, m: int, k: int, center: CenterInput = (X0, Y0)) -> list[acb]:
    """Return the 106 unscaled coefficients for Y0 (g|_2 alpha)(z0+Y0*v).

    Supply the exact rational pair (Re(z0), Y0) with Y0 = Im(z0) > 0.
    At |4v| <= 1 add MODEL_ERROR to the sum of weighted ball errors
    for the finite jet. To enclose the full value also add TAYLOR_TAIL
    or the tighter taylor_tail(radius) at a known |4v| <= radius <= 1.
    Rows are ordered by m dividing 6391 and then by k in [0, 51128/m).
    """
    if (any(type(v) is not int for v in (row_index, m, k)) or m not in FIRST
            or k < 0 or k >= L // m or row_index != FIRST[m] + k):
        raise ValueError("invalid HNF row")
    with ctx.workprec(PRECISION):
        return _transport(m, k, COMPACT, validate_center(center))


_check_form(ETA_EXPONENTS)
_check_bound(BASELINE)
_check_bound(COMPACT)
