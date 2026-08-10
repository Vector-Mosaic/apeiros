# ADR-20260810-mathematical_research_local_stdio_mcp: Local stdio MCP for Mathematical Research

[Private operational or separate-project material omitted.]

## Scope

This decision controls the first MCP contract, provider, local trust partition,
and proof boundary owned by `sys.mathematical_research`. It covers only
canonical authority validation and semantic interpretation of one already-
collected remote research attempt. It does not expose remote qualification,
artifact writes, Card 11, an autonomous Mission, provider operation, or any
proof or Admission effect.

## Context

Mathematical Research has three current agent-facing CLI capabilities. Calling
them meaningless would be inaccurate, so the system's prior empty MCP reference
set was honest report-only readiness debt rather than a durable disposition.
Mechanical CLI mirroring would also be wrong: remote qualification can write
canonical ignored derived artifacts, while Card 11 is completed one-use
repository-bootstrap maintenance with its own consumed authority and mandatory
stop boundary.

The smallest useful safe slice is the pair of read-only semantic jobs already
owned by current Math validators: validate the canonical research authority,
and interpret one canonical Workstation-collected remote research attempt.
Both can run through fixed existing CLI entrypoints without a network listener,
caller-selected path, shell, provider access, retry, or new business logic.

Remote attempt interpretation must preserve an unusually important epistemic
distinction. A coherent failed run is valid finite software Evidence and is not
an Exact Refutation. Invalid or unsafe Evidence is different: it is a failed
tool invocation and must not be projected as a semantic `failed` result.
Likewise, invalid canonical authority is the successful result of validation
and must remain `valid = false`, rather than being hidden as infrastructure
failure.

## Decision

[Private operational or separate-project material omitted.]

## Alternatives Considered

[Private operational or separate-project material omitted.]

## Consequences

[Private operational or separate-project material omitted.]

## Links

- Related docs: [Mathematical Research index](../systems/mathematical_research/INDEX.md), [Architecture](../systems/mathematical_research/Architecture.md), [Behavior](../systems/mathematical_research/Behavior.md), [Contracts](../systems/mathematical_research/Contracts.md), [Security](../systems/mathematical_research/Security.md), [Status](../systems/mathematical_research/Status.md), [Testing](../systems/mathematical_research/Testing.md), and [Observability](../systems/mathematical_research/Operations/Observability.md)
- Related ADR: [repo-wide Interface Readiness standard decision](20260806_interface_readiness_repo_wide_standard.md)
- Implementation or proof surfaces: contract authority `systems/mathematical_research/services/mathematical-research-mcp/src/mcp-contract.ts`; bounded audit `src/audit.ts`; fixed CLI adapter `src/adapter.ts`; revision and pre-dispatch gate `src/transport.ts`; registration `src/server.ts`; stdio entrypoint `src/main.ts`; snapshot generator `src/mcp-contract-snapshot.ts`; service-focused tests; committed normalized snapshot `systems/mathematical_research/contracts/mcp/mathematical-research-mcp-v1.stdio-2025-11.local-os-user.default.json`; and `systems/mathematical_research/verification.manifest.json`
- Related manifests: `systems/mathematical_research/system.manifest.json` and `systems/mathematical_research/services/mathematical-research-mcp/service.manifest.json`
