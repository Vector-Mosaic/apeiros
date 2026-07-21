"""Exact checks for the post-C-108 non-affine heat candidate pass.

This checker reproduces the finite algebra and rigorous theta-source
discriminators used by C-109 and CE-103:

* the Toeplitz--Hankel convolution and full finite-cutoff heat ledger;
* the pointwise obstruction to every scalar Weyl ordering of that ledger;
* the distinct lower/upper Toeplitz orientation family and its N=2 Arb gate;
* the source-coefficient Bezoutian congruence and its scale-neutral failure;
* the exact odd/even mixed coefficients of the connected characteristic
  logarithm germ and its negative smallest even diagonal coefficient.

It does not classify arbitrary non-affine, augmented, wider-band, or
cross-channel heat gauges.  It proves neither Hankel ladder, the Stieltjes
bridge, nor RH.
"""

from __future__ import annotations

import sympy as sp
from flint import arb, arb_mat

from check_post_c107_orthogonal_source_synthesis import theta_m_sequence


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def symbolic_data(max_n: int) -> tuple[list[sp.Symbol], list[sp.Expr]]:
    """Return formal moments and their exact C-70 derivatives."""

    moments = list(sp.symbols(f"m_0:{max_n + 2}"))
    dots = []
    for n in range(max_n + 1):
        convolution = sum(moments[a] * moments[n - a] for a in range(n + 1))
        dots.append(
            sp.expand(
                (n + 1)
                * (convolution - (n + sp.Rational(3, 2)) * moments[n + 1])
            )
        )
    return moments, dots


def hankel(moments: list, epsilon: int, size: int) -> sp.Matrix:
    """Build the size-by-size epsilon-shifted Hankel matrix."""

    return sp.Matrix(
        size,
        size,
        lambda i, j: moments[i + j + epsilon],
    )


def lower_toeplitz(moments: list, size: int) -> sp.Matrix:
    """Build the lower Toeplitz multiplication matrix."""

    return sp.Matrix(
        size,
        size,
        lambda i, j: moments[i - j] if i >= j else 0,
    )


def upper_shift(size: int) -> sp.Matrix:
    """Build the finite upper shift."""

    return sp.Matrix(size, size, lambda i, j: int(j == i + 1))


def b_value(epsilon: int, i: int | sp.Expr) -> sp.Expr:
    """Return the unique separated diffusion coefficient."""

    return (
        i**2
        + (2 * epsilon + sp.Rational(5, 2)) * i
        + sp.Rational(1, 2)
        * (epsilon + 1)
        * (epsilon + sp.Rational(3, 2))
    )


def verify_toeplitz_heat_ledger() -> None:
    """Verify the convolution split and complete symmetric-ordering ledger."""

    moments, dots = symbolic_data(10)
    for epsilon in (0, 1):
        for degree in range(4):
            size = degree + 1
            h_matrix = hankel(moments, epsilon, size)
            h_next = hankel(moments, epsilon + 1, size)
            h_dot = hankel(dots, epsilon, size)
            toeplitz = lower_toeplitz(moments, size)
            d_matrix = sp.diag(*range(size))
            e_matrix = d_matrix + sp.Rational(epsilon + 1, 2) * sp.eye(size)
            shift = upper_shift(size)
            b_matrix = sp.diag(*(b_value(epsilon, i) for i in range(size)))
            vector = sp.Matrix(moments[:size])

            convolution = sp.Matrix(
                size,
                size,
                lambda i, j: sum(
                    moments[a] * moments[i + j + epsilon - a]
                    for a in range(i + j + epsilon + 1)
                ),
            )
            expected_convolution = toeplitz * h_matrix + h_matrix * toeplitz.T
            if epsilon == 0:
                expected_convolution -= vector * vector.T
            require(
                convolution.equals(expected_convolution),
                f"Toeplitz convolution mismatch for epsilon={epsilon}, N={degree}",
            )

            operator = e_matrix * toeplitz + toeplitz * e_matrix - b_matrix * shift
            residual = sp.simplify(
                operator * h_matrix + h_matrix * operator.T - h_dot
            )
            commutator = d_matrix * h_matrix - h_matrix * d_matrix
            expected = toeplitz * commutator - commutator * toeplitz.T
            if epsilon == 0:
                expected += (
                    e_matrix * vector * vector.T
                    + vector * vector.T * e_matrix
                )
            expected += 2 * d_matrix * h_next * d_matrix
            terminal = sp.zeros(size, 1)
            terminal[degree, 0] = 1
            overflow = sp.Matrix(
                [moments[degree + j + epsilon + 1] for j in range(size)]
            )
            expected += b_value(epsilon, degree) * (
                terminal * overflow.T + overflow * terminal.T
            )
            require(
                residual.equals(sp.simplify(expected)),
                f"finite heat ledger mismatch for epsilon={epsilon}, N={degree}",
            )

    print("exact Toeplitz convolution and complete finite-cutoff heat ledger verified")


def verify_scalar_ordering_obstruction() -> None:
    """Check the interior zero-row obstruction for every scalar ordering."""

    moments, dots = symbolic_data(8)
    theta = sp.symbols("theta", real=True)
    epsilon = 1
    size = 4
    h_matrix = hankel(moments, epsilon, size)
    h_dot = hankel(dots, epsilon, size)
    toeplitz = lower_toeplitz(moments, size)
    d_matrix = sp.diag(*range(size))
    e_matrix = d_matrix + sp.eye(size)
    b_matrix = sp.diag(*(b_value(epsilon, i) for i in range(size)))
    operator = (
        (1 + theta) * e_matrix * toeplitz
        + (1 - theta) * toeplitz * e_matrix
        - b_matrix * upper_shift(size)
    )
    residual = sp.simplify(operator * h_matrix + h_matrix * operator.T - h_dot)
    require(residual[0, 0] == 0, "scalar-ordering R_00 mismatch")
    require(
        sp.factor(residual[0, 1] - theta * moments[1] ** 2) == 0,
        "scalar-ordering R_01 mismatch",
    )
    require(
        sp.factor(
            residual[0, 2] - (1 + 3 * theta) * moments[1] * moments[2]
        )
        == 0,
        "scalar-ordering R_02 mismatch",
    )
    print(
        "exact scalar-ordering obstruction verified: "
        "R00=0, R01=theta*m1^2, R02=(1+3*theta)*m1*m2"
    )


def arb_matrix(rows: list[list[arb]]) -> arb_mat:
    """Build an Arb matrix from rows."""

    return arb_mat(rows)


def arb_moment_dots(moments: list[arb], max_n: int) -> list[arb]:
    """Evaluate the exact C-70 recurrence with Arb balls."""

    values = []
    for n in range(max_n + 1):
        convolution = sum(
            (moments[a] * moments[n - a] for a in range(n + 1)), arb(0)
        )
        values.append(
            arb(n + 1)
            * (convolution - (arb(n) + arb(3) / 2) * moments[n + 1])
        )
    return values


def orientation_residual(
    moments: list[arb], dots: list[arb], epsilon: int, degree: int, theta: arb
) -> arb_mat:
    """Build the normalized lower/upper Toeplitz orientation residual."""

    size = degree + 1
    toeplitz = arb_matrix(
        [
            [moments[i - j] if i >= j else arb(0) for j in range(size)]
            for i in range(size)
        ]
    )
    oriented = theta * toeplitz + (arb(1) - theta) * toeplitz.transpose()
    d_matrix = arb_matrix(
        [[arb(i) if i == j else arb(0) for j in range(size)] for i in range(size)]
    )
    shift = arb_matrix(
        [[arb(1) if j == i + 1 else arb(0) for j in range(size)] for i in range(size)]
    )
    g_values = [
        arb(i * i)
        + (arb(2 * epsilon) + arb(5) / 2) * arb(i)
        + (arb(epsilon + 1) * (arb(epsilon) + arb(3) / 2)) / 2
        for i in range(size)
    ]
    g_matrix = arb_matrix(
        [
            [g_values[i] if i == j else arb(0) for j in range(size)]
            for i in range(size)
        ]
    )
    operator = (
        d_matrix * oriented
        + oriented * d_matrix
        + arb(epsilon + 1) * oriented
        - g_matrix * shift
    )
    h_matrix = arb_matrix(
        [[moments[i + j + epsilon] for j in range(size)] for i in range(size)]
    )
    h_dot = arb_matrix(
        [[dots[i + j + epsilon] for j in range(size)] for i in range(size)]
    )
    return operator * h_matrix + h_matrix * operator.transpose() - h_dot


def determinant_quadratic(
    constant: arb_mat, slope: arb_mat, first: int, second: int
) -> tuple[arb, arb, arb, arb]:
    """Return coefficients and discriminant of a 2-by-2 determinant."""

    a = slope[first, first] * slope[second, second] - slope[first, second] ** 2
    b = (
        constant[first, first] * slope[second, second]
        + slope[first, first] * constant[second, second]
        - 2 * constant[first, second] * slope[first, second]
    )
    c = constant[first, first] * constant[second, second] - constant[first, second] ** 2
    discriminant = b**2 - 4 * a * c
    return a, b, c, discriminant


def verify_rigorous_orientation_obstruction() -> None:
    """Certify N=1 feasibility and the all-theta N=2 obstruction."""

    moments, _ = theta_m_sequence(7)
    dots = arb_moment_dots(moments, 6)
    theta = -arb(7) / 25
    for epsilon in (0, 1):
        low = orientation_residual(moments, dots, epsilon, 1, theta)
        require(low[0, 0].lower() > 0, f"epsilon={epsilon} N=1 first diagonal")
        require(low[1, 1].lower() > 0, f"epsilon={epsilon} N=1 second diagonal")
        require(low.det().lower() > 0, f"epsilon={epsilon} N=1 determinant")
        print(f"rigorous epsilon={epsilon}, N=1, theta=-7/25 determinant = {low.det()}")

        constant = orientation_residual(moments, dots, epsilon, 2, arb(0))
        unit = orientation_residual(moments, dots, epsilon, 2, arb(1))
        slope = unit - constant
        a, b, c, discriminant = determinant_quadratic(constant, slope, 1, 2)
        print(
            f"rigorous epsilon={epsilon}, N=2 determinant polynomial: "
            f"a={a}, b={b}, c={c}, discriminant={discriminant}"
        )
        require(a.upper() < 0, f"epsilon={epsilon} quadratic is not concave")
        require(
            discriminant.upper() < 0,
            f"epsilon={epsilon} discriminant is not certified negative",
        )
    print("RIGOROUS RESULT: every real normalized orientation mix fails at N=2")


def verify_bezoutian_and_scale_neutral_obstruction() -> None:
    """Check the source Bezoutian congruence and its first normalized defect."""

    z, w = sp.symbols("z w")
    fz = sp.Function("F")(z)
    fw = sp.Function("F")(w)
    mz = -sp.diff(fz, z) / fz
    mw = -sp.diff(fw, w) / fw
    lhs_zero = sp.cancel(fz * fw * (z * mz - w * mw) / (z - w))
    rhs_zero = sp.cancel(
        (w * fz * sp.diff(fw, w) - z * sp.diff(fz, z) * fw) / (z - w)
    )
    lhs_one = sp.cancel(fz * fw * (mz - mw) / (z - w))
    rhs_one = sp.cancel(
        (fz * sp.diff(fw, w) - sp.diff(fz, z) * fw) / (z - w)
    )
    require(sp.simplify(lhs_zero - rhs_zero) == 0, "B0 Bezoutian mismatch")
    require(sp.simplify(lhs_one - rhs_one) == 0, "B1 Bezoutian mismatch")

    mu_1, mu_2, mu_3 = sp.symbols("mu_1 mu_2 mu_3", positive=True)
    m_0 = 2 * mu_1
    m_1 = 4 * mu_1**2 - sp.Rational(4, 3) * mu_2
    m_2 = (
        8 * mu_1**3
        - 4 * mu_1 * mu_2
        + sp.Rational(4, 15) * mu_3
    )
    dot_m_0 = m_0**2 - sp.Rational(3, 2) * m_1
    dot_m_1 = 4 * m_0 * m_1 - 5 * m_2
    b_01 = m_1 - m_0**2
    dot_b_01 = dot_m_1 - dot_m_0 * m_0 - m_0 * dot_m_0
    residual_01 = sp.factor(dot_m_0 * b_01 / m_0 - dot_b_01)
    require(
        sp.factor(m_0 * residual_01 - sp.Rational(8, 3) * (mu_1 * mu_3 - mu_2**2))
        == 0,
        "scale-neutral Bezoutian off-diagonal mismatch",
    )
    require(
        sp.factor(dot_m_0 - 2 * (mu_2 - mu_1**2)) == 0,
        "raw Bezoutian scalar derivative mismatch",
    )
    print(
        "exact Bezoutian obstruction verified: raw R00=-2*Var(u^2), while "
        "m0*R01=(8/3)*(mu1*mu3-mu2^2) for the 00-neutral repair"
    )


def verify_connected_log_coefficients() -> None:
    """Check the odd/even connected-log coefficients and local defect."""

    s, t = sp.symbols("s t")
    moments = sp.symbols("m_0:6")
    cumulants = {}
    for n in range(6):
        cumulants[2 * n + 2] = 2 * (-1) ** n * sp.factorial(2 * n + 1) * moments[n]
    connected = 0
    for degree, cumulant in cumulants.items():
        connected += cumulant * (sp.I * (t - s)) ** degree / sp.factorial(degree)

    for i in range(3):
        for j in range(3):
            n = i + j
            odd = sp.expand(connected).coeff(s, 2 * i + 1).coeff(t, 2 * j + 1)
            expected_odd = (
                2
                * sp.factorial(2 * n + 1)
                * moments[n]
                / (sp.factorial(2 * i + 1) * sp.factorial(2 * j + 1))
            )
            require(sp.simplify(odd - expected_odd) == 0, "odd connected sign")

            even = sp.expand(connected).coeff(s, 2 * i + 2).coeff(t, 2 * j + 2)
            expected_even = (
                -2
                * sp.factorial(2 * n + 3)
                * moments[n + 1]
                / (sp.factorial(2 * i + 2) * sp.factorial(2 * j + 2))
            )
            require(sp.simplify(even - expected_even) == 0, "even connected sign")
    require(
        sp.expand(connected).coeff(s, 2).coeff(t, 2) == -3 * moments[1],
        "smallest even-sector coefficient mismatch",
    )
    print(
        "exact connected-log mixed coefficients verified; "
        "the smallest even diagonal coefficient is -3*m1"
    )


def main() -> None:
    verify_toeplitz_heat_ledger()
    verify_scalar_ordering_obstruction()
    verify_rigorous_orientation_obstruction()
    verify_bezoutian_and_scale_neutral_obstruction()
    verify_connected_log_coefficients()
    print(
        "LIMITATION: these exact ledgers and scoped counterexamples do not "
        "exclude broader non-affine heat invariants or prove either Hankel "
        "ladder, the Stieltjes bridge, or RH."
    )


if __name__ == "__main__":
    main()
