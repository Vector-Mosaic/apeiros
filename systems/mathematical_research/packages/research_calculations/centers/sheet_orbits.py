"""Exact translation orbits for the level-90 weight-two form."""

from __future__ import annotations

from functools import cache
from math import gcd
from typing import NamedTuple

if __package__:
    from . import jet_inputs as form
else:
    import jet_inputs as form


def width(c):
    """Least positive w with the lower-left entry −w c² divisible by 90."""
    return 90//gcd(c*c, 90)


class Cusp(NamedTuple):
    matrix: tuple[int, int, int, int]
    width: int
    shift: int


@cache
def sheets():
    """Return unique representatives and the exact translation orbits of all 216."""
    representatives = {
        form._representative(c, d) for c in range(90) for d in range(90)
        if gcd(c, d, 90) == 1
    }
    lookup = {}
    for matrix in sorted(representatives):
        _, _, c, d = matrix
        if (c, d) in lookup:
            continue
        size = width(c)
        for shift in range(size):
            a, b, u, v = form._representative(c, (d+c*shift) % 90)
            if (u, v) in lookup or (u*(d+c*shift)-v*c) % 90 or a*v-b*u != 1:
                raise ArithmeticError("cusp orbit mismatch")
            lookup[u, v] = Cusp(matrix, size, shift)
    if len(lookup) != len(representatives) or len(lookup) != 216:
        raise ArithmeticError("incomplete level-90 sheets")
    return lookup
