"""Interval origin certificate and diagnostics for the post-C-58 pass.

Only the explicit first-component plus tail enclosure for phi second at zero
is an interval certificate.  Every cross-horizon value is non-interval
diagnostic evidence and licenses no all-order theta inequality, operator sign,
T-001, Stieltjes, or RH conclusion.
"""

from __future__ import annotations

import mpmath as mp


mp.mp.dps = 50
mp.iv.dps = 50


def phi_jet(t: mp.mpf, nmax: int = 4) -> tuple[mp.mpf, mp.mpf, mp.mpf]:
    """Return phi, phi prime, and phi second from differentiated summands."""
    values = [mp.mpf("0"), mp.mpf("0"), mp.mpf("0")]
    for n in range(1, nmax + 1):
        q = mp.pi * n**2 * mp.exp(2 * t)
        a = 4 * mp.pi**2 * n**4 * mp.exp(mp.mpf("4.5") * t)
        b = -6 * mp.pi * n**2 * mp.exp(mp.mpf("2.5") * t)
        decay = mp.exp(-q)
        values[0] += (a + b) * decay
        values[1] += (
            mp.mpf("4.5") * a + mp.mpf("2.5") * b - 2 * q * (a + b)
        ) * decay
        values[2] += (
            mp.mpf("20.25") * a
            + mp.mpf("6.25") * b
            - 22 * q * a
            - 14 * q * b
            + 4 * q**2 * (a + b)
        ) * decay
    return values[0], values[1], values[2]


def u_bb(u: mp.mpf, boundary: mp.mpf, nmax: int) -> mp.mpf:
    x = (u + boundary) / 2
    y = (u - boundary) / 2
    phi_x, phi_x_prime, phi_x_second = phi_jet(x, nmax=nmax)
    phi_y, phi_y_prime, phi_y_second = phi_jet(y, nmax=nmax)
    return (
        phi_x_second * phi_y
        - 2 * phi_x_prime * phi_y_prime
        + phi_x * phi_y_second
    ) / 4


def m_bb(
    a: mp.mpf,
    boundary: mp.mpf,
    method: str,
    *,
    nmax: int,
    reach: mp.mpf,
) -> mp.mpf:
    # The exchanged sheet may have a < boundary.  The direct even theta series
    # remains legal on this bounded strip.  Both the component cutoff and upper
    # endpoint are convergence-tested below, but remain diagnostic truncations.
    breaks = [
        a,
        a + mp.mpf("0.25"),
        a + mp.mpf("0.75"),
        a + mp.mpf("1.5"),
        a + reach,
    ]
    integrand = lambda u: u * u_bb(u, boundary, nmax)
    if method == "tanh-sinh":
        return mp.quadts(integrand, breaks, maxdegree=6)
    if method == "gauss-legendre":
        return mp.quadgl(integrand, breaks, maxdegree=6)
    raise ValueError(f"unknown quadrature method: {method}")


def c_minus(
    x: mp.mpf,
    y: mp.mpf,
    method: str,
    *,
    nmax: int,
    reach: mp.mpf,
) -> mp.mpf:
    s = x + y
    delta = x - y
    return m_bb(s, delta, method, nmax=nmax, reach=reach) - m_bb(
        delta, s, method, nmax=nmax, reach=reach
    )


def _agree(label: str, first: mp.mpf, second: mp.mpf) -> None:
    scale = max(abs(first), abs(second), mp.mpf("1e-40"))
    tolerance = mp.mpf("1e-12") * scale
    if abs(first - second) > tolerance:
        raise AssertionError(
            f"{label} quadratures disagree: {mp.nstr(first, 20)} vs "
            f"{mp.nstr(second, 20)}"
        )
    print(f"{label}, tanh-sinh     = {mp.nstr(first, 20)}")
    print(f"{label}, Gauss-Legendre = {mp.nstr(second, 20)}")


def _converged(label: str, base: mp.mpf, refined: mp.mpf) -> None:
    scale = max(abs(base), abs(refined), mp.mpf("1e-40"))
    tolerance = mp.mpf("1e-10") * scale
    if abs(base - refined) > tolerance:
        raise AssertionError(
            f"{label} truncation did not stabilize: {mp.nstr(base, 20)} vs "
            f"{mp.nstr(refined, 20)}"
        )
    print(f"{label}, refined       = {mp.nstr(refined, 20)}")


def certify_origin_second_derivative() -> None:
    """Certify the first negative component dominates the absolute tail."""
    iv = mp.iv
    q = iv.pi
    polynomial = 16 * q**4 - 112 * q**3 + 165 * q**2 - iv.mpf(75) * q / 2
    first_component = polynomial * iv.exp(-q)
    ratio = (iv.mpf(3) / 2) ** 8 * iv.exp(-5 * q)
    tail_bound = (
        27 * q**4 * 2**8 * iv.exp(-4 * q) / (1 - ratio)
    )
    upper_bound = first_component + tail_bound
    if not 4 * q > 12:
        raise AssertionError("interval proof did not certify 4 pi > 12")
    if not ratio < 1:
        raise AssertionError("interval proof did not certify geometric ratio < 1")
    if not upper_bound < 0:
        raise AssertionError(
            f"origin tail enclosure did not stay negative: {upper_bound}"
        )
    print("phi''(0) certified upper bound =", upper_bound)


def main() -> None:
    certify_origin_second_derivative()

    phi_0, _, phi_second_0 = phi_jet(mp.mpf("0"), nmax=8)
    origin = phi_0 * phi_second_0 / 2
    if not origin < 0:
        raise AssertionError("actual-theta origin curvature was not negative")
    print("phi(0) diagnostic    =", mp.nstr(phi_0, 20))
    print("phi''(0) diagnostic  =", mp.nstr(phi_second_0, 20))
    print("U_BB(0,0) diagnostic =", mp.nstr(origin, 20))

    primary = {"nmax": 6, "reach": mp.mpf("4")}
    refined = {"nmax": 8, "reach": mp.mpf("5")}
    near_ts = c_minus(
        mp.mpf("0.2"), mp.mpf("0.1"), "tanh-sinh", **primary
    )
    near_gl = c_minus(
        mp.mpf("0.2"), mp.mpf("0.1"), "gauss-legendre", **primary
    )
    near_refined = c_minus(
        mp.mpf("0.2"), mp.mpf("0.1"), "tanh-sinh", **refined
    )
    _agree("C_minus(0.2,0.1)", near_ts, near_gl)
    _converged("C_minus(0.2,0.1)", near_ts, near_refined)
    if not near_refined < 0:
        raise AssertionError("near-origin C-minus diagnostic did not stay negative")

    far_ts = c_minus(
        mp.mpf("1.5"), mp.mpf("0.1"), "tanh-sinh", **primary
    )
    far_gl = c_minus(
        mp.mpf("1.5"), mp.mpf("0.1"), "gauss-legendre", **primary
    )
    far_refined = c_minus(
        mp.mpf("1.5"), mp.mpf("0.1"), "tanh-sinh", **refined
    )
    _agree("C_minus(1.5,0.1)", far_ts, far_gl)
    _converged("C_minus(1.5,0.1)", far_ts, far_refined)
    if not far_refined > 0:
        raise AssertionError("separated C-minus diagnostic did not turn positive")

    print("INTERVAL CERTIFICATE ONLY AT ORIGIN; CROSS-HORIZON VALUES DIAGNOSTIC.")


if __name__ == "__main__":
    main()
