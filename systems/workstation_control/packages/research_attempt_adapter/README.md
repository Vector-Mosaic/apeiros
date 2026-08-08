# Research Attempt Adapter

This internal Workstation Control package owns concrete research Attempt
identity, lifecycle, provider references, cancellation, fencing, retry, and
restart reconciliation. It is an execution adapter, not a research scheduler,
Mission coordinator, mathematical evidence authority, or proof-state writer.

The SQLite journal is append-only. An Attempt is persisted before a provider
can be called. Ambiguous launch or cancellation effects become `unknown`, block
blind retry, and may only be inspected by reconciliation. A semantic retry is
allowed only after a known failed or cancelled Attempt; it retains a
byte-identical binding digest and receives a new Attempt ID and sequence.

Every Attempt binding freezes the provider profile, model profile, sandbox
policy, source commit/tree digest, and requested vCPU, memory, disk, timeout,
and output ceilings. It also binds the exact allowed-tool set, network policy
and allowlist, plus the authorization/coordination-bound cancellation policy.
An injected `SourceVerifier` must prove the exact launch
worktree before the journal records `launch_requested` or a provider is called.
`GitSourceVerifier` defines its source digest as SHA-256 over the raw
`git ls-tree -r -z --full-tree HEAD` bytes; callers using another canonical
source digest must inject a verifier implementing that exact algorithm.

Providers return a typed `ResourceEnforcementReport`. Nonsecret work may use
honestly declared best-effort or unsupported resource ceilings. Restricted
qualification is fail-closed unless every requested resource ceiling and the
sandbox are hard-enforced. Qualification/custody classification is not inferred
by this package; it must come from an upstream authority that owns that meaning.

SQLite stores only bounded identifiers, safe lifecycle metadata, digests, and
absolute paths. Prompt and output bodies remain in caller-owned/provider-owned
files. Restart recovery never launches work.

`CodexExecProvider` invokes only the noninteractive CLI boundary using exact
frozen `--model`, `--profile`, and `--sandbox` arguments plus JSON output and
ephemeral state. Its wall-clock timeout and post-run output-size check are
best-effort; vCPU, memory, and disk ceilings are unsupported by the bare local
CLI provider. It therefore cannot execute restricted qualification. It never
uses Desktop/UI automation or the dangerous sandbox bypass. Unit tests use the
fake provider or subprocess stubs and never launch real Codex.
