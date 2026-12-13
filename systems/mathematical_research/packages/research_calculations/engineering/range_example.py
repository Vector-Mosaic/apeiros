"""A finite example for engineering.range. Enumerate reduced primitive forms."""
from math import gcd, isqrt


def forms(lo, hi, options, inputs):
    """Return representatives [a,b,c] of discriminant D with lo <= a < hi."""
    d = options["discriminant"]
    if (set(options) != {"discriminant"} or inputs or type(d) is not int
            or not -2**53 < d < 0 or d % 4 not in (0, 1) or not 1 <= lo < hi <= isqrt(-d // 3) + 1):
        raise ValueError("expected a negative discriminant and a nonempty range of possible leading coefficients")
    rows = []
    for a in range(lo, hi):
        # Exclude -a, include a. The parity of b is determined by D.
        for b in range(1 - a + ((d + a - 1) & 1), a + 1, 2):
            c, remainder = divmod(b*b - d, 4*a)
            if not remainder and (c > a or (c == a and b >= 0)) and gcd(a, b, c) == 1:
                rows.append([a, b, c])
    return rows
