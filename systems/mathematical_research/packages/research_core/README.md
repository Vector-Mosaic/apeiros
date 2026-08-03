# research-core

Standard-library semantic validation and read-only reference-model
qualification for Mathematical Research. The incumbent canonical state remains
the sole mathematical authority, and the single campaign slot remains either
explicitly idle or one active coordination contract. The package checks
structure, references, proof-strength gates, dependency propagation, frozen
baselines, campaign authority/routing, immutable snapshots, deterministic
derived views, a synthetic non-authoritative workbench, authored context
rendering, and byte-bound historical replay. It does not determine whether a
mathematical proof is true.

Gate A additionally exercises all Architecture scenarios A-L through an
evidence-only ledger. Approved contexts are current-authority-bound; unrelated
record changes revoke them while preserving their old binding, and only an
explicit context revision regenerates them. Literal workbench aliases and
construction eligibility remain synthetic, non-authoritative records.

The direct workbench binder accepts only the revision-one initial fixture.
Later snapshots are accepted only through an exact replayable parent transition
chain. Session actions are closed and non-authoritative, candidate-local graphs
cannot cross ownership or cycle, eligible construction requires independent
review evidence and non-inferences, and future context resolution follows exact
same-kind aliases without changing historical context bindings. Projection
entrypoints revalidate captured Campaign meaning before use.

Canonical contracts and operating rules:

- `docs/systems/mathematical_research/Contracts.md`
- `docs/systems/mathematical_research/Operations/Research_Protocol.md`
- `docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md`
- `docs/systems/mathematical_research/Reference_Model_Qualification.md`

The reference-model APIs are package-only during Gate A qualification. They
write no live workbench, canonical state, campaign slot, or proof receipt and
have no public CLI.

Use the stable repo entrypoint:

```text
python scripts/tools/validate_mathematical_research.py validate --root .
```
