# Riemann Hypothesis checks

This directory promotes the reproducible checks used in the 2026-07-10 audit.

- `run_exact_checks.py` runs finite exact symbolic identities and elementary
  counterexamples with SymPy, including the promoted Fourier-interval
  feature identities and pairwise factor-one route exclusions.
- `run_numerical_diagnostics.py` runs truncated theta quadrature and finite
  Hankel diagnostics with mpmath.
- `requirements.lock.txt` records the exact audited dependency versions.

Install the pinned packages into an ignored environment, activate it, then run
the `SYS-FULL` verification target. Passing output is never an all-order proof
or a proof of RH.
