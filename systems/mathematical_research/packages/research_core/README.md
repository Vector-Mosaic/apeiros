# research-core

Standard-library semantic validation for Mathematical Research project-state
documents and the single campaign slot. The slot records either an explicit
idle boundary or one active campaign. This package checks structure, references,
proof-strength gates, dependency propagation, frozen baselines, and campaign
authority/routing; it does not determine whether a mathematical proof is true.

Canonical contracts and operating rules:

- `docs/systems/mathematical_research/Contracts.md`
- `docs/systems/mathematical_research/Operations/Research_Protocol.md`
- `docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md`

Use the stable repo entrypoint:

```text
python scripts/tools/validate_mathematical_research.py validate --root .
```
