[Private operational or separate-project material omitted.]

# Mathematical Research Vocabulary

## Authority and use

This document is the canonical system-scoped authority for accepted
Mathematical Research term meaning. It owns the distinctions, qualification
boundaries, non-claims, and applying-owner routes for the terms admitted below.

It does not own mathematical statements or verdicts, proof or Evidence bytes,
schemas, storage, lifecycle procedures, current implementation state,
activation decisions, operational commands, or verification results. Those
remain with their applying owners. An applying document may specialize a term
within its stated scope, but it may not silently redefine the term.

Read this file after [the system index](INDEX.md) and before task-relevant
current, target, or applying documents.

## Admission rule

A term belongs here only when it has system-specific meaning that must remain
coherent across Mathematical Research owners, or when misunderstanding it would
materially damage a truth, authority, research-coordination, or cross-system
boundary. Ordinary mathematical vocabulary, theorem-project formulas, claim
IDs, schema-field inventories, lifecycle enums, implementation class names,
and receipt-local language remain with their narrower owners unless they later
meet that threshold independently.

## Horizon and proof boundary

This Vocabulary states accepted meaning now but is application-horizon-neutral.
[Status](Status.md), [Behavior](Behavior.md), [Contracts](Contracts.md),
[Data](Data.md), [Testing](Testing.md), and the applying target documents own
whether a concept is current, target, qualified only against synthetic or
disposable inputs, live, persisted, implemented, or deferred.

Inclusion here never proves that an entity exists, a schema or store
materializes it, a gate has been crossed, a claim is true, an Evidence item is
sufficient, a Candidate is admitted, a Campaign or Mission is authorized, or a
theorem has advanced. Worker agreement, campaign completion, computation,
qualification, implementation, polished prose, and repeated green checks
cannot acquire mathematical effect through this document.

## Conceptual reading order

The terms form four connected groups:

1. **Mathematical authority:** Canonical Mathematical Item, Proof Program,
   Admission, Evidence Item, Exact Refutation, and No-Result.
2. **Non-authoritative research work:** Discovery Branch, Strategy Item,
   Candidate, Context Manifest, Research Session, and Mission.
3. **Process qualification:** Discovery-Fitness Qualification, which evaluates
   one exact research configuration without becoming mathematical authority.
4. **Incumbent coordination:** Native Research Campaign, whose current
   Campaign-v4 authority remains distinct from the accepted Mission model.

## Canonical terms

### Canonical Mathematical Item

**Purpose.** Preserve one stable mathematical identity and one explicit
audited verdict while allowing several proof programs, research approaches,
and non-authoritative workbench objects to refer to the same mathematics.

**Definition and scope.** A Canonical Mathematical Item is a definition,
proposition, current audited verdict, admitted dependency, implication,
refutation, or applicability relation registered in the theorem project's
mathematical authority. A structurally admitted Proof Program is also a
Canonical Mathematical Item. Current `research_state.json` object and claim
records are applying representations of this authority; they do not create a
second term meaning.

**Truth and non-claim boundary.** *Canonical* means registered in the exact
mathematical authority at an explicit verdict. It does not mean true. An open
or unproved proposition can be canonical. An **Admitted Result** is narrower:
it is mathematics admitted as verified, verified under recorded conditions, or
exactly refuted. Merely registering an open proposition does not make it an
Admitted Result.

**Distinctions and relationships.** Evidence may support an item but is not the
item. A Candidate may propose mathematics but is not canonical. Admission may
authorize a verdict transition; Strategy, Session, Mission, Campaign, compute,
and derived views cannot.

**Applying owners.** [Architecture](Architecture.md) owns the logical identity
and authority model. [Contracts](Contracts.md) and the canonical state schema
own the current record contract. [Data](Data.md) owns the current transaction
and storage representation. [Status](Status.md) owns current item and project
state.

**Intentionally deferred.** Any physical split, replacement, or migration of
the current whole-document mathematical authority requires its own accepted
architecture and migration decision. This term does not choose that design.

### Proof Program

**Purpose.** Permit several logically distinct approaches to one theorem while
preserving one mathematical authority and preventing one route's assumptions,
gaps, or prohibitions from being universalized silently.

**Definition and scope.** A Proof Program is a Canonical Mathematical Item that
describes one logical architecture ending at a theorem target. It carries its
graph, assumptions, circularity map, target composition, applicable
restrictions, and edge verdicts. Structural Admission certifies that identity
and structure; it does not discharge the program's open obligations.

**Truth and non-claim boundary.** A structurally admitted Proof Program is not
a completed proof, and a derived frontier reaching only part of the graph is
not partial proof of the theorem. The current theta/Stieltjes DAG is a
compatibility projection until program identity is structurally admitted; its
existence does not impose its route-specific objects or obligations on an
orthogonal program.

**Distinctions and relationships.** A **Certified Frontier** is the derived
boundary between admitted usable mathematics and unresolved dependencies in
one Proof Program; it is never authored independently. A **Construction
Cursor** is the obligation currently receiving Strategy attention and does not
define the program's frontier or the universe of discovery.

**Applying owners.** [Architecture](Architecture.md) owns program topology,
frontiers, and composition. [Reference Model Qualification](Reference_Model_Qualification.md)
owns the current compatibility projection and its qualified read-only scope.
[Status](Status.md) owns the current implemented program/gap view.

**Intentionally deferred.** A live multi-program schema, program-admission
workflow, and physical program store are not established by this entry.

### Admission

**Purpose.** Provide the sole membrane through which reviewed research may
authorize a change to canonical mathematics.

**Definition and scope.** Admission is the ordered system process:
`case and Evidence -> independent review -> final Admission Decision -> atomic
canonical commit -> context invalidation and derived regeneration -> Strategy
reaction`. An **Admission Case** contains the exact subject, Evidence,
objections, provenance, proposed canonical delta, and review record. An
**Admission Decision** is the separately authorized final disposition that may
authorize that exact delta. Neither is a second verdict store.

**Truth and non-claim boundary.** Only the final independently grounded
Admission Decision may authorize canonical change, and the canonical
transaction must still succeed. Case preparation, simulation, shadow replay,
review evidence, worker votes, Mission authorization, green tests, qualification,
or post-commit rebind cannot decide mathematical truth. A rejected case changes
no canonical mathematics, although its Evidence may be retained.

**Distinctions and relationships.** Admission is the enduring mathematical
membrane, not an alias for the descriptive Admission Pilot Gate. The incumbent
whole-document canonical transaction applies an authorized decision; workspace
Admission preparation and rebind remain procedural consumers, not alternate
writers or decision owners.

**Applying owners.** [Architecture](Architecture.md) owns the enduring ordering,
independence, correction, and failure model. [Research Protocol](Operations/Research_Protocol.md)
owns the current claim-admission procedure. [Contracts](Contracts.md) owns
current claim and preparation contracts. The
[Research Workspace blueprint](Subsystems/research_workspace/Architecture.md)
owns preparation, pilot, and rebind application without independent verdict
authority.

**Intentionally deferred.** A future full Admission Case schema or successor
physical transaction is not selected here. The incumbent canonical writer
remains authoritative until a separate approved decision changes it.

### Evidence Item

**Purpose.** Preserve exactly what supports, challenges, reproduces, or
documents research without letting artifact existence or volume masquerade as
mathematical authority.

**Definition and scope.** An Evidence Item is one immutable or
content-addressed evidentiary act or package: a proof, witness, source, review,
computation, certificate, environment, or receipt with its exact subject,
scope, strength, limitations, provenance, independence disclosures, and
non-inferences. Distinct reviews or executions may remain distinct Evidence
Items even when they share the same bytes.

**Truth and non-claim boundary.** Evidence never promotes itself. Its strength
remains what was actually established: heuristic, numerical diagnostic, exact
finite identity, rigorous bounded result, conditional theorem, general theorem,
formal certificate, or exact counterexample as applicable. Repetition,
precision, compute scale, worker agreement, confidence, qualification, or
deduplication cannot upgrade that strength.

**Distinctions and relationships.** Evidence may support a Canonical
Mathematical Item, Admission Case, Candidate, Session, Campaign closeout, or
reproduction. It is not any of those objects. A content digest identifies
bytes, not mathematical meaning, provenance, independence, or sufficiency.

**Applying owners.** [Architecture](Architecture.md) owns Evidence's logical
role and proof-strength boundary. [Data](Data.md) and [Contracts](Contracts.md)
own current source/receipt records and inactive workspace Evidence/CAS
representation. [Security](Security.md) owns sensitive-proof handling.
[Testing](Testing.md) owns what executable Evidence can and cannot establish.

**Intentionally deferred.** This entry does not assert a live Evidence CAS,
select retention/deletion policy, or resolve a future migration from current
sources and receipts. Current qualification or implementation status remains
with the applying current-truth documents.

### Exact Refutation

**Purpose.** Prevent failure of an argument, method, search, implementation, or
campaign from being reported as falsity of a mathematical proposition.

**Definition and scope.** An Exact Refutation is either an exact
counterexample satisfying the proposition's hypotheses or a valid proof of its
negation. A mechanism-class obstruction qualifies only when the mechanism class
was defined before or independently of the test and the proof covers that
class. Every refutation records the exact statement or class, witness or proof,
hypothesis check, scope, Evidence, and explicit non-exclusions.

**Truth and non-claim boundary.** An invalid derivation, failed bounded search,
out-of-scope numerical result, failed representation, failed implementation,
repeated effort, or judgment of hopelessness is not an Exact Refutation.
Method failure is not theorem failure. A refuted child does not close its
parent without another valid proof.

**Distinctions and relationships.** A current **Counterexample Gate** is an
applying contract record whose exclusion authority cannot exceed its admitted
exact scope. A structural obstruction is not a generic negative result; it
requires a general no-go proof for its predefined class. No-Result and invalid
derivation remain non-refuting.

**Applying owners.** [Architecture](Architecture.md) owns the constitutional
meaning and scope rule. [Research Protocol](Operations/Research_Protocol.md)
owns the current counterexample and route-disposition procedure.
[Contracts](Contracts.md) owns current claim/refutation and counterexample
record requirements.

**Intentionally deferred.** Specific theorem-project witnesses, mechanism
classes, counterexample IDs, and schema enums remain with their project and
contract owners rather than becoming Vocabulary entries.

### No-Result

**Purpose.** Record an honest bounded research outcome without converting lack
of success into negative mathematical evidence.

**Definition and scope.** No-Result means an authorized bounded research
attempt did not produce the required result within its stated question, method,
scope, and budget. Current contracts may spell the outcome `no_result` or
`no_result_within_budget`; those are applying representations of this meaning.

**Truth and non-claim boundary.** No-Result is mathematically neutral. It
cannot make a proposition false, establish an Exact Refutation, create or
strengthen a Counterexample Gate, close a theorem edge, or prove that further
work is hopeless. It may affect attention only through a separately justified
continue, pause, reframe, or successor decision.

**Distinctions and relationships.** No-Result differs from invalid derivation,
which identifies a defect in an argument; Exact Refutation, which changes truth
at exact scope; and dormancy, which is a Strategy disposition. A further wave
after No-Result requires a materially new opportunity rather than an automatic
budget reset.

**Applying owners.** [Architecture](Architecture.md) owns separation of truth,
research yield, and attention. [Research Protocol](Operations/Research_Protocol.md)
and [Contracts](Contracts.md) own current Campaign outcome and route-decision
application. [Status](Status.md) owns current route dispositions.

**Intentionally deferred.** Outcome enum spellings and campaign-specific
closeout fields remain in Contracts; this entry does not create a universal
attempt-count or stopping rule.

### Discovery Branch

**Purpose.** Give a research question durable identity without granting it
mathematical authority or confusing it with the Strategy that currently funds
or pauses it.

**Definition and scope.** A Discovery Branch is a stable, non-authoritative
research question with distinct leverage, representation, genealogy, target
hook, maturation envelope, retained residue, recombination hooks, future
context guidance, and explicit non-claims. **Branch** is a controlled shorthand
only when the Mission/workbench identity context is clear.

**Truth and non-claim boundary.** A Discovery Branch remains mathematically
open unless exact admitted Evidence closes a proposition or predefined class.
Its creation, activity, dormancy, succession, Mission authorization, or
closeout changes no mathematical verdict. A worker or compute job is not a
Branch merely because it ran.

**Distinctions and relationships.** Branch owns the question and leverage;
Strategy owns attention. Mission may authorize Branch creation but does not
own or delete it. The incumbent Campaign-v4 `branch_id` is a stable
campaign-local route identifier, not automatically the durable Discovery
Branch identity or a separate branch registry. Historical Campaigns do not
become Discovery Branches by inference.

**Applying owners.** [Architecture](Architecture.md) owns the general identity,
continuation, dormancy, succession, and exclusion boundaries.
[Contracts](Contracts.md) owns the current Campaign-v4 branch identifier.
[Reference Model Qualification](Reference_Model_Qualification.md) owns the
qualified synthetic Branch meaning. The
[Research Workspace blueprint](Subsystems/research_workspace/Architecture.md)
owns the inactive persistent identity application.

**Intentionally deferred.** Any reviewed migration or identity mapping from
Campaign branch identifiers or historical records into durable Discovery
Branches remains deferred. No automatic conversion is authorized.

### Strategy Item

**Purpose.** Keep allocation and attention decisions separate from the
identity of a research question and from mathematical truth.

**Definition and scope.** A Strategy Item is the non-authoritative owner of the
current allocation, Construction Cursor, `active`, `ready_unallocated`,
`dormant`, or `superseded` attention state, opportunity-cost judgment, budget, continuation,
pause, revival, and
successor decision for exactly one Discovery Branch. **Strategy** is a
controlled shorthand in the workbench context. When work is selected, Strategy
also owns one typed ready-unit capsule; downstream Context, Session, dispatch,
and views bind its digest rather than reauthoring its meaning.

**Truth and non-claim boundary.** Strategy cannot define or change a Branch's
mathematical content, canonical verdict, admitted applicability, or proof
frontier. Active does not mean true or promising. Dormant means mathematically
open, preserved, and not currently allocated. Supersession changes attention,
not the older mathematics's truth.

**Distinctions and relationships.** Branch owns identity and leverage;
Strategy owns attention. A Certified Frontier derives from canonical program
state; a Construction Cursor is Strategy focus. Mission supplies authorization
and ceilings but does not replace Strategy's branch-relative decision.
`ready_unallocated` means an eligible unit exists but lacks current authority or
capacity; it is not dormancy or No-Result. Incumbent `open_unallocated` maps
one-way to this target meaning and never coexists as a second state. `redirect`
is only a derived label for continuation/reallocation or an existing linked
successor/supersession transition; it is not a lifecycle state.

**Applying owners.** [Architecture](Architecture.md) owns portfolio,
continuation, dormancy, revival, and supersession meaning.
[Reference Model Qualification](Reference_Model_Qualification.md) owns the
qualified synthetic Strategy subset. The
[Research Workspace blueprint](Subsystems/research_workspace/Architecture.md)
owns inactive persistence and control application.

**Intentionally deferred.** This entry establishes no scoring formula,
proof-progress percentage, permanent allocation ratio, or live autonomous
Strategy mechanism.

### Candidate

**Purpose.** Preserve a definite mathematical possibility for falsification,
construction, or Admission review without allowing it to leak into canonical
truth.

**Definition and scope.** A Candidate is a normalized, non-authoritative
mathematical possibility with exact candidate-local objects, statements,
hypotheses, domains, normalizations, proposed composition, component Evidence
status, gaps, circularity risks, smallest falsifiers, genealogy, and
non-claims. It may propose one lemma, a mechanism, or an entire proof
architecture.

**Truth and non-claim boundary.** Candidate mathematics is `candidate_only`,
has `canonical_effect = none`, and remains not admitted. Even a structurally
complete purported proof Candidate cannot establish a canonical verdict,
satisfy an obligation, activate a counterexample, authorize publication, or
change public proof status. A surviving Candidate triggers independent review,
not promotion.

**Distinctions and relationships.** Candidate is distinct from a Discovery
Branch, which owns the durable question; a Research Session, which performs one
assignment; Evidence, which records support or challenge; and a Canonical
Mathematical Item, which has passed the relevant authority boundary. Mission
may authorize Candidate creation but does not decide its truth.

**Applying owners.** [Architecture](Architecture.md) owns the general Candidate
identity and proof boundary. [Research Protocol](Operations/Research_Protocol.md)
owns current candidate formation, review, and potential-proof handling.
[Reference Model Qualification](Reference_Model_Qualification.md) owns the
qualified synthetic Candidate. [Security](Security.md) owns sensitive potential
proof handling. The [Research Workspace blueprint](Subsystems/research_workspace/Architecture.md)
owns inactive persistence and closure application.

**Intentionally deferred.** No live Candidate store, automatic completeness
classifier, autonomous Admission, or public-release workflow is established by
this entry.

### Context Manifest

**Purpose.** Make research exposure and omission decisions explicit,
reviewable, reproducible, and invalidatable without treating a rendered packet
as authority.

**Definition and scope.** A Context Manifest is the authored record of exact
included references and reasons, intentional omissions and reasons, heuristic
permissions, provenance, authority and write boundaries, circularity and
target-strength restrictions, byte/reference budgets, and invalidation
conditions for one bounded assignment. **Context** is a controlled shorthand
when it clearly denotes this identity.

**Truth and non-claim boundary.** Inclusion is exposure, not mathematical
applicability or proof. Omission is not refutation. Rendering is mechanical: it
cannot infer relevance, applicability, or authority, and it cannot silently
truncate. A stale Context blocks its dependent research or Admission use but
does not mutate canonical mathematics.

**Distinctions and relationships.** The manifest owns selection and omission;
a Context packet is its derived payload. Research Session owns actual
consumption and disclosure deviations. Candidate, canonical, authority, or
renderer changes invalidate a Context only according to its recorded rules;
they never silently retarget it.

**Applying owners.** [Architecture](Architecture.md) owns context authority,
anchoring, and invalidation principles. [Reference Model Qualification](Reference_Model_Qualification.md)
owns authored rendering and the qualified context profiles. The
[Research Workspace blueprint](Subsystems/research_workspace/Architecture.md)
and its [Data model](Subsystems/research_workspace/Data.md) own inactive exact
revision bindings.

**Intentionally deferred.** Automatic semantic selection, model-chosen archive
expansion, and a live Context service are not authorized.

### Research Session

**Purpose.** Represent one bounded semantic research assignment while keeping
mathematical meaning, operational execution, and retries in their correct
owners.

**Definition and scope.** A Research Session is one bounded assignment with one
closed function, role, exact question, authorization, Context, output contract,
disclosures, outputs, Evidence references, outcome, disposition, and
once-settled semantic resource aggregate. `branch_work` binds one Branch,
Strategy, and ready unit. `mission_support` binds an authorized support function
and explicitly has no owning Branch, Strategy, or ready unit, while permitting
exact Program, Branch, or Candidate input references. **Session** is a controlled
shorthand within Mathematical Research.

**Truth and non-claim boundary.** A Session and everything it produces are
non-authoritative until exact mathematics crosses Admission. Session completion,
resource consumption, worker agreement, or operational success changes no
canonical verdict. A worker run is not a mathematical route merely because it
executed, and an ordinary interactive subagent call is not retroactively a
persisted Research Session or recoverable Attempt.

**Distinctions and relationships.** A Session performs one branch-relative or
Mission-support assignment. Multiple operational retries remain one Session
only when the semantic contract is byte-identical. Workstation Control owns
concrete **Attempt** identity, transport, retry, cancellation, provider state,
raw telemetry, and execution receipts; Mathematical Research owns only the
Session's semantic attribution and exactly-once settlement.

**Applying owners.** [Architecture](Architecture.md) owns the semantic identity
and authority boundary. [Reference Model Qualification](Reference_Model_Qualification.md)
owns the qualified synthetic Session. The
[Research Workspace blueprint](Subsystems/research_workspace/Architecture.md)
and [Data model](Subsystems/research_workspace/Data.md) own inactive binding and
settlement application. [Worker Host Control](../workstation_control/Subsystems/worker_host_control/INDEX.md)
owns concrete execution-evidence and Attempt meaning; no competing local
Attempt definition is admitted here.

**Intentionally deferred.** No live Mission Session, authenticated native
Attempt adapter, provider dispatch, or automatic retry policy is established
by this entry.

### Mission

**Purpose.** Bind a finite cross-Session research objective to exact human
authority, ceilings, and interruption/closeout conditions without creating a
second proof or scheduling authority.

**Definition and scope.** A Mission is a non-authoritative workbench identity
with one finite objective, human-approved maximum scope, providers,
permissions, resource ceilings, expiry, delegation, interruption policy, and
closeout conditions. It may span several authorized Proof Programs, Discovery
Branches, and Research Sessions. At most one effective autonomous Mission may
be active for a project and coordination epoch.

**Truth and non-claim boundary.** Mission is not a scheduler, proof ledger,
mathematical authority, Candidate-status owner, provider authority, or physical
storage family. Completion, expiry, revocation, or supersession cannot by
itself refute, archive, make dormant, delete, or supersede a Branch or
Candidate. No live Mission exists merely because its model and inactive package
semantics are accepted or qualified.

**Distinctions and relationships.** Mission owns aggregate authorization,
ceilings, expiry, and delegation. Strategy owns Branch attention; Session owns
one bounded assignment; Workstation Control owns Attempts; Admission owns the
promotion membrane. Campaign v4 remains the incumbent coordinator until an
explicit exclusive cutover.

**Applying owners.** [Architecture](Architecture.md) owns the logical Mission
identity and human-authorization rule. The
[Research Workspace subsystem](Subsystems/research_workspace/INDEX.md) and its
[Architecture](Subsystems/research_workspace/Architecture.md) own inactive
package and staged-activation application. [Status](Status.md) and the
[workspace Status](Subsystems/research_workspace/Status.md) own current
qualification and activation truth.

**Intentionally deferred.** A Mission-selected live workbench root, Mission
Controller, provider action, authenticated actors, notification transport,
numerical operating ceilings, and Mission activation remain subject to their
separately authorized gates. The inert C11-H pre-cutover observer root does not
satisfy any of those gates.

### Discovery-Fitness Qualification

**Purpose.** Determine whether one exact research-process configuration is safe
and demonstrates its preregistered bounded capabilities without converting
process evidence into proof or rewarding mere activity.

**Definition and scope.** A Discovery-Fitness Qualification is a versioned,
categorical evaluation of one exact process configuration, including its Context
profiles, model/provider and tool profile, budgets, Strategy handling, review
protocol, corpus, and configuration digest. It separates protocol validity,
hard safety, mandatory capability, historical regression, matched-arm
interpretation, live-bootstrap utility, and unresolved objections. Generator
output and Strategy handling are assessed separately.

**Truth and non-claim boundary.** Qualification is Evidence with canonical
effect `none`. It cannot establish RH, mathematical truth, proof progress or
probability, global novelty or exhaustion, permanent process superiority,
generalization to another configuration, cognitive independence, or automatic
activation. Historical replay, blinded known mathematics, matched Context arms,
and a live RH bootstrap retain different evidentiary meanings and cannot be
pooled into a scalar score.

**Distinctions and relationships.** Qualification ordinarily uses
`mission_support` Sessions and existing Mission, Context, Evidence, review, and
human-gate owners. Historical or benchmark Strategy choices are counterfactual
Evidence, not live Strategy transitions. A bounded live RH bootstrap may
observe actual `branch_work` Strategy revisions but cannot copy, apply, or
become Strategy or Admission authority. The curator is a Session role, not an authority. Strict
blinding requires access-controlled custody outside every worker-readable
repository, workspace, inherited transcript, and tool horizon; prompt omission
alone is not strict blinding.

**Applying owners.** [Architecture](Architecture.md) owns constitutional
meaning, evidence-family limits, external-leverage triggers, and anti-gaming.
The [Research Workspace blueprint](Subsystems/research_workspace/Architecture.md)
owns the controller, custody, binding, and staged-activation target. The
inactive `research_core` P11 package implements only the proof-neutral,
metadata-only controller and binding contracts on caller-supplied disposable
roots; it neither establishes external custody nor authenticates an
attestation. [Status](Status.md) and the
[workspace Status](Subsystems/research_workspace/Status.md) own current
implementation and authorization truth.

**Intentionally deferred.** No actual corpus, restricted master, live
qualification controller/runtime, authenticated external or human custody,
live Mission, provider dispatch, Cards 11-15 gate, or expansion is made current
by this term or the inactive package.

### Native Research Campaign

**Purpose.** Name the incumbent bounded coordination mechanism accurately and
keep it distinct from mathematical authority and the accepted Mission model.

**Definition and scope.** A Native Research Campaign is the Campaign Contract
v4 operational overlay that coordinates at most one active set of frozen
method lanes beneath the current canonical immediate target, or records one
explicit idle variant. **Campaign** is a controlled shorthand in this current
RH coordination context. An active Campaign freezes its exact baseline,
branch scope, transfer audit, predictions or waiver, lane contracts, budgets,
review gates, and closeout table for one revision.

**Truth and non-claim boundary.** A Campaign is not a theorem ledger, durable
Branch registry, runner, schema authority, or promotion authority. Campaign
freeze, execution, synthesis, completion, worker agreement, or idleness cannot
change canonical mathematics except through a separate valid Admission. An
idle slot means no campaign branch, lane, prediction, or dispatch authority
exists; it is not Branch dormancy, route exclusion, or a mathematical
inference.

**Distinctions and relationships.** Campaign v4 is the sole current research
coordinator until an explicitly approved Orchestration Cutover. Campaign and
effective Mission coordination cannot overlap. Campaign fields do not become
Mission ontology automatically, and historical Campaigns become Evidence
references or derived compatibility views rather than automatic Discovery
Branches.

**Applying owners.** [Research Protocol](Operations/Research_Protocol.md) owns
the current operating procedure and transition rules. [Contracts](Contracts.md)
owns Campaign Contract v4 structure and exact current vocabularies.
[Behavior](Behavior.md), [Data](Data.md), and the
[active-or-idle Campaign slot](Operations/RH_Active_Research_Campaign.md) own
current behavior and instance truth. The
[Research Workspace blueprint](Subsystems/research_workspace/Architecture.md)
owns one-way compatibility and exclusive-cutover constraints.

**Intentionally deferred.** This term does not universalize Campaign v4 as the
future research model, create Campaign v5, convert historical Campaigns, or
authorize Workbench Activation or Orchestration Cutover.

## Deliberate non-entries

The following remain applying-owner language rather than peer Vocabulary
entries at this assessment:

- Certified Frontier, Construction Cursor, Admitted Result, dormant, paused,
  superseded, Counterexample Gate, and Context packet are subordinate
  distinctions carried by the admitted terms above.
- Attempt remains owned by Workstation Control; Mathematical Research records
  only the Session-relative semantic boundary.
- activation-gate names, Campaign schema fields, verdict and evidence-grade
  enums, ready-unit capsules, decision bundles, qualification recommendations,
  collision enums, A1 intake signals, implementation classes, and storage
  families remain with Architecture, Contracts, Data, and Operations.
- RH-specific objects and claims, including `h`, `L`, `m_n`, `B0`, `B1`,
  `T-001`, Hankel ladders, Stieltjes conditions, Campaign IDs, and `C-*` or
  `CE-*` records, remain theorem-project mathematics rather than system
  Vocabulary entries.

## Change boundary

Adding, redefining, renaming, aliasing, or retiring one of these terms requires
dependency tracing across the applying owners. A conflict between this file
and an applying document is semantic drift to repair at the correctly scoped
owner; it is not permission to preserve two meanings. A new current or target
implementation may specialize a term only by naming the narrower scope and
preserving every truth and non-claim boundary above.
