# research-core

Standard-library semantic validation, read-only reference-model qualification,
and an inactive Research Workspace implementation for Mathematical Research.
The incumbent canonical state remains the sole mathematical authority, and the
single campaign slot remains either explicitly idle or one active coordination
contract. The package checks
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

Research Workspace Cards 1-10 are implemented as inactive package APIs. They
cover validated caller-supplied workspace paths, a versioned SQLite
single-writer store, store-owned complete Mission-source snapshots, Evidence
CAS custody and authorization-bound committed-closure read handles, backup and
verified-read-only recovery, Mission/Campaign/Attempt/Admission semantics, and
typed operator controls and views. The implementation runs only against
caller-supplied disposable roots. It has no configured live root, external
principal authenticator, native Workstation Attempt adapter, Mission dispatch,
provider action, Campaign mutation, canonical write, publication path, or
mathematical effect.

The `WORKSPACE-INACTIVE` verification target owns the integrated disposable-root
qualification. Until its final exact-commit receipt is recorded, the
implementation is present but qualification remains pending. Cards 11 and
later activation gates remain separately unauthorized.

Use the stable repo entrypoint:

```text
python scripts/tools/validate_mathematical_research.py validate --root .
```
