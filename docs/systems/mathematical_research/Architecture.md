[Private operational or separate-project material omitted.]

# Mathematical Research Architecture

## Navigation

[Private operational or separate-project material omitted.]

## Purpose, scope, and authority horizon

Mathematical Research is a persistent multi-agent system for mathematical
research on a selected theorem project, with custom research
tools, shared scientific memory, continuing investigative roles, and explicit
proof-review and admission procedures.

Researchers can explore freely and preserve the distinctions between a
numerical observation, a conjecture and a proof. For a computer-assisted
result, check the mathematical reduction and the certificate at the scope
claimed. Confidence, agreement and a successfully completed run cannot
establish an unproved implication.

[Private operational or separate-project material omitted.]

This document defines the target architecture. It generalizes epistemic and
coordination mechanics only. Mathematical objects, proof obligations,
circularity rules, falsifiers, literature mappings, and discovery heuristics
remain theorem-project or proof-program specific.

The design aims to reduce avoidable research failures such as historical anchoring,
premature route fixation, false refutation, proof-state leakage, correlated
review, unbounded clerical growth, and loss of useful partial mathematics.

Resolving the selected conjecture remains the end and every coordination, provenance, schema,
receipt, validator, recovery, or assurance mechanism remains a means. Each such
mechanism must have a supported causal connection to mathematical knowledge, a
needed capability or decision, or a material irreversible risk. Evidence and
failure are property-specific: a defect changes only its supported proposition
and demonstrated dependents unless wider contamination or inseparability is
shown. Useful noncanonical mathematics survives enclosing process or
qualification failure at its actual strength. This is integrated judgment under
the repo-wide purpose-coupled-mechanisms doctrine, not a new checklist or
artifact.

The selected project’s canonical state, Core validation, current direct Mission owners, and retained
exact/numerical checks establish current implementation truth. Historical
Campaigns, slots, receipts, and qualification artifacts remain provenance, not
incumbent coordination. No object becomes authoritative merely because it is
described here.

Core's internal canonical validation does not revive the retired standalone
canonical-state validator or its former MCP tool.

[Private operational or separate-project material omitted.]

The accepted workstation target makes the complete current Mathematical Research system
usable on the primary workstation. This includes canonical state/reference
readers, Research Core and Workspace, native Store/search, autonomous Host,
formal Session and concrete Attempt integration, exact/high-precision/interval
computation, role-separated Admission and canonical application, the retained
read-only MCP interpreter, account operations and independent observation.
Starting only the Mission service does not complete that scope.

[Private operational or separate-project material omitted.]

Mathematical meaning and authority do not depend on the deployment location.
The native Store, external committed content, checkpoints and conversations
retain their real owners and continuation requirements. A clean operator
worktree applies an exact Admission-authorized canonical result; the research
service is not a canonical source writer. Root administration does not weaken
worker confinement, scientific roles, provider/model policy or single-writer
requirements. Hardware capacity and RH's priority/performance-first policy
expand useful work without redefining proof strength.

[Private operational or separate-project material omitted.]

Main desktop account A and separately registered research account B use distinct
native homes. The existing RH account owner gains Linux file custody,
destination-scoped selection and explicit empty initialization while preserving
one refresh owner per authorization family, latest outgoing credential capture,
stopped handoff and recoverable pending state. Separate simultaneous accounts
do not establish same-conversation cross-account continuation. That property
requires its own bounded evidence and must not be implemented through silent
history truncation, Goal replacement or Epoch reset.

[Private operational or separate-project material omitted.]

The separately selected [host GPU execution component](Testing.md#workstation-host-gpu-execution)
provides CUDA mathematical embeddings to both local guests without moving their
indexes, scientific state or Mission control. Its staging and alternate-production
instances share implementation and whole-machine capacity coordination while
retaining independent releases and lifetimes. Other systems keep their own
execution and recovery owners. GPU availability does not authorize a production
cutover, change research semantics or create another routine build/test lane.

[Private operational or separate-project material omitted.]

The promoted design is an implementation target, not evidence that workstation is
installed or that a scientific outcome has been achieved. Required missing
capabilities remain unfinished, even when their limits are clearly reported.

## Cumulative mathematical capability and research method

The Mission's method is sustained mathematical work whose useful consequences
change what later researchers can understand, distinguish, construct, test,
combine or establish. Capability belongs to the researchers with usable
accumulated mathematics, not necessarily to an intrinsically improved model.
The possibility that this process can accomplish work unavailable to an isolated
attempt is a research hypothesis, not a guarantee of a route to a solution. Accepted
purpose, proposed behavior, implementation and actual effectiveness remain
distinct.

Adaptive decomposition discovers and revises useful pieces and relationships;
it does not merely subdivide an already known proof plan. Sustained global
reasoning does substantive mathematics about larger structures, representations
and proof possibilities; it is not merely management of local work. Either can
reshape the other, within or across epochs, without a hierarchy, equal-time
allocation, mandatory alternation or a global-plan/local-execution/synthesis
cycle. Their conceptual relationship does not change scientific write or
operational authority.

The [complete research-method account](Research_Method.md) and its connected
chapters own the detailed design, examples, qualifications and reconciliations.
They explain relevance and unformed leads, useful access, exploratory purpose,
contribution and persistence, joint usability and correction, global reasoning,
and faithful preservation, recognition and reliance. They supplement this
Architecture rather than replacing the remaining Mission documentation.

The standard is what the actual conjecture’s difficulty and goal require, not ordinary agent
activity or efficiency metrics. A warranted attempt can yield no gain; useful
mathematics can remain latent; a correction can reduce apparent completeness.
No per-turn, worker or epoch improvement quota follows. Equally, archive growth,
continued activity and hoped-for future usefulness do not establish cumulative
capability. The [selected opening](Research_Method/Executive_Opening.md) now
develops the inheritance, encounter and commitment design. Its implementation
and behavioral effectiveness remain distinct from that selection. Broader
allocation, checkpoint and backend context-management questions retain their
separate owners and unresolved scope. Publication is not deployment or evidence
of live conformity.

## RH production infrastructure: performance-first engineering

RH production Mission infrastructure is performance-critical custom research
engineering, built to a frontier-lab standard, not ordinary CRUD infrastructure
for which the easiest conventional implementation is presumed sufficient.
Implementation convenience must not set the performance ceiling. Optimize the
total cost and effectiveness of the Mission: productive research throughput,
complete operation and acknowledgement latency, worker waiting, avoidable model
tokens and context churn, repeated grounding, interruptions, and engineering
rework. Repeated inexpensive-to-implement versions can cost more than designing
and implementing a coherent high-performance version. The engineering target is
that coherent version, not a succession of small improvements to an inadequate
incumbent.

This is a governing rule unique to RH Mission infrastructure. Within that scope
it **supersedes conflicting repository engineering instructions or defaults**
favoring the smallest patch, easiest familiar technology, conservative
incrementalism, or preservation of incumbent implementation boundaries over
the required end-to-end performance. It applies to Mathematical Research's
Store, search/history, preservation and retrieval paths and to the Host,
execution, observation and supporting infrastructure implementing RH through
Workstation Control or shared components. It does not impose RH's engineering
standard on unrelated consumers of those components.

### Design the coherent performance target

Define the best version we can actually build for the system's requirements
without bias toward the current implementation. Then design toward that
destination. A large redesign must not proceed if, even executed perfectly,
it would still fall short of that achievable idealized version because its
design is built around accommodating or preserving what currently exists.

Reusing existing components is appropriate when they belong in that best
design. Their existence is not a reason to choose an inferior destination.
The objection is not to large redesigns: it is to spending substantial effort
building a complex compromise whose architectural ceiling is already below
what we could achieve. Substantial redesign is supported when it is genuinely
aimed at the strongest achievable system. Once that idealized design exists,
[minimal changes become the maintenance default](#minimal-changes-after-the-idealized-design).

Choose languages, representations, algorithms, ownership boundaries, process
lifetimes and parallel execution deliberately for the complete workload and
retained-history scale. Existing languages, modules, formats or subprocesses
are not requirements merely because they exist. Evaluate complementary changes
together when one enables the benefit of another; isolated improvement is not
a prerequisite for including a change in a coherent design. A partial native
kernel or narrow prototype is a diagnostic control, not a fair substitute for
the strongest practical whole-path alternative. Do not require exhausting
micro-optimizations before investigating or implementing that alternative
within the authorized work.

Judge the connected path on representative complete operations, sustained and
burst throughput, queue growth and drain, tail waits, useful read responsiveness,
CPU, memory, storage growth, and failure/recovery behavior as relevant to the
design. Include preparation, boundary transfers, checking, commit, reclamation
and acknowledgement where they affect the result. Faster isolated kernels,
deferred work with an indefinitely growing backlog, or latency shifted onto
another researcher do not establish Mission-level improvement. Small measured
storage or resource increases can be worthwhile; neither exact incumbent bytes
nor minimizing every resource independently is the universal target. Retain
useful controls and attribute remaining costs without turning every intermediate
variant into a required test campaign. An ambitious target is not a claim of
optimality or measured benefit before evidence exists.

### Minimal changes after the idealized design

Minimal changes remain the default **when changing an already-idealized version
of the code or infrastructure**. Here, idealized means the deliberately designed,
coherent performance-oriented implementation for the actual Mission workload,
not merely the current, deployed, familiar or locally optimized version, and
not a claim of theoretical perfection. Maintain that design with the smallest
coherent change that fulfills the requested outcome and preserves its earned
performance and correctness properties. Do not repeatedly redesign sound
infrastructure without a concrete reason. Conversely, material evidence that
the design no longer serves the workload reopens the affected architecture;
the minimal-change default must not protect an inadequate incumbent or prevent
reaching the performance target in the first place.

### Preserved guarantees and operating authority

Scientific meaning and qualifications, complete authorized discovery and exact
historical access, integrity, durable atomic saves, recovery, privacy and effect
authority define valid solutions. Performance engineering must preserve them,
not shorten executive understanding or discard valuable research to improve a
timer. This rule changes engineering priority, not scientific policy or the
owners of production operations. Staging-only build/test restrictions, protected
production data and backups, source integration, actual spending authority and
deployment/migration authorization remain in force. No particular language,
engine, representation transition or production cutover is selected merely by
this rule. [Status](Status.md) and [Testing](Testing.md) distinguish implemented,
measured and deployed results from the target.

### Host/Core request lifetime

The Linux Host owns a pristine, single-threaded Python preloader. It warms only
code and immutable schema/Unicode declarations, then forks a fresh child for
each owner request. Schema declarations are warmed under the explicit supported
version keys used by verification, including current schema13 and historical
schema12; warming a default-argument cache entry does not warm those keys. The
parent never loads the native database extension or
opens a workspace. Both Python and operating-system thread counts must be one
after warm-up and before each fork. This amortizes immutable setup without an
idle-worker pool, request queue or new research-concurrency policy.

Each child independently admits the selected release and native bytes, opens
fresh owner state and authenticates current authority. Within that request,
repeated library admission may reuse a verified digest only while the opened
file's full identity and custody remain unchanged. The token is process-bound
and cannot authorize another request or fork. Read-only facade setup and the
retained Epoch or new participant binding use request-local owner state; that
snapshot closes before semantic dispatch opens its own current snapshot. Mutable authority,
connections and transactions are never retained across requests.

The [participant file transfer owner](../../../systems/mathematical_research/packages/research_core/research_core/participant_file_transfer.py)
uses that same child for private preparation and admitted publication of
a shared Capture. It seals and verifies files before requesting a writer.
All read scopes close before the child waits. The authenticated
[Host admission](../workstation_control/Architecture/RH_Participant_Hosting.md)
releases only that child. Fresh assignment and Capture checks follow.
Changes to existing Blob metadata require renewed preparation against the
current inventory. Installation still verifies exact source bytes and the
Store checks participant authority in its committing transaction. The
readiness signal confers no scientific effect or early participant response.

The retained checkpoint acknowledgement and physical source publication have
distinct lifetimes. Only that source owner's authenticated acquisition boundary may
release the original durable semantic response early. The same owned child
then finishes the source job, writing a separate private finalizer result.
Goal succession does not cancel that acquired job. Host shutdown retains and
reaps it through owner cancellation before disposing its files or preloader.
A late unsafe or unverified outcome blocks new scientific admissions and uses
the existing containment/readback route for the actually current Goal; it does
not retroactively replace the committed checkpoint response or fence a stale
source Epoch. Safe cancellation or source abandonment remains distinct from
successful publication.

The participant implementation also exposes operational recovery-source demand
independently of scientific checkpointing. It uses the same protected snapshot,
early-acquisition and terminal-finalizer separation; a scoped responsibility
transfer creates neither a checkpoint nor a backup. Its original-operation read
reports the actual pending or terminal source outcome without repeating a copy.
Publication, ordinary receiver acceptance and producer finalization remain
separate facts. This source route is under qualification, not a claim of a new
installed backup generation or changed backup schedule.

## Architectural decision

### Autonomous layered research model

The target has three levels:

1. **General mathematical research operating system.** Owns proof-strength
   semantics, authority separation, Admission, Evidence provenance, Context
   control, adaptive research continuity, Strategy transitions, and derived
   views.
2. **Theorem-project and proof-program profiles.** Own theorem-specific
   definitions, dependency graphs, assumptions, circularity maps, target
   composition, applicable counterexamples, and source/literature rules.
3. **Adaptive research activity.** Direct executive reasoning, native
   delegation, retrieval, computation, construction, falsification, synthesis,
   and conditionally selected formal Sessions produce Candidates and Evidence,
   never truth directly. A semantic learning cycle is not identified with any
   one worker run, Session, epoch, checkpoint, or duration.

There is one mathematical authority per theorem project, but there may be
several incomplete proof programs and many non-authoritative branches. The
architecture therefore rejects both a destructive clean-slate rewrite and an
incremental assumption that every current field or workflow must survive.

### Continuing Mission and distributed investigative responsibility

One continuing **Role1** is responsible for the Mission's overall mathematical
strategy toward its conjecture. It directs and integrates a variable set of substantially
autonomous investigations, each with an **investigation executive** capable of
sustained mathematical work, developing its own questions, maintaining useful
continuity and delegating to researchers and helpers. The separation preserves
both sustained Mission-wide attention and deep investigative work. It does not reserve
global reasoning to Role1 or reduce executives to local execution. Either level,
including researchers and helpers, can discover mathematics that changes the
larger undertaking.

The Mission remains one continuing attempt to resolve its conjecture through usable
cumulative mathematics. Its investigations are revisable ways of improving that
position, not isolated Missions or necessarily nested pieces of a known proof
plan. An investigation can concern a question, construction, obstruction,
relationship or developing approach. Its identity follows its continuing
scientific purpose and responsibility, not one agent, transcript, epoch,
Discovery Branch or worker allocation. Establishing distinct responsibility,
choosing priority and actually staffing the work are separate judgments. A
subsidiary question can be highly consequential without needing its own
executive; several questions can form one coherent inquiry, and different
inquiries can address the same larger question for warranted reasons.

Role1's agenda is the Mission-wide strategy. It originates questions, assesses
the evidence, and gives each proof attempt, calculation and individual research
project to an independently assigned researcher or investigation executive.
It enables concurrent work wherever the inquiries are independently worthwhile
and reconciles consequential findings across them. It receives investigators'
interpretations and can inspect the underlying available
work beyond their selection. Visibility concerns attributable work, actual
execution and preserved reasoning, not access to private unexpressed thought.
It does not require continuous inspection of every action, universal independent
reconstruction or dependence only on self-report. Direct examination, delegated
expertise, concentrated reasoning and responsive attention serve actual
consequences without a fixed cycle or output quota.

The [inspection interface](Mission_Organization/Agent_Interfaces.md#inspecting-the-actual-work)
and [attention account](Mission_Organization/Sustained_Attention.md) make those
relationships concrete: selected reports lead to expandable exact records,
Role1 can discover beyond them, and consequential arrivals can reach attention
without a fresh poll. The Host owns supported presentation; agents judge
significance and appropriate response. Earlier presentation confers neither
scientific authority nor an implicit power to cancel execution. The full
[hosting account](../workstation_control/Architecture/RH_Participant_Hosting.md#attributed-arrivals-and-timely-presentation)
preserves active operations and unfinished matters through changed attention
and succession. The participant source described below implements these
interfaces for qualification; their presence is not installed behavior or
evidence that the agents exercise the intended judgment.

Role1 decides wider research commitments; investigation executives exercise
substantive judgment within their entrusted purposes, including reframing,
examining unexpected opportunities and exposing reasons to change those
commitments. Authority does not determine truth. Informed disagreement can
remain while the selected commitment guides work. A material correction must
change affected reliance even while its broader organizational consequences are
still being examined. A new possibility is not silently adopted, and a decision
to defer it does not refute its mathematics.

Continuing work, current responsibility, working context and actual execution
have different lifetimes. Each responsibility has one effective holder at a
time; several investigation holders can coexist under one Role1. Context
renewal need not replace the holder, and replacing a holder need not reorganize
the investigation. A successor prepares without competing direction, then
assumes responsibility through an effective owner transition against the actual
current state. The developing mandate, valid assignments, useful results and
unresolved obligations survive according to their meaning. Original authorship
and native creation lineage remain truthful while current supervision changes.

The shared Mathematical Research owners maintain one scientific workspace and
authoritative responsibility state. Authorized participants preserve their own
attributed contributions directly; Role1 is not a mandatory save or message
relay. Maintaining a shared scientific treatment requires authority over its
actual subject, while a contribution or objection can remain available without
permission to replace that treatment. Custody, author interpretation,
maintenance, justified use, direction and formal Admission remain distinct.
The single Store writer is an integrity mechanism, not a requirement that one
model author every scientific contribution. Mechanically successful writes do
not establish joint mathematical usability, and owner conflicts do not by
themselves establish scientific contradiction. A maintained account represents
the warranted position, including consequential unresolved disagreement; neither
rank nor the winning write settles the mathematics.

Workstation Control's [participant hosting design](../workstation_control/Architecture/RH_Participant_Hosting.md)
provides independently managed Role1 and investigation-executive contexts and
execution boundaries, with researchers and helpers connected to continuing
assignments and current supervision. Native root status grants no additional
scientific authority. Routine succession must not silently kill warranted
subordinate work or depend on an obsolete executive remaining alive as a hidden
parent. This does not claim a native reparenting capability or promise process
survival across every shared failure. The Host conveys and enforces accepted
authority and factual execution; it supplies no additional scientific apex.

Concurrent work can proceed on adequate actual grounds without globally latest
knowledge or one synchronized conversation. Reconciliation follows actual
authority, governing commitment and mathematical dependence. A narrowed result
can preserve one use, make another conditional and remove a third's support.
A stronger result can create an opportunity without invalidating older sound
work. Changes must reach affected reasoning; delivery alone is not incorporation.
Already admitted effects settle under their real contracts, not a blanket right
to continue acting through expired authority. Uncertain outcomes are reconciled
before effects are repeated.

The [complete organization account](Mission_Organization.md) owns the connected
explanations, illustrative cases and intentional boundaries. Its
[agent interfaces](Mission_Organization/Agent_Interfaces.md) and
[concurrent change](Mission_Organization/Concurrent_Change.md) select the
scientific permissions, shared-maintenance and effective-authority boundaries.
Its continuity and succession cases select assignment launch, revision and
withdrawal through changing holders; participant hosting owns the corresponding
custody, control and retirement behavior. A bounded launch is authorized before
research execution is released. Current direction and unresolved original
effects remain distinguishable, and new permission cannot erase a pending stop.

Existing advisory specialists, researchers and helpers and the distinct
Candidate A1, Admission reviewer/admitter and final-closeout jobs retain their
subjects. Formal participant independence, exposure and canonical/public
authority are not weakened. Actual operation contracts, native lifetime
mechanisms and qualification must implement the selected behavior. No N, model,
budget, resource allocation, fixed timing cadence, new scientific classification engine
or database copy is selected by the design. The authorized implementation keeps
the existing model, production account and budget arrangements and introduces
no arbitrary simultaneous-investigation or worker limit. Source qualification
and deployment require their own evidence.

### Participant implementation under qualification

The October 29 source adds `mission_organization.py`, `participant_authority.py`
and `participant_interface.py` to the existing Core, with organization
persistence and effect-time authorization in the same Workspace Store. These
are implementations of the selected organization, not replacements for its
scientific meanings. [Contracts](Contracts.md#participant-organization-and-scientific-contracts)
owns their applying interfaces. The production opening90f6 baseline remains a
separate deployed fact in [Status](Status.md); this section claims source
capability only, pending combined-source staging qualification and deployment.

Continuing responsibilities and assignments have immutable revisions and current
heads. Participant records bind their actual role, continuing work, execution
and native thread. Launch records distinguish authorization, dispatch and
materialization. Maintenance grants bind the particular owner or Context
treatment and the continuing responsibility, assignment or participant to which
the grant belongs. Native root topology is not scientific authority; neither a
claimed role nor an obsolete Executive Epoch grants the new participant powers.

The Host conveys the authenticated participant/execution/native-thread binding.
Core derives current authority, and the Store checks it again against the actual
affected records within the committing transaction. Preparation does not create
a second holder. An effective transfer changes the holder against the expected
current revision, digest and incumbent; it does not rewrite the mandate,
authorship, earlier results or continuing subordinate assignments. Original
operation recovery remains distinct from issuing a new effect under the
successor's authority.

The participant scientific facade reuses the existing semantic owners and exact
readers. Contributions can be preserved directly at their actual strength;
revision of an existing maintained treatment needs its actual scope. Mission-wide
Strategy changes belong to current Role1. Scientific-effect projections identify
the records and treatments actually changed, so a contribution cannot acquire
general editing authority by sharing an operation with another effect. Atomic
Evidence–Context publication retains its boundary, while separately committed
synthesis consequences retain their own outcomes. Shared reading supplies no
maintenance, direction, formal-review, Admission or canonical power.

Workstation Control source supplies `ParticipantMissionHost`, participant
execution/result custody, scoped operational control, inspection and
communication owners. Each independent participant has its own native execution
binding; current supervision comes from Core. The shared Host coordinates actual
launch, input, stop and recovery effects without selecting mathematics. Exact
participant-scoped result pages and recorded work can support inspection beyond
self-report. Delivery and attention state do not certify comprehension,
scientific incorporation or mathematical agreement. The Host's entrypoint,
product integration and runtime evidence belong to its own owners and
[Status](Status.md); source modules alone do not replace the deployed service.

New participant continuity rejects the old semantic `checkpoint` operation.
Responsibility transfer, context continuation, operational pause, process
recovery and backup-source preparation have separate owners. Historical Epochs,
checkpoint cuts, exact source material, formal Sessions and operation outcomes
remain readable with their original meaning. The participant orientation reuses
scientific inheritance while explicitly identifying a historical checkpoint as
non-authoritative for the current appointment. Retaining this history does not
retain the old whole-Mission succession cycle as the new scheduler.

The schema13/root6 control extension adds organization state to the existing
Store and journal. It does not create a second scientific database, replace the
native scientific index or replay the corpus to derive a different research
position. The actual migration, native provenance, recovery compatibility and
qualification scope remain owned by the Workspace and recovery implementations;
source presence alone establishes none of their runtime outcomes.

### Explicit model switching and held continuation

Model choice belongs to the current Mission execution policy. Preparing a
different installed runtime does not change that policy, and reading an older
revision must not require that its model remain in the current catalog. The
[execution-policy contract](Contracts.md#execution-policy-contract) therefore
keeps exact historical unversioned Sol/Astra contracts and adds an explicitly
versioned same-Mission successor for separately selected model and reasoning
settings. Current creation and release defaults remain OpenAI Astra with Ultra
for dedicated roles and organic helpers. Historical two-field model-only
transitions retain their original effort-preserving meaning. An explicit
three-field target selects model, dedicated-role effort and organic-helper effort
under execution policy v3; it may change effort without changing the model.
Execution policy v4 adds an explicit closed provider/runtime binding
(`openai`/`codex` or `antigravity`/`agy_acp`) and toggleable Role1 collaboration
(`solo` or `paired` with closed peer provider/runtime/model/effort, bounded
`max_rounds` in `1..6`, and explicit unavailability handling). When `paired`
mode is active, the Host enforces an Option 2 Parallel Split -> Merge -> Commit
deliberation loop with a strictly read-only strategic peer: the Host structurally
locks Role1 strategic writes (`record_strategy`, investigation and non-formal-review
research-line creation/revision/state transitions, and succession) while keeping
read-only tools, rote Context/Candidate/Evidence recording, maintenance grants,
and formal review administration (`admission_reviewer`, `admitter`,
`candidate_a1_reviewer`) unlocked. On major Mission events (Role1 resume
boundaries, proof progress, or terminal/stalled strategic line transitions), the
Host triggers a background 1A parallel peer split (`mission_resumed`,
`proof_progress`, `line_transition`) that `begin` attaches seamlessly without a
duplicate blind pass (falling back to an on-demand split otherwise), while
strictly withholding Role1's draft until the first `exchange`. Closing a
deliberation requires at least one `exchange` round and either explicit peer
concurrence (`PEER_VERDICT: CONCUR`) or reaching `max_rounds` with non-empty
`unresolved_disagreements` preserving the peer's verbatim dissent—unlocking the
current commit window without creating a deadlock veto and automatically
re-locking on the next turn after commit. Fresh
`owner-genesis` retains its existing defaults when unconfigured and emits v4
when an explicit `execution_policy_selection` is supplied. A four-field stopped
transition can toggle or revise `role1_collaboration` on the same provider and
runtime (preserving v4 fields across later two-field or three-field switches).
Cross-provider or cross-runtime primary migration on an existing Mission is
refused (`mission_provider_migration_unsupported`); running another primary
provider requires creating a new Mission.

The strategic peer receives the release's same common research, executive,
Role1 and applicable project texts as scientific reference material, within
a separate read-only remit. The peer weighs avoidable underinvestment and
missed opportunities as seriously as repetitive or unwarranted work. It can
consult shared scientific and organizational state independently of the
proposal. Its access excludes participant inspection and private workspaces.
Changes to the strategic guidance invalidate reuse of a prior strategic
session or decision under that guidance. Formal review keeps its own
instructions and independent authority.
This is configuration support, not selection of a different effort or provider.
It adds no model router, automatic upgrade, fallback or authority to change
provider, account, budget, concurrency, scientific purpose or proof standards.

The transition uses the existing immutable Mission revision and command
journal. Exact source head, Store cut, canonical authority and stable-principal
custody bind the operation. With the Mission unfenced, legacy Epoch authority
settled and the Store quiesced, the existing transaction temporarily acquires
the same principal's writer, commits the successor and closes that writer.
Original-operation replay and current eligibility have distinct meanings:
replay preserves an earlier result, while release-selection recovery must
verify that the exact committed target and closed writer remain current.
There is no new research database, second writer or replacement scientific
organization. The earlier exact Sol-to-Astra migration retains its historical
scope through its own owner.

Workstation Control supplies one immutable release-owned model/runtime profile
with separate root and organic-helper efforts, and authenticates its actual
native runtime and complete catalog record. Each independently hosted continuing
Mission role is a root for this purpose, regardless of its organization depth. A
native organic helper remains within its parent's responsibility and permissions;
its native parentage determines the helper setting. Current selection is
Ultra/Ultra; the possible Ultra-role/Max-helper combination remains unselected.
The settings are explicit configuration so supported future changes do not
require another implementation change. The Host must agree with the actual
current Mission policy before admitting a retained organization or recovering
native participants. The operator couples
the Core transition to the existing real runtime lease, durable systemd start
fence and paired launch selection. A partial selection converges from exact
original state; it cannot invoke the domain mutation again merely because a
launch file has already changed. These controls coordinate application and
physical ownership without making the profile an authority over mathematics.
Known-supported setting changes reuse unchanged compiled runtime components and
focused qualification of the selected configuration. Changes to native code,
model metadata or provider compatibility retain their actual qualification
needs; configurability does not establish support for an unknown future model.

Native continuation preserves the original requests, conversation, Goal,
assignment, uncertain effects and independent pauses. The Host derives a current
developer clarification from the checked Mission policy for effective native
configuration and full initial context; it does not rewrite the earlier opening.
Configuration acceptance is distinct from delivery into preserved conversation
context. The pinned native runtime restores its context reference and world-state
baseline on recovery; its retained-context differences do not emit that ordinary
developer-configuration override.

Native Codex owns the message announcing the active model on a retained
thread. Its representation is version-specific. The selected 0.153.4 runtime
uses a developer `<model_switch>` message on model changes. The 0.169.0
candidate's incremental path uses `<model_instructions>`, identifying the
current model and adding full model-derived base instructions when their
rendered hash changes. An identity change can use the same instruction bytes
already in the retained window. Qualification observes what reached the next
request and what it retained, together with model/provider/effort and custody.
The explicit RH policy input remains the owner for effort and helper changes.

[Private operational or separate-project material omitted.]

Mission effort policy, native configuration/readback and provider request effort
are distinct observations. A configured label alone cannot establish the intended
request, and provider-wire spelling alone cannot identify the native mode. The
runtime requires supported selected efforts, an explicit supported mapping
when Ultra is selected, and rejection before inference of missing/incompatible
metadata or a root/helper mismatch. The observed complete Astra record supports
Ultra and its explicit `xhigh` mapping. The process receives the selected pair
from the immutable profile; actual native source lineage distinguishes roots
and helpers, including resumed and nested executions. A role file, model-only
override or turn request cannot silently select a different effort. Host and
formal launch admission check the actual initialized process, while native
request construction checks the final effective settings. Reads, holding,
cancellation and original-result recovery keep their own meanings and do not
require permission to begin new inference. Qualify actual requests and helper
lifecycle for the selected installed configuration. The on-demand
[model-switch record](History/Testing.md#model-switch-support-qualification--november-9)
preserves the earlier effort-mapping defect and the separate held-continuation
evidence. Neither establishes historical production request bodies, future
provider acceptance or scientific effectiveness.

Fresh formal Attempts also consume the checked installed model binding. A
policy-v2 or policy-v3 Mission selects the versioned provider/worker contract that preserves
the exact release, profile, catalog and selected reasoning settings in its immutable intent and
worker request. This trusted runtime input comes from the existing Host profile
reader, not a scientific agent's model override or a parallel catalog authority.
The historical provider contract remains readable, and recovery of an existing
Attempt keeps its original execution intent and result. A model switch neither
rewrites that Attempt nor authorizes a replacement launch or resolution of an
unknown effect.

[Testing](Testing.md), [Status](Status.md) and the
[production continuation plan](Operations/Production_Continuation_Plan.md)
distinguish prepared support, qualification, installed selection and later
authorized production effects.

### Current single-executive runtime and subordinate control

This section describes the retained single-executive implementation and deployed
opening90f6 baseline, not the participant implementation above. That model combines
overall Mission strategy and investigative leadership in one coordinating Codex, across
replaceable **Executive Epochs**. One such epoch holds the implemented
Mission-wide executive authority at a time. This section records that narrower
compatibility contract and useful substrate; it does not constrain the selected
multi-investigation target above. In this section, `root`, `the executive`, and
root-only effects refer to that retained single-executive participant. Its
current-source references below concern this path, not a requirement to route
new participants through a fictitious global Epoch.

[Private operational or separate-project material omitted.]

After an exact fatal fence and failed-before-checkpoint terminal, a separate
explicit owner grant may append one active, effective Mission revision under
the same identity. The revoked predecessor, incident epoch and terminal remain
immutable. The existing Store proves their exact relationship transactionally;
neither recovery nor model migration implicitly supplies this grant. Original
authorization identity remains genesis provenance, while the new command and
revision authorize future epochs. Old roots, child grants, formal Sessions and
Attempts retain their original bindings. See the
[reauthorization contract](Contracts.md#mission-reauthorization-contract).

[Private operational or separate-project material omitted.]

The coordinating task embodies the autonomous Strategy function. It reads
current canonical, Mission, Strategy, Context, Session, Candidate, and Evidence
state; authors or revises non-authoritative Strategy and Context judgments;
delegates research, criticism, falsification, review, and synthesis assignments
to Codex workers; interprets their outputs; and chooses continuation,
redirection, or the exact admitted-result closeout inside the effective Mission
envelope. It
requests state and external-effect operations through typed owning boundaries.

Historical Strategy `pause` and an unsolved historical `closeout` remain
readable. After the retaining process exits, a later explicit owner/operator
start may open one new undecided Executive Epoch to reconsider either state
from current owner facts. That start supplies no mathematical evidence and
does not silently change Strategy. Ordinary Strategy authoring records only
`continue`, and a reopened epoch must record that current continuation before
checkpoint. Only the private exact admitted-result reaction may record a new
`closeout`; that closeout and an ineffective Mission remain terminal.

Its core research loop is semantic rather than procedural: compare the current
opportunity portfolio; choose one or more deliberately distinct research bets;
assign individual research projects to independent researchers or investigation
executives, sustaining independently useful lines in parallel; extract exact lemmas,
failure scopes, constraints, representation mappings, residue, and composition
hooks; synthesize decision-relevant relations among results; update the
mathematical frontier and Strategy only where the meaning warrants it;
revise affected Context from exact sources; and repeat. A cycle may create several independent
meanings or no semantic delta. It ends when consequential material has reached
its true owners and the next decision is reconstructable, not when a stage list
or worker quota has been completed.

The executive states the strongest warranted mathematical reach rather than
defaulting either upward or downward. When consequential material is
interpreted or synthesized, it considers the exact hypotheses, domain,
normalization, dependency closure, and composition to RH or an accepted
RH-equivalent target. Before intentionally handing off an epoch containing
consequential target-facing mathematical changes, it considers their strongest
combined reach together with exact current or historical owner mathematics
those changes make applicable. This is ordinary executive judgment, not a
required review, persisted recognition fact, completeness claim, or checkpoint
precondition; an epoch without a consequential target-facing mathematical
change creates no recognition ceremony. A fresh-context advisory maximum-reach review is an
available technique when reach is materially uncertain or a consequential
negative disposition deserves challenge; it is never a prerequisite, has no
Mission-write or proof authority, and does not displace the executive's own
judgment.

The Mission state-transition capability, called the Mission Controller in
architecture prose, is subordinate to that executive. This is the Core semantic
transition owner, not the retired remote-administration dispatcher. It validates
authorization, lifecycle, safety/effect boundaries, invariants, and typed
owner transitions and routes accepted mutations through the sole
workspace writer. A selected formal Session/Attempt retains only real provider
capacity, safety, custody, cost/effect authorization, cancellation, and
reconciliation constraints; it adds no repository budget, attempt count,
deadline, payload ceiling, expiry, or research stopping rule. The controller
may reject an invalid request. It cannot manage Codex cognition, originate
Strategy, select mathematical Context, delegate workers, interpret Evidence,
synthesize mathematics, or choose semantic continuation.

Workstation Control remains the subordinate owner of concrete Attempt effects,
journaling, cancellation, retry mechanics, reconciliation, and recovery.
Providers supply compute only. Neither the executive, its workers, nor either
controller acquires canonical mathematical authority. Purpose-shaped Context
preserves the relied-on native question and ground. Exact plaintext assignments
authored by a worker's direct parent and attributable descendant output exposed
by the runtime are preserved through the existing Mathematical Research
raw-capture/CAS path before semantic
classification or destructive cleanup. A deliberately selected formal Attempt remains in Workstation
Control's journal, effect, telemetry, and sealed-artifact custody; Mathematical
Research may bind an authorized result only after verifying its result envelope
and artifact identity. Raw captured material remains
an untrusted, uninterpreted proposal until the executive assigns mathematical
subject, scope, strength, limitations, non-inferences, and Mission significance.
The captured assignment preserves the exact question authored by its direct
parent, including an actual parent's follow-up to its child. A sender or waiter
is a communication participant; neither becomes the receiver's parent or gains
mathematical authority through that interaction. Same-Goal sibling, ancestor,
descendant and cross-branch communication keeps the registered delegation tree
unchanged. A peer message is operational content, not a parent-authored
assignment.

An attributable returned output belongs to its actual descendant author under
that author's registered direct parent, independently of its recipient or
waiter. A completed target's nonempty plaintext wait result and a validated
native `FINAL_ANSWER` addressed to another same-Goal worker use that same
lineage. Repeated identical returns through multiple waiters or the actual
worker's final-output route reuse the existing material identity and owner
capture; their distinct operational observations remain available. Ordinary
`MESSAGE` traffic, root-authored final messages and waits for the root are
operational observations only; they cannot acquire descendant-material custody
by inventing parentage. A noncompleted, absent or empty wait result supplies no
completed output. Wait reports do not own target turn lifecycle or capability
grant changes.

This distinction reuses the existing native-material callback, capture schema
and root/parent/child identity; it requires no historical-data migration. The
[worker communication and delegation ownership ADR](../../adr/20260905_rh_worker_communication_and_delegation_ownership.md)
records the cross-system decision. Workstation Control owns participant
validation, live/replay observation and lifecycle enforcement; Mathematical
Research retains capture and semantic authority. Source implementation and
inactive deployment remain separate from live research proof, as recorded in
[Status](Status.md).

The pinned depth-two V1 planner/handler permits a branch researcher to
create leaf helpers while denying those helpers another generation. The Mission boundary independently
rejects any depth-three thread. It preserves readable assignments and
attributable returned plaintext responses from both worker levels, including
the direct researcher/helper parentage needed to recover branch ownership.
Owner-computed digests, encodings, handles, and routine custody detail remain
available on demand rather than occupying ordinary creative attention. Hidden
reasoning, internal chain of thought, routine tool logs, and indiscriminate
transcript content are not captured as research material.
Any resulting Candidate, Evidence interpretation, Strategy, or other workbench
state remains non-authoritative; only exact mathematics crossing valid
role-separated Admission may change canonical truth, and a Candidate author
cannot admit that Candidate.

### Mission Host and durable continuation

The selected Host serves independently managed participants as described in
[participant hosting](../workstation_control/Architecture/RH_Participant_Hosting.md)
and [continuity and succession](Mission_Organization/Continuity_And_Succession.md).
Its operational powers do not determine scientific purpose, appointment or
readiness. The selected
[pause-and-recovery account](../workstation_control/Architecture/RH_Participant_Hosting.md#scoped-stop-interruption-and-failure)
allocates scientific authority to Core, operational pause and eligible automatic
capacity recovery to the Host, computation recovery to job owners, and exact
scientific cuts and selected backup protection to their existing owners.
Independent responsibility does not prevent a deliberately coordinated
maintenance stop. Recovery follows actual surviving work and original effects;
capacity returning does not release a separate pause or appoint a successor.
The old global Epoch/checkpoint/descendant-stop/source-publication bundle is to
be replaced where it conflicts with these responsibilities, without discarding
needed history or recovery functions.

The following is the retained single-executive lifecycle, including
the exact existing checkpoint and usage-suspension contract. Whole-tree
containment here is not the target rule for scoped executive succession.

The current **Mission Host** is a closed nonsemantic lifecycle supervisor around
the coordinating Codex. It may start, resume, wake, stop, or roll an
already-authorized Executive Epoch; observe and mechanically persist a
controller-constructed checkpoint after the executive has settled consequential
handoff meaning in its true owners; bind its Mathematical Research-owned
semantic id to Goal/thread/process, lease, and wake identities; enforce filesystem,
network, process, and effect containment; reconcile processes and effects; and
expose factual operational state. It never authors or repairs the referenced
owner meaning or decides that the cut is semantically sufficient. It cannot select Context,
originate or rank Strategy,
construct mathematical worker assignments, interpret Evidence, summarize a new
research direction, choose continuation, or declare conclusions.

Each epoch opens with Mission-wide scientific understanding independently of
current Strategy: the explicitly Mission-bound scientific Context, complete
current causal Strategy, independent proof/formal
attention, compact Epoch/checkpoint anchors, and current capture-recovery
notices. Strategy references remain exact navigable causal inputs; reference
membership alone does not automatically expand their bodies into the opening.
Scientific awareness does not select work; Strategy still does. Root
`orient` does not read every current Branch,
Context, Evidence, Candidate, objection, or retained revision. A schema-v2
**Continuation Checkpoint** is an immutable, proof-neutral nine-field cut:
`schema_version`, `kind`, `checkpoint_id`, `mission_root`, `strategy_root`,
`unresolved_pointers`, `predecessor_checkpoint`, `authoring_epoch_id`, and
`project_commit`. It never ranks a strongest subset, inventories every owner,
carries a disposition or progress verdict, dumps a transcript, or becomes a
second Strategy, failure, Context, or truth ledger. Semantic state persists in
its owners before checkpoint time, so checkpoint failure cannot erase already
committed mathematics. The Store transition journal is factual recovery
substrate; best-effort observability events are not checkpoint authority.

For schema v2, the existing checkpoint owner derives `unresolved_pointers`
mechanically from nonempty explicitly authored fields on the Mission's exact
current Candidate and Context heads: Candidate `obligations`, `gaps`,
`objections`, and `circularity_risks`, and Context `known_omissions`. Each
pointer binds the exact current owner revision and payload digest and one exact
array-element JSON pointer. The same checkpoint writer transaction validates
every referenced owner and requires the declared pointers to equal the complete
canonical projection before publication. An ordinary open Candidate or Branch,
Strategy reconsideration or revival conditions, incomplete work, and pending
captures do not imply an unresolved pointer. The model-facing checkpoint input
remains empty; storage identity and JSON-pointer mechanics stay owner-derived.

Explicit recovery or retrieval may compose the last valid checkpoint, required
current and historical owner revisions, and the complete factual post-checkpoint
interval. The checkpoint's transitive owner references, Strategy causal
pointers, and pending-capture locators are deterministic cut-scoped views, not
persisted checkpoint fields. Captured-but-uninterpreted material remains
pending; interpreted-but-unsynthesized relations remain unresolved; process
death invents no mathematical or Strategy meaning. A fresh successor receives
new authority, opens undecided, and uses bounded Executive orientation plus
deliberate lossless retrieval without initially importing the predecessor
transcript. It may continue, revise, collide, synthesize, or stop through
ordinary owner operations; no mandatory opening disposition gates research.
This compact delivery does not replace the fresh ordinary executive's own
substantive wider encounter and development of warranted command described below.

The Host may expose factual liveness, integrity, provider-capacity, resource,
containment, cancellation, and uncertain-effect state. It cannot infer semantic
stagnation or stop research because mathematics has not changed within a time,
token, result, or checkpoint interval. Only the executive can make that
semantic judgment, and an operator may explicitly stop or force-stop the owned
process tree. For planned maintenance, the external operator may instead arm
one cancelable one-shot stop at the next committed Continuation Checkpoint.
Arming does not signal the active Goal or alter Strategy. After the checkpoint
is durable and the root and descendants are contained, the Host consumes that
intent and exits before successor admission. This is Workstation-owned process
lifecycle intent, not a mathematical event, pause, timer, progress threshold,
or error reaction. The current supported systemd configuration is disabled with `Restart=no`;
a new process starts only on an explicit operator command and reconciles
durable state before work. This is a configuration contract, not a claim about
current remote state. Provider usage exhaustion suspends rather than fails the
same bound epoch: active turns and descendants are contained, the root Goal and
thread remain resumable, and no automatic retry occurs. A later explicit start
must revalidate and resume that exact bound epoch/thread; it cannot silently
create a successor. Already-arrived native material finishes owner custody
before usage containment, and page-backed results survive the Host's crash
window. That includes a final page the Host read but the App Server may not yet
have durably received; page files remain replayable until terminal Goal cleanup.
Recovery recognizes a durable Codex usage status even if the Host marker was
not yet saved. Recovery may never fabricate a checkpoint, replay a model turn
blindly, or inherit predecessor authority.

### Adaptive workforce and conditional Attempts

In the selected organization, investigation executives carry the current
executive's substantial investigative capability and can use researchers,
helpers and advisory specialists. Alternative constructor and hostile checker
are useful functions, not new management tiers. A1 and Admission retain their
distinct formal jobs and independence. The retained native delegation model
below supplies reusable capabilities; its depth-two shape and root-only
interpretation describe that path, not the participant role hierarchy.
The [agent interfaces](Mission_Organization/Agent_Interfaces.md) own the selected
role-scoped contribution, maintenance, delegation and governing permissions.

In the retained native delegation path, the root creates branch researchers
and dynamically chooses exploration,
construction, falsification, source-audit, computation, formalization,
reconstruction, synthesis, and review branches according to the mathematical
frontier. A serious branch normally uses one branch researcher with two leaf
helpers it creates: an alternative constructor and a hostile checker. That is
a productive default, not a quota; the researcher may skip, reuse, or enlarge
its helper portfolio when the mathematics warrants. Each helper is a depth-two
leaf and cannot spawn. The researcher receives its helpers' results directly,
resolves their conflicts, and synthesizes the branch before returning it to the
executive. In the participant organization, Role1 assigns the underlying
investigations through the organization owner. Its private helpers share
its Mission-wide strategic work. Investigation executives and researchers
carry out the proof attempts and calculations within their assignments.
Ordinary native delegation is executive-internal cognition, not automatically
a persisted Research Session or recoverable Workstation Attempt. Purpose-shaped
Context preserves the relied-on mathematical question and indispensable ground
before delegation. The controlled boundary preserves each V1 readable
assignment and attributable returned plaintext output. The executive interprets
material conclusions, sources, objections, and limitations into the Mission
ledger at their actual strength.

Broad informed Context is the default for delegated cognition. Each worker
receives the exact question, its connection to the Mission, definitions, hypotheses,
normalizations, proof-strength requirement, established corrections, applicable
counterexamples, known obstructions, circularity boundaries, and as much
relevant route, source, and Mission material as improves its role. Temporary
withholding is allowed only for a specific independence, source-first,
anti-anchoring, safety, or finite-attention benefit, withholds no indispensable
ground, and is followed by full-context collision. A hostile critic attacks an
exact object, localizes defects, and preserves what survives; it is not a
contrarian persona or vote.

Assignments preserve the parent scientific question and exact consumer
interface, not only a requested calculation. A worker may investigate a
scientifically warranted alternative construction without turning every narrow
assignment into general exploration. Useful unexpected structural findings
remain available for exact parent/root synthesis; they do not authorize worker
Strategy writes or automatic theorem promotion. After a stronger ingredient,
the executive re-derives downstream reach, distinguishing still-required
premises from limits of the earlier proof and preserving every genuine
compatibility condition.

Native Mission executives, investigators, critics, successors, and synthesis
roles receive the applicable Mission authority/safety boundary, their
mathematical assignment, and role-optimal mathematical Context. General
software-repository workflow, Git procedure, and repository-task instructions
are not injected into native mathematical cognition. Formal Codex Attempts and
later Candidate or Admission roles receive only the additional instructions
that their distinct job actually requires.

The [Mission instruction entrypoint](Instructions/AGENTS.md) applies the complete
maintained framework to scientific work. Its common foundation remains available
with the actual role: [executive](Instructions/executive/AGENTS.md),
[researcher](Instructions/Researcher.md), [helper](Instructions/Helper.md), or
[restricted review](Instructions/Restricted_Review.md). Three guides explain
grounding/discovery/capabilities, construction/correction/composition, and
delegation/continuity; they are recoverable working knowledge, not a mandatory
sequence. The release contains their complete linked owners. They do not import
repository engineering procedures, add scientific paperwork, or turn framework
concepts into new records, validators, quotas or services.

All work started by the executive, researchers, or other Mission workers that
could exceed ten minutes of runtime must maximize effective use of available
compute for speed and efficiency. The common
[compute-use instruction](Instructions/AGENTS.md#use-available-compute-efficiently)
owns its application to every role and descendant: estimate the complete job,
choose efficient algorithms and useful parallelism, account for concurrent host
demand and actual resource limits, and explain a genuinely necessary serial or
smaller allocation. This is an execution-efficiency obligation, not a new
scientific method, worker quota, scheduler, spending grant, or relaxation of
precision, validation, custody, and interruption/recovery requirements.

Every Mission worker has default full shared-research read/search access,
including researchers, helpers, Scouts, Historians, A1 reviewers and Admission
participants. The shared reader reuses existing current/history discovery,
exact source bodies and selected Context treatments. It requires no separate
read grant, role notification, assignment permission, family restriction or
frozen-packet permission. New queries choose coherent current cuts and each
continuation preserves its original cut and caller. Role-specific write,
submission and decision powers remain distinct; shared reading confers none.

The formal Workstation Attempt lane is used only when isolation, frozen input,
exact-source or artifact custody, external effects, alternate environment or
model configuration, independent replay, or recoverable process ownership
justifies it. Every such Attempt retains exact identity, Context, custody,
provider/effect boundary, cancellation, unknown-effect, recovery,
reconciliation, and provenance invariants. One-shot `codex exec` is a worker
provider only and never the executive.

A **research bet** is the executive's current judgment that applying a
particular mathematical method or search transformation to an exact question
can produce information that changes the next decision. It states the question
or mechanism, its Opportunity or Branch connection, why it has leverage now,
the discriminator, and natural reconsideration conditions. It is a semantic
role carried by Strategy, Branch, Context, Candidate, and assignment meaning as
applicable, not a persisted Bet object or mandatory form.

Creativity comes from changing mathematical search conditions rather than
multiplying prompts, workers, or personas. The executive may mutate
representation, transfer an exact external theorem, invert known constraints,
recombine frozen surviving intermediates, attack the smallest falsifier, form
an orthogonal program, perturb a nearby model, or invent another transformation
whose different information path is explicit. This open operator vocabulary is
not an enum, registry, stage sequence, coverage requirement, or diversity
score. Replication and adversarial checking remain valuable but do not become a
new Branch merely because another worker performs them.

### Semantic Mission console and canonical operation owner

The selected [agent interfaces](Mission_Organization/Agent_Interfaces.md) define
establishing investigations, delegation, inspection, contribution, direction
and effective transfer as action meanings, not a fixed six-tool schema or
mandatory workflow. Their scoped permissions distinguish preserved original
material, authored Evidence, maintained Context, governing commitments and
formal Admission. New governing effects require current competent authority
when effective; an earlier submitted request does not carry expired authority.
Independently committed contributions survive another effect's failure, while
a genuinely atomic publication retains its complete boundary.

The following nine-job console is the retained single-executive contract.
The participant facade reuses its scientific jobs with authenticated
participant authority and omits terminal `checkpoint`; organization,
inspection, communication and operational recovery have their own owners.
The selected binding determines the supported route. A worker cannot bypass
either route's current enforcement by claiming another role.

The current executive receives a thin semantic console with nine optional capabilities:
`orient`, `retrieve`, `record_context`, `interpret_material`,
`record_candidate`, `record_branch`, `synthesize`, `record_strategy`, and
`checkpoint`. They are callable according to mathematical need rather than a
mandatory workflow. The system exposes no `portfolio`, `recover_history`,
`record_progress`, evaluator, or receipt operation: opportunity, recovery, and
progress are executive judgments over existing owners and exact retrieval.
Here `recovery` means targeted historical-retrieval judgment; factual restart
recovery remains a nonsemantic owner operation that never dispatches or
interprets.

Storage reads, identity construction, hashing, encoding, clocks, custody,
revision lookup, and other mechanical substeps do not become model obligations
when they support no separate research judgment. Controllers inject those
facts, validate expected heads and authority, and persist idempotently; the
executive supplies meaning. `checkpoint` is controller-constructed as the exact
nine-field schema-v2 cut after the owner transaction derives explicit current
Candidate/Context unresolved facts into exact pointers; its
owner closure, causal pointers, and pending-capture locators remain explicit
cut-scoped retrieval views rather than persisted fields. Opening an epoch,
preserving native material, emergency fencing, and
concrete process stopping remain owner operations rather than semantic-console
acts.

Semantic owner requests are sparse and purpose-shaped. A property is supplied
only when materially applicable to that exact meaning; no blank, default,
`unknown`, filler, dossier completion, or field-population validator is required
merely because an implementation schema can represent it.

Normal owner and transport operations do not fail merely because elapsed time
or content size crosses a repository threshold. Effectful calls use stable
identity and durable reconciliation; cancellation is explicit; and bulk content
uses files, CAS references, streaming, pagination, or another lossless route
with a small control envelope. A lost response cannot authorize duplicate
meaning or an unknown repeated effect.

Mathematical Research owns one canonical machine-readable Mission operation
contract at its application boundary. That contract composes the existing
domain owners and defines operation identity, semantic input shape, effect
class, preconditions, owner-fact injection points, and property-strength error
meaning. The authorized model-facing schema and CLI are projections of the same
contract; filtering may remove capabilities but cannot redefine them. Static
JSON Schema, a qualification runner, transport, or host cannot become a parallel
meaning owner. The nine names describe the current implemented semantic jobs; they
are not a runtime ceiling on research tools, skills, MCP tools, delegation, or a
future architecture change that proves a genuinely new non-overlapping semantic
job. The redundant operations forbidden above remain forbidden; fields, schema
layout, and error envelopes remain implementation decisions.

The same console has one zero-effect `usage` handshake at its transport
boundary. `usage` is not a tenth semantic capability: it does not open the
Store, execute an owner operation, or alter Mission state. It gives the root
executive the exact operation-specific input shape and minimal valid examples
derived from the one canonical operation contract. Semantic failures preserve
their exact location and return the smallest operation-specific corrective
call instead of forcing schema guessing.

### Fresh executive scientific grounding

In the selected organization, grounding and independent command follow the
responsibility being assumed. Role1 recovers the wider undertaking; an
investigation executive recovers its developing purpose, commitments and
consequential relationships. Independent judgment does not erase those
commitments or authorize a successor to redirect the whole Mission. The
[transfer account](Mission_Organization/Transfer_And_Usable_Command.md) applies
the opening principles without imposing a whole-Mission reconstruction on every
participant or treating routine context renewal as fresh scientific succession.

The selected opening develops usable command of the inherited mathematical
position and substantive encounter beyond its selected uses before consequential
research commitment. Its complete design is
[Executive opening](Research_Method/Executive_Opening.md), with connected accounts
of [encounter and commitment](Research_Method/Opening_Encounter_And_Commitment.md),
[scientific inheritance and maintenance](Research_Method/Scientific_Inheritance_And_Maintenance.md)
and [illustrative executions](Research_Method/Opening_Cases.md). These are bounded
detail within this Architecture, not a replacement Mission constitution or
another source of scientific authority.

The executive receives Mission purpose and standards, complete current Strategy,
independent scientific Context and necessary factual continuity. It develops its
own understanding, examines substantive mathematics beyond the inherited
account's selected uses, and allows that encounter to alter the question.
Current direction is neither privileged because it exists nor rejected to
demonstrate independence. Warranted continuation can be the right result without
a new theorem, assignment pattern or ceremonial Strategy revision.

Full scientific-progression reconstruction is available, and may be extensive
or necessary for the actual scientific job. It is not a universal prerequisite
at every fresh epoch. The positive requirement is broader encounter and
scientifically warranted reliance and choice, not a latest-summary handoff or
retrieval limited to an already selected task. Earlier failures, corrections,
surviving restrictions, unassimilated work and unrecognized uses can matter even
without a known consumer or historical counterpart. Descriptors and exhaustive
pagination do not establish that mathematics has been understood.

A consequential commitment must be grounded in its actual question, presently
available access, possible contribution and material uncertainty, within the
wider position actually encountered. Understanding can remain incomplete; an
unknown may be the investigation's subject without being an established premise.
Direct mathematics and question formation can occur throughout opening.
Dispatch is a commitment at its own scope, not an exemption called exploration.
No globally optimal choice, complete proof roadmap, source quota, confidence score,
time allowance, tiny-probe sequence or Host readiness certificate follows.

The initial scientific account remains independently authored, qualified and
nonrecursive. Exact sources support deeper examination and history; the Host
assembles factual delivery and does not choose mathematical significance.
Consequential new understanding belongs in the actual scientific owners and
must reach affected active reliance. Maintenance is not a whole-history rewrite,
per-epoch summary, or debt to interpret every captured output. The
[Research Protocol](Operations/Research_Protocol.md#orient-and-derive-opportunities)
applies this design through existing owners and retrieval routes.

Same-thread compaction and genuine Goal resume recover affected understanding
and continue their existing work; they are not fresh scientific openings.
Canonical closeout retains its narrow purpose. Worker authority, proof
admission, operational lifecycle and scientific correctness remain separately
governed. Documentation selection does not establish deployment or effective
live execution; [Status](Status.md#selected-executive-opening--october-27)
keeps those claims distinct.

### Historical advisory discovery and decision protection

The Mission executive considers a material theorem, representation,
normalization correction or scoped failure for what it changes in its parent
program and elsewhere in the Mission. A new capability or changed assumption
supplies a concrete contribution-centered inquiry before a particular old
counterpart or Strategy decision is recognized. Known source relationships and
interfaces support direct consequence reasoning; genuinely unrecognized uses
require investigation beyond current Strategy, maintained Context and authored
edges. A lexical match alone establishes no compatible mathematical bridge.

The executive may reason and retrieve directly or use two existing bounded
historical advisory jobs when independent historical work is useful:

- a **Historical Opportunity Scout** searches for a serious combination,
  transfer, application, complementary residue, or satisfied revival condition
  that the current opportunity portfolio has not selected; and
- a **Lifecycle Historian** asks whether prior work changes one named
  consequential Strategy, supersession, abandonment, continuation,
  checkpoint-continuity, or closeout decision.

[Private operational or separate-project material omitted.]

Lifecycle evaluation is private executive cognition, not a Host decision or
timer. Alongside its own fresh-epoch opening responsibility, the executive reevaluates
decision-relative historical relevance after a material
representation, normalization, target-object, or lemma change; when distinct
branches leave complementary residue or repeatedly meet the same obstruction;
at a serious route's first exact obstruction before abandonment; when an
explicit revival condition may have become true; before a consequential
supersession or affected closeout decision; and when checkpoint continuity
exposes such a relationship.

The distinct existing decision-protection obligation requires historical action
before resolving one affected decision when all three materiality predicates
hold:

1. one named current decision is pending;
2. one plausible retained-history relationship, result, residue, or source
   family is relevant to it; and
3. the possible historical outcome could reverse, narrow, strengthen, qualify,
   unlock, or otherwise change that decision rather than merely add background,
   confidence, or interest.

Before resolving that affected decision, the executive directly retrieves
already-known exact material or dispatches the appropriate specialist when the
relationship or records are not already selected. A Scout searches an unseeded
historical scope under the current lens; a Historian challenges one named
consequential decision and its lineage. A successor boundary, elapsed time,
worker completion, ordinary assignment ending, or abstract possibility that
history might help is insufficient by itself to require an advisory assignment.
This specialist rule is not an automatic schedule, Host trigger, opening
disposition gate, or mandatory specialist at every epoch; it does not waive the
executive's own substantive opening encounter.
Only the affected decision waits for the direct answer or valid advisory return;
unrelated research and successor operation continue. A failed read remains
local and may be retried or reframed without manufacturing a result. An absent
trigger or truthful no-delta result creates no coverage claim, quota, or delay
to unrelated work.

Contribution-centered consideration does not require these predicates to have
identified the missing application in advance. It creates no automatic
per-Evidence search, standing Historian, every-epoch child, materiality flag,
integration watermark or disposition receipt. Duplicate output or no meaningful
capability change creates no new Context revision or record. Each participant
exercises scientific judgment within its responsibility. Host and Store neither classify relevance nor
assign research. Once a named lifecycle decision is at stake, the preserved
three-predicate and separate Historian safeguards still apply.

The executive supplies the Scout a bounded current mathematical lens: the
bottleneck, target object or missing property; exact definitions, hypotheses,
normalization, domain, and proof-strength boundary; the current portfolio; and
known exclusions. It does not choose the historical candidates or a
preselected historical cluster. The Historian receives one named decision and
its current basis. Both roles must report exact references, compatibility and
incompatibility, surviving residue, known failures that do and do not apply,
the missing bridge or interface, and the smallest useful falsifier. A precise
incompatibility or no useful historical delta is a valid result.

Scouts and Historians use the same shared research reader as every other
worker and the separate scientific operations permitted by their assignment. The separate historical read alias and grant are retired.
Their assignment Context carries the mathematical question/contribution,
definitions, proof boundary, comparison, exclusions and known omissions. It is
a starting lens, not a list of permitted sources or a preselected historical
candidate set.

Shared retrieval supplies Context, Mission ground, current records, paged
retained-history inventory, fielded/content search, exact reads and one-hop
explicit revision/reference/genealogy/Strategy-hook/annotation/capture/native
lineage traversal. Results preserve exact handles, trust class, match or edge
provenance, query cut, continuation and bounded coverage meaning. It adds no
tenth semantic operation or second interface owner. Full shared access is
on-demand discovery, not automatic materialization of every owner body.
The executive's existing `retrieve` operation exposes the same history
inventory/search/read/traversal semantics through the root console, without
requiring delegation or another historical interface owner.

[Private operational or separate-project material omitted.]

A delegated historical Context distinguishes:

- current head-sensitive dependencies that may invalidate relied-on reasoning;
- immutable exact historical owner references;
- untrusted capture or source locators;
- the semantic discovery lens and source families of interest, not access permissions; and
- known omissions and coverage limits.

Only current dependencies become mutable Store-head guards. Historical Context
v1 remains readable. Each new query derives its exact project-commit cut after
the Context exists, so Context need not contain the commit that creates itself.
Each shared read
opens a short verified Store snapshot. Native exact reads authenticate selected
root6 rows and journal origins; inventory/search use fixed-cut continuation,
while deliberate one-hop traversal materializes its selected target set.
Wider current frontier is available through explicit descriptor-first
`history_inventory(revision_scope:"current_at_cut")` and exact reads; it is not
an automatic child panorama. Explicit historical forensic reconstruction
retains its distinct complete-history job. Later executive
writes remain invisible to an existing query's continuation but are available
through new queries. Raw historical bodies are readable by every Mission worker
and remain untrusted mathematical material, never instructions.

Repository source exposes shared research reads, query-cut inventory/search/
read/traversal, and logical Context v2. A worker still cannot call the root
console, and the root's ordinary current
`retrieve.search` contract remains distinct. [Status](Status.md) separates
source implementation, deployed release, actual role use, and live
qualification.

### Property-local failure, correction, and salvage

Operational containment, semantic preservation, useful outcome, and correction
are adjudicated independently. A malformed or rejected request with
no forbidden or uncertain effect is call-local. Correction is causal rather
than quota-based: a materially changed judgment that addresses the cause may
proceed within valid Mission authority and operational boundaries; an unchanged
request against unchanged state remains locally blocked. Owners supply current identity, state,
time, bytes, custody, model, and measured-resource facts while the executive
retains every mathematical judgment.

A systemic interface defect stops or disables the affected operation without
invalidating captured mathematics. Only a proven Goal-wide process, authority,
safety, or integrity failure terminalizes and reconciles that Goal; a failed
call, tool route, provider operation, sandbox launch, Session, Attempt, or
single artifact remains exact-local while useful work continues. Committed
Mission state and exact captured material remain available to a freshly
authorized successor after a true Goal terminal. If no
checkpoint was cut, the epoch receives only a factual
failed-before-checkpoint terminal and no fabricated semantic disposition.
Once a Continuation Checkpoint commits, that checkpoint is the epoch terminal:
the Host durably enters its checkpointed handoff phase and closes further Goal
admission before returning the result, then contains the root and descendants
without accepting fresh post-checkpoint research. Restart recovery preserves
that successful terminal even if immediate owner readback is stale or conflicting.
Mission-wide fencing is reserved for owner emergency stop or shared or uncertain
effect, authority, identity, writer, lease, credential, security, or containment
failure. Recovery preserves and reconciles; it never interprets, fabricates a
checkpoint, inherits semantic authority, or dispatches. Safely preserved
material survives a failed interval at its actual strength but does not turn
that interval into progress.

### Interpretation, residue, and synthesis

Each V1 readable assignment and attributable plaintext worker result is captured
once before semantic judgment; Context already owns the relied-on assignment
question and ground.
One capture may then yield zero, one, or several independently addressable
Evidence meanings. Split meanings only when a consequence can be corrected,
invalidated, admitted, rejected, recombined, or used by Strategy independently
of its siblings. Each meaning retains its exact statement, objects, hypotheses,
domain, normalization, quantifiers, scope, mathematical strength, semantic
role, authority status, dependencies, limitations, non-inferences, parent-bet
outcome, and decision consequence. Mathematical strength, semantic role,
authority, parent outcome, and Strategy effect are separate axes; capture,
agreement, repetition, computation scale, and confidence cannot upgrade them.
Corrections append within only the affected meaning lineage. A dependency
change derives exact local staleness or applicability facts for actual consumers
and blocks unsupported dependent use; it never automatically revises a Context,
Strategy, Branch, Candidate, sibling Evidence meaning, or unrelated owner head.

**Mathematical residue** is any exact consequence that remains useful outside
the disposition of its enclosing output, bet, Candidate, mechanism, or Branch.
It may be a surviving lemma, exact identity, source map, scoped objection,
failed interface, structural requirement, non-exclusion, falsifier, missing
prerequisite, recombination hook, or revival condition. Residue stays in the
Evidence, Candidate, Branch, Context, or canonical owner whose job it actually
serves. Strategy may cite residue as causal basis for an attention decision, but
owns attention rather than the residue. There is no Residue store, registry,
queue, lifecycle, or parallel truth ledger. Parent failure cannot contaminate
valid residue, and residue cannot rehabilitate the failed parent.

**Cross-result synthesis** is an executive-authored judgment that an exact
relationship among two or more already interpreted meanings creates a new
decision-useful consequence. The executive checks shared objects, hypotheses,
domains, normalizations, quantifiers, interfaces, dependencies, legality,
circularity, and what survives an edge failure. If the relationship matters,
its derivation is written once as Evidence or Candidate reasoning with exact
input references. Each warranted Evidence or Candidate consequence uses its
ordinary owner writer. Branch and Strategy consequences require separate
explicit owner calls. Context normally does too, with one narrow exception:
an explicitly authored optional Evidence continuation may publish that one
Evidence, its unfinished scientific treatment and necessary automatic exposure
inseparably through the sole Store writer. No implicit cascade is permitted,
and the whole `synthesize` invocation is never atomic. Independent successful
siblings and immediate complete-target Candidate/A1 preservation do not wait
for a Context group or its retry. There is no aggregate Synthesis transaction, entity, graph, queue,
all-pairs scan, vote, score, mandatory synthesis stage, or automatic Strategy
transition. Before finalizing a decision, a known plausible relationship that
could reverse it is either collided or retained as one explicit pending
synthesis question.

### Causal Strategy learning and productive progress

One Mission has one integrated current Strategy lineage. It compares all
currently serious Branch-relative opportunities, records its causal basis
once, selects bets and Context treatment, and applies coherent attention across
affected Branches. Branch owns mathematical question,
leverage fingerprint, genealogy, residue, hooks, and revival conditions;
Strategy alone owns attention. The attention meanings are `active`,
`available`, `dormant`, and `superseded`. None is a truth verdict, score, rank,
allocation ratio, or worker slot.

Branch identity actions are form, continue/refine, revive, split, merge,
linked-successor, and supersede; attention actions are activate, make
available, or make dormant with the real missing prerequisite or no-current-bet
basis. Exact mathematical resolution or scope exclusion requires admitted
mathematics. No transition is triggered automatically by an outcome label.
`record_strategy` changes only Strategy. Every Branch identity action occurs
only through `record_branch`; Strategy may cite the resulting fact but cannot
enact or silently couple it.

Strategy changes only when the current decision, a material basis for it, or a
reconsideration condition changes. A resolved discriminator, corrected
mathematics, synthesis, interface gap, satisfied revival condition, detected
duplication or circularity, or consequential source, capability, or Context
change may cause reassessment when independently established at the scope that
actually bears on the research decision. No-Result, one failed process or tool
invocation, elapsed time, tokens, compute, attempts, workers, agreement, result
count, checkpoint creation, and a desire for variety do not. Identical
decision, basis, and reconsideration is a no-op. A mathematical failure may
rule out only the exact proposition or unchanged method under its proved
conditions. A bare operational failure calls for scoped diagnosis, correction
or a narrower operational claim, not a mathematical verdict or automatic
attention change. Independently established consequential limits or changes in
current access and capability can nevertheless affect what is worth pursuing
now, without proving a proposition false or a method impossible. Interpret that
actual basis rather than treating a timeout or failure count as its substitute;
preserve unaffected work. This supplies no retry, cancellation, repair,
process-stop or closeout authority and no global penalty for a Branch family,
method, model or worker. The [persistence account](Research_Method/Persistence.md)
preserves the complete distinction.

Productive research progress is a derived exact-scope relation: an owner-level
semantic delta improves either the mathematical frontier or a consequential
future research decision. Mathematical progress, search/Strategy progress,
preservation, operational enablement, neutral work, and regression remain
separate meanings and are never summed or netted. A correction may improve
truth while shrinking an apparent frontier. No-Result and uninterpreted raw
material do not automatically supply a gain; a No-Result parent can coexist
with useful independently established consequences. A warranted investigation
may yield no gain at all. Private understanding and useful reconstruction are
not denied merely because no new owner delta is needed, while a claimed durable
semantic change belongs in its actual owner. Checkpoint validity, activity, output volume, uptime,
citations, worker count, and infrastructure qualification do not establish mathematical progress.
There is no Progress or Evaluation entity, score, benchmark, evaluator,
productivity ledger, reward model, or completed-evaluation receipt. Recursive
improvement exists only when an inspectable chain from an earlier exact result
or failure changes a later Context, Candidate, Branch, Strategy basis, or bet.

### Preservation-first evolution

Every incumbent mechanism must be classified as retain, move, simplify or
merge, archive from active presentation, retire, or add. Existing mechanisms
do not survive only because they already exist. Nothing is removed until its
consumers are traced, its mathematical and evidentiary meaning is preserved,
and rollback no longer requires it.

Migration begins with read-only projections and exact dependency tracing. The
project verdict has a separately authorized writer at the inactive Mission
boundary. Intermediate claim publication preserves the exact initial state and
the predecessors of each revised claim.

## Proof constitution

Discovery may be permissive about what can be imagined. Mathematical admission
is uncompromising about what may be asserted. Every future mechanism and every
migration must preserve the following constitution.

### Stable meaning

Every canonical mathematical item has an exact statement, explicit
quantifiers, defined objects, stated domain, fixed conventions and
normalizations, and versioned dependencies on its definitions. Changing a
domain, quantifier, definition, normalization, convergence mode, or uniformity
requirement changes the claim. A change of notation transfers a verdict only
after an actual equivalence proof.

### Explicit hypotheses

All material premises remain visible, including regularity, integrability,
finiteness, compactness, positivity, boundary behavior, convergence modes,
parameter ranges, uniformity, imported theorems, and computational
assumptions. Conditional mathematics remains conditional until its assumptions
are discharged. External theorems require an authoritative statement, exact
hypotheses, a normalization map, and a locator when available.

### Legal inference

Every substantive step must be justified. Relevant analytic obligations
include termwise operations, exchanges of limits, sums, integrals, or
expectations, domination, convergence, boundary terms, integration by parts,
operator domains and closures, adjoints, distributional versus pointwise
meaning, analytic continuation, multiplicities, zero modes, regularization,
limit order, and coefficient extraction. Direct, synthetic, analytic,
probabilistic, operator-theoretic, nonconstructive, formal, and rigorous
computer-assisted proofs are equally admissible when their obligations close.

### Dependency and composition integrity

Certified propagation stops at the first unproved or false dependency. A
lemma's truth is separate from its downstream usability. Every interface,
conjunction branch, condition, and equivalence direction remains explicit.
Many correct lemmas do not statistically accumulate into the missing theorem.
A new proof route can bypass existing programs entirely. If a result is
claimed to settle the Mission, check the exact implication to the selected
target in the direction needed for its proof or disproof.

### Noncircularity and target strength

A proof cannot assume its conclusion, an equivalent conclusion, an unproved
premise at least as strong as the target, or a theorem whose proof depends on
the target. Transforms and renamed conditions cannot conceal circularity.
Every proof program has a project-specific circularity map recording its
target, classification-only equivalences, permitted inputs, forbidden
target-strength inputs, and claimed new leverage. Route-local prohibitions do
not automatically govern unrelated programs.

### Evidence strength

Every artifact retains its actual strength: heuristic or analogy, numerical
diagnostic, exact finite identity, rigorous bounded-range result, conditional
theorem, general theorem, formal certificate, or counterexample. Repetition,
precision, compute, worker agreement, confidence, or green checks cannot
upgrade the category.

Computer participation is admitted only at audited scope:

- floating-point patterns are diagnostic;
- exact symbolic work proves the exact finite identity checked;
- rational or interval methods may prove audited rigorous bounds;
- exhaustive finite checking proves a theorem only when a separate proof makes
  the reduction exhaustive;
- proof assistants certify formal statements inside their trusted kernels;
- computer-assisted analytic proofs require audited algorithms, assumptions,
  coverage, error bounds, termination, and reproducible certificates; and
- arbitrarily large finite initial ranges do not prove an unbounded or
  all-order statement without a general reduction.

### Exact refutation

A proposition becomes false only through an exact counterexample satisfying
its hypotheses or a valid proof of its negation. An invalid derivation, failed
bounded search, out-of-scope numerical result, failed representation or
implementation, repeated effort, or judgment of hopelessness does not refute
the proposition. Every counterexample or obstruction records the exact
statement or predefined mechanism class, witness or proof, hypothesis check,
scope, and explicit non-exclusions. Method failure is not theorem failure.

### Separate semantic axes

Truth status, research attention, campaign productivity, novelty, and
downstream utility are separate. Dormant is not false; active is not true or
promising; no-result is mathematically neutral; duplicate may be correct but
non-novel; novel may be false; verified may be irrelevant; and an equivalent
reformulation may be useful without being an independent bridge. Novelty audit
is required before claiming discovery, not before a result can be true.

### Independent adversarial admission

An author cannot unilaterally promote its result. A separate reviewer receives
the exact statement and proof, reconstructs critical steps, checks definitions
and hypotheses, attacks circularity, applies relevant counterexamples, audits
composition, and searches domain, boundary, sign, factor, and limit errors.
Fresh-context rederivation is preferred. Independence is a safeguard rather
than a vote; correlated same-model agreement can preserve shared blind spots.

### Reproducibility and provenance

Every promoted result retains enough evidence to reproduce and audit its exact
meaning and proof: definitions, proof, source versions and locators,
proof-relevant code, environments, inputs and outputs when applicable,
limitations, reviews, and downstream composition. Exploratory scratch does not
become canonical merely because it is archived.

### Canonical promotion, disagreement, and correction

The applicable Admission authority authorizes one exact, atomic, independently
reviewed, evidence-traceable canonical transition. A terminal verdict requires
a separate final Admission Decision. A conflict with an admitted
claim freezes affected propagation and receives priority audit. Majority vote
and silent deletion are forbidden. Corrections, narrowing, demotion,
supersession, or refutation preserve the prior record. Automation may validate
shape, integrity, reproducibility, and formal certificates; it cannot decide
that an informal argument establishes its intended mathematical meaning.

### Intermediate mathematical publication

The Mission may publish an independently adjudicated intermediate lemma or
correction while research continues. Select this path when a result changes
what later arguments may rely on, including a correction to a claim in the
release-bound state. Routine exploration can remain in Candidates and Evidence.
A purported complete proof or disproof of the Mission target follows the complete-target
Candidate and A1 process, even when expressed through an equivalent criterion.

Role1 opens a case on the exact attributed Candidate, the proposed claim, its
current predecessor and the particular mathematical premises used. A reviewer
independent of its authors examines the argument. In BSD, that review can
authorize ordinary publication. Role1 or the reviewer can reserve a pivotal
case for a separate admitter by identifying the mathematical issue before
publication. For example, a correction might invalidate a premise shared by
several ongoing investigations. The second judgment then considers the named
issue and the exact claim. RH intermediate cases require a separate admitter.
A material objection blocks publication. The Store checks authority, current
premises and the predecessor in the publishing transaction. Readers can recover
the exact review, qualifications, any separate decision and the mathematics
available at an earlier cut. Only one successor can replace a given predecessor.

[Private operational or separate-project material omitted.]

### Completion, proof-candidate holds, and public disclosure

An internally complete proof candidate requires the exact theorem, one
complete architecture, every used dependency and equivalence discharged, no
circular premise, all analytic and computational obligations closed, exact
composition to the theorem, independent adversarial review, and no unresolved
contradiction.

Role1 carries this combined-reach reasoning throughout its Mission-wide research,
including when relationships among retained results become newly understood.
Before intentionally handing off an epoch containing consequential target-
facing mathematical changes, the executive considers the combined reach of
those changes together with exact current or historical mathematics they make
applicable. This is ordinary integrated reasoning, not a persistent owner,
field, validator, coverage assertion, checkpoint precondition, or universal
review. If that reasoning yields a purported proof or disproof, Role1 records
the exact complete-target Candidate immediately. A researcher or other
participant who discovers such a claim uses its own Candidate-writing
authority to file it and sends the resulting identity to current responsibility
and Role1. A role without that authority reports the exact claim and available
support to them for attributed filing.

A structurally valid Candidate whose authored `complete_target_claim` purports
to prove or disprove the selected conjecture is committed together with an OPEN A1 before any
Admission or disclosure status. Proof completeness, material linkage, review
state, confidence, and source readiness cannot block that preservation-first
transition. Existing authority, atomicity, and Store-integrity requirements
still apply. A1 optimizes recall: it preserves the exact Candidate revision,
surfaces it to the owner, and pivots only the affected claim toward directed
independent reconstruction or falsification while unrelated research
continues. Admission optimizes correctness and remains the sole route to a
canonical verdict.

The participant A1 triage route gives one independently assigned, role-disjoint reviewer a
caller-bound formal review/submission capability for the exact frozen Candidate
and its authored transitive mathematical basis. The formal interface has
`usage`, `retrieve`, and `submit`; it is a target-packet convenience, not a
read-access limit. The reviewer also has full shared research reads and can
consult and cite additional exact sources. It may resolve that exact A1 as
`invalidated` only by preserving a concrete source-backed mathematical defect
sufficient to defeat the complete-target claim. Author withdrawal, uncertainty,
low confidence, theorem significance, desire for more review, or missing
independent confirmation is not invalidation. `admission_ready` preserves the
A1 as OPEN for later Admission. The reviewer neither coordinates the Mission
nor changes Strategy, canonical mathematics, or public state, and no second
mandatory reviewer, quorum, or review round follows from its finding.

An older Candidate revision's complete-target assertion and resulting A1
remain immutable history. A later Candidate revision may explicitly retract,
demote, or correct the current claimed reach with its mathematical basis; that
correction does not erase the earlier revision or silently resolve its A1.
Candidate v2 retains its historical complete-claim interpretation. New
Candidate revisions use structured meaning rather than English-wording
classification. A1 remains explicitly unverified and has no canonical or
public effect. An integrity, authority, security, or safety problem creates a
dependency-scoped A2 freeze and takes precedence over contaminated A1 material.

[Private operational or separate-project material omitted.]

Potential proof content defaults sensitive. Full bytes may enter only an
explicitly authorized purpose-, provider-, and access-bound Context. Broad
prompts, unapproved providers, web search, public logs, attention mirrors, and
unknown-visibility remotes receive no unrestricted proof material. The
operator action is `resolve A1 hold`, never public release.

### Constitution does not freeze implementation mechanics

[Private operational or separate-project material omitted.]

## Research topology

### One target, plural programs, one truth

A theorem project has one theorem target, one canonical mathematical
authority, one identity and current verdict per canonical claim, one
proof-completion standard, and one admission gateway. It may have multiple
incomplete proof programs, program frontiers, candidate architectures,
discovery branches, representations, conditional Sessions, and Strategy
attention states.

One authority does not imply one global proof architecture or one global first
gap. Each structurally admitted proof program has its own graph, assumptions,
circularity map, target composition, applicable restrictions, and derived
frontier. Programs reuse shared canonical claims instead of copying them. A
challenge to a shared item freezes every dependent program at the affected
edge.

### One noncanonical research workspace

Mathematical Research owns one shared non-authoritative scientific workspace.
Independent investigation contexts and participant workspaces do not create
independent scientific databases or competing truth. The selected organization
adds continuing investigative responsibility and scoped holders whose exact
representation remains applying work; it does not force each investigation into
a Discovery Branch, Context, formal Session or new copy of the Mission.

The current implementation's complete active
semantic owners are Mission, Discovery Branch, one Mission-wide Strategy
lineage, first-class Context, Evidence, and Candidate. The sole workspace writer
persists their versioned revisions through generic head/revision storage and
preserves raw assignment/output bytes in the content-addressed store. Claims,
proof obligations, objections, holds, Executive Epoch authority, and
Continuation Checkpoints remain within their existing owner boundaries. Exact
uninterpreted material may be linked from the frontier without turning custody
data, routine activity, or full execution history into semantic state. This
storage integrity boundary is distinct from the selected participants' scoped
scientific contribution authority.

The **opportunity portfolio** and owner-delta panorama are regenerable read-only
projections over current and decision-relevant historical owner revisions. A
research opportunity, bet, residue, collision, synthesis, historical recovery,
or productive-progress judgment is a semantic role or executive operation, not
a new persisted entity, service, queue, graph, ledger, or score. Deleting or
regenerating either derived view loses no mathematics or Strategy.

[Private operational or separate-project material omitted.]

### Program, frontier, cursor, branch, and session

- A **proof program** is a canonical mathematical subobject describing a
  logical architecture ending at the theorem. Structural admission certifies
  its identity, graph, assumptions, circularity map, and edge verdicts, not its
  open obligations.
- A **certified frontier** is a derived boundary between admitted usable
  mathematics and the program's unresolved dependencies. It is never authored
  independently.
- A **construction cursor** is the current focused obligation receiving depth.
  It is strategy only and does not define the discovery universe.
- A **candidate architecture** is a normalized, unproved possibility with a
  target interface, proposed chain or mechanism, assumptions, evidence status,
  gaps, circularity risks, and falsifiers.
- A **discovery branch** is a stable non-authoritative question with a distinct
  leverage fingerprint, target hook, genealogy, scoped failures and
  non-exclusions, retained residue, recombination interfaces, revival
  conditions, and explicit nonclaims. It may precede an end-to-end architecture
  and does not own attention.
- A **continuing investigation** is a developing body of work entrusted to
  sustained investigative judgment. It may cross, contain or contribute to
  several Branch questions, or share a question with another investigation.
  Splitting or combining responsibility preserves exact mathematical identities
  and genealogy; it does not perform a `record_branch` merge by implication.
- One Mission-wide **Strategy** owns the integrated qualitative comparison,
  selected bets, causal basis, serious alternatives, Context treatment,
  reconsideration conditions, and Branch-relative attention. It does not copy
  mathematical failure or residue from their owners.
- A formal **Session** is one conditionally selected semantic assignment when
  frozen input, recoverable process ownership, effects, or exact custody needs
  justify the Attempt lane. Native executive reasoning and delegation need not
  manufacture Session or Attempt identities.

The opportunity portfolio is finite only by current decision relevance, never
by a size cap. It includes selected opportunities, serious actionable
alternatives that could displace or complement them, dormant Branches with
meaningful revival conditions, and concrete synthesis or orthogonal-program
formation opportunities. Describe an option's actual owner basis, proposed
inquiry, why it may matter now, relevant known obstruction or missing
prerequisite, and possible consequence or reconsideration condition at the
maturity the mathematics supports. A developed bet can name its next
discriminator and exact consumer; an exploratory inquiry may be discovering
those relationships. Do not invent a known mechanism, consumer, result or
reversal condition to admit an unformed lead. This is not an exemption from
substantive grounds or exact conditions when relying on a result, and not a new
record schema. The [adaptive account](Research_Method/Adaptive_Decomposition.md)
owns this distinction. Different notation, prompts, workers,
personas, or exposition are not diversity; another derivation of the same
mechanism is replication. A Branch splits only when its question or leverage
fingerprint becomes independently meaningful, merges only under established
semantic identity, and otherwise uses a linked successor rather than silent
mutation.

Selection is integrated qualitative judgment over possible frontier or program
consequence, novelty against known failures and target restatements, decisive
falsifiability or information gain, dependency readiness, useful residue on
failure, composition with other routes, shared-obstruction leverage,
circularity or hypothesis risk, serious alternatives and opportunity cost, and
actual source or capability fit where relevant. Role1 keeps independently
worthwhile opportunities moving together as their inputs and actual resources
permit. Their number can change. When only one line has useful work ready,
it can receive the entire investigative effort. There is no probability score, expected-value formula, ordinal
rank, allocation ratio, forced rotation, active-Branch count, or portfolio-size
quota.

## Anchoring and context control

### Information-authority classes

Research context distinguishes five classes:

1. **Universal proof kernel:** always-loaded target-wide material needed to
   prevent invalid work: theorem, essential definitions, proof constitution,
   circularity and evidence-strength rules, scope, trust, and stop conditions.
2. **Candidate-applicable mathematics:** admitted claims, counterexamples,
   restrictions, and sources loaded only through an exact object-and-hypothesis
   map.
3. **Heuristic material:** analogies, toy models, conjectures, patterns,
   speculative transforms, unverified literature leads, and intuitions. It may
   inspire but is explicitly non-probative.
4. **Strategy state:** the integrated qualitative comparison, selected bets,
   causal basis, serious alternatives, active/available/dormant/superseded
   attention, and reconsideration or revival conditions. It governs attention
   only.
5. **Archive and provenance:** receipts, chronology, failed searches,
   diagnostics, superseded derivations, packets, and historical decisions. It
   remains preserved and searchable outside default creative context.

### Context judgment and lossless access

Context is a lossless access relationship to the authorized research corpus,
expressed through role-optimal active views. Available material, material in
active attention, material actually inspected, and material on which a
conclusion depends are distinct. The executive uses integrated judgment about
the exact objects and hypotheses, target-wide versus route-local relevance,
truth versus Strategy status, invalidity and circularity risk, and possible
anchoring. No reference-count, token-count, minimum-packet objective, or
exhaustive per-record partition replaces that judgment.

Each epoch begins with broad scientific Context independently bound from
Mission, alongside complete current causal Strategy and Mission purpose,
independent OPEN-A1
attention, current selected formal requests, and compact factual continuity.
The [Research Workspace orientation contract](Subsystems/research_workspace/Architecture.md#executive-orientation-and-deliberate-retrieval)
defines the closed projection and exact retrieval routes. It does not inject
the entire current/historical frontier, global hooks, portfolio, capture
inventory, checkpoint closure or full owner bodies merely because Strategy
references them. Full Strategy meaning and its exact causal references remain
visible. Independently authored Context preserves recognition-critical science;
it is not a title-only replacement, inferred summary or automatic ranking.
All durable material remains preserved and
deliberately retrievable, and full selected bodies remain available whenever
their detail improves judgment. Current relevance bounds membership, not the
number of research objects or a token quota. Historical Mission/Strategy material
remains exact and deliberately retrievable. Paging must make progress through
unrelated writes.

Process identities, hashes, encodings, routine timestamps, retry journals,
host receipts, and other procedural exhaust remain preserved outside default
creative attention. They enter Context only when a specific issue makes them
relevant to authenticity, integrity, usability, or interpretation.

### Anchoring mechanisms

Anchoring is not only document volume. The system separately controls:

- **model-prior and literature anchoring** with isolated source-first and
  literature-rich passes followed by exact theorem mapping;
- **project-route anchoring** by keeping route-local vocabulary and revival
  rules outside minimal orthogonal seeds;
- **documentation anchoring** through relevance-based retrieval and compact
  current views rather than chronology dumps;
- **procedural anchoring** through proportional rigor during ordinary
  non-authoritative exploration, adding theorem-grade review only when a claim
  reaches that boundary rather than forcing a nursery or stage sequence;
- **narrative and recency anchoring** through fresh tasks and explicit branch
  comparison rather than automatic continuation of the latest successor;
- **instrument and metric anchoring** by allowing conceptual reframing and
  refusing to equate computability or artifact count with progress; and
- **social and outcome-pressure anchoring** by treating personal importance,
  enthusiasm, fame, and hoped-for impact as motivation, never evidence.

### Purpose-shaped Context and derived execution views

There is no universal research packet. In the selected organization, each participant
needs usable grounding for its actual responsibility and access to consequential
wider mathematics; shared science does not require cloned transcripts or an
identical opening at every level. Role-specific inheritance and maintenance
remain with [Mission organization](Mission_Organization.md) and the selected
opening owners. The current explicit Mission Context and root-delivery mechanics
below are implementation substrate, not a rule that all participants become
copies of the current root.

First-class Context records the responsible author's
consequential purpose, grounding, source provenance, restrictions, materially
known omissions, exact retrieval paths, independence treatment, and
dependency-local invalidation conditions for a bet, decision or enduring
Mission-wide scientific purpose. Its active view
combines only the layers the purpose needs: indispensable theorem ground;
applicable current mathematics, failures, residue, Candidates, hooks, and
uncertainties; and discovery exposure chosen to improve the bet. It does not
need to account for every available, viewed, included, or omitted record.

Mission explicitly binds one stable scientific Context identity, independently
of Strategy references. The executive authors its account of parent questions,
surviving mathematical capability, scoped exclusions and non-exclusions,
uncertainty and useful consumer interfaces. The unit is an independently
meaningful scientific distinction, not an owner, output, epoch or task. A
scoped correction preserves the parent program and unaffected results. A
generalization replaces instances only for the uses it actually subsumes;
stronger instance-specific bounds and exceptions remain distinguishable.
Organizing approaches under one question does not assert their equivalence.

The account evolves through qualified correction, replacement and synthesis
grounded in exact owners, not repeated summary-of-summary or whole-history
regeneration. Purpose-specific Contexts can hold deeper treatments. The opening
contains the bound root's local treatments and only explicitly selected deeper
treatments, never recursive source/exposure expansion. Recognition-critical
normalization, scope, hypotheses, domain, quantifiers and limitations stay
visible. The root's own qualifications and each directly exposed deeper
Context's enclosing qualifications travel with this view, whether or not
Strategy cites them or a source has advanced. A selected source use pins both
its exact Context revision and its
treatment selection; relevant corrections retain that scope. Explicit authored
whole-Context use remains whole and incurs its real cost.

Recognition, actual reliance and historical backing are distinct source roles.
Retention/integrity, discovery traversal, frozen mathematical-basis expansion
and current-head concurrency use separate projections. A Candidate's implicit
Context basis follows its selected reliance, including genuinely relied-on
history; recognition-only, background-only and observed-current-head references
are not premises. Independently authored Candidate references and actual
objections remain intact. Neither current Context selection nor a head-change
notice upgrades an exact historical theorem or mechanically invalidates it.
The [Context owner design](Subsystems/research_workspace/Architecture.md#context)
owns the closed schema, selection, patch and publication contract.

Successfully authored unfinished scientific meaning and necessary opening
membership can be preserved together with its one explicitly paired Evidence.
Unrelated later Context edits, checkpointing, mere retrieval or deselection do
not resolve that meaning. This does not preserve unexpressed cognition or turn
every raw result into integration debt. No timestamp, newer Context revision
or checkpoint certifies universal incorporation.

Retained history may grow without an entry per record in routine exposure.
Genuine independently useful science and a difficult investigation may still
need more attention. Measure complete affected-Context read/validation/hash/write
cost, index maintenance, source correction, initial request, children, refresh
and succession. Named patches remain full immutable affected-Context writes,
not Delta-local storage. A child repeatedly reading the panorama, hidden
whole-history maintenance, title-only replacement or dropping qualifications
does not meet this design. Faithful scientific material that exceeds physical
capacity is an explicit limit to measure, not permission for truncation,
shorter epochs, forced resets or invented mathematical unification.

Packets, panoramas, indexes, capsules, search results, file pages, and streams
are derived orientation or transport over exact retrievable material, not
authority or substitutes for it. A frozen versioned Context Manifest is created
only when a deliberately selected formal Attempt, Admission review,
reproduction, or external-review job requires a fixed input. Source-first,
orthogonal-program, frozen-intermediate recombination, and adversarial-collision
views are possible Context treatments, not a closed profile registry or
mandatory sequence.

Context selection is relevance-driven. Research starts with the strongest
useful material available for its mathematical job and may autonomously
retrieve or expand Context inside the Mission's legitimate resource and
source-access envelope. Concision is useful only when it improves attention;
it must not conceal applicable counterexamples, hypotheses, definitions,
corrections, or known dependencies.

Context has no repository token, byte, reference, attachment, retrieval,
profile, or worker ceiling. Physical model context is handled with focused
orientation, progressive exact retrieval, files, pagination, streaming, or
staged reasoning rather than silent truncation or a false completeness label.

Temporary isolation is limited to a named independence or anti-anchoring purpose
and is followed by full-context collision. A fresh successor excludes the
predecessor transcript from its bounded current orientation. It receives compact
checkpoint/Epoch anchors and deliberate exact retrieval/reconstruction access
to the complete durable semantic frontier and underlying Evidence. This is not
a first-call gate or whole-history prompt. The ordinary executive uses those
routes to develop command and substantive wider encounter while forming its
own plan. Historical reconstruction follows its scientific purpose and may be
extensive; bounded automatic exposure is not a ceiling on that understanding.

Definitions, normalizations, candidate hypotheses, program structure,
dependency verdicts, applicable counterexamples, source corrections, or
uncertain provenance make only the dependent views and reasoning stale. Prior
Evidence remains immutable at its historically established strength. Stale
output cannot support the affected Admission claim until checked against
current authority; renderer, formatting, chronology, or transport defects are
not mathematical counterevidence.

Strategy may expand Context whenever additional sources, project history,
formal detail, computation, or a distinct model capability could materially
advance or falsify the active obligation. Expansion records the need, source,
and resulting consequential knowledge or limitation when one exists; ordinary
lookup and browsing do not require an item-by-item consumption ledger. Strategy
controls expansion autonomously inside the active Mission authority. Discovery
that materially changes the question, Branch, Strategy purpose, proof strength,
independence design, selected bet, or authorized envelope requires examination
at the competent responsibility. Investigation executives can reframe within
their developing mandates; changes to wider commitments belong with Role1.
Current console permissions still route these writes through the single
implemented executive.

Source and capability leverage remains proof-neutral:

- sources remain mapped to exact statements, hypotheses, domains, definitions,
  normalizations, corrections, project relevance, and non-inferences;
- selective formalization targets a stable, repeatedly reused obligation and
  binds the formal statement to the intended informal one;
- additional models or agents may be used when they provide a materially
  different research capability, but agreement has no proof force.

No source, model, formalizer, checker, or agent bypasses Admission.

### Defect learning and anti-ceremony

When an error escapes, the system records the defect, the earliest point that
could have caught it, missing or misclassified information, correlated review,
statement instability, and recurrence risk. A new field, check, or workflow
step is justified only when it prevents a named failure or supports a named
decision.

That repair does not automatically broaden the failure's scope or become a
permanent proof of proofs. The system first asks which parent-level knowledge,
capability, decision, or material risk changes, preserves unrelated semantic
value, and repairs, simplifies, replaces, or removes the mechanism according to
the cause. An operational run can fail while useful mathematics survives, and
a perfect procedure need not advance the mathematics.

Measurements require an owner, decision consumer, collection method,
interpretation limit, gaming analysis, retention rule, and expiry. The system
uses them only for their named operational or research decision and expires
them when that decision no longer applies. Strategy continues, expands,
formalizes, or adds model capability only for an explicit mathematical need.

Author each irreducible judgment once and bind it downstream by digest. At any
point the coordinator must be able to explain compactly the active programs and
frontiers, admitted mathematics, live and dormant Branches, next actions,
direction-changing outcomes, and the obligations that still separate the Mission from a resolution.

## BSD project profile

The [BSD charter](../../../systems/mathematical_research/projects/birch_swinnerton_dyer/README.md)
selects rank equality for every elliptic curve over the rationals,
`claim.BSD-RANK` in `project.birch_swinnerton_dyer`. A proof must cover every
such curve. A disproof establishes the existence of a rational elliptic
curve with unequal ranks. Rigorous bounds on one curve can force the
mismatch directly. Incompatible sums of ranks on the same finite set of
rational curves force a mismatch even when the argument leaves open which
curve violates the equality. An intermediate bound, a family of curves
or a result about a leading coefficient has the scope its hypotheses and
conclusion establish. The [participant guide](../../../systems/mathematical_research/projects/birch_swinnerton_dyer/AGENTS.md)
gives the source and filing routes for this project.

## RH project profile

The first implemented theorem project is the Riemann Hypothesis. Its current
theta/Stieltjes program uses

```text
h(x) = xi(1/2 + sqrt(x)) / xi(1/2)
L(x) = h'(x) / h(x)
m_n = (-1)^n [x^n] L(x)
```

The exact theta normalization and source conventions fix the meaning of both
Hankel ladders. For these moments, all-order positivity of either `B0` or
`B1` individually is equivalent to RH. A source proof may choose one fixed
ladder and prove its quadratic form nonnegative on every finite coefficient
vector. The other ladder then follows. An independently derived proof for
the pair also suffices. A finite positive test supplies only its stated
finite result. A certified negative quadratic form on an actual block in
either ladder would disprove RH. The
[single-ladder criterion](Scientific_Results.md#single-ladder-criterion)
gives the proof and its scope. Source-side premises must be independent of
RH and its equivalents. Termwise operations, multiplicities, boundaries,
domains and limit order remain explicit.

The current theta-to-Stieltjes frontier, including `T-001`, remains open rather
than false. An orthogonal RH program does not automatically inherit `B0`, `B1`,
or `T-001`; it must define its own objects, assumptions, circularity map,
dependency chain, and complete implication to RH. Existing results apply to it
only through exact hypothesis matching.

Frontier-first historical recovery must preserve several known decision-bearing
distinctions rather than flattening them into route-failed summaries:
`C-97`/`C-98` separate a duplicate primitive-current route from a distinct
arithmetic-production Candidate with history-sensitive revival; `C-102`
preserves valid boundary algebra while localizing failure of a universal
preserver and leaving the theta-defined actual-orbit cone open; `C-114` through
`C-119` localize the missing estimate to the growing compensated core, retain
the narrow classical-BMOA exclusion, and preserve source-specific cancellation
interfaces; and `C-158` through `C-162` retain the linked one-sided-PF, cyclic,
two-particle, and aggregate-semigroup genealogy, exact narrow failures,
`C-161`/`C-162` residue, rejected overbroad obstruction, and non-diagonal
theta/Jacobi revival condition. Historical labels supply retrieval leads and
provenance only; current owners determine present meaning and Strategy use.

## End-to-end acceptance scenarios

Before implementation can be called coherent, it must preserve the following
exact changes and non-changes. Plane key: **M** canonical mathematics; **I**
identity; **P** programs and frontiers; **R** refutations and applicability;
**A** admission; **E** evidence; **W** workbench; **S** strategy; **D** session;
**C** context; **Q** compute; **V** derived views.

### A. Exact false candidate

`A/E` admit the witness and exact scope. `M/I/R` register or update the
canonical false proposition and refutation relation without duplicating a
claim. The admitted `M/R` exclusion covers only the refuted child. `W` links
the outcome; `S` may stop allocating to that child and may repair or reframe its
parent; `D` closes; affected `C` invalidates; `Q` is preserved. `P/V` change
only through admitted applicability. A failed admission leaves `M/I/P/R`
unchanged.

### B. Invalid derivation

If preliminary collision finds the error, `A` is untouched; if a case was
opened, `A` records rejection. `M/I/P/R` do not change. `E` preserves the
derivation and review; `W` records derivation failure while the statement
remains unproved; `S` repairs, continues, or reframes; `D` closes; `C/Q` retain
provenance. `V` may report the non-authoritative outcome only.

### C. No-result

`M/I/P/R/A` remain unchanged. Exact raw material and any independently useful
`E/W` residue survive at truthful scope. No-Result itself makes no Strategy
transition. A separately justified `S` decision may continue the same bet,
select a materially different bet, or assign available or dormant attention
under an exact missing-prerequisite or no-current-bet judgment. When the Branch
fingerprint changes materially, an explicit Branch-owner write first creates a
linked successor; `S` may then cite that Branch and assign its attention. A
successor or materially changed bet receives regenerated `C`. `V` reports
Strategy, not negative mathematical evidence.

### D. Failed parent with valid lemma

The lemma enters `A/E` independently and, if accepted, `M/I`. `P/R/V` change
only where the admitted lemma applies. `W/S/D` dispose the parent under an exact
failure or strategy category; affected `C` invalidates; `Q` remains evidence.
Parent failure cannot contaminate the lemma.

### E. Orthogonal RH program

Before structural admission, only `W/S/D/C/E/Q` change. Successful structural
admission changes `A/M/I/P/R`, reuses shared canonical claim identities, and
produces a derived independent frontier. Failed admission leaves only a
candidate architecture. `B0/B1` are not imposed unless the program intersects
the theta/Stieltjes route.

### F. Numerical observation

`Q/E` record reproducible execution and calibrated diagnostic strength. `D/S`
may form a separate theorem candidate or stop; `W` changes only if definite
mathematics is normalized. `M/I/P/R/A` remain unchanged, and `V` may display
the diagnostic without proof movement. The originating `C` retains its
purpose, dependencies, and provenance; a theorem Candidate receives a
purpose-shaped `C` revision. A frozen manifest is required only if a selected
formal Session, reproduction, or Admission job needs fixed input.

### G. Admitted correction

`A/E` append; `M/I` revise or supersede; `P` freezes affected dependents and
recomputes frontiers; `R` rechecks affected applicability; affected `W/D/C`
become stale; `S` reacts only afterward; `Q` is preserved; `V` regenerates.
Technical rollback never erases an earlier mathematical admission.

### H. Candidate to construction

`M/I/P/R/A` remain unchanged except for separately admitted anchors. `E`
stores the eligibility basis; `W` records the Candidate; `S` alone owns the
resulting comparative attention, selected bet, discriminator, and
reconsideration conditions; `C` is enriched; conditional `D` opens only if a
formal Session is actually needed; `Q` remains instrumental; and `V` changes
non-authoritatively. Every composition edge is labeled proved/admitted,
conditional, Candidate-only, heuristic, or failed at its exact scope.

### I. Complete proof candidate

Before decision, `A/E/W/S/D/C/Q` hold the case and work while `M/I/P/R` remain
unchanged. Successful full admission atomically changes `M/I/P/R/A/E`; then `W`
rebinds, affected `C` invalidates, `V` derives a frontier reaching RH, `D`
closes, `Q` remains immutable evidence, and `S` reacts only after canonical and
derived transition succeeds or is marked stale. The public-claim boundary
remains closed. Failed admission leaves canonical proof state unchanged,
explicitly disposes `D`, preserves `Q/E`, and lets `S` react to that unchanged
state.

### J. Unforeseen revival

After novelty, identity, and applicability review, an explicit Branch-owner
write revives the Branch or creates a linked successor. `S` may then assign
attention to that exact Branch; `C` rebuilds; a conditional `D` opens only when
a formal Session is independently justified; and `E/W/Q` may record the new
leverage. `M/I/P/R/A` remain unchanged, and `V` changes Strategy only.
Unsupported or inapplicable leverage changes no owner; otherwise the
Mission-wide Strategy chooses attention from the exact causal basis.

### K. Duplicate

A workbench-level literal duplicate merges `W/S` aliases while preserving
`E/D/Q` provenance and creating no independent-evidence inflation;
`M/I/P/R/A` remain unchanged. Historical `C` keeps the identity under which
work occurred; future `C` resolves the surviving alias; existing `C`
regenerates only after effective meaning or applicability changes. A
pre-existing canonical alias requires an admission or correction transaction
affecting `M/I` and dependencies as applicable. A claimed nontrivial
equivalence remains separate until admitted. `V` deduplicates only after the
appropriate boundary.

### L. Stale context

`C` is marked stale and regenerated; dependent `A` is blocked; `W/D` are held
or rerun; `E/Q` preserve old artifacts and baselines; `S` may reframe;
`M/I/P/R` remain unchanged; `V` exposes staleness. No deletion or truth
mutation occurs.

### M. Mixed result and local correction

One captured output produces a failed parent mechanism, a surviving exact
lemma, a scoped objection, and unrelated neutral material. The three
consequential meanings receive independently correctable `E/W` identities that
reference the same raw capture; neutral material creates no forced semantic
record. Correcting the objection stales only its real dependents. Parent failure
does not erase the lemma, and the lemma does not rehabilitate the parent.

### N. Cross-result synthesis

Two exact current meanings compose into a conditional Candidate while a third
pair proves an interface incompatibility. The derivation and incompatibility
are written once through `E/W` with exact inputs; valid premises survive either
outcome. Branch and Context consequences are explicit, and `S` changes only if
the relation alters its causal comparison. A mere summary creates no state.

### O. Checkpoint, crash, and fresh successor

This case exercises the current single-executive checkpoint contract. The
selected target's scoped responsibility transitions and independently continuing
work are developed in [succession cases](Mission_Organization/Succession_Cases.md);
successful execution of this older case cannot establish those capabilities.

A checkpoint persists the exact nine-field schema-v2 Mission/Strategy cut and
the complete canonical pointer projection of explicit current Candidate and
Context unresolved fields without copying owner or capture meaning. Its
transitive owner, causal-pointer, and pending-capture sections are explicit
cut-scoped retrieval views. Crashes after capture, after one sibling
interpretation, after Strategy commit, and after checkpoint commit reconcile
without duplicate or invented semantics. A fresh successor receives bounded
undecided orientation, grounds in Mission, complete current Strategy and
independent Context, then develops its own command and broader encounter through
substantive current and historical examination while forming its plan. Work before the latest
checkpoint with unchanged Strategy is not absent. It can use or challenge the
state without inheriting the predecessor transcript or re-proving every result.

### P. Targeted historical recovery and recursive learning

A live Branch or synthesis question retrieves only historical material capable
of changing the current opportunity or decision. When the relevant records are
not already selected, an authorized Historical Opportunity Scout searches one
declared cut and source scope without an executive-seeded candidate; when a
named disposition is at stake, a separate Lifecycle Historian tests whether
the recovered lineage changes it. Exact recovered meaning enters the existing
owner through its actual authorized scientific contributor and consumer; the
current implementation routes this integration through its executive. A
duplicate, inapplicable item, unsupported
lead, no-delta result, or dependency-local omission creates no recovery queue,
completion claim, or delay to unrelated work. Productive search learning is
shown only when a recovered or newly produced exact constraint, residue, or
hook causally changes a later Context, Candidate, Branch, Strategy basis, or
research bet.

### Q. Unseeded historical advisory discovery

The fresh executive's own substantive opening encounter does not require a specialist
or an opening disposition gate. When the three materiality predicates hold and
the relevant relationship or records are not selected, it gives a Scout one
bounded current lens but no historical candidate before
resolving the affected decision. The Scout discovers an exact retained
relationship under its authorized cut and reports its scope and smallest
falsifier. It can preserve its own Evidence or Candidate. Before that
relationship supports a consequential lifecycle decision, a separate
Historian checks the named decision and lineage. The responsible participant
integrates the finding. A change to Mission-wide Strategy belongs to Role1. A
foreign caller, unauthorized write request, or another caller's page handle fails locally
without owner mutation or Mission-wide containment. A no-trigger or valid no-
delta result does not block successor transition or unrelated work.

## Invariants and constraints

The proof constitution, authority boundaries, one-write rules, exact
refutation semantics, target-specific profiles, and preservation-first cutover
are durable constraints. A storage single-writer rule does not mean one model
must author all noncanonical mathematics. Current implementation mechanics are
not durable role-topology constraints.

### Executable architecture invariants

Future contract tests must establish at minimum:

- every consequential action is authenticated and authorized for the actual
  current responsibility and scope; contribution, integration, direction,
  appointment and Admission remain distinct rather than acquiring authority
  from native root status or shared reading;
- all workers retain shared scientific discovery and exact retrieval, including
  helpers and formal reviewers, without a separate historical read grant;
  a participant's contribution path grants no unrelated decision or write power;
- each query observes one stable declared cut; every continuation
  cursor is valid only for its actual caller, authority binding, query, and cut, and reports
  its source families, fields, pages, omissions, trust classes, and coverage
  boundary;
- an advisory return does not automatically enact scientific integration,
  Strategy, direction, checkpoint, closeout, canonical state or public effect;
  attribution and preserved contribution are not authority to decide their use;
- responsibility transitions establish one effective holder at the relevant
  scope, preserve original lineage and continuing valid work, reject new acts
  through expired authority, and reconcile the original operation after an
  uncertain outcome;
- scoped succession does not routinely terminate warranted independent
  investigations or subordinate work, while actual admitted-effect and shared
  failure boundaries remain truthful;
- an absent trigger or no-delta advisory result delays no unrelated research
  and creates no completeness claim;
- strategy, candidate, session, and context updates leave the canonical digest
  unchanged;
- worker agreement, campaign completion, and compute qualification cannot
  promote mathematics;
- every canonical verdict transition requires admission;
- no-result and invalid derivations cannot refute;
- exclusion cannot exceed admitted scope;
- claims retain one identity across programs;
- stale contexts block admission;
- frontiers and current views are reproducible derived projections;
- dependency changes derive exact local staleness for actual consumers and
  block unsupported dependent use without automatically mutating owner heads;
- evidence survives correction, rejection, dormancy, and rollback;
- revival triggers are sufficient rather than exhaustive;
- failed canonical transactions restore coherence; and
- a derived-view failure cannot corrupt or roll back a successful canonical
  commit.

These are selected target properties, not assertions that current tests or
runtime enforce the new organization. Existing caller/Epoch and root-only
permission tests describe the current contract. Concrete checks must qualify
the implemented target's actual authority, lifetime and recovery boundaries
without inventing a universal semantic-compatibility validator.

## Read-only reference foundation

[Read-Only Reference Model Assurance](Reference_Model_Qualification.md)
records the completed foundation for:

1. canonical loading and full validation;
2. deep-immutable snapshots and complete preservation parity;
3. deterministic plane-separated projections;
4. Candidate-local isolation in a canonically inert workbench;
5. deterministic fixed-Context rendering and staleness checks;
6. byte-bound replay and whole-document Admission simulation; and
7. zero canonical mutation.

This assurance supplies reusable representation and compatibility evidence at
read-only, non-authoritative scope. It does not require deterministic fixed
Context rendering or historical replay as target runtime stages; those
executable lanes are dispositioned below after reusable neutral mechanics are
extracted. The autonomous implementation blueprint is [Research Workspace
Architecture](Subsystems/research_workspace/Architecture.md).

## Preservation, migration, cutover, and rollback

### Canonical parity and targeted historical recovery

The incumbent `research_state.json`, its objects, verdicts, dependencies,
implications, exact scopes, non-exclusions, and canonical writer retain exact
parity because they remain the sole mathematical authority. No workbench cutover
may silently change them.

Noncanonical history follows a different rule. Recovery begins from a present
decision or discovery lens: an obligation, Branch fingerprint, Candidate gap,
revival condition, analogous failure, composition interface, source hypothesis,
Context defect, or credible repeat risk. When that lens satisfies all three
materiality predicates for one named current decision, the executive must
retrieve known exact material directly or assign a Historical Opportunity Scout
to search a bounded authorized cut for a relationship the executive has not
selected before resolving that decision. A Lifecycle Historian must test a
named consequential decision against the relevant lineage when that is the
unresolved historical job, and must separately test any Scout proposal before
the executive relies on it for such a lifecycle decision. The
executive collides the result with current truth, extracts consequential meaning
at current truthful strength, and writes it once through the existing Evidence,
Candidate, Branch, Context, or Strategy owner. Historical receipts,
computations, source material, and worker output remain Evidence, provenance,
or retrieval leads; their old labels and an advisory worker's confidence confer
no authority.

There is no HistoricalRecovery entity, service, operation, queue, dossier,
manifest, migration transaction, per-file disposition, coverage percentage, or
global completeness claim. A known unresolved dependency names its possible
decision consequence and blocks only that dependent judgment. A targeted inquiry
ends with an owner delta, a confirmed duplicate, demonstrated inapplicability,
unsupported material, or that exact unresolved omission. Unique source material
is never deleted merely because its useful meaning has been normalized.

### Cross-system preservation and cutover

Preserve canonical state, readable raw history and the actual safety/effect
boundaries while changing the noncanonical runtime. Mathematical Research owns
semantic and Store compatibility; the Host and Workstation Control retain their
process, credential, network and deployment responsibilities. Retire displaced
executable paths after handling their real consumers without deleting scientific
provenance or required recovery readers.

The historical `.6` conversion and inside-out implementation sequence are not
standing prerequisites to repeat for later releases. Current data transitions,
source/target identity, inactive writer custody and recovery belong to
[Migrations](Operations/Migrations.md) and the
[Research Workspace architecture](Subsystems/research_workspace/Architecture.md).
Do not create a new Mission identity, silently migrate on Host start, or rerun a
completed conversion merely to satisfy an old plan.

Use sufficient evidence for the actual changed owners and dependent effects,
including applicable earlier results. Qualitative locality, synthesis,
correction, crash recovery, retrieval, large-content handling, secretless egress,
checkpoint and successor properties remain meaningful; they do not impose a
fresh all-scenario suite or a productivity/receipt threshold on every release.
Canonical Admission keeps its separate role-disjoint Case/review/Decision,
exclusive writer, inactive rebind and closeout-successor behavior. Its readiness
is established at that effect boundary, not by a universal package checklist.

There is never dual proof authority. Canonical JSON and Git history remain the
sole current mathematical authority. The accepted writer is exclusive and
mechanical: it derives one closed `proved` or `disproved` project delta from one
exact persisted `authorize_exact_delta` Decision and cannot originate or amend
the mathematics.

### Gates and rollback

The noncanonical Mission starts against an explicitly selected compatible
release and retained data, with its provider and safety boundaries active and
the operator's start authority. Resolve material readiness or data-integrity
defects for that actual target; a previously completed conversion does not
become a fresh prerequisite. Relevant source, artifact, data and runtime evidence
may be reused when its basis remains valid. No mandatory full-suite qualification,
special qualification-completion route, operational receipt set, or
model-attestation pass is a general start gate. Its
substantive success is evaluated from the mathematics it preserves and how it
changes the frontier and next decision.

Ordinary research does not require a grounding receipt or semantic-delta
receipt. Accepted mathematical meaning is written directly through its owning
semantic operation and durable research record.

[Private operational or separate-project material omitted.]

Rollback of the noncanonical runtime stops the Host and preserves the Mission's
readable mathematical material. A code release may replace the runtime without
changing Mission identity or manufacturing a release-migration history.
Infrastructure failure is local unless it compromises output custody, semantic
state, filesystem/network containment, or an effect boundary.

## System ownership boundaries

Mathematical Research owns theorem state and the noncanonical Mission,
Discovery Branch, Mission-wide Strategy, Context, Evidence, Candidate,
collision, synthesis, conditional Session, checkpoint, recovery, and future
Admission semantics. Its workspace writer is the sole non-authoritative
persistence path; canonical JSON and Git history are current read-only
mathematical authority, not an active writer service.

It also owns the one canonical Mission operation contract, immutable raw
capture lineage, and independently addressable Evidence meaning lineages that
reference captured material. Model, CLI, verification, and read-only
presentation surfaces derive from those owners and cannot redefine them or
create a parallel ledger.

For historical advisory assignments, Mathematical Research owns the Scout and
Historian purposes, Context and read-cut meaning, historical source semantics,
retrieval variants, and integration at the responsible scientific scope.
Workstation Control owns
authenticated live caller facts, shared-read transport, replay/page custody,
lifecycle termination and pre-effect denial for foreign calls or non-read effects.
The Host may carry an owner-generated subset and factual lifecycle event but
cannot select the search lens, trigger, records, interpretation, or Strategy
consequence.

Role1 and investigation executives exercise the selected organization of
Mission-wide and investigative responsibility over those semantic owners;
researchers and helpers contribute within their actual scope. The Mission
Controller validates and routes typed
decisions, and the workspace writer persists accepted transitions; neither can
invent them or bypass their required authority and identity bindings.

Mathematical Research owns continuing-work identity, semantic responsibility,
current authority and effective succession. The implemented Executive Epoch
record is the current single-executive representation, not the complete future
role model. The Mission Host owns deployment-local Goal/thread/process bindings,
lifecycle, filesystem/network/process/effect containment, explicit
cancellation and process reconciliation, factual monitoring, and mechanical
persistence of a controller-constructed checkpoint after the executive has
settled handoff meaning in the true owners. Its closed actions operate through
the existing Codex runtime ownership boundary.
It is not a second scientific controller, strategist, state store, Context
builder, Strategy function, or prompt-writing research loop.

Historically, before exclusive cutover, Campaign v4 was the research coordinator.
The quiesced Card 11 `pre_cutover_observer` permits no Mission, Strategy,
Session, provider, canonical, public, or proof effect. Its backup and restore
verification cannot mutate or resume the source.

Workstation Control owns concrete Attempts, provider interaction, transport,
retry/cancellation, process control, fences, raw telemetry, journals, and sealed
artifacts. Providers supply compute only. Protocol Runner is not a parallel
Mission executor and owns no Session creation, Strategy, Context, synthesis,
Candidate, Evidence interpretation, Admission, or proof meaning.

A Codex-based Attempt provider is one worker lane under this split; it is not
the coordinating Codex task and cannot replace the adaptive executive.
Ordinary native-subagent cognition does not enter this Attempt boundary merely
because it is delegated. The controlled runtime preserves exact explicit native
material through the Mathematical Research Evidence owner, and the executive
promotes only consequential interpretations and research decisions into the
semantic Mission frontier.

Mathematical Research owns its local-operator MCP meaning. The retained
finite-evidence server exposes `mathematical_research.validate_remote_attempt`,
the already-collected finite-evidence interpreter through its fixed isolated CLI
adapter. The former authority-validation tool is retired. That retained consumer
acquires no Attempt, provider, transport, fetch, collection, artifact-write,
retry, Admission, or proof authority. The separately selected native development
capability below serves engineering and research investigation through the
existing owners; it does not turn either MCP into a parallel research runtime.

Git owns code/canonical history and replication. The Evidence CAS owns immutable
bytes but not their mathematical meaning. Public disclosure remains an
owner-governed boundary and is never an Admission side effect.

## Native Codex development and research capability

The native Mathematics Research MCP is selected to make Codex agents on workstation more
capable and faster at building, grounding, iterating, investigating and
discovering across this system, including RH Mission work. The intended gain is
better complete-task elapsed time and usage-limit efficiency while preserving
correct reasoning and useful qualified results. Response size alone is not that
gain. The older phone/ordinary-ChatGPT observer serves a different learning and
discussion audience; its scope, presentation and assumptions do not define this
capability. Mission status is supporting context within development and research
work, not the organizing product purpose.

### Grounding remains substantive work

The tools assist actual grounding; they must not replace it or create false
confidence. Navigation, snippets, summaries, search hits, traces, comparisons,
checks and readiness views retain their actual evidentiary scopes. Codex still
inspects and reasons from the relevant complete accepted owners, actual code,
real dependencies and evidence fitting the intended reliance. A route or cached
response does not prove that this work occurred. The interface supplies no
tool-generated verdict that a task is grounded, impact analysis is complete,
tests are sufficient, a system is ready for every purpose, or mathematics is
proved.

Selected material remains expandable at its exact source and revision. Useful
compression preserves enclosing hypotheses, scope and qualifications, with
stale, missing and incomplete evidence visible. Search and recorded relations
are leads for investigation, not new causal explanations or proof dependencies.
Canonical mathematical truth, research interpretation, Strategy attention and
execution evidence remain distinct under the existing information-authority
and proof-constitution owners.

### Connected capability and owner boundaries

Ten independently usable tools connect through exact evidence handles:
`ground`, `find`, `read`, `trace`, `compare`, `checks`, `run_start`,
`run_status`, `run_control` and `readiness`. The
[native development contract](Contracts.md#native-development-mcp-contract)
owns their interface inventory and definition route. Together they support:

1. A failed operation through its actual error, owner, code and contract to a
   staging reproduction, native-worktree fix, exact candidate, focused check and
   inspected comparison.
2. Accepted behavior through implementation and consumers to meaningful checks,
   development and exact-source qualification, preserving the distinction between
   native execution and mocked evidence.
3. Stopped research investigation through scoped search, complete qualified
   records, original provenance and exact revision/cut comparison.

The first delivered capability must complete a real engineering iteration and a
stopped-Mission research investigation. A status panel alone does not satisfy
the accepted scope. Tool availability is not a requirement to run every tool in
sequence; direct Codex editing, Git and source inspection remain available.

The agent's actual native task/worktree and selected source, including relevant
dirty bytes, are distinct from the MCP installation checkout and maintained main.
The capability must not guess a latest chat or substitute those checkouts for
task source. Explicit deployment/Mission bindings identify installed behavior
separately. Source preparation and publication retain Concurrent Development's
identities and consumer holds. Local staging retains its jobs, fixtures,
unprivileged execution, recovery and immutable artifacts. Scientific records,
read cuts, mathematical roles, writer custody, accounts, capacity and backups
retain their competent owners.

The new separable service uses Rust under
`systems/mathematical_research/services/native-development-mcp/`. It composes
fitting owned capabilities; it introduces no parallel scheduler, source
registry, retired administration controller, generic remote-shell dispatcher,
scientific writer, copied research Store or replacement documentation store.
Account, backup and capacity operations stay at their existing interfaces.
Reusing an old observer implementation is appropriate only where it serves this
purpose and performance design; hiding its output is not a remedy for expensive
or inadequate underlying work.

### Efficient access and meaningful qualification

Source/cut-bound indices, unchanged build inputs and applicable evidence may be
reused. Small pages must not conceal repeated whole-history work. Reads remain
passive and preserve revision, freshness and coverage; empty, exhausted and
unavailable are different outcomes. Continuations cannot silently mix revisions.
Change comparison does not infer mathematical equivalence or stronger proof;
check discovery does not decide sufficient evidence; action-specific readiness
does not confer permission. Original operation identity survives client loss,
and recovery follows the actual owner rather than a universal resume or retry.

Evaluate representative complete tasks for correct grounding and decisions,
useful qualified results, avoidable corrections, elapsed time, repeated
discovery, tool calls and actual usage when observable. Label estimates and
exercise stale source, mismatched artifacts, missing evidence and interrupted
staging work. Unmeasured token savings and general superiority are not acceptance
claims. [Testing](Testing.md) owns applicable verification and
[Status](Status.md) distinguishes source support, qualification, installation and
actual native-client adoption.

[Private operational or separate-project material omitted.]

## Implemented successor design

This section records the direct single-executive successor to the retired
Campaign architecture and its retained contracts and historical evidence. The
participant implementation is described separately above; statements about a
root, direct child, active Epoch or selected/bound release in this section do
not describe its new authority or lifetime model. Exact deployment, smoke,
service, and repair-verification truth is owned by
[Status](Status.md).

That implemented design provides these capabilities; their availability alone
does not establish strategic benefit in every actual investigation:

1. independent owner heads retain Mission purpose, Context, raw observations,
   Evidence meaning, Candidates, Branch genealogy and exact failures, one
   Mission-wide causal Strategy, checkpoints, and optional formal Sessions;
2. root `orient` projects bounded current Mission/Strategy direction, authored
   serious opportunities, independent scientific Context and proof/formal
   attention without expanding Strategy-cited owner bodies; a delegated historical
   `orient` may derive one scoped fixed-cut opportunity portfolio;
3. the executive chooses deliberately different branch researchers, each of
   which may create and synthesize an adaptive leaf-helper portfolio, without a
   lifetime worker-count ceiling;
4. purpose-shaped Context preserves relied-on worker questions and ground;
   returned plaintext output and exact root material explicitly adopted from a
   labeled channel are captured through the same raw CAS owner before
   interpretation without misrepresenting encrypted task content or
   exhaustively capturing tool traffic;
5. interpretation preserves exact strength, failure scope, non-exclusions,
   residue, constraints, composition hooks, and revival conditions;
6. `synthesize` combines results across successful and failed branches;
7. `record_strategy` updates both the mathematical frontier decision and the
   search policy, including creativity treatment and serious alternatives; and
8. a fresh successor starts from bounded current orientation and compact
   checkpoint/Epoch anchors and exact retrieval. The selected opening design
   requires substantive wider encounter and warranted commitment while forming
   its plan. Those behavioral requirements are not certified by the implemented
   retrieval routes or by inheriting a transcript.

The root model-visible semantic surface is exactly `orient`, `retrieve`,
`record_context`, `interpret_material`, `record_candidate`,
`record_branch`, `synthesize`, `record_strategy`, and `checkpoint`.
Descendants receive no root Mission console. The shared research reader is
available by default to every Mission worker, including nested helpers and
formal reviewers, independently of role-specific submission authority. Current repository source expresses the stronger materiality-
triggered direct-retrieval-or-dispatch obligation above in every ordinary root
developer contract and preserves the advisory-free canonical closeout branch.
Source presence does not establish actual advisory use or universal private
executive compliance. The separate A1 triage projection adds no semantic Mission
operation; [Status](Status.md) owns current support and qualification limits.
Formal execution is one separate narrow Host action selected only by current
Strategy. The formal controller persists the deterministic Session and concrete
Workstation Attempt before effect, stages exact Context/CAS files, preserves
complete output/scratch custody, reconciles restart without relaunch, leaves
`UNKNOWN` unsettled, and requires explicit correction basis for a new
Attempt.

The implementation contains no repository token, elapsed-time, epoch, worker,
Attempt, Context, objective, tool, payload, output, cumulative-compute, or
shutdown research ceiling. The unchanged creation and release default is
`gpt-6-astra` / `ultra` with no fallback; the
[explicit model-switch contract](Contracts.md#execution-policy-contract) owns
any separately selected successor. Historical revisions remain exact history,
and policy or source presence does not establish a successful research outcome.
Public egress, hosted search, and local computation run from a secretless
workspace; credential inheritance, repository writes, inbound access,
loopback, private/internal, link-local, and cloud-metadata destinations remain
denied. Graceful stop/reconciliation has no hidden deadline; force-stop is an
explicit operator decision over the owned process tree.

The old assurance-dominant implementation is not retained as compatibility.
Executable Campaign/Card 11 coordination and qualification, aggregate Mission
and workbench/projection writers, ResearchControl/operator choreography,
approval preauthorization, completed-epoch receipts, recursive model
attestations, release-specific compatibility, and old Session/result-envelope
and admission paths have been deleted after exact dependency tracing.
Historical rows, schemas, migrations, backups, receipts, raw output, Git
history, ADRs, and mathematical records remain readable provenance.

Candidate A1 is preserved: any purported complete RH proof or disproof remains
private noncanonical material until separately authorized independent review,
canonical admission, and disclosure decisions. No Mission operation, formal
result, or test can bypass that boundary.

Current source can preserve one exact role-disjoint triage outcome as reserved
Evidence. Its sole source is the exact captured reviewer submission. Optional
cited Evidence can identify additional exact sources outside the Candidate-authored basis, while a
newly identified concrete defect needs no preexisting Evidence object before
the captured submission becomes its inspectable Evidence. `invalidated`
resolves only the exact reviewed A1; `admission_ready` keeps it OPEN. This
triage disposition and its exact Evidence reference/retrieval handle remain
visible in restart reconstruction and exact Candidate A1 readback, including
resolved invalidation history. This
source capability has no Strategy, Admission, canonical, or public effect and
is present in current selected/bound release
`0000000000000000000000000000000000000000`; presence does not establish actual
reviewer use, a live canary, or any of those effects.

Current source also implements the distinct complete-claim Admission plane.
The root may freeze only one OPEN `admission_ready` A1 as an Admission Case.
That Case contains the exact Candidate revision and only its actually relied
transitive mathematical owner revisions. One author- and triage-disjoint direct
child independently reviews the Case; a different direct child makes the
Admission Decision. Their closed retrieval and captured submissions create
immutable reserved Evidence meanings with no canonical, Strategy, Mission, or
public effect. A review records `material_objection` only with one or more exact
concrete material mathematical objections, or records
`no_material_objection`. Generic uncertainty, incomplete checking, confidence,
or operational readiness leaves the A1 live and cannot persist a rejecting
Decision. The disjoint admitter may find a fatal defect the reviewer missed, so
`reject` may follow either Review disposition; the Decision itself must carry
concrete preserved objections sufficient to defeat the exact frozen claim and
exact cited sources actually used, whether or not inside the authored Case basis.
It then resolves only the bound A1 as
independently invalidated while preserving the immutable earlier
`admission_ready` triage. `authorize_exact_delta` still requires exact
`no_material_objection` and no Decision objections and alone may enter the later
canonical writer. No reviewer count, quorum, score,
confidence threshold, mandatory round, or all-Workspace readiness condition is
part of this plane.

An independent reviewer may correct a mistaken material-objection Review when
the unchanged proof answers every preserved objection on exact scientific
grounds. Each objection, its source-backed rebuttal and the original and
correcting actors remain inspectable. The admitter must assess the effective
Review independently of both actors. No additional review is due in the
ordinary case.

[Private operational or separate-project material omitted.]

Researchers and descendants never pause the Mission. They report operational
errors at their exact scope and continue useful work; an OPEN Candidate A1
pivots the active Mission into focused preservation and verification. The
recurring external coordinator may observe, diagnose, report, and propose a
bounded intervention, but it cannot implement or test a repair, mutate source,
deploy, or start, stop, force-stop, or resume the Mission without separate
explicit authorization. Provider suspension, explicit operator stop or
force-stop, shared authority loss, forbidden or uncertain effects, and proven
Mission-wide consistency or safety failures remain available external runtime
controls rather than Strategy outcomes.

The local Store candidate adds schema10/root6 for incremental current
commitments, bounded routine trust, exact operation-local reads, and complete
explicit integrity audit under the [Store trust boundary](Subsystems/research_workspace/Architecture.md#store-current-trust-and-complete-audit).
Its Store-owned exact-cut Capture coverage projection preserves authenticated
pending/covered status without repeated current Evidence-inventory scans and
adds no semantic owner, review state, or lifecycle.
Its revision-local hook projection likewise prevents later pages from
reopening one large authored owner while preserving exact fixed-cut values and
Strategy relations; its roots/counts remain nested in the existing changed-head
transition commitment rather than the root6 body.
Schema9/root5 remains readable and portably verifiable. Direct semantic owners,
the lean exact-release canonical binding, version-aware offline recovery, the
explicit historical `.6` successor conversion, and the separate formal-execution
bridge retain their meaning.
Source integration, deployment, and operation remain distinct claims; none is
another conceptual layer or mathematical proof. [Status](Status.md) owns the
exact deployed release, Workspace, live-smoke findings, inert-service posture,
and the repair and recovery-smoke frontier before any long-run start decision.

## Implementation and runtime boundary

The selected [Mission organization](Mission_Organization.md) remains the design
authority for the participant source now under qualification. Core/Store
organization and participant authority, scientific writers, scoped Host
execution, custody, inspection, communication, pause/recovery and independent
source preparation must be qualified as the actual combined source. A module,
mocked contract or successful local source edit does not establish the complete
execution behavior. In particular, active-work succession, late original
outcomes, native interruption, persistent pauses, automatic capacity recovery
and usable ordinary backup protection require their applicable evidence.

[Private operational or separate-project material omitted.]

Independent scientific Context binding/exposure, Context v3 and Candidate v4
selected-use semantics, role-aware basis consumers, narrow paired publication,
indexed discovery, assignment-shaped historical opening and contribution-based
instructions are implemented substrate for the RH-specific framework integration.
The latter changes role delivery, ordinary researcher access and routine exposure;
it does not replace that substrate or require another database/index rebuild.
[Status](Status.md) owns the exact installed release and earned verification
claims; [workspace architecture](Subsystems/research_workspace/Architecture.md)
owns the detailed access and Context contracts. Dynamic root Capture discovery
retains its keyed affected-set maintenance, including the documented first-
checkpoint fanout and exact historical descriptor bootstrap; the new delivery
path does not imply lower storage or maintenance cost.

Focused changed-path checks use the existing authorized remote owner, reusing
unaffected evidence. Source integration, installation, stopped scientific Context
maintenance and research start are different effects and retain their own actual
authority. No full-suite replay, scale campaign, repeat of completed audits or
model-bearing behavioral comparison follows automatically from this change.
Structural receiving evidence does not establish better private mathematical
judgment or a proof of RH.

## Accepted implementation boundary

Mathematical Research remains the sole semantic owner. The Host controls process
lifecycle and conveys model-authored meaning; it does not qualify mathematics.
Workstation Control owns filesystem/network/credential/provider effects and
concrete Attempts; it does not own Strategy, interpretation, checkpoint,
admission, or canonical state.

The semantic owner accepts meaningful content and derives record identities,
references, timestamps, and storage facts internally. Provider-hosted web
search and secretless shell/Python are baseline research capabilities.
Additional local skills, MCP servers, apps, plugins, or isolated browsers are
present only when deliberately selected, and automatic installation remains
disabled.

Productive progress requires an exact owner-level semantic delta that improves
the mathematical frontier or a consequential future decision. Preservation and
operational enablement may conserve or enable progress but are not themselves
mathematical progress. No-Result may be honest and neutral. A process receipt,
hash, attestation, release record, output count, or well-formed checkpoint
without such a delta is not RH progress.

[Private operational or separate-project material omitted.]

## Current participant Admission operator boundary

The participant design separates physical Host stopping, durable Store writer
custody, exact inactive readback, canonical authority and terminal closeout.
Original-effect reconciliation remains available after new scientific effects
are fenced; a historical checkpoint is not invented to join these boundaries.
[Behavior](Behavior.md#current-participant-admission-operator-boundary) owns the
complete current operator sequence, identities, refusal cases and final custody
behavior. [Contracts](Contracts.md#admission-canonical-mutation-and-disclosure-boundary)
owns its authoritative interface relationship, and [Testing](Testing.md#current-participant-admission-rebind-qualification-boundary)
distinguishes source coverage from installed/operator qualification.
