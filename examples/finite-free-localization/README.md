# A missing hypothesis and a sharper bound

A polynomial can keep distinct positive roots while its roots stray too far
from the proposed scale. A degree-two counterexample in the earlier RH
investigation exposed that distinction. The researchers retained the
counterexample and added a comparison between two parameters to obtain a
corrected bound.

## Check the calculation

From the repository root, use Python 3.12 with the standard library.

```sh
python3 examples/finite-free-localization/check.py
```

Compare the result with the [recorded output](checker-output.json).
The [checker](check.py) verifies polynomial signs, root counts, six repaired
cases and several constants using exact arithmetic. The
[written derivation](mathematics.md) gives the general counterfamily and
states the extra hypothesis needed by the repaired argument.

## Follow the correction across a handoff

1. Read the [original question](problem.json) and [provenance](provenance.md).
2. In the [recorded run](live-run.json), follow the first executive's
   `candidate_write`, then the second executive's `successor_retrieval` and
   `successor_assessment`. The latter relates the retained correction to a
   [sharper bound](successor-refinement.md).
3. Read the [historical validation](validation.md). The executives had access
   to the reference solution. The selection documents a handoff between
   distinct threads, with local labels replacing thread, epoch, checkpoint
   and observation identifiers.

This earlier run left the candidate open. The larger Riemann Hypothesis
question remained unresolved. For a fresh example of storing and reopening
a research correction in the current release, follow the
[Core demonstration](../../docs/reproducing.md).
