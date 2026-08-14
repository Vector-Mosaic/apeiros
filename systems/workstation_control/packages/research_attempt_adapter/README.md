# Research Attempt Adapter

This internal Workstation Control package owns concrete research Attempt
identity, lifecycle, provider references, cancellation, fencing, retry, and
restart reconciliation. It is an execution adapter, not a research scheduler,
Mission coordinator, mathematical Evidence authority, or proof-state writer.

Intent binding `wc.research_attempt_intent_binding.v5` freezes exact ID and
SHA-256 pairs for the Project, Mission, Session, Context, semantic work unit,
execution configuration, coordination authority, and authorization authority.
Branch and Strategy ID/digest pairs are either wholly present or wholly absent,
so Mission-support work has no fabricated Branch owner. The binding also
freezes the provider/model/reasoning-effort profiles, sandbox, source commit/tree digest,
requested vCPU, memory, disk, timeout and output ceilings, exact allowed-tool
set, network policy/allowlist, cancellation policy, working directory, prompt,
output root, issuer execution-policy digest, Context-composition-policy digest,
provider-input-capability digest, and sorted exact source-attachment inventory.
These values are operational bindings; the adapter does not interpret their
research meaning.

The SQLite journal schema is version 6 and append-only. An Attempt is persisted
before a provider can be called. Ambiguous launch or cancellation effects become
`unknown`, block blind retry, and may only be inspected by reconciliation. A
semantic retry is allowed only after a known failed or cancelled Attempt; it
retains a byte-identical binding digest and receives a new Attempt ID and
sequence. Earlier journal schemas fail closed and are not migrated by this
package.

After input staging, `ResearchAttemptAdapter.issue_prepared_attempt_receipt`
may issue a process-sealed `PreparedAttemptReceipt` v2 over the exact current
PREPARED journal-v6 projection. It binds Attempt/chain/sequence/predecessor,
fence, intent semantic and operational digests, the complete record projection,
the exact provider/model/reasoning effort, and the deterministic staged inventory. Public structural construction or
alteration carries no issuer authority. The Store-facing
`verify_issued_prepared_attempt_receipt` operation reopens the current journal,
requires the exact active fence, complete retry lineage, durable staging event,
and verified source/staged bytes, then rejects stale or substituted receipts.
The receipt is observation-only: it authorizes no dispatch, retry, settlement,
Admission, or mathematical conclusion. Its process-local seal is not persisted;
after restart the adapter reissues from journal truth.

For a terminal Attempt, `issue_attempt_termination_observation` may issue a
process-sealed `AttemptTerminationObservation` v2 over the exact current
journal-v6 record and its complete ordered event history. The fact binds the
Attempt chain/sequence/predecessor, fence and intent identities/digests,
record and history digests, exact termination event, closed termination class,
and provider-effect certainty. A primary on-time provider observation is bound
separately from the latest terminal late observation. In particular, an
`unknown` Attempt remains `unknown_effect` even when later terminal provider
evidence is preserved; that evidence never becomes its primary resolution.
Provider launch rejection and cancellation before launch are distinct
pre-effect classes, while a known provider cancellation records whether a
provider cancellation request crossed the durable journal boundary.
`verify_issued_attempt_termination_observation` reopens the current journal,
revalidates the exact retry lineage and event history, reissues the fact, and
rejects structural forgeries, alterations, and stale observations. This value
is observation-only and conveys no retry, operational closeout, settlement,
Admission, dispatch, or mathematical authority. Its process-local seal is not
persisted and must be reissued from journal truth after restart.

`ProviderInputCapability` v3 is provider-issued technical truth, not execution
authorization. It binds the exact provider/profile/model/reasoning-effort identity, closed
`stdin_prompt` transport, hard prompt-byte ceiling, closed deterministic
measurement profile, hard prompt-unit ceiling, nullable qualification-receipt
digest, attachment count/byte ceilings, sorted media and encoding support,
binary-encoding support, staged-input support, and a canonical digest. A
measurement profile defines local units; it is not silently treated as an exact
vendor tokenizer. Callers cannot supply a free capability mapping.
`ResearchAttemptAdapter.input_capability` returns the registered provider's exact
record. `assess_prompt_bytes` validates the provider's raw measurement and
issues a process-sealed `PromptInputAssessment` v2 over immutable bytes before
CAS installation, binding the capability, provider/profile/model/reasoning effort, prompt digest
and byte length, measurement profile, measured units, and fit result. Public
structural construction does not carry issuer authority. Creation owners can
call `verify_issued_prompt_assessment` with the live value and exact bytes to
verify its seal and reissue current provider truth immediately before commit;
only the structural document and digest persist. Prepare and both dispatch
pre-effect gates reissue and independently validate the assessment. Mission
policy may narrow provider limits but cannot raise them.

For every prepared Attempt, journal v6 records the exact source descriptors and
the deterministic Workstation-derived layout before the first copy effect. The
adapter copies each verified regular source file into
`.<journal-name>.research-attempt-inputs/<attempt-id>/<logical-name>`. Logical
names are canonical portable relative paths; absolute, empty, dot, dot-dot,
reserved, duplicate, and Windows case-fold-colliding names fail closed. Source,
staging, provider-output, and artifact-custody boundaries must be disjoint.
Copy and pre-launch verification reject symlink/reparse traversal, containment
escape, hard-link identity conflicts, size/digest drift, layout collisions, and
source or staged-copy mutation. Zero-byte files and nullable binary encoding are
valid. Reopen reconstructs the exact journaled layout and recovery never stages,
launches, or repairs it implicitly.

Providers never receive the full Attempt intent or CAS/source paths. The
adapter derives one closed `ProviderExecutionSpec` v3 containing only the opaque
Attempt binding digest, provider/profile/model/reasoning effort, operational policy and minima,
working/output paths, prompt digest/length/assessment binding, and
non-authoritative staged-copy layout. Immediately before launch, the adapter
reopens and rehashes the private prompt source and passes immutable prompt bytes
through `LaunchRequest`; its representation hides the bytes, and process
metadata never stores them. Reconcile receives only digest/length/assessment
bindings, never a prompt body or path. An attachment-capable provider may
receive one staging root, not individual source paths; provider-visible copies
may mutate and are never canonical Evidence. The Context packet itself remains
the singular stdin prompt and is not duplicated as a staged attachment.

Provider observations and output are untrusted input. An observation must carry
the frozen `provider_id`; its first legitimate `provider_ref` may bind under
that provider and is immutable afterward. A wrong provider ID or foreign
reference records `unknown`, evidence-only state under the original reference,
admits no foreign artifact, and cannot clear recovery.

Accepted terminal or late artifacts carry an exact media type and nullable
encoding and are copied into the adapter-owned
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
The fixed fake provider used by tests makes its reported hard output ceiling
falsifiable: launch persists the exact Attempt binding and requested
`max_output_bytes`, and launch, cancellation, reconciliation, and explicit
observation installation all reject an aggregate artifact declaration above
that ceiling or a changed backend binding. The adapter independently reopens
every admitted artifact and validates its actual size and digest, so failed and
cancelled observations cannot bypass the same output bound. This synthetic
enforcement supports disposable adapter qualification only; it is not a claim
about Codex or another live provider.

SQLite stores only bounded identifiers, safe lifecycle metadata, digests,
attachment descriptors, deterministic staging paths, artifact media/encoding,
and other absolute operational paths. Prompt, staged-input, and provider-output
bodies remain outside SQLite; accepted artifact bytes live in the adapter-owned
seal store. Restart recovery never launches work.

`CodexExecProvider` invokes only the noninteractive CLI boundary under the
repository-owned RH cognitive policy: provider `openai`, model
`gpt-5.6-sol`, and session reasoning effort `ultra`. It passes exact frozen
`--model`, `model_provider`, `model_reasoning_effort`, and `--sandbox`
configuration with `--strict-config`, `--ignore-user-config`, and
`--ignore-rules`; any mismatch fails before process creation. Formal Attempts
also disable both native multi-agent feature lanes, and JSONL validation rejects
any child/collaboration event, so Goal-mode native delegation remains the sole
recursive agent boundary. It also rejects exact structured model-reroute events
and, because Codex Exec 0.144.1 projects reroutes into a lossy generic error
item, conservatively rejects every completed runtime error item without reading
its message text. Process metadata v4 and completion metadata v4 bind the
requested provider/model/effort, `multi_agent_enabled: false`, and the closed
runtime-evidence counts; they do not claim an unexposed backend response model.
On Windows it resolves the shell-false-compatible `codex.cmd` or
`codex.exe` executable rather than relying on a PowerShell command alias. Its
unqualified code-versioned capability for this tranche permits at most 262,144
UTF-8 prompt bytes and 262,144 `utf8_bytes_v1` units, with a null qualification
receipt. Null means that no separate qualification receipt is claimed; it does
not disable exact prompts within this conservative code-owned ceiling. The
capability also permits UTF-8 `application/json`,
`application/x-ndjson`, and `text/plain`; it reports zero attachment count and
bytes, no binary encoding, and no staged-input support. Codex argv never uses
`--add-dir`; generic staging remains qualified only through the fixed fake
provider. No larger Codex stdin limit is advertised until a separate bounded
exact-source qualification supplies its receipt and supports a code-versioned
measurement profile. Codex output
declares and strictly validates UTF-8 text, JSON, or JSONL before sealing:
`final_message` and `stderr` are `text/plain`, `process_record` is
`application/json`, and `codex_jsonl` is `application/x-ndjson`. Its wall-clock
timeout and post-run output-size check are best-effort; vCPU, memory, disk, tool,
and network enforcement are unsupported by the bare local CLI provider. Callers
must select compatible explicit minima. It never uses Desktop/UI automation or
the dangerous sandbox bypass. Unit tests use the fake provider or subprocess
stubs and never launch real Codex. Nothing in this package establishes
live-provider behavior, mathematical correctness, Admission, publication
authority, or proof.
