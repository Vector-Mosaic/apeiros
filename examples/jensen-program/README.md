# A tighter finite estimate with open analytic dependencies

A broad error estimate made retained complementary mass look like the
limiting factor in a program on Jensen polynomials. Accounting for that
mass locally recovered a factor of the bin width while preserving every
atom, including the last one.

The [mathematical note](mathematics.md) follows this change from finite
mixing through a Hilbert-space estimate to a conditional budget for
$A < 2/19$. The [problem](problem.json) states which inputs still need an
analytic argument.

## Check the finite example

Use the [example environment](../README.md#run-the-three-specialist-checks)
with SymPy and python-flint installed. From the repository root run

```sh
.venv/bin/python examples/jensen-program/check.py
```

The [checker](check.py) applies rigorous intervals to a finite configuration
constructed for this demonstration and verifies exact algebraic identities.
The [recorded output](checker-output.json) names the conditional conclusions.
It leaves open whether the actual theta source meets the hypotheses and
whether the estimate transfers to the desired Jensen root statement.

## Trace the dependencies

Follow the [provenance](provenance.md), then the
[recorded revisions](store-summary.json). The authored walkthrough keeps
the finite calculation available to later work and links the larger
claim to the assumptions on which it depends. The
[historical validation](validation.md) describes the earlier execution.
