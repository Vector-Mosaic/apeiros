# A failed restriction leads to wider Jacobi factors

Could a few positive-gap corrections produce the target coefficients?
Under the original restriction, the limiting equations require a positive
weighted sum of squares to equal $-1/6$.

The [mathematical note](mathematics.md) changes the factor arrangement.
A negative offset **between** factors can coexist with positive gaps
**inside** each factor. For two wider factors, the limiting equations have
a solution at $(a,b,\mu,t)=(3,-2/3,-16/3,2)$, with Jacobian determinant
$-1/6$.

## Check the identities

Use the [example environment](../README.md#run-the-three-specialist-checks)
with SymPy installed. From the repository root run

```sh
.venv/bin/python examples/jacobi-extension/check.py
```

The [checker](check.py) uses exact symbolic and rational arithmetic.
Compare the [recorded result](checker-output.json) with the
[problem](problem.json). The finite witness and limiting equations leave
analytic convergence and stability conditions outstanding.

## Trace the change in construction

The [provenance](provenance.md) includes a historical script that failed
to start. The [validation notes](validation.md) explain the separate
check that succeeded. Follow the [recorded revisions](store-summary.json)
to see how an authored walkthrough retains the obstruction, the replacement
construction and the unresolved hypotheses as distinct records.
