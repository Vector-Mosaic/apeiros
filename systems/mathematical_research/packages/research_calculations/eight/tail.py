"""Certified alternate tail using exact Euler recurrences at 2, 3 and 5."""

from __future__ import annotations

from native import Curve, SCALE, direct, require


def local_factor(curve: Curve, p: int):
    """Upper bounds for sum |a_{p^i}| p^{-3i/2} and sum |a_{p^i}| p^{-i}."""
    from flint import arb
    x = arb(p)
    root = x.sqrt()
    ap = direct(curve.model, p)
    if curve.conductor % p == 0:
        # The bad Euler factor is linear, including the additive case.
        require(abs(ap) <= 1, "invalid local factor")
        return 1/(1 - abs(ap)/(x*root)), 1/(1 - abs(ap)/x)

    depth = 32
    values = [1, ap]
    for _ in range(2, depth+1):
        values.append(ap * values[-1] - p * values[-2])
    def factor(weight, ratio):
        partial = sum((abs(a) * weight**i for i, a in enumerate(values)), arb(0))
        # Beyond the exact terms use |a_{p^i}| <= (i+1)p^(i/2).
        remainder = ratio**(depth+1)*((depth+2) - (depth+1)*ratio)/(1-ratio)**2
        return partial + remainder
    return factor(1/(x*root), 1/x), factor(1/x, 1/root)


def wheel_bound(curve: Curve) -> int:
    """Upper numerator over 2^192 for sum_{n>T} |a_n| 2E_1(cn)/n.

    Use in the driver before parallel phases. The caller compares this
    bound with the unrestricted divisor bound, also on the same scale.
    """
    from flint import arb, ctx
    with ctx.workprec(224):
        n = arb(curve.T)
        smooth_r = arb(1)
        smooth_v = arb(1)
        for p in [2, 3, 5]:
            r, v = local_factor(curve, p)
            smooth_r *= r
            smooth_v *= v

        # For x real the 30-wheel count A(x) has
        # |A(x)-rho*x| <= delta (check the eight jumps in one period).
        rho = arb(4)/15
        delta = arb(14)/15
        discrepancy = 2*delta
        # S_j=sum |a_n|/sqrt(n) for T < n <= T+j is bounded by A+Bj+Cj^2.
        # The README derives these coefficients from coprime divisor pairs.
        a = 2 * discrepancy * n.sqrt() * smooth_v
        b = (2*rho*(rho+delta) + rho*rho*n.log()) * smooth_r + discrepancy * smooth_v/n.sqrt()
        c = rho*rho*smooth_r/n
        rate = 2 * arb.pi()/arb(curve.conductor).sqrt()
        q = (-rate).exp()
        d = 1 - q
        require(d > 0, "insufficient wheel precision")
        weighted = a*q + b*q/d + c*q*(1+q)/(d*d)
        bound = 2 * (-rate*n).exp() * weighted / (rate*n*n.sqrt())
        require(bound.is_finite() and bound > 0, "invalid wheel bound")
        return int((bound * SCALE).upper().ceil().unique_fmpz())
