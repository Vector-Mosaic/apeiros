# research-core

Standard-library semantic validation for Mathematical Research project-state
documents. This package checks structure, references, proof-strength gates, and
dependency propagation; it does not determine whether a mathematical proof is
true.

Canonical contracts and operating rules:

- `docs/systems/mathematical_research/Contracts.md`
- `docs/systems/mathematical_research/Operations/Research_Protocol.md`

Use the stable repo entrypoint:

```text
python scripts/tools/validate_mathematical_research.py validate --root .
```
