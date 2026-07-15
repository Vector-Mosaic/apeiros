# Riemann Hypothesis checks

This directory promotes the reproducible checks used in the 2026-07-10 audit.

- `run_exact_checks.py` runs finite exact symbolic identities and elementary
  counterexamples with SymPy, including the promoted Fourier-interval
  feature identities, pairwise factor-one route exclusions, and all tracked
  native-campaign exact check modules.
- `check_native_campaign_010.py` checks only the finite signed-resolvent
  factorization, retained-interface count and finite gap pattern,
  multiplicative word origins, the operator factor `2^j`, and finite cases of
  the exact aggregate word-multiplicity formula. It does not verify the
  weighted-space proof, exponential growth of `C(T)`, `(IR)`, or a theorem-DAG
  edge.
- `run_numerical_diagnostics.py` runs truncated theta quadrature and finite
  Hankel diagnostics with mpmath.
- `requirements.lock.txt` records the exact audited dependency versions.

Install the pinned packages into an ignored environment, activate it, then run
the `SYS-FULL` verification target. Passing output is never an all-order proof
or a proof of RH.
