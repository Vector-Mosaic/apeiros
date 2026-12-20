# Five research examples

Start with a calculation you can read in one sitting. Then follow four
episodes from the project's earlier work on the Riemann Hypothesis (RH).
Each example separates the question, the computation and what a reader may
conclude from the result.

| Question | What survives scrutiny | What to open next |
| --- | --- | --- |
| [Can two pairs have the same sum of cubes?](cube-collisions/README.md) | A witness fails the stronger coprimality test. Two exhaustive searches find the least one that passes. | [Problem](cube-collisions/problem.json) · [Report](cube-collisions/checker-output.json) |
| [Do the roots stay near a given scale?](finite-free-localization/README.md) | A degree-two counterexample exposes a missing hypothesis. A successor reads the correction and sharpens the bound. | [Run record](finite-free-localization/live-run.json) · [Refinement](finite-free-localization/successor-refinement.md) |
| [Can a proposed interpolation be a Pick function?](loewner-obstruction/README.md) | Four points rule out one route. A weaker question stays open. | [Interval certificate](loewner-obstruction/checker-output.json) · [Revisions](loewner-obstruction/store-summary.json) |
| [Can wider Jacobi factors match more coefficients?](jacobi-extension/README.md) | Short positive gaps fail. A wider construction solves the limiting equations. | [Algebra](jacobi-extension/mathematics.md) · [Dependencies](jacobi-extension/store-summary.json) |
| [Can a local estimate improve the Jensen program?](jensen-program/README.md) | A finite mixing calculation preserves every atom. The larger application still needs analytic estimates. | [Argument](jensen-program/mathematics.md) · [Dependencies](jensen-program/store-summary.json) |

## Run the first two offline

From the repository root with Python 3.12, run the following commands.
They need no third-party packages, account, model server or network.

```sh
python3 examples/cube-collisions/check.py
python3 examples/cube-collisions/check.py --json
python3 examples/finite-free-localization/check.py
```

The first command shows the correction in plain language. The second prints
the same calculation as JSON for comparison with the
[expected report](cube-collisions/checker-output.json). The third uses
rational arithmetic to check polynomial signs, root counts and specific
bounds. To use the current research store with the first example, follow
[Reproducing an investigation](../docs/reproducing.md).

## Run the three specialist checks

These examples use SymPy or python-flint. On Linux, the following setup
installs pinned versions for all three in a fresh virtual environment. Use a
clean checkout with no existing `.venv`. Only the installation needs package
access. Run the checks from the repository root.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: \
  -r examples/loewner-obstruction/requirements.txt \
  -r examples/jacobi-extension/requirements.txt \
  -r examples/jensen-program/requirements.txt
.venv/bin/python examples/loewner-obstruction/check.py
.venv/bin/python examples/jacobi-extension/check.py
.venv/bin/python examples/jensen-program/check.py
```

Each successful program exits with code zero. Look for `passed` in the first
two JSON reports and `certified` in the other three. The latter reports also
contain run times, dates and dependency versions. Compare their mathematical
outputs and the scope of the checks, allowing for run-specific metadata.
Read each `mathematics.md` alongside the computation. Several conclusions
depend on arguments or hypotheses outside the program.

## What the records mean

The cube exercise is a teaching example. The four RH examples preserve the
earlier `Vector-Mosaic/mathematical-research` release's checkers and recorded
outputs. Their `provenance.md` and `validation.md` files describe the work and
software available at that time. Mission inputs, walkthroughs, recorded
summaries and old command transcripts are historical materials. A fresh
checker run executes only the mathematics.

The finite-free example includes a selection from a real, reference-assisted
model run and its successor. The other three store summaries come from
scripted walkthroughs with judgments supplied by the authors. These examples
do not establish RH, evaluate the current Host or measure how often autonomous
research succeeds. The separate Birch and Swinnerton-Dyer investigation is
outside this collection.
