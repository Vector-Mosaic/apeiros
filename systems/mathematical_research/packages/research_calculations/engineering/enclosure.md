# Enclose your own expression

Use the calculation package's Python FLINT bindings directly for real balls
(`arb`), complex rectangles (`acb`), series, matrices and polynomials.
[`enclosure.py`](enclosure.py) adds precision retries, reusable derivatives
and bounds on a whole range. The arithmetic runs in your process.

## Decide a sign or target an absolute error

[Check the installed package and pin](../README.md#discover-and-verify-the-installation)
and set `entry` to that absolute launcher path. Try this short calculation in
your private workspace. Use the same import setup in your own script.

```sh
/usr/bin/python3 -I -B - "$entry" <<'PY'
import sys
from pathlib import Path
root = Path(sys.argv[1]).parent
sys.path[:0] = [str(root / "python"), str(root)]
from flint import acb, arb, ctx
from engineering.enclosure import Taylor, dyadics, jet, refine

def residual():
    return (arb(1) / 3) * 3 - 1 + arb((1, -130))

for limit in (96, 149):
    result = refine(residual, start_bits=48, max_bits=limit)
    print(result.status, result.bits, dyadics(result.value))

z = refine(lambda: acb(1, 2) / 7, abs_bits=180)
print(z.status, z.bits, dyadics(z.value))
PY
```

The residual equals `2^-130`. Rounding obscures its sign at 96 bits.
At 149 bits the lower bound is positive. `refine` doubles the starting
precision up to the supplied maximum, including a final partial step.
Defaults are 96 and 1536 bits. Build every inexact input inside the callback
on each attempt. Use `arb("1/10")` or `arb(1) / 10`. A Python float such as
`0.1` already carries a different value.

| Status | Scope |
|---|---|
| `positive`, `negative` | The entire real ball has this strict sign. |
| `zero` | The ball is exactly the singleton zero. |
| `enclosed` | With `abs_bits=b`, each component radius is at most `2^-b`. The sign may be open. |
| `inconclusive` | The last finite enclosure misses the requested decision or accuracy. Check input widths, cancellation, dependency or omitted terms before raising precision. |
| `nonfinite` | The last result has no finite bound. Check for singularities and invalid domains. |

Use a real expression for sign, or supply `abs_bits` for real or complex
accuracy. Exceptions propagate. For any finite result, `dyadics` returns
one `(midpoint, radius)` pair per component in real then imaginary order.
Each quantity is an exact integer pair `(m, e)` representing
`m * Fraction(2)**e`. Keep these values with the expression, inputs,
precision and package identity when the displayed digits would lose detail.

## Reuse derivatives across many linear combinations

Continue with the imports above. A jet contains coefficients through the
requested order, including the constant term. FLINT evaluates the expression
on the truncated series `center + t` once per jet.

```python
from math import factorial
with ctx.workprec(192):
    a = jet(lambda x: (x*2).exp(), arb(0), 24)
    b = jet(lambda x: (x*3).cos(), arb(0), 24)
    for m, n in [(1, 1), (-23, 5), (0, 7)]:
        k = 12
        print(m, n, factorial(k) * (m*a[k] + n*b[k]))
```

Here the exact derivative is `m*2**12 + n*3**12`. For complex derivatives
use an `acb` center. Supply a series expression valid on the given domain.
A callback returning fewer than `order + 1` known terms fails, even when
missing terms might plausibly vanish. A finite jet alone gives no bound
on the discarded tail.

## Bound nearby values with a remainder

```python
with ctx.workprec(160):
    model = Taylor(lambda x: 1 / (2 - x), arb(0), arb(0, "1/4"), degree=8)
    points = [arb(i) / 64 for i in range(-16, 17)]
    values = model.evaluate(points)
    print(model(arb(0, "1/8")))  # one enclosure for the whole subinterval
```

The inputs are **offsets** from the center `a`. The offset interval or
rectangle `H` must contain zero. Model construction computes the degree-`d`
jet at `a` and the coefficient of order `d+1` over `a + H`. For each `h` in
`H`, Taylor's integral remainder divided by `h^(d+1)` for nonzero `h` is the
average of `f^(d+1)(a + t*h)/(d+1)!` with weight `(d+1)*(1-t)^d` for
`0 <= t <= 1`. The weight integrates to one. Convexity keeps the segment
inside the domain and the average inside the coefficient enclosure. FLINT
evaluates the resulting polynomial. The fast batch method applies the
remainder once per point to avoid spreading its uncertainty through the
multipoint calculation.

Establish `d+1` continuous derivatives on the real domain, or holomorphy
on a neighborhood of the complex box. Check the chosen branches throughout.
The reciprocal example is regular because the entire translated interval
lies below 2. These premises and the validity of your expression remain
yours to establish. External truncations and omitted terms need their own
bounds.

Use the same ball type throughout. The model checks each entire offset and
evaluates at construction precision. Rebuild it inside a retry callback
to increase that precision. For large batches compare the default
`algorithm="iter"` with `algorithm="fast"` on the same inputs and check
the widths as well as time. Fast multipoint evaluation can lose accuracy.
FLINT precision and series length share process state. Use separate processes
for concurrent precision changes. For long runs follow the package's
[pilot](../README.md#assess-feasibility) and
[workspace custody](../README.md#retain-the-program-and-inputs) guidance.
