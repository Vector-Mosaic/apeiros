# Four points rule out a proposed interpolation route

Positivity and monotone growth alone cannot guarantee the matrix positivity
needed by a proposed Pick extension. Evaluate the selected theta-kernel
interpolation at `1, 2, 4, 6`. With the integer vector
`q = (28336, -66314, 64141, -26181)`, the resulting Loewner matrix `L` has a
strictly negative quadratic form. The [derivation](mathematics.md) explains
why that rules out this function's Pick and complete-Bernstein route.
The weaker ordinary Bernstein question stays open.

## Check the interval

Use the [example environment](../README.md#run-the-three-specialist-checks)
with python-flint installed. From the repository root run

```sh
.venv/bin/python examples/loewner-obstruction/check.py
```

The [checker](check.py) uses Arb ball arithmetic to enclose each integral
and add bounds for omitted regions and theta components. The upper endpoint
of the resulting interval for $q^\top Lq$ must be negative. The historical
[certificate](checker-output.json) encloses it between
`-374.57073357307433` and `-374.57073357307320`. Its exact endpoint data
support the decision independently of decimal formatting.

## Trace what failed and what remains open

Compare the [problem](problem.json), [provenance](provenance.md) and
[recorded revisions](store-summary.json). The authored walkthrough
refutes a specific claim and preserves its evidence while leaving the
weaker candidate open. The [validation notes](validation.md) document
the earlier software and its checks.
