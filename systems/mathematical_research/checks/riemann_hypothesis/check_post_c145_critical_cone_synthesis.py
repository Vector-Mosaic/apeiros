"""Exact and directed checks for the post-C-145 critical-cone synthesis.

This checker verifies C-146's Hermite--Genocchi sign composition and the
finite/exact algebra behind CE-134's generic inward-propagation obstruction.
It also certifies CE-135's actual-theta counterexample to the proposed
pointwise Hermite--Genocchi derivative sign.  It does not determine the sign
of the weighted Hermite--Genocchi average, any unresolved critical-cone
determinant, either logarithmic Hankel ladder, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import math

import sympy as sp
from flint import acb, arb, arb_mat, ctx


ctx.dps = 110

N_THETA = 5
X_LEFT = 60
Y_RIGHT = 1
REL_TOL = arb("1e-78")
ABS_TOL = arb("1e-78")


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def epsilon(order: int) -> int:
    """Return the canonical row-reversal orientation."""

    return (-1) ** (order * (order - 1) // 2)


def verify_hermite_genocchi_composition() -> None:
    """Check every sign and factorial in the conditional C-146 reduction."""

    for order in range(2, 25):
        forced_zero_product = math.prod(
            -2 * shift for shift in range(1, order)
        )
        sigma = epsilon(order) * (-1) ** (order - 1)
        # F(0)=epsilon_r D and Q(0)=F(0)/prod_p(0-2p), so
        # D/Q=prod_p(0-2p)/epsilon_r.  Derive this side independently
        # from the forced-zero product before comparing with sigma_r.
        coefficient = forced_zero_product // epsilon(order)
        require(
            coefficient == sigma * 2 ** (order - 1) * math.factorial(order - 1),
            f"Hermite--Genocchi composition sign failed at r={order}",
        )
        require(sigma in (-1, 1), f"invalid sigma at r={order}")

    require(epsilon(5) == 1, "r=5 epsilon changed")
    require(epsilon(5) * (-1) ** 4 == 1, "r=5 sigma changed")
    require(
        math.prod(-2 * shift for shift in range(1, 5)) // epsilon(5) == 384,
        "r=5 Hermite--Genocchi factor changed",
    )

    # The derivative-sign condition is strictly stronger than positivity of
    # the divided difference.  For r=2, rho=0, this F has the required forced
    # zero at 2 and Q(0)>0, but F' changes sign on the hull [0,2].
    z = sp.symbols("z")
    source = (z - 2) * (z + 1)
    quotient = sp.cancel(source / (z - 2))
    require(source.subs(z, 2) == 0, "generic forced zero changed")
    require(quotient.subs(z, 0) == 1, "generic quotient sign changed")
    require(sp.diff(source, z).subs(z, 0) == -1, "generic derivative witness changed")
    require(sp.diff(source, z).subs(z, 2) == 3, "generic derivative witness lost sign change")

    # The exact smallest actual-source endpoint algebra from C-142.
    a0, a1 = sp.symbols("A0 A1", positive=True)
    lambda_minus_one = sp.Integer(0)
    lambda_one = a0
    lambda_three = a1
    f_zero = a1 * lambda_minus_one - a0 * lambda_one
    f_two = a1 * lambda_one - a0 * lambda_three
    q_zero = sp.cancel(f_zero / (sp.Integer(0) - 2))
    d_zero_two = epsilon(2) * (-1) * 2 * q_zero
    require(f_zero == -(a0**2), "r=2,k=0 endpoint F(0) changed")
    require(f_two == 0, "r=2,k=0 forced zero F(2) changed")
    require(q_zero == a0**2 / 2, "r=2,k=0 quotient changed")
    require(d_zero_two == a0**2, "r=2,k=0 determinant composition changed")

    print("C-146 Hermite--Genocchi composition and strict-strength witness verified")


PREFIX = (
    sp.Integer(1),
    sp.Integer(3),
    sp.Integer(3),
    sp.Integer(1),
    sp.Rational(1, 10),
    sp.Rational(39, 5000),
    sp.Rational(13, 40000),
)


def coefficient(index: int) -> sp.Rational:
    """Return CE-134's positive coefficient sequence."""

    if index < 0:
        return sp.Integer(0)
    if index <= 6:
        return PREFIX[index]
    return sp.factor(
        PREFIX[6]
        * sp.factorial(12)
        * 4 ** (index - 6)
        / sp.factorial(2 * index)
    )


def consecutive_minor(order: int, center: int) -> sp.Rational:
    """Return det[A_(center+j-i)] in C-145's order-first convention."""

    matrix = sp.Matrix(
        order,
        order,
        lambda row, column: coefficient(center + column - row),
    )
    return sp.factor(matrix.det(method="domain-ge"))


def verify_generic_far_tail_obstruction() -> None:
    """Verify CE-134's exact finite witness and global scalar margins."""

    ratios = []
    for index in range(1, 16):
        previous = sp.factorial(index - 1) * coefficient(index - 1)
        current = sp.factorial(index) * coefficient(index)
        ratios.append(sp.factor(current / previous))
    require(
        ratios[:7]
        == [
            sp.Integer(3),
            sp.Integer(2),
            sp.Integer(1),
            sp.Rational(2, 5),
            sp.Rational(39, 100),
            sp.Rational(1, 4),
            sp.Rational(2, 13),
        ],
        "CE-134 prefix ratios changed",
    )
    require(
        all(ratios[index] > ratios[index + 1] for index in range(len(ratios) - 1)),
        "CE-134 normalized ratios are not strictly decreasing",
    )

    # Decreasing gamma_n/gamma_(n-1), gamma_n=n!A_n, is exactly the
    # normalized strict Turan inequality.
    for index in range(1, 14):
        lhs = coefficient(index) ** 2
        rhs = (
            sp.Rational(index + 1, index)
            * coefficient(index - 1)
            * coefficient(index + 1)
        )
        require(lhs > rhs, f"CE-134 Turan inequality failed at k={index}")

    # Direct the six non-tail logarithmic cases.  The all-tail proof uses
    # log(1+x)>x/(1+x) and log(1+x)<x, checked symbolically below.
    for index in range(1, 7):
        q_exact = sp.factor(
            coefficient(index - 1)
            * coefficient(index + 1)
            / coefficient(index) ** 2
        )
        q_ball = arb(int(sp.numer(q_exact))) / arb(int(sp.denom(q_exact)))
        tau = -q_ball.log()
        require(
            tau.lower() > (arb(1) / (2 * index)).upper(),
            f"CE-134 lower curvature bound failed at k={index}",
        )
        require(
            tau.upper() < (arb(4) / index).lower(),
            f"CE-134 upper curvature bound failed at k={index}",
        )

    k = sp.symbols("k", integer=True, positive=True)
    ratio = (k + 1) * (2 * k + 1) / (k * (2 * k - 1))
    x = sp.factor(ratio - 1)
    lower_margin = sp.factor(x / (1 + x) - sp.Rational(1, 2) / k)
    upper_margin = sp.factor(sp.Rational(4, 1) / k - x)
    require(
        sp.simplify(
            lower_margin
            - (6 * k**2 - k - 1) / (2 * k * (k + 1) * (2 * k + 1))
        )
        == 0,
        "CE-134 symbolic lower tail margin changed",
    )
    require(
        sp.simplify(upper_margin - (4 * k - 5) / (k * (2 * k - 1))) == 0,
        "CE-134 symbolic upper tail margin changed",
    )

    witness = consecutive_minor(order=3, center=4)
    require(
        witness == -sp.Rational(7499, 50_000_000),
        f"CE-134 critical-cone witness changed: {witness}",
    )

    # Once the minimum block index is at least six, every entry is a positive
    # geometric rescaling of 1/(2n)!.  The written receipt proves strictness
    # from the positive-variable Schur/Pascal minor; these samples guard the
    # normalization and orientation only.
    for order in range(2, 7):
        center = order + 5
        require(
            center - order + 1 == 6,
            "far-block minimum-index calibration changed",
        )
        require(
            consecutive_minor(order, center) > 0,
            f"CE-134 far-block sample failed at r={order}",
        )

    print("CE-134 generic curvature-plus-far-tail obstruction verified")


def symmetric_error(radius: arb) -> arb:
    """Return a zero-centered Arb ball containing ``+/- radius``."""

    return arb(0, radius.upper())


def theta_source_truncated(t: acb) -> acb:
    """Return the first five exact unnormalized theta-source components."""

    pi = acb.pi()
    e4t = (4 * t).exp()
    total = acb(0)
    for component in range(1, N_THETA + 1):
        square = component * component
        q = pi * square * e4t
        total += pi * square * (5 * t - q).exp() * (2 * q - 3)
    return total


def integration_segments() -> list[arb]:
    """Return the fixed finite-integration partition in logarithmic scale."""

    values = list(range(-X_LEFT, -10, 5))
    values += list(range(-10, 1))
    values += [arb(1) / 4, arb(1) / 2, arb(3) / 4, arb(Y_RIGHT)]
    return [arb(value) for value in values]


def polynomial_evaluate(coefficients: list[arb], value: acb) -> acb:
    """Evaluate ascending coefficients by Horner's rule."""

    result = acb(0)
    for coefficient_value in reversed(coefficients):
        result = result * value + coefficient_value
    return result


def finite_weighted_integral(parameter: int, coefficients: list[arb]) -> arb:
    """Enclose the retained theta components on ``[-60,1]``."""

    def integrand(x: acb, analytic: bool) -> acb:
        del analytic
        t = x.exp()
        return (
            (parameter * x).exp()
            * polynomial_evaluate(coefficients, x)
            * theta_source_truncated(t)
        )

    total = acb(0)
    segments = integration_segments()
    for left, right in zip(segments, segments[1:]):
        total += acb.integral(
            integrand,
            left,
            right,
            rel_tol=REL_TOL,
            abs_tol=ABS_TOL,
            deg_limit=180,
            eval_limit=300000,
            depth_limit=45,
            use_heap=True,
        )
    require(total.imag.contains(0), "finite HG integral is not real")
    return total.real


def fourth_power_gaussian_tail(first_component: int, q: arb) -> arb:
    """Bound ``sum_(n>=first_component) n^4 exp(-q n^2)``."""

    first = (
        arb(first_component) ** 4
        * (-q * first_component * first_component).exp()
    )
    ratio = (
        (arb(first_component + 1) / first_component) ** 4
        * (-q * (2 * first_component + 1)).exp()
    )
    require(ratio.upper() < 1, "theta-tail ratio is not below one")
    return first / (1 - ratio)


def source_global_bound() -> arb:
    """Bound the complete positive theta source uniformly on ``t>=0``."""

    pi = arb.pi()
    return 2 * pi**2 * fourth_power_gaussian_tail(1, pi)


def source_component_tail_bound() -> arb:
    """Bound the omitted theta components uniformly on ``t>=0``."""

    pi = arb.pi()
    return 2 * pi**2 * fourth_power_gaussian_tail(N_THETA + 1, pi)


def left_monomial_tail(parameter: int, power: int) -> arb:
    """Bound ``x<-60`` for one logarithmic monomial."""

    scale = arb(parameter)
    series = arb(0)
    for index in range(power + 1):
        series += (
            math.comb(power, index)
            * arb(X_LEFT) ** (power - index)
            * math.factorial(index)
            / scale ** (index + 1)
        )
    return source_global_bound() * (-scale * X_LEFT).exp() * series


def finite_component_monomial_tail(parameter: int, power: int) -> arb:
    """Bound omitted theta indices on the finite logarithmic interval."""

    scale = arb(parameter)
    exponential_integral = (
        (scale * Y_RIGHT).exp() - (-scale * X_LEFT).exp()
    ) / scale
    logarithmic_bound = arb(1) if power == 0 else arb(X_LEFT) ** power
    return source_component_tail_bound() * logarithmic_bound * exponential_integral


def right_monomial_tail(parameter: int, power: int) -> arb:
    """Bound the complete ``x>1`` double-exponential theta tail."""

    pi = arb.pi()
    q0 = pi * (4 * arb(Y_RIGHT).exp()).exp()
    theta_ratio = 16 * (-3 * q0).exp()
    require(theta_ratio.upper() < 1, "right-tail theta ratio is not below one")
    alpha = arb(parameter + power) + arb(1) / 4
    require(alpha.upper() < q0.lower(), "right-tail denominator is not positive")
    source_factor = 2 * pi**2 / (4 * pi ** (arb(9) / 4) * (1 - theta_ratio))
    return source_factor * q0**alpha * (-q0).exp() / (1 - alpha / q0)


def weighted_lambda_ball(parameter: int, coefficients: list[arb]) -> arb:
    """Enclose a polynomial-log weighted derivative integral over ``Gamma``."""

    finite = finite_weighted_integral(parameter, coefficients)
    radius = arb(0)
    for power, coefficient_value in enumerate(coefficients):
        coefficient_bound = abs(coefficient_value).upper()
        radius += coefficient_bound * (
            left_monomial_tail(parameter, power)
            + finite_component_monomial_tail(parameter, power)
            + right_monomial_tail(parameter, power)
        )
    return (finite + symmetric_error(radius)) / arb(parameter).gamma()


def polynomial_multiply(left: list[arb], right: list[arb]) -> list[arb]:
    """Multiply ascending Arb coefficient lists."""

    result = [arb(0) for _ in range(len(left) + len(right) - 1)]
    for left_index, left_value in enumerate(left):
        for right_index, right_value in enumerate(right):
            result[left_index + right_index] += left_value * right_value
    return result


def integer_polygammas(parameter: int) -> tuple[arb, arb, arb, arb]:
    """Return psi through psi_3 at a positive integer with directed Arb."""

    psi0 = arb(parameter).digamma()
    tails = []
    for power in (2, 3, 4):
        harmonic = sum(
            (arb(1) / arb(index) ** power for index in range(1, parameter)),
            arb(0),
        )
        tails.append(arb(power).zeta() - harmonic)
    psi1 = tails[0]
    psi2 = -2 * tails[1]
    psi3 = 6 * tails[2]
    return psi0, psi1, psi2, psi3


def fourth_lambda_derivative(parameter: int) -> arb:
    """Enclose the fourth parameter derivative of ``tilde lambda``."""

    psi0, psi1, psi2, psi3 = integer_polygammas(parameter)
    ell = [-psi0, arb(1)]
    ell_squared = polynomial_multiply(ell, ell)
    ell_fourth = polynomial_multiply(ell_squared, ell_squared)
    coefficients = list(ell_fourth)
    for index, value in enumerate(ell_squared):
        coefficients[index] -= 6 * psi1 * value
    coefficients[0] += 3 * psi1**2 - psi3
    for index, value in enumerate(ell):
        coefficients[index] -= 4 * psi2 * value
    return weighted_lambda_ball(parameter, coefficients)


def verify_actual_theta_hg_counterexample() -> None:
    """Certify CE-135 at ``r=5,k=3,rho=0,y=3``."""

    coefficients = [
        weighted_lambda_ball(2 * index + 1, [arb(1)])
        for index in range(8)
    ]
    fixed_rows = [
        [coefficients[row + column] for column in range(5)]
        for row in range(4)
    ]
    cofactors: list[arb] = []
    for omitted_column in range(5):
        minor = arb_mat(
            [
                [
                    row[column]
                    for column in range(5)
                    if column != omitted_column
                ]
                for row in fixed_rows
            ]
        ).det()
        cofactors.append(minor if omitted_column % 2 == 0 else -minor)

    derivatives = [fourth_lambda_derivative(2 + 2 * index) for index in range(5)]
    witness = sum(
        (cofactor * derivative for cofactor, derivative in zip(cofactors, derivatives)),
        arb(0),
    )

    require(witness.upper() < 0, "actual-theta HG derivative witness is not negative")
    require(
        witness.lower() > arb("-1.37e-52")
        and witness.upper() < arb("-1.36e-52"),
        f"actual-theta HG derivative witness magnitude changed: {witness}",
    )
    print(f"CE-135 directed-Arb F_(5,3,0)''''(3) witness = {witness}")


def main() -> None:
    verify_hermite_genocchi_composition()
    verify_generic_far_tail_obstruction()
    verify_actual_theta_hg_counterexample()
    print(
        "PASS: post-C-145 critical-cone synthesis algebra and scoped actual-"
        "theta derivative-sign counterexample. The weighted HG average, "
        "critical cone, Hankel ladders, Stieltjes bridge, and RH remain open."
    )


if __name__ == "__main__":
    main()
