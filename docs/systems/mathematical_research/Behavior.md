[Private operational or separate-project material omitted.]

# Mathematical Research Behavior

## Authority and relationships

| Relation category | Target | Edge | Grounding role | Significance / reason |
|---|---|---|---|---|
| Owning system index | `docs/systems/mathematical_research/INDEX.md` | node_listed_in_index | scope_authority | Routes current behavior through the canonical system docs. |
| Machine state | `systems/mathematical_research/projects/riemann_hypothesis/research_state.json` | constrained_by | current_truth | The state document is the input consumed by current validation behavior. |
| CLI implementation | `scripts/tools/validate_mathematical_research.py`; `systems/mathematical_research/packages/research_core/research_core/validator.py` | evidence_for | current_truth | The wrapper and package implement the observable validator behavior. |
| Contracts | `docs/systems/mathematical_research/Contracts.md`; `systems/mathematical_research/contracts/schemas/research_state.schema.json` | constrained_by | current_truth | Contracts define accepted state and result semantics. |
| Testing | `docs/systems/mathematical_research/Testing.md`; `systems/mathematical_research/verification.manifest.json` | evidence_for | current_truth | Tests and targets prove the described read-only behavior. |

## Current interfaces

The stable entrypoint is:

```text
python scripts/tools/validate_mathematical_research.py
python scripts/tools/validate_mathematical_research.py usage --format json
python scripts/tools/validate_mathematical_research.py validate --root .
```

No arguments and `usage` return a zero-risk usage contract. `validate` loads one
tracked research-state JSON document and returns text or a standard JSON result
envelope. The default is the RH project state; `--state` can select another
repo-relative or absolute document for review and tests.

## Validation behavior

The validator checks:

- required top-level state families and globally unique IDs
- status vocabulary and reference integrity
- exactly one first dependency-gap edge and one active immediate target
- active, unproved `B0` and `B1` obligations
- prohibited source-side proof inputs
- all-order exclusions for finite/numerical evidence
- candidate-bridge implications and blocked dependency propagation
- SHA-256 syntax and audit receipt references

Failures are accumulated so one run exposes the full deterministic defect set.
The tool performs no network access and writes no file.

## Research-check behavior

The full verification target can run pinned exact symbolic and numerical RH
checks. Exact checks establish only their displayed finite identities.
Numerical checks print their approximation regime and disclaim all-order or RH
conclusions. Neither route mutates canonical state.

## Failure and recovery

- Invalid JSON, missing state, unresolved references, or violated epistemic
  gates return nonzero.
- Missing SymPy/mpmath affects only the optional full diagnostic target; install
  the pinned research requirements in an ignored environment.
- A failing research calculation must be investigated and audited before any
  state verdict is changed.
