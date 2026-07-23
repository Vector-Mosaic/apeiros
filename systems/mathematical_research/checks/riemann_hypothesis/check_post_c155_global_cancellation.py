"""Exact finite checks for C-156, C-157, and CE-140.

The written post-C-155 receipt owns the arbitrary-r determinant reductions,
endpoint coefficient proofs, Young-lattice reformulation, and Volterra
identity.  The weighted-Pascal closeout receipt owns the all-size pointwise
total-nonnegativity proof, the all-size consecutive-column coefficient theorem,
and the separated-run product-binomial observation.  This checker independently calibrates
those formulas at bounded rank, reproduces the scoped mechanism obstructions,
and tests the stronger unresolved weighted-Pascal candidate on finite matrices.

Finite coefficient checks are diagnostic only.  In particular, this module
does not prove coefficientwise total nonnegativity at all size, the complete
C-155 derivative-minor family, the radial inequality, an orbital estimate,
either Hankel ladder, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import math

import sympy as sp


x, y, c, t, z = sp.symbols("x y c t z")


EXPECTED_ORIGINAL_COUNTS = {
    6: 429,
    7: 1430,
    8: 4862,
    9: 16796,
    10: 58786,
    11: 208012,
}

EXPECTED_ORIGINAL_HASHES = {
    6: "2c454e2909fa7f84ef37f043ae1eaba5d11a9bd58ccb418145362058874b72bf",
    7: "6f20944acdaeac05af4b26eeacf4f8dd65a93ff79ba5d43d0bd5603d1814f471",
    8: "bda08ffbfdcdb693dc5840655565344cf5512bffdc1140ff5c65b7cfd8b6af5c",
    9: "8d54aa9c7295c00d21846214d21270fb63cdb16eb8a6ec8d31782239387237e5",
    10: "0c2a6ae81a212aec7c9d466e83b7f31d246c8b38da07786e99f4fbd389957aa8",
    11: "fc4ad4f2239b2a2b1e034fbcbec2085d52a0dd2c95601246b6835f2f3f94e745",
}

EXPECTED_ORIGINAL_META_HASH = (
    "e13c0c1647d0877a4bee9f8b3f1c6be91b73a9841cc05b131917f58503482da8"
)

EXPECTED_STRICT_WEIGHTED_PASCAL_N10_BY_ORDER = (
    55,
    825,
    4950,
    13860,
    19404,
    13860,
    4950,
    825,
    55,
    1,
)


def require(condition: bool, message: str) -> None:
    """Raise a stable verification failure instead of relying on ``assert``."""

    if not condition:
        raise RuntimeError(message)


def choose(top: int, bottom: int) -> sp.Integer:
    """Return a binomial coefficient with the usual zero extension."""

    if bottom < 0 or bottom > top or top < 0:
        return sp.Integer(0)
    return sp.binomial(top, bottom)


def admissible_sets(order: int) -> list[tuple[int, ...]]:
    """Return the Catalan row sets ``s_i <= 2 i + 1``."""

    n = 2 * order - 1
    return [
        rows
        for rows in itertools.combinations(range(n + 1), order)
        if all(value <= 2 * index + 1 for index, value in enumerate(rows))
    ]


def f_matrix(rows: tuple[int, ...], x_value=x, y_value=y) -> sp.Matrix:
    """Return the C-156 common-coordinate coefficient matrix."""

    order = len(rows)
    n = 2 * order - 1
    return sp.Matrix(
        order,
        order,
        lambda row, column: (
            (n - (2 * column + 1) + x_value)
            * choose(2 * column, rows[row])
            + (n - (2 * column + 1) + y_value)
            * choose(2 * column, rows[row] - 1)
        ),
    )


def f_polynomial(rows: tuple[int, ...], x_value=x, y_value=y) -> sp.Expr:
    """Return the determinant ``F_S(x,y)``."""

    return sp.expand(f_matrix(rows, x_value, y_value).det())


def h_ratio(n: int, m: int, q: int) -> sp.Expr:
    """Return ``binom(m,q)/binom(n,q)`` with zero below support."""

    if q < 0 or q > n or m < q:
        return sp.Integer(0)
    return sp.binomial(m, q) / sp.binomial(n, q)


def original_derivative(rows: tuple[int, ...]) -> tuple[sp.Expr, sp.Integer]:
    """Return the original C-155 derivative and its positive row factor."""

    order = len(rows)
    n = 2 * order - 1
    original_rows = tuple(n - rows[order - 1 - index] for index in range(order))
    matrix = sp.Matrix(
        order,
        order,
        lambda row, column: (
            (c + 2 * column) * h_ratio(n, original_rows[row], 2 * column)
            - c
            * (1 - t)
            * h_ratio(n, original_rows[row], 2 * column + 1)
        ),
    )
    derivative = sp.expand(sp.diff(matrix.det(), t).subs(t, 0))
    row_factor = sp.prod(sp.binomial(n, value) for value in rows)
    return derivative, row_factor


def coefficient(expr: sp.Expr, x_degree: int, y_degree: int) -> sp.Expr:
    """Return one bivariate coefficient."""

    return sp.Poly(sp.expand(expr), x, y).coeff_monomial(
        x**x_degree * y**y_degree
    )


def verify_common_coordinate_reduction() -> None:
    """Check ``C_I p_I(c)=c partial_x F_S(0,c)`` independently."""

    for order in range(1, 5):
        for rows in admissible_sets(order):
            derivative, row_factor = original_derivative(rows)
            transformed = c * sp.diff(f_polynomial(rows), x).subs({x: 0, y: c})
            require(
                sp.expand(row_factor * derivative - transformed) == 0,
                f"common-coordinate reduction changed at r={order}, S={rows}",
            )

    print("C-156 common-coordinate derivative reduction calibrated through r=4")


def verify_rank_two_list_and_endpoints(max_order: int) -> None:
    """Check the complete rank-two list and the two all-r endpoint formulas."""

    rank_two = [f_polynomial(rows) for rows in admissible_sets(2)]
    expected = [
        2 * (x**2 + x + y),
        (x + 2) * (x + 2 * y),
        y * (x + 2),
        (x + 2 * y) * (y + 2),
        y * (y + 2),
    ]
    require(
        all(sp.expand(left - right) == 0 for left, right in zip(rank_two, expected)),
        "complete rank-two F_S list changed",
    )

    for order in range(1, max_order + 1):
        a = [2 * (order - column - 1) for column in range(order)]
        endpoint_columns = tuple(range(1, 2 * order - 2, 2)) + (2 * order - 2,)
        for rows in admissible_sets(order):
            polynomial = f_polynomial(rows)
            first_endpoint = coefficient(polynomial, 1, 0)
            endpoint_minor = sp.Matrix(
                [
                    [choose(degree, row) for degree in endpoint_columns]
                    for row in rows
                ]
            ).det()
            expected_first = sp.prod(a[:-1]) * endpoint_minor
            require(
                sp.expand(first_endpoint - expected_first) == 0,
                f"q=0 endpoint formula changed at r={order}, S={rows}",
            )
            require(
                first_endpoint >= 0,
                f"q=0 endpoint lost positivity at r={order}, S={rows}",
            )

            last_endpoint = coefficient(polynomial, 1, order - 1)
            require(
                last_endpoint >= 0,
                f"q=r-1 endpoint lost positivity at r={order}, S={rows}",
            )

        maximal_rows = tuple(2 * index + 1 for index in range(order))
        maximal_expected = sp.prod(value + y for value in a)
        require(
            sp.expand(f_polynomial(maximal_rows) - maximal_expected) == 0,
            f"maximal odd-row equality case changed at r={order}",
        )

    print(
        "C-156 rank-two list and both endpoint coefficient families "
        f"calibrated through r={max_order}"
    )


def legal_raises(rows: tuple[int, ...]) -> list[int]:
    """Return row indices that can be raised without leaving the staircase."""

    order = len(rows)
    n = 2 * order - 1
    result = []
    for index, value in enumerate(rows):
        if value + 1 > 2 * index + 1 or value + 1 > n:
            continue
        if index + 1 < order and value + 1 >= rows[index + 1]:
            continue
        result.append(index)
    return result


def verify_tangent_and_young_lattice(max_order: int) -> None:
    """Check the exact tangent/raising identity and staircase bookkeeping."""

    for order in range(1, max_order + 1):
        staircase_size = order * (order + 1) // 2
        for rows in admissible_sets(order):
            base = f_polynomial(rows, 0, c)
            derivative = sp.diff(f_polynomial(rows), x).subs({x: 0, y: c})
            raised_sum = sp.Integer(0)
            for index in legal_raises(rows):
                raised = list(rows)
                raised[index] += 1
                raised_sum += (rows[index] + 1) * f_polynomial(tuple(raised), 0, c)

            right = (sum(rows) - order**2) * base + raised_sum
            require(
                sp.expand(c * derivative - right) == 0,
                f"tangent/raising identity changed at r={order}, S={rows}",
            )

            partition = tuple(
                rows[order - part] - (order - part)
                for part in range(1, order + 1)
            )
            require(
                all(
                    partition[index] >= partition[index + 1]
                    for index in range(order - 1)
                ),
                f"Young-lattice partition order changed at r={order}, S={rows}",
            )
            require(
                all(
                    0 <= partition[index] <= order - index
                    for index in range(order)
                ),
                f"Young-lattice staircase containment changed at r={order}, S={rows}",
            )
            require(
                staircase_size - sum(partition) == order**2 - sum(rows),
                f"Young-lattice deficit changed at r={order}, S={rows}",
            )
            for index in legal_raises(rows):
                content = rows[index] - order + 1
                require(
                    order + content == rows[index] + 1,
                    "Young-lattice content weight changed",
                )

    print(
        "C-156 tangent and Young-lattice identities calibrated through "
        f"r={max_order}"
    )


def verify_volterra_identity() -> None:
    """Check the exact monomial action behind the Volterra alternative."""

    positive_z = sp.symbols("positive_z", positive=True)
    for degree in range(7):
        monomial = positive_z ** (2 * degree)
        g = (
            positive_z * sp.diff(monomial, positive_z)
            + c * (1 - positive_z) * monomial
        )
        expected = positive_z ** (2 * degree) * (
            c + 2 * degree - c * positive_z
        )
        require(sp.expand(g - expected) == 0, "L_c monomial action changed")

        # The defining weighted integral of T_c L_c f is an exact derivative:
        # d/dz [z^c exp(-cz) f] = z^(c-1) exp(-cz) L_c f.
        weighted_primitive = (
            positive_z**c * sp.exp(-c * positive_z) * monomial
        )
        weighted_integrand = (
            positive_z ** (c - 1) * sp.exp(-c * positive_z) * g
        )
        require(
            sp.simplify(
                sp.diff(weighted_primitive, positive_z) - weighted_integrand
            )
            == 0,
            "Volterra weighted-primitive identity changed",
        )
        require(
            sp.expand(
                g
                + c * t * positive_z ** (2 * degree + 1)
                - (g + c * t * positive_z * monomial)
            )
            == 0,
            "Volterra perturbation identity changed",
        )

    print("C-156 Volterra monomial identity calibrated")


def verify_scoped_obstructions() -> None:
    """Reproduce CE-140's two smallest exact mechanism obstructions."""

    rows = (0, 1)
    u0 = sp.Matrix([choose(0, row) for row in rows])
    v0 = sp.Matrix([choose(0, row - 1) for row in rows])
    u1 = sp.Matrix([choose(2, row) for row in rows])
    v1 = sp.Matrix([choose(2, row - 1) for row in rows])
    require(sp.Matrix.hstack(v0, u1).det() == -1, "negative mixed gate changed")
    require(sp.Matrix.hstack(u0, v1).det() == 1, "positive mixed gate changed")
    polynomial = f_polynomial(rows)
    require(
        sp.expand(polynomial - 2 * (x**2 + x + y)) == 0,
        "rank-two global cancellation changed",
    )
    require(coefficient(polynomial, 1, 1) == 0, "rank-two xy cancellation changed")

    root_parameters = (sp.Rational(1, 10), sp.Rational(1, 10), sp.Integer(0))
    root_matrix = sp.Matrix(
        [
            [
                sp.expand((1 + z) ** (2 * column) * (z + root_parameters[column]))
                .coeff(z, row)
                for column in range(3)
            ]
            for row in (0, 1, 2)
        ]
    )
    require(
        root_matrix.det() == -sp.Rational(13, 100),
        "weak root-parameter counterexample changed",
    )

    print("CE-140 local-gate and weak root-parameter obstructions calibrated")


def weighted_pascal_matrix(n: int) -> sp.Matrix:
    """Return the prospective full weighted-Pascal matrix."""

    def entry(row: int, column: int) -> sp.Expr:
        if column == 0:
            return n + x if row == 0 else sp.Integer(0)
        return (
            (n - column + x) * choose(column - 1, row)
            + (n - column + y) * choose(column - 1, row - 1)
        )

    return sp.Matrix(n + 1, n + 1, entry)


def pascal_matrix(n: int) -> sp.Matrix:
    """Return the square Pascal coefficient matrix through degree ``n``."""

    return sp.Matrix(
        n + 1,
        n + 1,
        lambda row, column: choose(column, row),
    )


def weighted_pascal_bidiagonal(n: int) -> sp.Matrix:
    """Return the upper-bidiagonal factor in ``K^(n)=P^(n) B^(n)``."""

    matrix = sp.zeros(n + 1)
    matrix[0, 0] = n + x
    for column in range(1, n + 1):
        matrix[column, column] = n - column + y
        matrix[column - 1, column] = x - y
    return matrix


def rencontres_polynomial(
    order: int,
    x_value: sp.Expr = x,
    y_value: sp.Expr = y,
) -> sp.Expr:
    """Return the fixed-point/nontrivial-cycle polynomial ``R_order``."""

    return sp.expand(
        sum(
            sp.binomial(order, omitted)
            * (x_value - y_value) ** omitted
            * sp.rf(y_value, order - omitted)
            for omitted in range(order + 1)
        )
    )


def permutation_rencontres_polynomial(order: int) -> sp.Expr:
    """Enumerate the permutation interpretation of ``R_order``."""

    total = sp.Integer(0)
    for permutation in itertools.permutations(range(order)):
        seen: set[int] = set()
        fixed = 0
        cycles = 0
        for start in range(order):
            if start in seen:
                continue
            cycles += 1
            current = start
            length = 0
            while current not in seen:
                seen.add(current)
                length += 1
                current = permutation[current]
            if length == 1:
                fixed += 1
        total += x**fixed * y ** (cycles - fixed)
    return sp.expand(total)


def verify_weighted_pascal_closure_lemmas(max_n: int) -> None:
    """Calibrate C-157's exact factors and consecutive-run formulas."""

    for n in range(1, max_n + 1):
        matrix = weighted_pascal_matrix(n)
        pascal = pascal_matrix(n)
        bidiagonal = weighted_pascal_bidiagonal(n)
        require(
            matrix == pascal * bidiagonal,
            f"weighted-Pascal bidiagonal factorization changed at n={n}",
        )

        transpose = matrix.T
        for order in range(1, n + 1):
            right_rows = tuple(range(order))
            right_columns = tuple(range(n - order + 1, n + 1))
            right_minor = sp.expand(
                matrix.extract(right_rows, right_columns).det()
            )
            require(
                sp.expand(right_minor - rencontres_polynomial(order)) == 0,
                "rightmost rencontres minor changed at "
                    f"n={n}, order={order}",
                )

        for order in range(1, n + 2):
            for initial_row in range(n - order + 2):
                row_set = tuple(
                    range(initial_row, initial_row + order)
                )
                column_set = tuple(range(order))
                initial_minor = sp.expand(
                    transpose.extract(row_set, column_set).det()
                )
                if initial_row == 0:
                    expected_initial = (n + x) * sp.prod(
                        n - column + y
                        for column in range(1, order)
                    )
                else:
                    shift = n - initial_row - order + 1
                    expected_initial = rencontres_polynomial(
                        order,
                        x + shift,
                        y + shift,
                    )
                require(
                    sp.expand(initial_minor - expected_initial) == 0,
                    "Neville initial-minor formula changed at "
                    f"n={n}, i={initial_row}, order={order}",
                )

        for first_column in range(n + 1):
            for last_column in range(first_column, n + 1):
                order = last_column - first_column + 1
                columns = tuple(range(first_column, last_column + 1))
                for rows in itertools.combinations(range(n + 1), order):
                    determinant = sp.expand(
                        matrix.extract(rows, columns).det()
                    )
                    if first_column == 0:
                        pascal_minor = pascal.extract(rows, columns).det()
                        expected = (
                            pascal_minor
                            * (n + x)
                            * sp.prod(
                                n - column + y
                                for column in range(1, last_column + 1)
                            )
                        )
                        require(
                            sp.expand(determinant - expected) == 0,
                            "column-zero run formula changed at "
                            f"n={n}, rows={rows}, columns={columns}",
                        )
                        continue

                    extended_columns = tuple(
                        range(first_column - 1, last_column + 1)
                    )
                    deltas = []
                    for omitted in range(order + 1):
                        selected = (
                            extended_columns[:omitted]
                            + extended_columns[omitted + 1 :]
                        )
                        deltas.append(pascal.extract(rows, selected).det())

                    run_base = y + n - last_column
                    omission_expansion = sp.expand(
                        sum(
                            deltas[omitted]
                            * (x - y) ** omitted
                            * sp.rf(run_base, order - omitted)
                            for omitted in range(order + 1)
                        )
                    )
                    require(
                        sp.expand(determinant - omission_expansion) == 0,
                        "consecutive-run omission formula changed at "
                        f"n={n}, rows={rows}, columns={columns}",
                    )

                    binomial_coefficients = [sp.Integer(0)] * (order + 1)
                    for index in range(order, -1, -1):
                        binomial_coefficients[index] = sp.expand(
                            deltas[index]
                            - sum(
                                binomial_coefficients[higher]
                                * sp.binomial(higher, index)
                                for higher in range(index + 1, order + 1)
                            )
                        )
                        require(
                            bool(binomial_coefficients[index] >= 0),
                            "bounded Pascal binomial inversion lost "
                            f"nonnegativity at n={n}, rows={rows}, "
                            f"columns={columns}, index={index}",
                        )

                    regrouped = sp.expand(
                        sum(
                            binomial_coefficients[index]
                            * sp.rf(run_base, order - index)
                            * sum(
                                sp.binomial(index, omitted)
                                * (x - y) ** omitted
                                * sp.rf(
                                    y + n - first_column + 1 - index,
                                    index - omitted,
                                )
                                for omitted in range(index + 1)
                            )
                            for index in range(order + 1)
                        )
                    )
                    require(
                        sp.expand(determinant - regrouped) == 0,
                        "consecutive-run positive regrouping changed at "
                        f"n={n}, rows={rows}, columns={columns}",
                    )
                    polynomial = sp.Poly(determinant, x, y)
                    require(
                        all(value >= 0 for _, value in polynomial.terms()),
                        "consecutive-run coefficient positivity changed at "
                        f"n={n}, rows={rows}, columns={columns}",
                    )

    for order in range(max_n + 2):
        direct = rencontres_polynomial(order)
        enumerated = permutation_rencontres_polynomial(order)
        require(
            sp.expand(direct - enumerated) == 0,
            f"rencontres permutation interpretation changed at order={order}",
        )
        require(
            all(value >= 0 for _, value in sp.Poly(direct, x, y).terms()),
            f"rencontres coefficient positivity changed at order={order}",
        )

    print(
        "C-157 weighted-Pascal factorization, Neville initial minors, "
        "rencontres boundary, and consecutive-column theorem calibrated "
        f"through n={max_n}"
    )


def verify_product_binomial_tensor_observation() -> None:
    """Reproduce the failed product-binomial run tensorization."""

    n = 3
    rows = (0, 1)
    columns = (1, 3)
    pascal = pascal_matrix(n)
    omission_array = (
        pascal.extract(rows, (0, 2)).det(),
        pascal.extract(rows, (1, 2)).det(),
        pascal.extract(rows, (0, 3)).det(),
        pascal.extract(rows, (1, 3)).det(),
    )
    require(
        omission_array == (2, 1, 3, 2),
        "separated-run Pascal omission array changed",
    )
    delta_00, delta_01, delta_10, delta_11 = omission_array
    c_11 = delta_11
    c_10 = delta_10 - c_11
    c_01 = delta_01 - c_11
    c_00 = delta_00 - c_10 - c_01 - c_11
    tensor_binomial_inversion = (c_00, c_01, c_10, c_11)
    require(
        tensor_binomial_inversion == (0, -1, 1, 2),
        "separated-run negative tensor coefficient changed",
    )
    determinant = sp.expand(
        weighted_pascal_matrix(n).extract(rows, columns).det()
    )
    expected = 2 * x**2 + 2 * x + 2 * y
    require(
        sp.expand(determinant - expected) == 0,
        "positive complete separated-run minor changed",
    )

    print(
        "Separated-run product-binomial tensorization observation calibrated; "
        "no broader mechanism gate inferred"
    )


def verify_weighted_pascal_diagnostics(max_n: int) -> None:
    """Check every finite minor of the stronger candidate through ``max_n``."""

    observed_counts = []
    for n in range(1, max_n + 1):
        matrix = weighted_pascal_matrix(n)
        checked = 0
        for size in range(1, n + 2):
            for row_set in itertools.combinations(range(n + 1), size):
                for column_set in itertools.combinations(range(n + 1), size):
                    minor = sp.Poly(
                        sp.expand(matrix.extract(row_set, column_set).det()),
                        x,
                        y,
                    )
                    require(
                        all(value >= 0 for _, value in minor.terms()),
                        "weighted-Pascal finite diagnostic found a negative "
                        f"coefficient at n={n}, rows={row_set}, cols={column_set}",
                    )
                    checked += 1
        expected_count = math.comb(2 * n + 2, n + 1) - 1
        require(
            checked == expected_count,
            f"weighted-Pascal minor count changed at n={n}",
        )
        observed_counts.append(checked)

    print(
        "C-156 weighted-Pascal candidate has coefficientwise nonnegative "
        f"minors through n={max_n}: {observed_counts}; "
        "arbitrary-gapped coefficientwise all-size theorem unproved"
    )


def affine_shift_add(
    target: dict[tuple[int, int], int],
    source: dict[tuple[int, int], int],
    scalar: int,
    x_shift: int,
    y_shift: int,
) -> None:
    """Accumulate one integer-affine polynomial multiple."""

    if scalar == 0:
        return
    for (x_degree, y_degree), value in source.items():
        key = (x_degree + x_shift, y_degree + y_shift)
        target[key] = target.get(key, 0) + scalar * value


def sparse_weighted_pascal_minor(
    n: int,
    rows: tuple[int, ...],
    columns: tuple[int, ...],
) -> dict[tuple[int, int], int]:
    """Return one exact determinant as a sparse integer polynomial."""

    order = len(rows)
    states: dict[int, dict[tuple[int, int], int]] = {0: {(0, 0): 1}}
    for row in rows:
        next_states: dict[int, dict[tuple[int, int], int]] = {}
        for mask, polynomial in states.items():
            for position, column in enumerate(columns):
                if mask & (1 << position) or row > column:
                    continue
                if column == 0:
                    constant_part, x_part, y_part = n, 1, 0
                else:
                    constant_part = (n - column) * math.comb(column, row)
                    x_part = (
                        math.comb(column - 1, row)
                        if row <= column - 1
                        else 0
                    )
                    y_part = (
                        math.comb(column - 1, row - 1)
                        if 1 <= row <= column
                        else 0
                    )
                sign = (
                    -1
                    if ((mask >> (position + 1)).bit_count() & 1)
                    else 1
                )
                new_mask = mask | (1 << position)
                destination = next_states.setdefault(new_mask, {})
                affine_shift_add(
                    destination,
                    polynomial,
                    sign * constant_part,
                    0,
                    0,
                )
                affine_shift_add(
                    destination,
                    polynomial,
                    sign * x_part,
                    1,
                    0,
                )
                affine_shift_add(
                    destination,
                    polynomial,
                    sign * y_part,
                    0,
                    1,
                )
        states = next_states
    return states.get((1 << order) - 1, {})


def verify_strict_weighted_pascal_n10_diagnostic() -> None:
    """Check every irreducible support pattern at ``n=10`` exactly."""

    n = 10
    universe = range(n + 1)
    counts = []
    for order in range(1, n + 1):
        checked = 0
        for rows in itertools.combinations(universe, order):
            for columns in itertools.combinations(universe, order):
                if not all(row < column for row, column in zip(rows, columns)):
                    continue
                polynomial = sparse_weighted_pascal_minor(
                    n,
                    rows,
                    columns,
                )
                require(
                    all(value >= 0 for value in polynomial.values()),
                    "strict weighted-Pascal diagnostic found a negative "
                    f"coefficient at n={n}, rows={rows}, columns={columns}",
                )
                checked += 1
        counts.append(checked)

    require(
        tuple(counts) == EXPECTED_STRICT_WEIGHTED_PASCAL_N10_BY_ORDER,
        "strict weighted-Pascal n=10 count changed",
    )
    print(
        "Weighted-Pascal strict irreducible n=10 diagnostic checked "
        f"{sum(counts)} minors by order {counts}; "
        "arbitrary-gapped coefficientwise all-size theorem unproved"
    )


def original_rows_are_admissible(rows: tuple[int, ...]) -> bool:
    """Return whether an original C-155 row set survives staircase pruning."""

    return all(value >= 2 * index for index, value in enumerate(rows))


def scaled_derivative_minors(
    order: int,
) -> dict[tuple[int, ...], tuple[list[int], list[int]]]:
    """Compute every positively scaled C-155 derivative by exterior recurrence."""

    n = 2 * order - 1
    universe = range(2 * order)
    old: dict[tuple[int, ...], tuple[list[int], list[int]]] = {
        (): ([1], [0])
    }

    for column in range(order):
        q = 2 * column
        choose_q = math.comb(n, q)
        choose_q1 = math.comb(n, q + 1)
        new: dict[tuple[int, ...], tuple[list[int], list[int]]] = {}

        for row_set in itertools.combinations(universe, column + 1):
            if not original_rows_are_admissible(row_set):
                continue

            base = [0] * (column + 2)
            derivative = [0] * (column + 2)
            for position, row in enumerate(row_set):
                previous_rows = row_set[:position] + row_set[position + 1 :]
                previous = old.get(previous_rows)
                if previous is None:
                    continue
                previous_base, previous_derivative = previous

                even = math.comb(row, q) if row >= q else 0
                odd = math.comb(row, q + 1) if row >= q + 1 else 0
                constant_part = q * even * choose_q1
                c_part = even * choose_q1 - odd * choose_q
                t_c_part = odd * choose_q
                sign = -1 if ((position + column) & 1) else 1

                for degree, value in enumerate(previous_base):
                    base[degree] += sign * constant_part * value
                    base[degree + 1] += sign * c_part * value
                    derivative[degree + 1] += sign * t_c_part * value
                for degree, value in enumerate(previous_derivative):
                    derivative[degree] += sign * constant_part * value
                    derivative[degree + 1] += sign * c_part * value

            new[row_set] = (base, derivative)
        old = new

    return old


def descending_coefficients(ascending: list[int]) -> list[int]:
    """Trim only high-degree zeros and return descending coefficients."""

    coefficients = list(ascending)
    while len(coefficients) > 1 and coefficients[-1] == 0:
        coefficients.pop()
    return list(reversed(coefficients))


def original_rank_payload_line(
    rows: tuple[int, ...], coefficients: list[int]
) -> bytes:
    """Return the historical byte-exact rank payload record."""

    return (
        str(rows) + "|" + ",".join(map(str, coefficients)) + "\n"
    ).encode("utf-8")


def verify_exhaustive_original_diagnostics() -> None:
    """Reproduce every scaled derivative polynomial and its audit fingerprints."""

    rank_hashes: dict[int, str] = {}
    for order in range(6, 12):
        output = scaled_derivative_minors(order)
        digest = hashlib.sha256()
        zero_rows = []
        for rows in sorted(output):
            coefficients = descending_coefficients(output[rows][1])
            require(
                all(value >= 0 for value in coefficients),
                f"negative original derivative diagnostic at r={order}, I={rows}",
            )
            if all(value == 0 for value in coefficients):
                zero_rows.append(rows)
            digest.update(original_rank_payload_line(rows, coefficients))

        rank_hash = digest.hexdigest()
        require(
            len(output) == EXPECTED_ORIGINAL_COUNTS[order],
            f"original derivative count changed at r={order}",
        )
        require(
            zero_rows == [tuple(2 * index for index in range(order))],
            f"original derivative zero set changed at r={order}",
        )
        require(
            rank_hash == EXPECTED_ORIGINAL_HASHES[order],
            f"original derivative payload hash changed at r={order}",
        )
        rank_hashes[order] = rank_hash
        print(
            f"C-156 exhaustive original derivative diagnostic r={order}: "
            f"{len(output)} sets, sha256={rank_hash}"
        )

    meta_payload = "".join(
        f"{order}:{rank_hashes[order]}\n" for order in range(6, 12)
    ).encode("utf-8")
    meta_hash = hashlib.sha256(meta_payload).hexdigest()
    require(
        meta_hash == EXPECTED_ORIGINAL_META_HASH,
        "original derivative meta-payload hash changed",
    )
    print(f"C-156 original derivative meta sha256={meta_hash}")


def main(
    *,
    extended: bool = False,
    exhaustive_original: bool = False,
    exhaustive_weighted_pascal: bool = False,
) -> None:
    """Run all bounded post-C-155 checks."""

    verify_common_coordinate_reduction()
    verify_rank_two_list_and_endpoints(6 if extended else 5)
    verify_tangent_and_young_lattice(5 if extended else 4)
    verify_volterra_identity()
    verify_scoped_obstructions()
    verify_weighted_pascal_closure_lemmas(6 if extended else 5)
    verify_product_binomial_tensor_observation()
    verify_weighted_pascal_diagnostics(6 if extended else 5)
    if exhaustive_original:
        verify_exhaustive_original_diagnostics()
    if exhaustive_weighted_pascal:
        verify_strict_weighted_pascal_n10_diagnostic()
    print(
        "Post-C-155 weighted-Pascal closure checks passed; arbitrary-gapped "
        "coefficientwise total nonnegativity, the all-r C-155 family, the "
        "radial sign, orbital verdict, Hankel ladders, Stieltjes bridge, and "
        "RH remain unproved."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--extended",
        action="store_true",
        help="include the n=6 full-minor and r=5 tangent diagnostics",
    )
    parser.add_argument(
        "--exhaustive-original",
        action="store_true",
        help="reproduce every scaled C-155 derivative polynomial for r=6,...,11",
    )
    parser.add_argument(
        "--exhaustive-weighted-pascal",
        action="store_true",
        help=(
            "check all 58,785 strict irreducible weighted-Pascal minors "
            "at n=10"
        ),
    )
    arguments = parser.parse_args()
    main(
        extended=arguments.extended,
        exhaustive_original=arguments.exhaustive_original,
        exhaustive_weighted_pascal=arguments.exhaustive_weighted_pascal,
    )
