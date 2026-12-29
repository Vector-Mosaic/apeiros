# Generate a numerical program and check its output

Use an independent mathematical control wherever possible. The same bug can
survive translation, optimization and repeated execution.

## Compare finite methods

[Run the finite examples](finite.md) to measure what a second method adds
under the same premises, keep undecided cases visible and check how an
implication can fail when its assumptions still hold.

## Compile a recurrence

[The two worked examples](expression_examples.py) use a determinant and a
cellular automaton. The determinant calculation evaluates the recurrence
`Dₖ = d·Dₖ₋₁ − e²·Dₖ₋₂` over a composite ring. An independent expansion
counts disjoint adjacent transpositions. The automaton uses binary rings
and an independent set-based model.

Run this from the calculation package directory with Python 3.11+,
C++20 and OpenMP on a little-endian 64-bit Linux system.

```sh
set -eu
kit="$PWD"
work="$(mktemp -d)"
cd "$work"
python3 -IB - "$kit" <<'PY'
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from engineering.expression_examples import determinants

job, witness = determinants()
if job.reference() != witness:
    raise ValueError("interpreter disagrees with the expansion")
Path("input.bin").write_bytes(job.encode())
Path("expected.bin").write_bytes(witness)
PY
python3 -IB "$kit/engineering/expression_cpu.py" emit --input input.bin --out determinant.cpp
g++ -O3 -std=c++20 -fopenmp -I "$kit/engineering" determinant.cpp -o portable
./portable < input.bin > portable.bin
cmp expected.bin portable.bin
g++ -O3 -march=native -std=c++20 -fopenmp -I "$kit/engineering" determinant.cpp -o native
./native < input.bin > native.bin
cmp expected.bin native.bin
```

Both `cmp` calls should exit successfully with no output. The executable
writes diagnostics to stderr and only the answers to stdout. The binary
request fixes the expression and shape. The same executable can handle
different columns or parameters of matching shape. It rejects a different
graph and a truncated or extended request.

[The emitter](expression_cpu.py) specializes the fixed graph, hoists
invariants and folds eligible products. [The header](expression_cpu.hpp)
contains scalar and AVX-512 paths. The compiler targets the current CPU
when passed `-march=native`. Such a binary may require rebuilding elsewhere.
A portable build or scalar implementation can win for small jobs. Record
the actual compiler flags and machine when comparing results.

To see the machine instructions, use `objdump -drwC native`. To challenge
changed inputs, boundary residues and incomplete vectors, run the following.
The longer check compiles and runs each selected variant. Omit `--case`
arguments to run the complete set.

```sh
python3 -IB "$kit/engineering/expression_cpu_test.py" --case determinants --case words
```

The output has one unsigned 32-bit word per input lane and parameter row.
For large cases keep a coverage plan over contiguous parameter rows.
`job.part(lo, hi)` preserves lane numbering for a half-open row interval.
A changed final batch size needs a corresponding executable. Splitting lanes
changes the value of `p.lane`. A foreground invocation has no checkpoint.

## Test exact arithmetic

From the original package directory with GCC, OpenMP, GMP and its C++ bindings,
use these controls. The check compiles three programs in a temporary directory,
then compares their results to an [independent Python oracle](arithmetic_oracle.py)
on generated examples, including edge cases and invalid inputs.

```sh
cd "$kit"
python3 -IB engineering/arithmetic_check.py
```

[The arithmetic headers](arithmetic.hpp) provide reusable prime and residue
operations. [The exact search](arithmetic_exact.hpp) tests whether
`P(a/b)/s` is a rational square over a specified rectangle. With
`k = ceil(degree(P)/2)`, the integer `N = s·b^(2k)·P(a/b)` satisfies
`P(a/b)/s = N/(s·b^k)²`. A nonsquare residue excludes a candidate.
Passing the modular filters requires an exact integer and rational check.

These commands compare a sieve with the independent reference on `P(x) = x`,
`s = 1`, `−80 ≤ a < 81` and `1 ≤ b < 22`. The square root is nonnegative.
The enumeration covers a finite affine rectangle.

```sh
g++ -O3 -std=c++20 -fopenmp engineering/arithmetic_squares.cpp -lgmpxx -lgmp -o "$work/squares"
"$work/squares" sieve -80 81 1 22 1 0 1 > "$work/squares.txt"
python3 -IB engineering/arithmetic_oracle.py squares -80 81 1 22 1 0 1 > "$work/reference.txt"
cmp "$work/reference.txt" "$work/squares.txt"
```

For weighted estimates, derivatives and precision retries, see
[enclosure.md](enclosure.md). Always distinguish an interval containing zero
from a proof that a quantity vanishes.
