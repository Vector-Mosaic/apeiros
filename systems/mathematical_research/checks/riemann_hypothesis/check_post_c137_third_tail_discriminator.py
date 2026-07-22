"""Rigorous discriminator for the complete third-tail ninth Wronskian.

For ``Q = pi exp(4 x_Q)`` and the canonical positive normalization ``B(Q)``, the
derivative sequence is

    (T_3, -T_2, T_1, -S_0, ..., -S_13).

Consequently its 9-by-9 Hankel determinant is

    F_9^(3)(Q) = B(Q)^(-9) W_9[Psi_3](x_Q).

This checker evaluates the logarithmic-square incomplete-gamma formula for
``T_3`` with directed Arb remainders, retains eight theta components
explicitly, and encloses every component beginning at ``n=9``.  Arb LU and a
division-free subset dynamic program independently certify positive values on
both sides of a strictly negative value at ``Q=4``.  Thus only the literal
complete-third-tail ``RR9`` continuation is excluded.  Nothing here determines
``D(k,9)``, a later iterated tail, an all-order coefficient theorem, either
Hankel ladder, the Stieltjes bridge, or RH.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from flint import arb, arb_mat, ctx

import check_post_c136_order_nine_discriminator as c137


MINIMUM_DPS = 300
if ctx.dps < MINIMUM_DPS:
    ctx.dps = MINIMUM_DPS

ORDER = 9
EXPLICIT_COMPONENT_END = 8
MAXIMUM_SIGMA_ORDER = 13

SOURCE_HASHES = {
    "check_post_c136_order_nine_discriminator.py":
        "35e9f2f4b284005ce7e88caf61159d0014a4867cac8a28af62d9a0c7ecc8379e",
}


def require(condition: bool, message: str) -> None:
    """Enforce a certificate gate even under ``python -O``."""

    if not condition:
        raise RuntimeError(message)


def verify_source_hashes() -> None:
    """Pin the complete prior analytic ledger used by this certificate."""

    root = Path(__file__).resolve().parent
    for name, expected in SOURCE_HASHES.items():
        actual = hashlib.sha256((root / name).read_bytes()).hexdigest()
        require(actual == expected, f"source hash changed: {name}")
    c137.verify_source_hashes()


def quarter_trigamma(numerator: int) -> arb:
    """Return trigamma at 5/4 or 9/4 using the Catalan identities."""

    # psi_1(1/4) = pi^2 + 8 G and psi_1(z+1) = psi_1(z) - z^-2.
    value = arb.pi() ** 2 + 8 * arb.const_catalan() - 16
    if numerator == 5:
        return value
    if numerator == 9:
        return value - arb(16) / 25
    raise ValueError(f"unsupported quarter trigamma numerator: {numerator}")


def logarithmic_square_gamma_tail(
    numerator: int,
    z: arb,
    terms: int,
) -> arb:
    """Enclose integral_z^inf exp(-y)y^(a-1)log(y/z)^2 dy.

    Here ``a=numerator/4`` is either 5/4 or 9/4.  Differentiating the
    everywhere-convergent lower-incomplete-gamma series twice gives

      Gamma(a)[(psi(a)-log z)^2 + psi_1(a)]
        - 2 z^a sum_{k>=0} (-z)^k / (k! (a+k)^3).

    Once the displayed absolute term ratio is below one, a geometric majorant
    encloses the entire omitted alternating tail without using its sign.  For
    ``a=5/4`` and ``a=9/4``, direct rational comparison shows that
    ``z/(k+1)*((a+k)/(a+k+1))^3`` is strictly decreasing in ``k>=0``; hence the
    first omitted ratio bounds every later ratio.
    """

    require(numerator in (5, 9), "unsupported log-square gamma parameter")
    require(z.lower() > 0, "log-square gamma argument is not positive")
    require(terms > 0, "log-square gamma truncation is empty")

    parameter = arb(numerator) / 4
    term = arb(1) / parameter**3
    series = term
    for index in range(1, terms):
        term *= (
            -z
            / index
            * ((parameter + index - 1) / (parameter + index)) ** 3
        )
        series += term

    omitted = (
        term
        * (-z / terms)
        * ((parameter + terms - 1) / (parameter + terms)) ** 3
    )
    ratio = (
        z.upper()
        / (terms + 1)
        * ((parameter + terms) / (parameter + terms + 1)) ** 3
    )
    require(ratio.upper() < 1, "log-square gamma absolute tail is not decreasing")
    geometric_tail = abs(omitted).upper() / (1 - ratio.upper())

    complete = parameter.gamma() * (
        (parameter.digamma() - z.log()) ** 2
        + quarter_trigamma(numerator)
    )
    scale = 2 * z**parameter
    return (
        complete
        - scale * series
        + c137.symmetric_error(scale.upper() * geometric_tail)
    )


def third_tail_component(z: arb) -> arb:
    """Enclose the normalized one-component third tail ``T_3(z)``."""

    # The surplus is intentionally generous.  The ratio gate in
    # logarithmic_square_gamma_tail, rather than this heuristic, proves the
    # omitted-series bound.  At the largest explicit argument Q=17/4, n=8,
    # this leaves far more than the 300-digit cancellation budget required.
    # This is a finite-point evaluator, not a uniform all-Q routine: precision
    # and term count must scale with z because the exact series has exp(z)-scale
    # cancellation.  Omitted large theta indices use complete_t3's analytic
    # bound instead of this series.
    terms = max(600, 4 * int(float(z.upper())) + 600)
    numerator = 2 * logarithmic_square_gamma_tail(9, z, terms)
    numerator -= 3 * logarithmic_square_gamma_tail(5, z, terms)
    value = z.exp() * numerator / (128 * z ** (arb(5) / 4))
    require(value.lower() > 0, "third-tail component enclosure is not positive")
    return value


def complete_t3(q: arb) -> arb:
    """Enclose complete ``T_3(Q)``, including every theta component."""

    value = sum(
        (
            c137.source_weight(component, q)
            * third_tail_component(arb(component * component) * q)
            for component in range(1, EXPLICIT_COMPONENT_END + 1)
        ),
        arb(0),
    )

    # If b_z(r)=B(z exp(4r))/B(z), then
    # b_z(r) <= exp(-(4z-5)r).  Since 0<T_1<1/2, two integrations give
    # 0<T_3(z)<1/[2(4z-5)^2].  Apply the largest such factor at n=9 to the
    # complete Gaussian weight tail.
    first = EXPLICIT_COMPONENT_END + 1
    denominator = 2 * (4 * first * first * q.lower() - 5) ** 2
    tail = c137.gaussian_weight_tail(q, first) / denominator
    result = value + c137.symmetric_error(tail)
    require(result.lower() > 0, "complete T_3 enclosure is not positive")
    return result


def normalized_wronskian(q: arb) -> tuple[arb, arb]:
    """Return complete ``F_9^(3)(Q)`` by two determinant algorithms."""

    sequence = [complete_t3(q), -c137.complete_t2(q), c137.complete_t1(q)]
    sequence.extend(
        -c137.complete_sigma(q, degree)
        for degree in range(MAXIMUM_SIGMA_ORDER + 1)
    )
    require(len(sequence) == 2 * ORDER - 1, "order-nine sequence length changed")
    matrix = [
        [sequence[row + column] for column in range(ORDER)]
        for row in range(ORDER)
    ]
    direct = arb_mat(
        ORDER,
        ORDER,
        [entry for row in matrix for entry in row],
    ).det()
    subset = c137.subset_determinant(matrix)
    require((direct - subset).contains(0), "determinant routes do not overlap")
    return direct, subset


def main() -> None:
    """Run the complete third-tail order-nine sign-change certificate."""

    if ctx.dps < MINIMUM_DPS:
        ctx.dps = MINIMUM_DPS
    verify_source_hashes()
    require(c137.jp.epsilon(ORDER) == 1, "epsilon_9 orientation changed")
    require(
        len(c137.P_COEFFICIENTS) > MAXIMUM_SIGMA_ORDER,
        "P_0 through P_13 are unavailable",
    )

    points = (
        ("left", arb(7) / 2, 1),
        ("near_left", arb(62) / 17, 1),
        ("first_clean_negative", arb(73) / 20, -1),
        ("clean_negative", arb(4), -1),
        ("right", arb(17) / 4, 1),
    )
    for label, q, sign in points:
        direct, subset = normalized_wronskian(q)
        if sign > 0:
            require(direct.lower() > 0, f"{label}: direct sign is not positive")
            require(subset.lower() > 0, f"{label}: subset sign is not positive")
        else:
            require(direct.upper() < 0, f"{label}: direct sign is not negative")
            require(subset.upper() < 0, f"{label}: subset sign is not negative")
        print(f"{label} Q={q}: direct={direct}; subset={subset}")

    print(
        "PASS: complete third-tail F_9 changes sign; literal K_3 in RR9 is "
        "excluded. No D(k,9), later-tail, all-order, Hankel, Stieltjes, or RH "
        "conclusion is licensed."
    )


if __name__ == "__main__":
    main()
