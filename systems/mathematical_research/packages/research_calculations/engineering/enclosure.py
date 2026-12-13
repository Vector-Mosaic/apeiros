"""Adaptive ball arithmetic and reusable Taylor bounds for workspace programs."""

from __future__ import annotations

from dataclasses import dataclass

from flint import acb, acb_poly, acb_series, arb, arb_poly, arb_series, ctx


def _parts(value):
    if isinstance(value, arb):
        return (value,)
    if isinstance(value, acb):
        return value.real, value.imag
    raise TypeError("expected an arb or acb enclosure")


def dyadics(value):
    """Exact ((midpoint, radius), ...) in real, imaginary order, each as m * 2**e."""
    parts = _parts(value)
    if not value.is_finite():
        raise ValueError("a nonfinite ball has no finite dyadic enclosure")
    return tuple((tuple(map(int, part.mid().man_exp())), tuple(map(int, part.rad().man_exp())))
                 for part in parts)


@dataclass(frozen=True)
class Result:
    status: str
    bits: int
    value: arb | acb


def refine(expression, *, start_bits=96, max_bits=1536, abs_bits=None) -> Result:
    """Rebuild at increasing precision until the real sign or requested radius settles.

    With abs_bits, require each component's radius <= 2**(-abs_bits).
    Otherwise report positive, negative or exact zero. An unresolved finite
    ball is inconclusive. Nonfinite results are retried, exceptions propagate.
    """
    if type(start_bits) is not int or type(max_bits) is not int or not 2 <= start_bits <= max_bits:
        raise ValueError("expected integer precisions 2 <= start_bits <= max_bits")
    if abs_bits is not None and (type(abs_bits) is not int or abs_bits < 0):
        raise ValueError("abs_bits must be a nonnegative integer")
    bits = start_bits
    while True:
        with ctx.workprec(bits):
            value = expression()
            parts = _parts(value)
            if abs_bits is None and isinstance(value, acb):
                raise TypeError("select a real quantity for sign or supply abs_bits")
            if value.is_finite():
                if abs_bits is not None:
                    tolerance = arb((1, -abs_bits))
                    if all(part.rad() <= tolerance for part in parts):
                        return Result("enclosed", bits, value)
                elif value.is_zero():
                    return Result("zero", bits, value)
                elif value > 0:
                    return Result("positive", bits, value)
                elif value < 0:
                    return Result("negative", bits, value)
            if bits == max_bits:
                return Result("inconclusive" if value.is_finite() else "nonfinite", bits, value)
        bits = min(bits * 2, max_bits)


def jet(expression, center, order: int) -> tuple:
    """Enclose f^(k)(center) / k! through order, for a series-compatible f."""
    if type(order) is not int or order < 0:
        raise ValueError("order must be a nonnegative integer")
    _parts(center)
    if not center.is_finite():
        raise ValueError("expected a finite center")
    series = arb_series if isinstance(center, arb) else acb_series
    previous = ctx.cap
    try:
        ctx.cap = order + 1
        result = expression(series([center, 1]))
        if not isinstance(result, series) or result.prec <= order:
            raise ValueError("expression must return the same series type through the requested order")
        coefficients = tuple(result[k] for k in range(order + 1))
        if any(not a.is_finite() for a in coefficients):
            raise ArithmeticError("nonfinite Taylor coefficient, check the domain and precision")
        return coefficients
    finally:
        ctx.cap = previous


class Taylor:
    """Bound f(center + h) over a real interval or complex rectangle of offsets.

    The caller must establish sufficient smoothness on the whole translated
    domain and use a series extension valid there. See enclosure.md.
    """

    def __init__(self, expression, center, offsets, degree: int):
        _parts(center)
        if (type(offsets) is not type(center) or not offsets.is_finite()
                or not offsets.contains(type(center)(0))):
            raise ValueError("expected finite offsets of the center's type containing zero")
        self._bits = ctx.prec
        self._offsets = offsets
        coefficients = jet(expression, center, degree)
        # The normalized integral remainder is a convex average of this
        # coefficient along center + t*h, 0 <= t <= 1. A box is convex.
        self._power = degree + 1
        self._remainder = jet(expression, center + offsets, self._power)[-1]
        polynomial = arb_poly if isinstance(center, arb) else acb_poly
        self._poly = polynomial([*coefficients, self._remainder])

    def _check(self, h):
        if type(h) is not type(self._offsets) or not h.is_finite() or not self._offsets.contains(h):
            raise ValueError("offset must lie entirely within the Taylor domain")

    def __call__(self, h):
        with ctx.workprec(self._bits):
            self._check(h)
            return self._poly(h)

    def evaluate(self, offsets, *, algorithm="iter"):
        """Reuse both series computations over many offsets via FLINT multipoint evaluation."""
        if algorithm not in ("iter", "fast"):
            raise ValueError("expected iter or fast")
        with ctx.workprec(self._bits):
            values = list(offsets)
            for h in values:
                self._check(h)
            if not values:
                return []
            if algorithm == "iter" or self._remainder.is_zero():
                return self._poly.evaluate(values, algorithm=algorithm)
            # Keep the wide remainder coefficient out of the product tree.
            # Repeated interval reductions would lose its common dependence.
            base = self._poly.truncate(self._power).evaluate(values, algorithm="fast")
            return [p + self._remainder * h**self._power
                    for p, h in zip(base, values, strict=True)]
