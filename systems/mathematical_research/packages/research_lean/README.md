# Check two cube collisions in Lean

[The search](../../../../examples/cube-collisions/README.md) found two equal
sums of cubes. [VectorMosaic.lean](VectorMosaic.lean) checks the sums and
ordering with Lean's kernel. The first pair of representations of 1,729
passes both within-pair tests, yet 12 and 9 share the factor 3. All six
pairs of bases for 4,342,914 pass.

The proof uses Lean 4.36.0 and its standard library. With that toolchain
installed, run these commands in this directory.

```sh
lake build
lake env lean -DwarningAsError=true Check.lean
```

[Check.lean](Check.lean) prints the axiom dependencies of all three theorems.
Expect no axioms. To replay directly without Lake, run
`lean -DwarningAsError=true VectorMosaic.lean`.

These declarations certify the displayed witnesses. Minimality depends on
the coverage arguments and exhaustive checks in the Python example. This
little library illustrates how to share a statement, proof, pinned toolchain
and replay. No research workspace or external proof bundle is needed.
