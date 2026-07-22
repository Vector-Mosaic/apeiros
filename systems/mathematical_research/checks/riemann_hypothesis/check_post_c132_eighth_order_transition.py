"""Rigorous order-eight first-tail transition certificate after C-132.

With the canonical C-126 complete-local/single-remote normalization, put

    c_n^(8)(Q) = n^2 exp(-(n^2-1)Q) epsilon_8 D_8(Q, n^2 Q),

where ``epsilon_8=+1`` and ``D_8`` has seven complete-local columns and the
actual first-tail remote column.  This checker first proves the origin
inequality

    c_1^(8)(pi) > sum_(n>=2) |c_n^(8)(pi)|.

It then proves the complete wrong-sign witness

    sum_(n>=1) c_n^(8)(9/2) < 0.

The complete local theta sums retain their rigorous omitted-component tails.
At the origin, even-source parity makes every odd local derivative exactly
zero.  This forces the incomplete-gamma row-zero cofactor to vanish exactly;
the gamma column is retained in every explicit determinant, but contributes
zero to the cofactor expansion.  Remote indices 2, 3, and 4 are enclosed by
direct Arb determinants.  Every index n>=5 is covered by a Gaussian/geometric
majorant through P_6.  At ``Q=9/2`` no parity simplification is used: all
eight cofactors, the actual incomplete-gamma entry, remote indices 1 through
4, and every omitted remote index are enclosed rigorously.

By C-126, the second inequality is a strict wrong sign for
``epsilon_8 W_8[Psi_1]``.  The standard two-sided confluent expansion therefore
excludes ``K_1 in RR8``.  The checker itself asserts no order-eight coefficient
sign, all-order statement, Hankel ladder, Stieltjes bridge, or Riemann
Hypothesis result.
"""

from __future__ import annotations

import sympy as sp
from flint import arb, arb_mat, ctx

from check_post_c126_jp_certificate import (
    P_COEFFICIENTS,
    P_SYMBOLIC,
    Q,
    arb_polynomial_evaluate,
    cofactor_jets,
    epsilon,
    scalar_determinant,
    sigma_jet,
)


if ctx.dps < 130:
    ctx.dps = 130

ORDER = 8
MAXIMUM_LOCAL_ORDER = 13
MAXIMUM_REMOTE_POLYNOMIAL_ORDER = 6
EXPLICIT_REMOTE_END = 4
FIRST_OMITTED_REMOTE = 5
DISPLAY_SCALE = arb(10) ** 57
WITNESS_Q = arb(9) / 2
WITNESS_SCALE = arb(10) ** 60


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even when Python is run with ``-O``."""

    if not condition:
        raise RuntimeError(message)


def remote_entry(row: int, z: arb) -> arb:
    """Return the actual normalized C-126 remote-column entry."""

    if row == 0:
        scaled_gamma = z.exp() * z.gamma_upper(arb(5) / 4) / z ** (arb(5) / 4)
        return arb(1) / 2 - scaled_gamma / 8
    return -arb_polynomial_evaluate(P_COEFFICIENTS[row - 1], z)


def determinant_matrix(local: list[arb], z: arb) -> list[list[arb]]:
    """Build the exact 8 by 8 complete-local/single-remote matrix."""

    return [
        [local[row + column] for column in range(ORDER - 1)]
        + [remote_entry(row, z)]
        for row in range(ORDER)
    ]


def verify_symbolic_ledger() -> None:
    """Verify the order, derivative ranges, source factor, and orientation."""

    require(epsilon(ORDER) == 1, "epsilon_8 orientation failed")
    require(
        MAXIMUM_LOCAL_ORDER == 2 * ORDER - 3,
        "order-eight local derivative range changed",
    )
    require(
        MAXIMUM_REMOTE_POLYNOMIAL_ORDER == ORDER - 2,
        "order-eight remote derivative range changed",
    )
    require(
        len(P_SYMBOLIC) > MAXIMUM_LOCAL_ORDER,
        "derivative-polynomial ledger is too short",
    )
    for index in range(MAXIMUM_LOCAL_ORDER):
        recurrence = sp.expand(
            (5 - 4 * Q) * P_SYMBOLIC[index]
            + 4 * Q * sp.diff(P_SYMBOLIC[index], Q)
        )
        require(
            sp.expand(P_SYMBOLIC[index + 1] - recurrence) == 0,
            f"P_{index + 1} recurrence failed",
        )

    n, q = sp.symbols("n q", positive=True)
    source_ratio = sp.cancel(
        n ** sp.Rational(-1, 2)
        * ((n**2 * q) ** sp.Rational(5, 4) * sp.exp(-n**2 * q))
        / (q ** sp.Rational(5, 4) * sp.exp(-q))
    )
    require(
        sp.simplify(source_ratio - n**2 * sp.exp(-(n**2 - 1) * q)) == 0,
        "remote common-factor identity failed",
    )
    require(
        sp.degree(P_SYMBOLIC[MAXIMUM_REMOTE_POLYNOMIAL_ORDER], Q) == 7,
        "P_6 must have degree seven",
    )
    require(
        2 * MAXIMUM_REMOTE_POLYNOMIAL_ORDER + 4 == 16,
        "order-eight remote allocation degree changed",
    )
    print(
        "exact p=8 ledger verified: epsilon_8=+1, local S_0..S_13, "
        "remote P_0..P_6, and B(Q)^8"
    )


def complete_origin_local() -> tuple[list[arb], list[arb]]:
    """Return raw and parity-exact complete local theta enclosures at Q=pi."""

    q = arb.pi()
    raw = [
        sigma_jet(q, derivative_order, 0)[0]
        for derivative_order in range(MAXIMUM_LOCAL_ORDER + 1)
    ]
    for derivative_order in range(1, MAXIMUM_LOCAL_ORDER + 1, 2):
        require(
            raw[derivative_order].contains(0),
            f"odd S_{derivative_order}(pi) enclosure misses exact parity zero",
        )

    # The canonical theta source Phi is even.  Hence Phi^(2j+1)(0)=0, and
    # S_(2j+1)(pi)=Phi^(2j+1)(0)/B(pi)=0 because B(pi)>0.
    parity_exact = [
        value if derivative_order % 2 == 0 else arb(0)
        for derivative_order, value in enumerate(raw)
    ]
    return raw, parity_exact


def verify_origin_parity_structure(local: list[arb], cofactors: list[arb]) -> None:
    """Verify the sparse cofactor pattern and its directed source signs."""

    symbols = sp.symbols("s0:14")
    parity_values = [
        symbol if index % 2 == 0 else sp.Integer(0)
        for index, symbol in enumerate(symbols)
    ]
    local_block = sp.Matrix(
        ORDER,
        ORDER - 1,
        lambda row, column: parity_values[row + column],
    )
    symbolic_cofactors = [
        (-1) ** (row + ORDER - 1)
        * local_block.extract(
            [index for index in range(ORDER) if index != row],
            list(range(ORDER - 1)),
        ).det(method="domain-ge")
        for row in range(ORDER)
    ]
    for row, cofactor in enumerate(symbolic_cofactors):
        if row % 2 == 0:
            require(
                sp.expand(cofactor) == 0,
                f"even row {row} cofactor did not vanish symbolically",
            )
            require(
                cofactors[row] == 0,
                f"even row {row} directed cofactor did not vanish exactly",
            )
        else:
            require(
                sp.expand(cofactor) != 0,
                f"odd row {row} cofactor vanished unexpectedly",
            )
            require(
                cofactors[row].upper() < 0,
                f"odd row {row} directed cofactor is not negative",
            )

    shifted = sp.symbols("y", nonnegative=True)
    for polynomial_order in (0, 2, 4):
        polynomial = sp.Poly(
            sp.expand(P_SYMBOLIC[polynomial_order].subs(Q, shifted + 12)),
            shifted,
        )
        require(
            all(coefficient > 0 for coefficient in polynomial.all_coeffs()),
            f"shifted even P_{polynomial_order} sign failed",
        )
    # P_6 is not coefficient-positive after the old shift by 12.  In fact its
    # n=2 value has the opposite sign.  Keep that exact low-index obstruction
    # instead of silently extending the p=7 rowwise sign argument.  The full
    # n=2,3,4 determinants are checked below, while n>=5 uses the valid P_6
    # shift by 78 (because 25*pi>78).
    for component in range(2, EXPLICIT_REMOTE_END + 1):
        z = arb(component * component) * arb.pi()
        for polynomial_order in (0, 2, 4):
            require(
                arb_polynomial_evaluate(
                    P_COEFFICIENTS[polynomial_order], z
                ).lower()
                > 0,
                f"P_{polynomial_order} sign failed at component {component}",
            )
    require(
        arb_polynomial_evaluate(P_COEFFICIENTS[6], 4 * arb.pi()).upper() < 0,
        "the actual P_6(4*pi) sign obstruction changed",
    )
    for component in (3, 4):
        require(
            arb_polynomial_evaluate(
                P_COEFFICIENTS[6], component * component * arb.pi()
            ).lower()
            > 0,
            f"P_6 sign failed at component {component}",
        )
    shifted_p6 = sp.Poly(
        sp.expand(P_SYMBOLIC[6].subs(Q, shifted + 78)), shifted
    )
    require(
        all(coefficient > 0 for coefficient in shifted_p6.all_coeffs()),
        "shifted P_6 sign failed on the omitted range",
    )
    require((4 * arb.pi()).lower() > 12, "remote sign threshold failed")
    require((25 * arb.pi()).lower() > 78, "P_6 omitted-tail threshold failed")
    require(cofactors[0] == 0, "incomplete-gamma cofactor did not vanish")
    print(
        "exact origin parity verified: only rows 1,3,5,7 survive, their "
        "cofactors are negative, the incomplete-gamma cofactor is zero, and "
        "the P_6(4*pi)<0 rowwise obstruction is retained"
    )


def component_ball(
    q: arb, local: list[arb], cofactors: list[arb], component: int
) -> arb:
    """Enclose one exact normalized component by three determinant routes."""

    z = arb(component * component) * q
    matrix = determinant_matrix(local, z)
    direct = arb_mat(
        ORDER,
        ORDER,
        [entry for row in matrix for entry in row],
    ).det()
    permutation = scalar_determinant(matrix)
    cofactor = sum(
        (cofactors[row] * remote_entry(row, z) for row in range(ORDER)),
        arb(0),
    )
    require(
        (direct - permutation).contains(0),
        f"component {component} direct/permutation determinants disagree",
    )
    require(
        (direct - cofactor).contains(0),
        f"component {component} direct/cofactor determinants disagree",
    )
    weight = arb(component * component) * (
        -arb(component * component - 1) * q
    ).exp()
    return weight * epsilon(ORDER) * direct


def omitted_weight_tail(q: arb) -> arb:
    """Bound sum_(n>=5) n^2 exp(-(n^2-1)Q)."""

    first = arb(FIRST_OMITTED_REMOTE**2) * (
        -arb(FIRST_OMITTED_REMOTE**2 - 1) * q.lower()
    ).exp()
    ratio = (
        (arb(FIRST_OMITTED_REMOTE + 1) / FIRST_OMITTED_REMOTE) ** 2
        * (-arb(2 * FIRST_OMITTED_REMOTE + 1) * q.lower()).exp()
    )
    require(ratio.upper() < 1, "omitted weight-tail ratio failed")
    return first / (1 - ratio)


def omitted_polynomial_tail(q: arb, polynomial_order: int) -> arb:
    """Bound sum_(n>=5) n^2 exp(-(n^2-1)Q)|P_d(n^2 Q)|."""

    coefficient_sum = sum(
        abs(coefficient) for coefficient in P_COEFFICIENTS[polynomial_order]
    )
    degree = 2 * polynomial_order + 4
    require(q.lower() > 1, "polynomial-tail power comparison requires Q>1")
    first = (
        arb(coefficient_sum)
        * q.upper() ** (polynomial_order + 1)
        * FIRST_OMITTED_REMOTE**degree
        * (
            -arb(FIRST_OMITTED_REMOTE**2 - 1) * q.lower()
        ).exp()
    )
    ratio = (
        (arb(FIRST_OMITTED_REMOTE + 1) / FIRST_OMITTED_REMOTE) ** degree
        * (-arb(2 * FIRST_OMITTED_REMOTE + 1) * q.lower()).exp()
    )
    require(ratio.upper() < 1, "omitted remote-tail ratio failed")
    return first / (1 - ratio)


def verify_origin_dominance() -> None:
    """Prove literal first-component dominance at the order-eight origin."""

    q = arb.pi()
    _, local = complete_origin_local()
    local_jets = [[value] for value in local]
    cofactors = [jet[0] for jet in cofactor_jets(local_jets, ORDER)]
    verify_origin_parity_structure(local, cofactors)

    first_component = component_ball(q, local, cofactors, 1)
    require(first_component.lower() > 0, "c_1^(8)(pi) is not positive")

    explicit_components = [
        component_ball(q, local, cofactors, component)
        for component in range(2, EXPLICIT_REMOTE_END + 1)
    ]
    for component, value in enumerate(explicit_components, start=2):
        require(
            value.lower() > 0,
            f"explicit remote component c_{component} is not positive",
        )

    tail_lower = sum((value.lower() for value in explicit_components), arb(0))
    tail_upper = sum((value.upper() for value in explicit_components), arb(0))
    omitted_upper = arb(0)
    for row in range(1, ORDER, 2):
        omitted_upper += abs(cofactors[row]).upper() * omitted_polynomial_tail(
            q, row - 1
        )
    tail_upper += omitted_upper.upper()

    require(
        first_component.lower() > tail_upper,
        "literal order-eight first-component dominance failed at Q=pi",
    )
    ratio_upper = tail_upper / first_component.lower()
    margin_lower = first_component.lower() - tail_upper

    first_lower_scaled = first_component.lower() / DISPLAY_SCALE
    first_upper_scaled = first_component.upper() / DISPLAY_SCALE
    tail_lower_scaled = tail_lower / DISPLAY_SCALE
    tail_upper_scaled = tail_upper / DISPLAY_SCALE
    require(
        first_lower_scaled > arb("7.65")
        and first_upper_scaled < arb("7.67"),
        "c_1^(8)(pi) regression envelope failed",
    )
    require(
        tail_lower_scaled > arb("4.08")
        and tail_upper_scaled < arb("4.09"),
        "absolute remote-tail regression envelope failed",
    )
    require(ratio_upper < arb("0.54"), "origin dominance ratio gate failed")

    print(
        "c_1^(8)(pi) / 1e57 lies in "
        f"[{first_lower_scaled}, {first_upper_scaled}]"
    )
    print(
        "sum_(n>=2)|c_n^(8)(pi)| / 1e57 lies in "
        f"[{tail_lower_scaled}, {tail_upper_scaled}]"
    )
    print(f"n>=5 absolute-tail majorant / 1e57 = {omitted_upper / DISPLAY_SCALE}")
    print(f"tail/base ratio upper bound = {ratio_upper}")
    print(f"strict dominance margin lower bound / 1e57 = {margin_lower / DISPLAY_SCALE}")


def verify_wrong_sign_witness() -> None:
    """Prove the complete eighth Wronskian has the wrong sign at Q=9/2."""

    q = WITNESS_Q
    local_jets = [
        sigma_jet(q, derivative_order, 0)
        for derivative_order in range(MAXIMUM_LOCAL_ORDER + 1)
    ]
    local = [jet[0] for jet in local_jets]
    cofactors = [jet[0] for jet in cofactor_jets(local_jets, ORDER)]
    for row, cofactor in enumerate(cofactors):
        require(
            cofactor.upper() < 0,
            f"Q=9/2 cofactor {row} is not strictly negative",
        )

    first_component = component_ball(q, local, cofactors, 1)
    require(
        first_component.upper() < 0,
        "c_1^(8)(9/2) is not strictly negative",
    )
    explicit_components = [
        component_ball(q, local, cofactors, component)
        for component in range(2, EXPLICIT_REMOTE_END + 1)
    ]
    explicit_tail_upper = sum(
        (abs(value).upper() for value in explicit_components), arb(0)
    )

    # For z>=25Q, positivity and concavity of (1+s/z)^(1/4) give
    # 0<R(z)<1/z+1/(4z^2), hence 0<v_0(z)<1/2.
    minimum_omitted_z = arb(FIRST_OMITTED_REMOTE**2) * q
    gamma_upper = 1 / minimum_omitted_z + 1 / (4 * minimum_omitted_z**2)
    require(gamma_upper.upper() < 4, "row-zero remote bound failed")
    omitted_upper = (
        abs(cofactors[0]).upper() * omitted_weight_tail(q) / 2
    )
    for row in range(1, ORDER):
        omitted_upper += abs(cofactors[row]).upper() * omitted_polynomial_tail(
            q, row - 1
        )

    tail_upper = explicit_tail_upper + omitted_upper.upper()
    aggregate_upper = first_component.upper() + tail_upper
    require(
        aggregate_upper < 0,
        "the complete p=8 Q=9/2 component sum is not strictly negative",
    )
    ratio_upper = tail_upper / (-first_component.upper())

    first_lower_scaled = first_component.lower() / WITNESS_SCALE
    first_upper_scaled = first_component.upper() / WITNESS_SCALE
    tail_upper_scaled = tail_upper / DISPLAY_SCALE
    aggregate_upper_scaled = aggregate_upper / WITNESS_SCALE
    require(
        first_lower_scaled > arb("-3.68")
        and first_upper_scaled < arb("-3.66"),
        "c_1^(8)(9/2) regression envelope failed",
    )
    require(
        tail_upper_scaled < arb("1.66"),
        "Q=9/2 complete tail regression envelope failed",
    )
    require(
        ratio_upper < arb("0.00046"),
        "Q=9/2 tail/base ratio gate failed",
    )
    require(
        aggregate_upper_scaled < arb("-3.66"),
        "Q=9/2 aggregate wrong-sign margin gate failed",
    )
    require(
        ORDER * (ORDER - 1) == 56,
        "order-eight two-sided confluent exponent changed",
    )

    print(
        "c_1^(8)(9/2) / 1e60 lies in "
        f"[{first_lower_scaled}, {first_upper_scaled}]"
    )
    print(
        "sum_(n>=2)|c_n^(8)(9/2)| / 1e57 is below "
        f"{tail_upper_scaled}"
    )
    print(f"Q=9/2 tail/|base| ratio upper bound = {ratio_upper}")
    print(
        "sum_(n>=1)c_n^(8)(9/2) / 1e60 is below "
        f"{aggregate_upper_scaled}"
    )


def main() -> None:
    verify_symbolic_ledger()
    verify_origin_dominance()
    verify_wrong_sign_witness()
    print(
        "Post-C-132 order-eight transition certificate passed: literal "
        "first-component dominance is true at Q=pi, but the complete first-tail "
        "eighth Wronskian has the wrong sign at Q=9/2 and K_1 is not RR8. "
        "No coefficient, all-order, Hankel, Stieltjes, or RH inference is licensed."
    )


if __name__ == "__main__":
    main()
