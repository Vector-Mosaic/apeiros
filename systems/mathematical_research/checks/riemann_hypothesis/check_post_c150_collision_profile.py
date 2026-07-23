"""Exact finite checks for C-151's reserve-collision audit.

The written receipt owns the arbitrary-order interpolation, normalization,
tube, and collision-profile proofs.  This checker calibrates their exact
finite algebra and exponent bookkeeping.  It does not prove the heterogeneous
quotient bound, the regular-region estimate, either Hankel ladder, the
Stieltjes bridge, or RH.
"""

from __future__ import annotations

import sympy as sp


def require(condition: bool, message: str) -> None:
    """Raise a stable verification failure instead of relying on ``assert``."""

    if not condition:
        raise RuntimeError(message)


def verify_center_deviation_jacobian() -> None:
    """Check the mean/center chart determinant in representative dimensions."""

    for order in range(2, 9):
        chart = sp.zeros(order, order)
        chart[:, 0] = sp.ones(order, 1)
        for column in range(1, order):
            chart[column - 1, column] = 1
            chart[order - 1, column] = -1
        require(
            abs(int(chart.det())) == order,
            f"mean/deviation Jacobian changed at order {order}",
        )

    print("C-151 center/deviation Jacobian calibrated")


def verify_interpolation_factorization() -> None:
    """Check P=VD-U_zV and the resulting determinant factorization."""

    c = sp.symbols("c", nonzero=True)
    for order in range(2, 5):
        nodes = tuple(sp.Integer(index + 1) for index in range(order))
        squared = tuple(node**2 for node in nodes)
        vandermonde = sp.Matrix(
            order,
            order,
            lambda row, column: squared[row] ** column,
        )
        diagonal = sp.diag(*(c + 2 * column for column in range(order)))
        node_diagonal = sp.diag(*nodes)
        polynomial = sp.Matrix(
            order,
            order,
            lambda row, column: (
                nodes[row] ** (2 * column)
                * (c + 2 * column - nodes[row])
            ),
        )
        require(
            polynomial == vandermonde * diagonal - node_diagonal * vandermonde,
            f"P=VD-U_zV changed at order {order}",
        )

        operator = (
            diagonal.inv()
            * vandermonde.inv()
            * node_diagonal
            * vandermonde
        )
        nodal_conjugate = vandermonde * operator * vandermonde.inv()
        expected_nodal_conjugate = (
            vandermonde
            * diagonal.inv()
            * vandermonde.inv()
            * node_diagonal
        )
        require(
            nodal_conjugate.applyfunc(sp.simplify)
            == expected_nodal_conjugate.applyfunc(sp.simplify),
            f"nodal conjugation changed at order {order}",
        )
        expected = (
            vandermonde.det()
            * diagonal.det()
            * (sp.eye(order) - operator).det()
        )
        require(
            sp.factor(polynomial.det() - expected) == 0,
            f"interpolation determinant factorization changed at order {order}",
        )

    print("C-151 interpolation determinant factorization calibrated")


def verify_inverse_diagonal_operator() -> None:
    """Check the integral formula dividing z^j by c+2j."""

    c, t, z = sp.symbols("c t z", positive=True)
    for degree in range(8):
        integral = sp.integrate(t ** (c - 1) * (t**2 * z) ** degree, (t, 0, 1))
        require(
            sp.simplify(integral - z**degree / (c + 2 * degree)) == 0,
            f"D inverse integral changed at degree {degree}",
        )

    print("C-151 inverse diagonal operator calibrated")


def verify_collision_exponents() -> None:
    """Check fixed and uniform collision powers and the explicit final bound."""

    order = sp.symbols("r", integer=True, positive=True)
    pairs = order * (order - 1) / 2
    fixed_power = sp.expand(4 * pairs + 2 * order - 1)
    uniform_power = sp.expand(3 * pairs + 2 * order - 1)

    require(
        sp.factor(fixed_power - (2 * order**2 - 1)) == 0,
        "fixed collision power changed",
    )
    require(
        sp.factor(uniform_power - (3 * order**2 + order - 2) / 2) == 0,
        "uniform collision power changed",
    )
    require(
        sp.factor(uniform_power - order**2) == (order - 1) * (order + 2) / 2,
        "uniform collision power no longer dominates r squared",
    )

    exponent_constant = 50
    chosen_power = 1_000_002
    require(
        chosen_power - exponent_constant >= 1,
        "explicit C-151 tube constants no longer imply c*=1",
    )

    print("C-151 collision exponents and explicit constants calibrated")


def verify_collision_profile_bookkeeping() -> None:
    """Check the complete collision profile powers and bare-saddle cancellation."""

    r, k, p, q = sp.symbols("r k p q", positive=True)
    c = k - r + sp.Rational(1, 2)
    pairs = r * (r - 1) / 2
    a_u = sp.expand(r * (c - 1) + pairs)
    a_v = sp.expand(r * c + pairs)

    require(a_u == r * k - r**2 / 2 - r, "A_u changed")
    require(a_v == r * k - r**2 / 2, "A_v changed")
    require(
        sp.expand(a_u + a_v + 1) == 2 * r * k - r**2 - r + 1,
        "split-integral power changed",
    )

    q_zero = (2 * r + 3) / 4
    exponential_log_derivative = 2 * r**2 + 3 * r - 4 * r * q
    require(
        sp.simplify(exponential_log_derivative.subs(q, q_zero)) == 0,
        "bare B_1 collision saddle changed",
    )

    # The nodal-norm contraction is 2*pi*r*U/c with U=1/(64*pi).
    nodal_bound = sp.simplify(r / (32 * c))
    require(
        nodal_bound.subs(k, 2 * r) < sp.Rational(1, 32),
        "nodal interpolation contraction lost its 1/32 bound",
    )

    print("C-151 collision profile bookkeeping calibrated")


def verify_ce137_center_is_not_uniform() -> None:
    """Check exact opposite Laguerre signs at generalized CE-137 centers."""

    def center_sum(order: int) -> sp.Expr:
        q_value = sp.Rational(2 * order + 3, 4)
        return sp.factor(
            sum(
                4**index * sp.laguerre(index, sp.Rational(9, 4) * q_value)
                for index in range(order)
            )
        )

    order_six = center_sum(6)
    order_eight = center_sum(8)
    require(order_six == sp.Rational(85769715, 8192), "order-six center sum changed")
    require(
        order_eight == -sp.Rational(6809939759999, 9175040),
        "order-eight CE-137 center sum changed",
    )
    require(order_six > 0 and order_eight < 0, "center signs no longer differ")

    print("C-151 nonuniform CE-137 center signs calibrated")


def main() -> None:
    """Run all exact finite post-C-150 collision checks."""

    verify_center_deviation_jacobian()
    verify_interpolation_factorization()
    verify_inverse_diagonal_operator()
    verify_collision_exponents()
    verify_collision_profile_bookkeeping()
    verify_ce137_center_is_not_uniform()
    print("Post-C-150 collision-profile checks passed; no RH conclusion licensed.")


if __name__ == "__main__":
    main()
