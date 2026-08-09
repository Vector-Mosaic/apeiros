# research-core

`research-core` is the Mathematical Research package for proof-neutral research
state, autonomous Mission and Session semantics, durable Evidence, operational
control, recovery, and exact settlement. It does not decide whether a
mathematical claim is true, publish a result, or silently promote work into the
canonical mathematical record.

The package's permanent execution boundary is one ordinary Research Session:

1. Mathematical Research validates a bounded Session execution intent.
2. The WorkspaceStore persists that intent before any provider effect.
3. Workstation Control prepares and journals the concrete Attempt, verifies its
   exact source and execution policy, and owns provider dispatch and recovery.
4. Mathematical Research binds the prepared Attempt to the Session before
   launch, admits only verified terminal artifacts as ordinary Evidence, and
   applies settlement exactly once.
5. Unknown, late, mismatched, or unreconciled provider effects remain
   Evidence-only and cannot settle the Session.

This boundary uses ordinary Mission, Session, semantic-work-unit, authorization,
coordination, source, configuration, provider, and execution-policy identities.
Agents pursue the Mission directly with the applicable mathematical context and
tools allowed by its execution envelope. Owner authorization governs resource,
credential, infrastructure, destructive, and public-disclosure boundaries.

The reusable safety properties remain strict:

- one canonical WorkspaceStore writer and CAS-bound transitions;
- stable Mission, Session, Attempt, authorization, and coordination identity;
- persist-before-effect dispatch and zero blind relaunch after restart;
- exact source, prompt, provider, configuration, budget, and policy binding;
- append-only Attempt journaling, cancellation, fencing, and reconciliation;
- content-addressed sealed artifacts with admission-time reopen and rehash;
- explicit uncertainty, provenance, collision checks, alerts, and holds;
- independent autonomous Admission with author/reviewer separation;
- no automatic Strategy, canonical-state, proof, publication, or public effect.

Card 11 remains a separately bounded operational/source/recovery assurance path
for the retained pre-cutover workspace. Its owner checkpoints authorize local
workspace effects; they do not assess mathematical capability and do not gate
ordinary Mission research.

The package currently supplies the execution substrate and a caller-authored
Session vertical slice. Autonomous Strategy selection, Context construction,
multi-Session scheduling, synthesis, and semantic Admission are the next
controller layer; their absence must not be confused with proof or research
completion.

Canonical documentation:

- `docs/systems/mathematical_research/INDEX.md`
- `docs/systems/mathematical_research/Architecture.md`
- `docs/systems/mathematical_research/Contracts.md`
- `docs/systems/mathematical_research/Operations/Research_Protocol.md`
- `docs/systems/mathematical_research/Subsystems/research_workspace/INDEX.md`

Stable repository validation entrypoint:

```text
python scripts/tools/validate_mathematical_research.py validate --root .
```
