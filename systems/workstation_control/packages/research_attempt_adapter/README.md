# Research Attempt Adapter

This internal Workstation Control package owns concrete research Attempt
identity, lifecycle, provider references, cancellation, fencing, retry, and
restart reconciliation. It is an execution adapter, not a research scheduler,
Mission coordinator, mathematical Evidence authority, or proof-state writer.

Intent binding `wc.research_attempt_intent_binding.v3` freezes exact ID and
SHA-256 pairs for the Project, Mission, Branch, Strategy, Session, Context,
semantic work unit, execution configuration, coordination authority, and
authorization authority. It also freezes the provider/model profiles, sandbox,
source commit/tree digest, requested vCPU, memory, disk, timeout and output
ceilings, exact allowed-tool set, network policy/allowlist, cancellation policy,
working directory, prompt, and output root. These values are operational
bindings; the adapter does not interpret their research meaning.

The SQLite journal schema is version 4 and append-only. An Attempt is persisted
before a provider can be called. Ambiguous launch or cancellation effects become
`unknown`, block blind retry, and may only be inspected by reconciliation. A
semantic retry is allowed only after a known failed or cancelled Attempt; it
retains a byte-identical binding digest and receives a new Attempt ID and
sequence. Earlier journal schemas fail closed and are not migrated by this
package.

Provider observations and output are untrusted input. An observation must carry
the frozen `provider_id`; its first legitimate `provider_ref` may bind under
that provider and is immutable afterward. A wrong provider ID or foreign
reference records `unknown`, evidence-only state under the original reference,
admits no foreign artifact, and cannot clear recovery.

Accepted terminal or late artifacts are copied into the adapter-owned
journal-adjacent store
`.<journal-name>.research-attempt-artifacts/<attempt-id>/sha256-<digest>.artifact`.
The provider output and seal roots must be disjoint. Sealing verifies lexical
and resolved containment, path components and files against symlink/reparse
traversal, single-hard-link regular-file identity before/during/after copy,
declared size and SHA-256, and collision-safe publication. The exact sealed
inventory is journaled. `verify_sealed_artifacts` accepts only that exact
recorded inventory and reopens and rehashes the canonical seal bytes before an
upstream semantic owner may admit them as Evidence.

An injected `SourceVerifier` must prove the exact launch worktree before the
journal records `launch_requested` or a provider is called. `GitSourceVerifier`
defines its source digest as SHA-256 over the raw
`git ls-tree -r -z --full-tree HEAD` bytes; callers using another canonical
source digest must inject a verifier implementing that exact algorithm.

Providers return a typed `ResourceEnforcementReport`. Each intent carries an
`ExecutionPolicyRequirements` value with explicit minimum enforcement for
resources, tools, network, and sandbox. Enforcement levels are ordered
`unsupported < best_effort < hard`; dispatch fails before provider effect when
any reported category is below its frozen minimum. The adapter does not infer
minimums from data sensitivity, evaluation status, or any other semantic label.

SQLite stores only bounded identifiers, safe lifecycle metadata, digests, and
absolute paths. Prompt and provider-output bodies remain outside SQLite;
accepted artifact bytes live in the adapter-owned seal store. Restart recovery
never launches work.

`CodexExecProvider` invokes only the noninteractive CLI boundary using exact
frozen `--model`, `--profile`, and `--sandbox` arguments plus JSON output and
ephemeral state. Its wall-clock timeout and post-run output-size check are
best-effort; vCPU, memory, disk, tool, and network enforcement are unsupported
by the bare local CLI provider. Callers must select compatible explicit minima.
It never uses Desktop/UI automation or the dangerous sandbox bypass. Unit tests
use the fake provider or subprocess stubs and never launch real Codex. Nothing
in this package establishes live-provider behavior, mathematical correctness,
Admission, publication authority, or proof.
