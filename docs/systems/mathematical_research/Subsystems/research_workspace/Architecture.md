[Private operational or separate-project material omitted.]

# Research Workspace Implementation Blueprint

## Navigation and authority

- [Mathematical Research Vocabulary](../../Vocabulary.md) owns the accepted
  meanings applied here.
- [Mathematical Research Architecture](../../Architecture.md) owns the
  mathematical constitution and cross-system boundaries.
- [Autonomous Mission ADR](../../../../adr/20260809_mathematical_research_autonomous_mission_architecture.md)
  owns the replacement decision.
- [Workstation Control Architecture](../../../workstation_control/Architecture.md)
  owns raw Attempt execution and provider effects.
- [Status](Status.md) owns current implementation truth. This target document
  must not be read as proof that the complete loop exists.

## Intended outcome

The Research Workspace is the durable, non-authoritative operating substrate
for autonomous work on RH. It must:

1. bind one finite Mission to an exact owner-rooted or system-rooted
   cost/effects envelope;
2. let autonomous Strategy select and continue mathematical work inside that
   envelope;
3. construct useful, expandable Context rather than intentionally incomplete
   packets;
4. dispatch bounded Sessions through one generic Workstation-owned Attempt
   route;
5. preserve exact Evidence, objections, failures, resource use, and recovery;
6. synthesize Session results into Candidates and further Strategy decisions;
7. prepare role-separated autonomous Admission without becoming a second
   mathematical authority; and
8. fail closed before any unbound provider, network, canonical, destructive,
   public, or other external effect.

The unit of work is one autonomous Mission. A build card, verification target,
or historical receipt is only a checkpoint.

## Present truth and non-goals

The repository has substantial reusable foundations: canonical RH state,
Campaign-v4 research history, immutable workbench identities, an inactive
SQLite/CAS workspace, exact-source binding, provider fencing, sealed artifacts,
recovery, and Card 11 owner assurance. Those foundations do not yet constitute
the complete autonomous loop.

The target does not:

- establish RH or assign proof probability;
- let worker agreement, tests, execution success, or numerical evidence become
  mathematical truth;
- give Workstation Control Strategy, Candidate, Admission, or proof authority;
- create a parallel theorem ledger, provider path, scheduler, or public route;
- require case-by-case owner intervention for mathematics inside an effective
  Mission envelope; or
- claim that a real RH Mission is active.

Campaign v4 remains the incumbent coordinator until one explicit exclusive
cutover. Effective Campaign and Mission coordination cannot overlap.

## Ownership

### Mathematical Research

Mathematical Research owns:

- Project, Mission, Proof Program, Discovery Branch, Strategy Item, Context
  Manifest, Research Session, Candidate, Evidence Item, and Admission meaning;
- the semantic Session intent and result interpretation;
- exactly-once Session settlement and Mission resource accounting;
- mathematical collision, synthesis, continuation, and role separation;
- the sole preparation route into canonical Admission.

### Workstation Control

Workstation Control owns:

- concrete Attempt identity and lifecycle;
- provider/model invocation, process control, cancellation, timeout, and retry
  mechanics;
- exact-source, working-location, tool, network, provider, and resource fences;
- append-only execution journaling, recovery, and reconciliation;
- raw telemetry and sealed result artifacts.

### Operational authority sources

An effective Mission binds a stable `authority_source_ref`. The allowed
authority modes are:

- `owner_root`;
- `system_root`;
- `owner_expansion`;
- `system_expansion`; and
- `restrictive_descendant`.

An owner or exact system policy may establish or expand the cost/effects
envelope. A restrictive descendant may narrow existing rights but cannot add
rights or restore revoked rights. Autonomous mathematical decisions inside the
effective envelope do not need a new authority revision.

Owner-only actions remain owner-only where governing policy says so, including
final shared-infrastructure destruction and public disclosure of a purported
complete RH result. System policy cannot silently manufacture those rights.

## One target topology

The target uses existing owners rather than parallel mechanisms:

- the canonical RH state and validator remain the only mathematical authority;
- `research_core` owns Mission-through-Admission semantics;
- one WorkspaceStore owns non-authoritative Mission state;
- one content-addressed Evidence store owns immutable artifacts;
- Workstation Control's Research Attempt adapter owns provider execution;
- the existing remote-compute route remains the only source-bound heavy-compute
  path;
- ordinary logging and receipts remain evidence, never proof authority.

No target component writes canonical mathematics directly. Admission prepares
and validates an exact delta; the canonical writer applies it atomically or not
at all.

## Identity and data invariants

Every durable identity is immutable once referenced. Revisions create new
identities linked to predecessors. Derived projections are rebuildable and do
not become alternate authority.

A Mission revision binds at least:

- Mission id and revision;
- finite objective and closeout conditions;
- `coordination_mode = bounded_autonomous_control`;
- `authority_source_ref` and authority mode;
- effective provider, model, tool, network, and filesystem policy;
- resource ceilings, expiry, pause/revocation state, and notification policy;
- exact source and schema compatibility requirements.

A Research Session binds at least:

- one semantic role and exact question;
- Mission, Strategy, Branch, Candidate, and Context references as applicable;
- expected outputs and evidence strength;
- resource request and settlement policy;
- invalidation conditions and retry semantics.

An Attempt binds before provider effect to the exact Session intent, Mission
authority, source revision, provider/model profile, tools, network, resource
request, working location, inputs, and output contract. Any mismatch fails
closed.

Evidence is content-addressed and records provenance, independence disclosures,
strength, limitations, and non-inferences. A digest identifies bytes, not
mathematical meaning or sufficiency.

## Autonomous Mission lifecycle

### Establish and activate

1. Resolve an owner-root or system-root authority source.
2. Validate exact source, schema compatibility, resource ceilings, providers,
   tools, network, paths, expiry, and emergency controls.
3. Reconcile prior journal state and prove no conflicting coordinator lease.
4. Create the Mission revision and its initial Strategy portfolio atomically.
5. Activate only after durable readback reproduces the effective envelope.

Activation grants operational capacity only. It changes no canonical
mathematics.

### Select, contextualize, and dispatch

1. Strategy selects an eligible mathematical unit from current canonical state,
   Evidence, collision data, and opportunity cost.
2. Context records useful included material, known omissions, permitted
   retrieval, and invalidation rules.
3. The Session intent binds the exact semantic assignment and output contract.
4. Mathematical Research requests one generic Attempt from Workstation
   Control.
5. Workstation Control persists the Attempt before any provider effect and
   returns only through the versioned result envelope.

Context may expand during legitimate research within the Mission envelope.
Security, licensing, privacy, cost, relevance, and finite-scope restrictions
remain valid; artificial deprivation for scoring does not.

### Ingest, synthesize, and continue

1. Verify the result envelope, Attempt identity, source, fences, and sealed
   artifacts.
2. Ingest output as Evidence with its actual strength and limitations.
3. Settle the Session and resource aggregate exactly once.
4. Detect collisions with existing canonical items, Candidates, Branches,
   Evidence, and prior failed mechanisms.
5. Synthesize the result into a Candidate update, Branch update, new question,
   Exact Refutation proposal, No-Result, or another Strategy decision.
6. Continue autonomously while useful work remains inside the effective
   envelope.

Late, unknown-effect, mismatched, or unverifiable output is Evidence at most.
It cannot settle the Session, clear a hold, trigger an automatic retry, or
enter Admission as accepted output.

### Pause, recover, and close

Restrictive authority revisions, exhausted ceilings, expiry, source drift,
provider ambiguity, unknown effect, security faults, or invariant violations
pause affected work. Recovery is readback-first and never launches work.

Restart reconciliation derives state from durable Mission, Session, Attempt,
Evidence, and journal records. It must not infer success from process exit,
silence, or an unsealed artifact. Retrying requires a new Attempt identity
linked to the same byte-identical Session intent; a semantic change requires a
new Session.

Mission closeout records resource use, Session dispositions, Evidence,
Candidates, unresolved objections, open questions, and any proposed Admission
cases. Closeout itself has no mathematical effect.

## Autonomous Admission

Admission is a role-separated autonomous membrane:

1. a Candidate author or synthesizer prepares an exact Admission Case;
2. independent reviewer roles attempt falsification, dependency checking,
   assumption checking, scope checking, and source verification;
3. deterministic or formal checkers run where applicable;
4. an admission role that did not author the Candidate decides the exact case;
5. the canonical writer applies the exact authorized delta atomically;
6. Context and derived projections invalidate and regenerate after commit.

Author and admitting roles must be disjoint for the same Candidate. Provider,
process, or model diversity may strengthen Evidence but does not substitute for
role separation or a valid proof.

A purported complete proof or disproof enters a preservation-first A1 hold.
Fresh-context adversarial review begins from the exact sealed Candidate and
Evidence. No automatic canonical, public, or external effect follows.

## Controls and external effects

Research-control operations may pause, resume, narrow, revoke, or close
semantic work. Operator-control operations may cancel processes, disable a
provider, preserve artifacts, or invoke emergency failback. Their identities,
effects, and audit records remain distinct.

Normal Mission operation must be possible without an owner in the mathematical
loop. A new authority source is required before any expansion beyond effective
cost, provider, network, credential, filesystem, infrastructure, or disclosure
rights. Public communication is owner-governed and outside Admission.

Alerts report invariant failures, holds, resource exhaustion, security issues,
unknown effects, and authority requests. They do not become mathematical
votes.

## Security

- Secrets, credentials, provider tokens, and restricted infrastructure data
  never enter Context, Evidence, prompts, logs, receipts, or canonical state.
- Provider and network access is explicit and fail-closed.
- Task-owned roots, journals, and artifacts use restrictive permissions.
- Untrusted model output is treated as content, never as a command or authority
  source.
- Source identity and output artifacts are verified independently of provider
  self-report.
- Sensitive purported complete results remain private until owner-governed
  disclosure.

## Card 11 assurance retained

Card 11 remains valid assurance for its exact operational boundary:

- C11-G qualified task-explicit destructive-operation protection on a
  disposable root and exact source;
- C11-H established an authenticated, quiesced pre-cutover observer root with
  startup/readback, fencing, backup, rollback, and owner control;
- neither receipt grants Mission coordination, provider dispatch, autonomous
  mathematics, canonical mutation, or public effect.

The retained authority and receipts are:

- [Card 11 task-explicit assurance ADR](../../../../adr/20260806_card11_task_explicit_qualification_assurance.md);
- [Card 11 live-activation assurance ADR](../../../../adr/20260806_card11_task_explicit_live_activation_assurance.md);
- [C11-G receipt](../../Operations/Receipts/Research_Workspace_Card11_G_Task_Explicit_Qualification_2026-08-06.md);
- [C11-H receipt](../../Operations/Receipts/Research_Workspace_Card11_H_Live_Activation_2026-08-07.md).

[Private operational or separate-project material omitted.]

## Replacement and migration

The generic route replaces obsolete parallel runtime rather than wrapping or
preserving it:

1. introduce the generic Mission, Session intent, Attempt result, Evidence, and
   lifecycle contracts;
2. port valid source/fence/journal/seal/recovery/failback mechanics;
3. redirect all callers and verification;
4. inventory and migrate any retained current data that has continuing value;
5. delete obsolete code, schema, fixtures, tests, targets, docs, generated
   routing, artifacts, and caches;
6. prove the retired route has no active callers or data dependencies.

No optional, disabled, or compatibility copy remains. A temporary migration
reader is permitted only for a demonstrated retained database, with an exact
migration-and-delete trigger.

## Verification and activation gates

The replacement must prove, on disposable state:

- schema closure and immutable identity;
- owner-root and system-root authority resolution;
- expansion and restrictive-descendant monotonicity;
- exact-source, provider, model, tool, network, resource, and path fencing;
- persist-before-effect Attempt journaling;
- cancellation, timeout, late-output, unknown-effect, and retry behavior;
- content-addressed sealing and admission-time rehash;
- exactly-once Session settlement and Mission accounting;
- crash recovery, restart reconciliation, backup, restore, and failback;
- useful Context expansion and invalidation;
- Strategy selection, collision detection, synthesis, and continuation;
- author/admitter separation and canonical atomicity;
- zero canonical, public, or other external effect during qualification.

Only after replacement deletion and disposable verification may one bounded
real RH Mission be activated. Its result may be useful progress, an Exact
Refutation, a partial lemma, a No-Result, or a newly exposed gap. None of those
outcomes establishes RH without valid Admission.

## Current implementation boundary

The intended generic contract names are
`research_session_execution_intent`,
`research_attempt_result_envelope`,
`mission_attempt_runtime`, and `mission_runtime`. Their actual implemented
status is reported only in [workspace Status](Status.md) and
[workspace Testing](Testing.md).

Autonomous Strategy selection, Context construction, multi-Session scheduling,
semantic synthesis, autonomous Admission, canonical mutation, and public effect
remain target-only until current docs cite passing implementation evidence.
