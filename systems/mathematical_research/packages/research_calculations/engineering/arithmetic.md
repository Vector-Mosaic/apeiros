# Exact arithmetic for new computations

Use these C++20 headers in your own private program. The two examples
take a polynomial you supply. Each can also serve as a starting point
for a different search, coefficient law or finite-field calculation.

Set `entry` to the absolute `calculate.py` from the
[checked Host installation](../README.md#discover-and-verify-the-installation).
Check [native toolchain availability](native.md) first. Start in a fresh
private directory. The SDK searches this release's `engineering` directory
for headers. Keep the corresponding package identity with the source.

```sh
set -eu
eng="$(dirname "$entry")/engineering"
cp "$eng/arithmetic_squares.cpp" squares.cpp
cp "$eng/arithmetic_characters.cpp" characters.cpp
cp "$eng/arithmetic_oracle.py" reference.py
/usr/bin/python3 -IB "$eng/native.py" build squares.cpp --out squares --math
/usr/bin/python3 -IB "$eng/native.py" build characters.cpp --out characters
```

Both programs use signed decimal coefficients in increasing degree order.
Bounds are half-open. Both write results to stdout in a deterministic
order and counts to stderr. Always check for exit 0 before using a file.
A failed output stream or a failed row invalidates the whole run.

## Search a rational rectangle

Find reduced fractions `x = a/b` where `P(x)/s` is a rational square.
The syntax is `squares/program METHOD A END_A B END_B s c0 [c1 ...]`.
Numerators and their endpoints are signed 64-bit integers. Denominators
and their endpoints are positive unsigned 64-bit integers. The rectangle
must be nonempty with fewer than 2^64 pairs. The scale `s` must be a
positive integer. Coefficients and scale have arbitrary precision. Omit
trailing zero coefficients, except for the single constant zero.

This pilot covers `-80 <= a < 81`, `1 <= b < 22`, `P(x) = x` and
`s = 1`. It includes `x = 0` and `x = 1/4`. The two corresponding
output lines are `0 1 0 1` and `1 4 1 2`.

```sh
/usr/bin/python3 -IB "$eng/native.py" compare --out root-check \
  --reference 'reference.py squares -80 81 1 22 1 0 1' \
  'squares/program direct -80 81 1 22 1 0 1' \
  'squares/program small -80 81 1 22 1 0 1' \
  'squares/program sieve -80 81 1 22 1 0 1'
```

Rows contain `a b root_numerator root_denominator`, ordered by `b`, then
`a`. Each root is reduced and nonnegative. A positive root also has a
negative companion. The rectangle bounds the representation of `x`
only. This affine search covers no points at infinity.

[SquareSearch](arithmetic_exact.hpp) clears denominators once per row.
For degree `d` put `k = ceil(d/2)`. Then

```text
N(a,b) = s * sum_j c_j * a^j * b^(2k-j)
P(a/b)/s = N(a,b) / (s * b^k)^2.
```

A rational square on the left requires the integer `N` to be a square.
Indeed a rational with integral square has denominator one in lowest
terms. This gives a complete modular rejection test for **nonsquare
residues** even when the modulus shares a factor with `b` or `s`.
Zero residues survive. A pass leaves the question open. For each period
`m`, a common divisor of `a,b,m` greater than one also rules out a
reduced representation.

`direct` checks every reduced pair with GMP. `small` first intersects
masks for 64, 3, 5 and 7. `sieve` also uses all primes from 11 to 41.
Each method checks the full gcd, tests the cleared integer, extracts
an exact root and substitutes the witness into the original polynomial
using rational arithmetic. `pairs` counts the entire rectangle,
`candidates` counts survivors of the periodic masks, `tested` counts
the reduced survivors and `hits` counts verified outputs.

Reuse the same read-only search for multiple denominators or chunks.
The `row` callback receives `a` and a temporary `const mpq_class&` root.
For example, the following counts witnesses for `(x²-2x+1)/4` at
denominator 35. The periods need not be coprime.

```cpp
#include "arithmetic_exact.hpp"
using namespace research::arithmetic;

u64 example() {
    const u32 periods[] = {16, 9, 5, 7, 11};
    const SquareSearch search({1, -2, 1}, 4, periods);
    return search.row(35, -1000, 1001, [](i64, const mpq_class&) {}).hits;
}
```

Each period precomputes a mask for every denominator residue. Expect
work proportional to the sum of squared periods times the number of
coefficients. Packed mask payload uses approximately `sum(m²/8)` bytes
plus alignment, boundary words and row objects. Use small periods, or
build only the relevant [ResidueMask](arithmetic.hpp) for a single
row. The program buffers one denominator's output per concurrent
worker. Estimate the output size separately when hits are dense.

For independent exact checks use `integer_root(n)` or `rational_root(n,d)`.
Both return an optional nonnegative root. The latter reduces first and
rejects a zero denominator. `rational(n,d)` builds a canonical rational.
`evaluate(coefficients,scale,x)` uses direct rational Horner evaluation
at canonical `x`. These functions need the SDK's `--math` profile.

## Generate and reuse prime coefficients

The syntax is `characters/program METHOD FIRST END c0 [c1 ...]`. Use
`3 <= FIRST < END <= 2^32` and signed 64-bit coefficients. For every
prime `p` in the interval the program emits one pair `p S_p`, in
increasing order, where

```text
S_p = sum over x in F_p of chi_p(P(x)).
```

Here `chi_p` is 0 at zero, 1 on nonzero squares and -1 elsewhere.
No prime is omitted when the degree drops or a polynomial acquires
a repeated root modulo that prime. The sum alone supplies no rule
for how to treat such primes in a particular application.

```sh
/usr/bin/python3 -IB "$eng/native.py" compare --out coefficient-check \
  --reference 'reference.py characters 3 503 7 -5 1 0 -11 2' \
  'characters/program horner 3 503 7 -5 1 0 -11 2' \
  'characters/program differences 3 503 7 -5 1 0 -11 2'
```

Both variants build the quadratic character by enumerating squares,
using `(x+1)² - x² = 2x+1`. `horner` evaluates at each abscissa.
`differences` samples consecutive values, takes forward differences
and updates each order by adding its next higher order. The difference
above the degree vanishes over any residue ring. If fewer points are
needed than the number of coefficients, the initial sample already
covers the entire request. The reference uses trial division, explicit
powers and Euler's criterion. Check the counts of primes and abscissae.
The character table needs one byte per field element per active worker.
The full sum costs at least `p` evaluations per prime. Large field
support for modular arithmetic does not make this enumeration cheap.

For example, this separate consumer reads the complete table from
`coefficient-check/reference.out` on stdin and computes a second exact
statistic. It requires exactly the requested ordered prime labels and
one signed 64-bit coefficient for each. It also checks the coefficient
bound implied by the supplied definition.

```sh
cat > reuse.cpp <<'CPP'
#include "arithmetic.hpp"
#include <iostream>
using namespace research::arithmetic;
int main() try {
    const PrimeRange primes(3, 503);
    const auto sums = primes.read_coefficients(std::cin);
    i64 moment = 0;
    for (std::size_t i = 0; i < sums.size(); ++i) {
        const i64 p = primes.labels()[i], v = sums[i];
        if (v < -p || v > p) return 1;
        moment += v*v; // fewer than 503 terms, each below 503^2
    }
    std::cout << moment << '\n';
    return std::cout.flush() ? 0 : 1;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
CPP
/usr/bin/python3 -IB "$eng/native.py" build reuse.cpp --out reuse
reuse/program < coefficient-check/reference.out
```

Capture the checked file together with the actual polynomial, normalization,
range, generating program, reference and comparison report. Share via
[pack and unpack](../README.md#launch-check-and-share). Inspect received
source and match the expected file identity and mathematical definition.
The table loader detects a missing, duplicate, reordered or extra entry.
A different polynomial can have exactly the same prime labels and valid
coefficient bounds. Regenerate independent values where needed.

## Compose your own filters and tables

[arithmetic.hpp](arithmetic.hpp) uses namespace `research::arithmetic`
and the default SDK C++ profile.

* `Modulus(m)` handles `2 <= m < 2^32`. `normalize(i64)` and
  `reduce(u64)` return canonical residues. `add`, `sub`, `mul`,
  `power` and `inverse` take unsigned 32-bit operands, with a 64-bit
  unsigned exponent. Normalize signed inputs before passing them.
  The inverse is empty on nonunits. `PrimeField(p)` checks primality
  by trial division through the square root. `QuadraticCharacter(field)`
  accepts an odd prime field.
* `PrimeRange(first,end)` sieves any half-open subrange of `[0,2^32)`.
  The returned `labels()` span borrows the ordered prime vector.
  `multiplicative_table(limit, local)` constructs `a(1)..a(limit)`
  with `a(1)=1` and unused slot zero. Supply a callback returning
  the integer `a(p^e)` from `(p,e,power)` with `power=p^e`.
  Every prime contributes exactly once per multiple at its full
  valuation. For example, `[](u32,unsigned e,u32){ return e==1 ? -1 : 0; }`
  gives the Möbius function. The input factors and intermediate products
  must fit signed 64-bit integers. Overflow raises an exception.
* `Polynomial(ring,coefficients)` accepts a span of signed 64-bit
  coefficients. Use `f(x)` for one unsigned argument or
  `f.scan(first,count,visit)` for consecutive values starting at
  signed `first`. The callback receives a canonical residue each time.
* `ResidueMask(Modulus(m),keep)` packs any predicate on canonical
  residues. `visit_congruent(first,end,masks,visit)` intersects these
  periods 64 candidates at a time, including partial words. Supply an
  array of pointers to live masks. The callback runs once per survivor
  in increasing order. An empty list visits the entire interval.
  Establish that each rejection preserves every sought solution and
  check survivors exactly under your own hypotheses.

## Size, compare and resume

These are foreground examples. Start with an independently checkable
interval, then [compare representative complete runs](native.md#measure-checked-work)
with the matching scale, coefficient growth, tails and concurrency.
Add `--parallel` before the Python reference's subcommand to split
prime or denominator rows across available CPUs. For example,
`reference.py --parallel characters 3 503 7 -5 1 0 -11 2` is a valid
reference invocation in `native.py compare`. Count reference preparation,
compilation and table transfer separately. A slower sieve on a short
interval or a dense square family can make direct calculation preferable.

For sustained work, split at prime or denominator boundaries and record
each verified interval under the original inputs. Reject gaps and overlaps
when joining results. Preserve the exact plan and execution identities
through [managed stop and recovery](../README.md#launch-check-and-share).
These example programs have no internal checkpoint. An interrupted
invocation repeats its interval. A finite result makes no claim about
unsearched bounds or an infinite family.
