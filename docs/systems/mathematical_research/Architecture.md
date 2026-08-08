[Private operational or separate-project material omitted.]

# Mathematical Research Architecture

## Navigation

- `docs/systems/mathematical_research/INDEX.md` - Routes readers to the
  canonical system docs and implementation.
- `docs/systems/mathematical_research/Vocabulary.md` - Owns accepted
  system-wide term meaning and truth/non-claim distinctions applied by this
  target architecture.
- `docs/north_star/Project_Charter_Mathematical_Research.md` - Defines the
  durable purpose, success conditions, non-goals, and epistemic invariants.
- `docs/adr/20260804_mathematical_research_mission_workspace_activation_architecture.md`
  - Preserves superseded historical Mission/workspace rationale. Its accepted
  physical-workspace and activation boundaries are carried forward by the
  current ADR.
- `docs/adr/20260805_mathematical_research_discovery_fitness_external_leverage.md`
  - Preserves the current Mission/workspace decision together with the
  discovery-fitness qualification boundary, external-leverage triggers,
  inference limits, and their relationship to Cards 11-16.
- `docs/systems/mathematical_research/Subsystems/research_workspace/Architecture.md`
  - Defines the complete implementation blueprint and build cards for the
  accepted but unimplemented live research workspace.
- `docs/systems/mathematical_research/Reference_Model_Qualification.md` -
  Defines the promoted, executable Reference Qualification Gate blueprint for the read-only
  reference-model qualification slice and its Cards 0-7 acceptance boundary.
- `docs/systems/mathematical_research/{Status,Behavior,Contracts,Data,Testing}.md`
  - Define current implementation truth. This target document does not claim
  that unimplemented objects already exist.
- `docs/systems/mathematical_research/Operations/Research_Protocol.md` - Defines
  the current proof-audit and campaign procedure.
- `systems/mathematical_research/projects/riemann_hypothesis/research_state.json`
  - Remains the canonical RH mathematical state until an explicitly approved,
  parity-preserving cutover.

## Purpose, scope, and authority horizon

Mathematical Research is a durable environment for serious theorem research.
It must make creative exploration possible while making it technically
impossible for worker confidence, campaign completion, computation, polished
prose, or repeated agreement to masquerade as proof.

This document defines the target architecture. It generalizes epistemic and
coordination mechanics only. Mathematical objects, proof obligations,
circularity rules, falsifiers, literature mappings, and discovery heuristics
remain theorem-project or proof-program specific.

The target is not an automated theorem prover and cannot guarantee a proof of
RH. It is designed to reduce avoidable process failure: historical anchoring,
premature route fixation, false refutation, proof-state leakage, correlated
review, unbounded clerical growth, and loss of useful partial mathematics.

The current RH state, validators, Campaign Contract v4, campaign slot, checks,
and receipts remain incumbent current behavior. No target object becomes
authoritative merely because it is described here.

## Architectural decision

### Clean-room layered reference model

The target is designed from first principles rather than by universalizing the
current campaign mechanism. It has three levels:

1. **General mathematical research operating system.** Owns proof-strength
   semantics, authority separation, admission, evidence provenance, context
   control, bounded sessions, strategy transitions, and derived views.
2. **Theorem-project and proof-program profiles.** Own theorem-specific
   definitions, dependency graphs, assumptions, circularity maps, target
   composition, applicable counterexamples, and source/literature rules.
3. **Ephemeral research instances.** Own bounded discovery, review,
   construction, calibration, or reproduction sessions. They produce
   candidates and evidence, never truth directly.

There is one mathematical authority per theorem project, but there may be
several incomplete proof programs and many non-authoritative branches. The
architecture therefore rejects both a destructive clean-slate rewrite and an
incremental assumption that every current field or workflow must survive.

### Preservation-first evolution

Every incumbent mechanism must be classified as retain, move, simplify or
merge, archive from active presentation, retire, or add. Existing mechanisms
do not survive only because they already exist. Nothing is removed until its
consumers are traced, its mathematical and evidentiary meaning is preserved,
and rollback no longer requires it.

Migration begins with read-only projections and adversarial historical replay.
Admission procedures may prepare and authorize an exact canonical delta only
through the incumbent whole-document canonical transaction. Replacing or
splitting that canonical writer would be a separate future architecture
decision; it is not part of workbench or orchestration cutover.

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
A new proof architecture may bypass the current RH route, but it must provide
an independently audited implication or equivalence to RH.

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

Only a final admission decision may authorize an exact, atomic, independently
reviewed, evidence-traceable canonical transition. A conflict with an admitted
claim freezes affected propagation and receives priority audit. Majority vote
and silent deletion are forbidden. Corrections, narrowing, demotion,
supersession, or refutation preserve the prior record. Automation may validate
shape, integrity, reproducibility, and formal certificates; it cannot decide
that an informal argument establishes its intended mathematical meaning.

### Completion, proof-candidate holds, and human-led disclosure

An internally complete proof candidate requires the exact theorem, one
complete architecture, every used dependency and equivalence discharged, no
circular premise, all analytic and computational obligations closed, exact
composition to the theorem, independent adversarial review, and no unresolved
contradiction.

A purported complete RH proof or disproof creates an A1 research hold before
it creates any Admission or disclosure status. The exact Candidate and
Evidence are frozen, broad speculation pauses, and only bounded independent
verification permitted by the active authorization may continue. A1 remains
explicitly unverified and has no canonical or public effect. An integrity,
authority, security, or safety problem creates a dependency-scoped A2 freeze
and takes precedence over contaminated A1 material.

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
discovery branches, representations, sessions, and attention allocations.

One authority does not imply one global proof architecture or one global first
gap. Each structurally admitted proof program has its own graph, assumptions,
circularity map, target composition, applicable restrictions, and derived
frontier. Programs reuse shared canonical claims instead of copying them. A
challenge to a shared item freezes every dependent program at the affected
edge.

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
- A **discovery branch** is a stable non-authoritative question with distinct
  leverage, representation, genealogy, target hook, maturation envelope, and
  explicit non-claims. It may precede an end-to-end architecture.
- A **session** is one bounded semantic assignment in exactly one topology.
  `branch_work` binds a Branch, its Strategy, and the selected ready unit;
  `mission_support` binds a Mission support function and explicitly has no
  Branch, Strategy, or ready-unit owner. Worker runs are not mathematical
  routes merely because they executed.

The active strategy portfolio is finite. Different notation is not diversity,
and multiple derivations of the same conjectural step are labeled replication,
not orthogonal discovery. Independent first passes remain isolated until exact
intermediates are frozen and rederived.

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
4. **Strategy state:** priorities, budgets, active or dormant attention,
   revival triggers, and allocation. It governs attention only.
5. **Archive and provenance:** receipts, chronology, failed searches,
   diagnostics, superseded derivations, packets, and historical decisions. It
   remains preserved and searchable outside default creative context.

### Context-admission test

Before adding a historical item to discovery context, the coordinator asks:

1. Is it target-wide or route-specific?
2. Does it match the proposed objects and hypotheses exactly?
3. Does it constrain mathematical truth or only current strategy?
4. Is it needed immediately to prevent invalidity?
5. Can it wait until candidate collision or admission without unacceptable
   duplication or circularity risk?
6. Is it being loaded because it is relevant, or merely because it is recent,
   available, or prominent?
7. What incorrect inference might the worker draw merely from seeing it?

No reference-count or token-count limit replaces this semantic test.

### Anchoring mechanisms

Anchoring is not only document volume. The system separately controls:

- **model-prior and literature anchoring** with isolated source-first and
  literature-rich passes followed by exact theorem mapping;
- **project-route anchoring** by keeping route-local vocabulary and revival
  rules outside minimal orthogonal seeds;
- **documentation anchoring** through relevance-based retrieval and compact
  current views rather than chronology dumps;
- **procedural anchoring** through a bounded non-authoritative maturation
  nursery before theorem-grade ceremony;
- **narrative and recency anchoring** through fresh tasks and explicit branch
  comparison rather than automatic continuation of the latest successor;
- **instrument and metric anchoring** by allowing conceptual reframing and
  refusing to equate computability or artifact count with progress; and
- **social and outcome-pressure anchoring** by treating personal importance,
  enthusiasm, fame, and hoped-for impact as motivation, never evidence.

### Context profiles

There is no universal RH packet. Versioned, read-only context manifests can
produce distinct profiles from the same authority:

- a minimal discovery seed;
- a direct-source or source-first packet;
- an orthogonal-program packet;
- a primary-literature transfer packet;
- a frozen-intermediate recombination packet;
- an adversarial collision packet;
- a complete applicable admission packet; and
- a self-contained reproduction or external-review packet.

Every manifest records identity and version, canonical baseline, project and
program when applicable, branch/session/role/phase, exact question, included
references and reasons, intentional omissions, permitted heuristics,
circularity restrictions, trust and write authority, invalidation conditions,
and context budget. Rendered packets are derived projections, not authority.

Intentional omission is legitimate during discovery and forbidden when it
hides applicable evidence during admission. Complete applicable history means
that every potentially material item was considered and classified; it does
not mean dumping every historical file into a reviewer prompt.

Packets become stale when definitions, normalizations, candidate hypotheses,
program structure, dependency verdicts, or applicable counterexamples change,
when the baseline cannot be reproduced, or when context loss makes provenance
uncertain. Stale output cannot support admission until regenerated and
reviewed. Native-agent isolation is contractual rather than cryptographic and
must be described honestly.

That ordinary discovery-isolation boundary is not sufficient for a strict
blinded qualification. A qualification may claim access-controlled answer
withholding only when its master and decryption material remain outside every
worker-readable repository, workspace, CAS mount, inherited transcript, and
tool horizon under a separate authenticated custody boundary. Prompt omission
without that custody is `prompt_withheld` or unblinded, not strict blinding, and
cannot support a later autonomy-expansion gate that requires blinded evidence.

### Controlled escalation

A worker does not autonomously expand into the complete archive when its packet
appears insufficient. It reports the missing information, why it is needed,
the exact step that cannot continue, and whether the request concerns truth,
inspiration, or strategy. The coordinator may issue a versioned packet
revision, answer the bounded question, determine that the material is
irrelevant, or end the assignment. Recalled or newly discovered literature must
be disclosed and cannot be treated as a verified theorem statement without the
ordinary source and hypothesis map.

## Research lifecycle

The unified lifecycle is:

`Frame -> Diverge -> Freeze/normalize -> preliminary collision -> Recombine -> recollide -> Construction-eligibility review -> Construct -> Mathematical admission -> Rebalance`

It is iterative, not a one-pass waterfall. Exact lemmas, counterexamples,
conditional implications, or source mappings produced at any substantive
phase may take a side exit to independent admission.

### Frame

The coordinator fixes a bounded question, relevant programs, what would change
the possibility space, allowed sources, circularity boundary, output contract,
budget, and stop or escalation conditions. Discovery begins from a bounded
generative question, not an unstructured command to solve RH.

### Diverge

Independent generators receive deliberately differentiated context. Functions
may include source construction, orthogonal architecture, invariant or
representation formation, literature transfer, discriminator design, and
analogy. These are dynamic functions, not permanent lanes. Outputs are
untrusted; no-result is neutral.

### Freeze and normalize

Before historical comparison, each output becomes a neutral candidate card:
object or leverage, statement and evidence type, hypotheses, domain,
normalization, target interface, circularity risk, smallest falsifier,
dependencies, provenance, exact gaps, and non-inferences. Rhetoric, identity,
confidence, and voting are removed. Literal duplicates and coordinate rewrites
are merged.

### Collide

Candidates face definitions, exact applicability, prohibited inputs,
target-equivalence checks, known counterexamples, analytic legality, target
composition, finite-versus-all-order scope, and the least expensive decisive
falsifiers. Immature candidates need not be publication-ready, but only exact
statements receive verdicts.

### Recombine and recollide

Only normalized intermediates enter synthesis. Every ingredient retains
provenance and evidence status; thematic resemblance cannot replace an
interface theorem. A combined proposal is a new candidate and must face
collision again. Failure of a parent does not discard an independently valid
component.

### Construction eligibility

Independent review asks whether the architecture is definite, noncircular,
nontrivially connected to the theorem, resistant to its first falsifiers, and
reducible to genuinely smaller obligations. A precise but unproved composition
interface is allowed only when every edge's evidence status is explicit; a
proved and admitted conditional composition is preferred before major
investment. Eligibility allocates attention and never changes truth.

### Construct

Resources concentrate on a selected survivor through exact derivations,
source construction, legality review, theorem verification, computation and
certificates, composition, formalization, and falsification. Construction may
continue while obligations genuinely shrink even if the final theorem edge
does not move each cycle. A bounded orthogonal reserve may remain.

### Admit and rebalance

Admission receives the complete applicable record and performs fresh
rederivation, hypothesis and domain audit, source mapping, factor and
normalization checks, circularity review, certificate validation, dependency
composition, falsification, and non-inference review. Only its final decision
may authorize a canonical transition.

After decision, the session closes and compute remains immutable evidence.
Strategy reacts only after the canonical commit and derived regeneration
succeed or affected views are explicitly stale. Mathematical outcomes and
strategy dispositions remain separate.

## State and authority model

### Nine logical identities

The minimum coherent model has nine logical identities:

1. **Canonical mathematical item:** definitions, propositions, current audited
   verdicts, admitted dependency, implication, refutation, and applicability
   relations, plus structurally admitted proof programs.
2. **Admission case and decision:** review process, authorization, objections,
   provenance, and exact canonical transition. It is not a second verdict
   store.
3. **Evidence item:** immutable or content-addressed proofs, witnesses,
   sources, reviews, computations, certificates, environments, and receipts.
   Evidence never promotes itself.
4. **Branch:** stable non-authoritative research question, distinct leverage,
   representation, genealogy, target hook, maturation envelope, and
   non-claims.
5. **Strategy item:** current allocation, primary cursor, `active`,
   `ready_unallocated`, `dormant`, or `superseded` attention state, opportunity-cost
   judgment, revival decision,
   and one typed ready-unit capsule when work is selected. It references
   exactly one branch rather than redefining it; each branch has one current
   project Strategy disposition. A bounded eligibility frontier is authored
   only for no-unit, qualification, rebalance, or contested decisions.
6. **Candidate:** normalized definite mathematical possibility, component
   evidence status, proposed composition, gaps, circularity risks, falsifiers,
   and genealogy.
7. **Session:** one bounded execution with a closed function classification,
   role, question, authorization, once-settled semantic consumption aggregate,
   context, disclosures, output, and outcome. It uses either `branch_work` or
   `mission_support` topology. Workstation Attempt owns raw execution telemetry.
8. **Context manifest:** non-derivable exposure and omission decisions,
   heuristic permissions, provenance, and invalidation basis.
9. **Mission:** a finite cross-session objective, human-approved authorization
   and ceilings, expiry, delegation, interruption policy, and closeout
   conditions. Mission is a non-authoritative workbench identity, not a
   scheduler, proof ledger, authority plane, or physical storage family.

A proof program is a canonical mathematical subobject. Compute is an evidence
subtype. Calibration is a session/evidence use. Packets, frontiers, first gaps,
indexes, dashboards, status, campaign and wave groupings, and rendered receipts
are derived views.

Retain many Missions but permit at most one effective active autonomous Mission
for the project and coordination epoch. One Mission may span several proof
programs, Branches, and Sessions. A `branch_work` Context and Session bind the
exact project/program/Branch/Strategy/Mission/planned-Session revisions, the
Strategy-authored ready-unit digest, and any frozen Candidate revisions under
review. A `mission_support` Context and Session instead bind the exact project,
Mission, support function, and explicit absent owning program/Branch/Strategy/
ready-unit. They may bind exact program, Branch, or Candidate inputs for source,
review, or recombination work without making them owners. Neither topology
silently retargets. Mission may authorize
Branch or Candidate creation but does not own or delete either. They survive
closeout, and Mission completion, expiry, revocation, or supersession cannot by
itself refute, archive, or supersede a Branch.

### Minimum physical model

The logical model requires only three durable writable families and one
generated layer:

1. authoritative research state, including logically distinct admission
   decisions and materialized current projections;
2. a content-addressed evidence archive;
3. a non-authoritative workbench containing typed mission, branch/strategy,
   candidate, session, and context-manifest identities; and
4. wholly derived views.

Physical co-location is allowed. Candidate and session, admission and evidence,
and strategy and mathematical truth cannot be merged semantically. No second
proof ledger, branch authority, campaign authority, packet authority,
evidence scheduler, compute scheduler, or top-level system is justified.

### One-write rules

- Definitions, statements, hypotheses, domains, and normalizations are written
  in canonical state only.
- A verdict transition is authorized by an admission decision; the current
  verdict is its canonical projection.
- Program membership and graph live in canonical state; frontiers and first
  gaps derive.
- Refutation scope and non-exclusions are admitted canonical relations;
  indexes derive.
- Proof, witness, source, review, and computation bytes live as evidence.
- Candidate mathematics lives in the candidate; sessions reference it.
- Branch identity and leverage live in the branch; Strategy owns attention and
  authors the selected ready unit once. Context, Session, dispatch, and operator
  views bind its digest rather than reauthoring its question, discriminator,
  consequence, or output contract.
- Mission owns aggregate authorization, ceilings, expiry, and delegation. It
  does not own raw runtime/provider measurements, provider state, queues,
  candidate status, or mathematical truth.
- Branch maturation envelope, portfolio allocation, and session authorization
  are different scopes. Workstation Attempt owns raw execution consumption;
  Session owns the once-settled semantic aggregate attributed to its assignment;
  remaining balances derive from Mission ceilings and reservations plus that
  settlement.
- Context selection and omission live in the manifest; packet payload derives.
- Counts, status, indexes, frontiers, receipts, and campaign summaries are not
  manually synchronized.

Automation may suggest candidate-to-result applicability. Before admission the
assessment is immutable review evidence with no proof, exclusion, or
context-omission effect. Only a final admission decision may establish a
canonical applicability relation.

### Status semantics

- **Canonical** means registered in the exact mathematical authority at an
  explicit verdict; it does not mean true. An open proposition may be
  canonically registered and remain unproved.
- **Admitted result** is reserved for mathematics admitted as verified,
  verified conditional, or exactly refuted. Admission may register an open
  proposition without turning that registration into a result.
- **Failed architecture** is not a mathematical verdict. It must resolve into
  invalid derivation, no-result, exact refutation, predefined-class
  obstruction, strategic supersession, or pause.
- Literal normalized identity may be merged administratively. A nontrivial
  mathematical equivalence requires admission before two mathematical objects
  are treated as one.

### Allowed and forbidden authority flow

A human-approved Mission authorizes a bounded scope. For `branch_work`, Strategy
selects a Branch and ready unit; a Context Manifest generates a packet; one
Session represents one exact function, role, question, Context, and output
contract; and one or more Workstation-Control-owned Attempts may execute that
unchanged contract. For `mission_support`, the same chain begins from an
authorized support function and explicitly omits Branch and Strategy ownership.
The Session produces candidates or evidence only as its contract permits;
collision and construction refine them; an Admission Case consumes exact
candidate/evidence versions; a final decision authorizes a canonical commit;
derived views regenerate; Strategy then reacts where a Branch exists.

Forbidden flows include strategy priority, candidate survival, worker
consensus, campaign completion, compute qualification, context summaries,
dormancy, or raw session output becoming mathematical truth. Admission is the
only promotion membrane.

Authority boundaries fail closed on unresolved references, stale baselines,
missing dependencies, disputed applicability, changed definitions, proofless
exclusions, nonatomic transitions, or overwritten candidates. Discovery fails
soft: incomplete ideas, analogies, failed computations, disagreement, and
no-result remain non-authoritative without damaging truth.

### Mission authorization, control, and execution

[Private operational or separate-project material omitted.]

Context and the initial Session are created atomically around a preallocated
Session ID and exact planned contract. A Session is one bounded semantic
assignment; a wave is a derived grouping of sibling Sessions. Workstation
Control owns concrete Attempts and raw measurements. Session owns semantic
attribution and once-settled aggregate consumption, while Mission owns ceilings
and reservations. Current interactive subagent calls must not be represented
as fictional recoverable Attempts.

Every settled Session may create typed resolution-requirement Evidence for
normalization, collision, source, review, synthesis, or Strategy decisions.
The system derives one unresolved decision bundle per settled Session and never
stores a bundle or queue. Mission owns a ceiling on unresolved bundles. Once the
ceiling is reached, broad generation stops and only exact debt-clearing work may
be selected. Dispatch, operator presentation, and recovery consume the same
pure research-control projection. Recovery recomputes ready work, Context
freshness, bundle occupancy, and portfolio state but remains zero-launch until
explicit resume.

The primary Codex task is the sole normal semantic control surface. Alerts are
append-only proof-neutral control events: A1 for a potential complete proof or
disproof, A2 for integrity/authority/security/safety, B for a required human
decision, C for a meaningful milestone, and D for a routine digest. A1, A2,
and B persist their hold before any notification Attempt. Created, presented,
delivered, acknowledged, decided, and resolved remain separate. No generic
acknowledgement expands scope, resolves a hold, admits mathematics, or
authorizes public release.

## Admission transaction and correction

Every case names a Mathematical Research admission-decision owner. The author
cannot be the sole reviewer or sole admission authority. A coordinator may own
the decision only when the case contract grants that authority and the
coordinator was not the sole author or reviewer.

The fixed order is:

`case and evidence -> independent review -> final admission decision -> atomic canonical commit -> context invalidation and derived regeneration -> strategy reaction`

The canonical transaction contains the admission decision and mathematical
changes: exact item or relation versions, admitted evidence references,
dependency changes, conflicts, and invalidation marks. Frontier or dashboard
computation is excluded. If view regeneration fails, canonical state remains
authoritative and affected views fail closed as stale or blocked. Canonical
rollback occurs only when the canonical commit itself fails.

A rejected case changes no canonical mathematics, although its evidence may be
retained. Technical rollback and later mathematical correction are distinct:
a failed precommit restores the prior state atomically, while a correction
appends a new admission, preserves the old record, freezes affected dependents,
recomputes frontiers, and invalidates contexts whose dependencies or
applicability changed.

## Portfolio formation and resource allocation

The strategy portfolio follows the current epistemic bottleneck rather than a
fixed worker topology. Entries may be proof programs receiving construction
attention, candidate qualification, adjacent repair or recombination,
orthogonal representations, source acquisition, literature transfer,
adversarial review, or bounded wildcards. Workers are assigned to entries;
workers and compute jobs are not branches.

Every entry states a bounded question, theorem program, distinct source of
leverage, representation, intended output, possible target interface,
non-duplication basis, smallest discriminator, context profile, maturation
envelope, stop condition, recombination hooks, and non-claims.

Diversity is audited across source, representation, target interface, central
conjectural step, locality, mathematical type, finite/all-order mechanism,
failure mode, context exposure, and external-theorem dependence. Allocation
uses separate qualitative dimensions: target reach, new leverage,
discriminability, reuse, orthogonality, composition clarity, falsifiability,
tractability, cost, and anchoring risk. They are never collapsed into a
pseudo-probability of proving RH.

Every parallel entry is labeled according to its actual relationship to the
others: independent generation, distinct derivation, adversarial opposition,
recombination, replication, or instrumentation. A different prompt or notation
cannot manufacture independence.

When there is no candidate, allocation favors differentiated discovery,
source/literature acquisition, and cheap discriminators. With several
candidates it favors normalization, deduplication, falsification, composition,
and recombination. With one survivor it favors construction, legality,
composition, and attack while retaining bounded orthogonal work. A near-complete
proof receives fresh reconstruction, source audit, closure, certification, and
external review. There are no permanent percentages or permanent lanes.

Compute serves named witness searches, exact algebra, rigorous bounds,
certificates, reproducibility, or bounded theorem suggestion. "Calculate
farther" is not a proof objective without a finite-to-infinite theorem.
Infrastructure work is justified only by a demonstrated research bottleneck,
authority risk, improved independence or reproducibility, enabled experiment,
or recurring clerical reduction.

A branch may state an honest prospective research prediction with its source
basis and separate confirming, disconfirming, and inconclusive outcomes, or it
may record an explicit no-prediction reason. Predictions test the research
model, not theorem truth; no-result remains inconclusive.

## Continue, pause, revive, exclude, and supersede

Every closeout separates mathematical disposition from strategic disposition.
A branch is mathematically open unless exact evidence closes it, and
strategically active only while it has a concrete non-redundant next unit.

### Continue or create a successor

Same-identity continuation requires stable objects, source, mechanism, and
question; a concrete executable unit; a discriminator; compatibility with
exact exclusions; finite budget; and justified opportunity cost. Changing the
central source of leverage, representation, conjecture, hypotheses, target
interface, objects, excluded-class boundary, or construction architecture
creates a linked successor rather than an immortal branch.

### Dormancy and revival

Dormant means mathematically open, preserved, and not actively allocated. It
records scope, last question, attempts, retained results, unresolved residual,
pause basis, non-inferences, dependencies, sufficient revival triggers,
recombination hooks, and future context guidance. Difficulty, indirect lemmas,
failed attempts, a finite budget, or no moved final edge do not by themselves
justify dormancy. Absence of a concrete executable smaller unit does.

Revival triggers are objective sufficient conditions, never exhaustive
necessary conditions or new mathematical axioms. Materially unforeseen
leverage may revive a branch after novelty, identity, applicability,
correlation, context, budget, and discriminator review.

### Exclusion, supersession, merge, and archive

Exclusion requires an admitted exact counterexample, proof of negation, or
general obstruction over a mechanism class defined before or independently of
the test. It preserves exact scope and non-exclusions. A refuted child does not
close its parent without another proof.

Supersession governs attention when a successor strictly improves the working
architecture; it does not change older mathematical truth. Merge handles
literal duplicates or admitted equivalences without inflating independent
evidence. Archive removes containers from ordinary navigation while preserving
provenance. Primary-cursor switching requires a discrete change in decision
value, not excitement, output volume, one difficult period, or worker
confidence.

## Process calibration and anti-gaming

### Three non-interchangeable dimensions

The system keeps three dimensions separate:

- **mathematical state:** admitted items, refutations, dependencies, frontiers,
  and obligations;
- **research yield:** categorical outputs such as results, candidates,
  representations, mappings, falsifiers, diagnostics, duplicates, invalid
  derivations, or no-result; and
- **process quality:** context fitness, differentiation, error escape,
  independence, reproducibility, clerical burden, and comprehensibility.

There is no composite proof-progress score. Counts of claims,
counterexamples, campaigns, workers, tokens, citations, compute, tested degree,
green checks, agreement, elapsed time, or completion rate do not measure
distance to RH. Even admitted lemmas cannot form a percentage without a proved
architecture giving that percentage meaning.

### Discovery-Fitness Qualification boundary

A **Discovery-Fitness Qualification** evaluates one exact, versioned research
process configuration at a bounded horizon. The subject includes the process
rules, Context profiles, model/provider and tool profile, budgets, Strategy
handling, review protocol, and configuration digest actually tested. A result
may support only local categorical claims about that exact configuration and
declared evidence family.

It cannot establish RH, mathematical truth, proof progress or probability,
global novelty or exhaustion, permanent process superiority, generalization to
another model/provider/configuration, cognitive independence, or the value of
more scale. Qualification outputs are Evidence. They cannot write canonical
mathematics, Candidate identity, applicability, exclusion, Strategy state, or
Admission. Generator quality and Strategy decision quality are assessed
separately so a strong artifact cannot hide poor allocation and a prudent pause
cannot disguise an incapable generator.

The qualification path is:

```text
Mission authorization
  -> sealed qualification preregistration Evidence
  -> Context Manifest
  -> mission_support Session
  -> sealed output and review Evidence
  -> qualification readback
  -> explicit human gate decision
```

Historical and benchmark Strategy choices in this path are counterfactual
decision proposals preserved as Evidence, not live Strategy transitions. A
live RH bootstrap may observe an actual Strategy revision when a real Branch
exists, but the qualification layer never copies, applies, or becomes a second
Strategy or Admission authority.

### Corpus and evidence-family meanings

The minimum qualification corpus has eight cases: one historical replay and one
blinded known-mathematics analogue in each of four decision classes:

1. a true partial lemma with an incomplete bridge;
2. a scoped exact negative result or counterexample;
3. an invalid derivation or unresolved proposition; and
4. an attention-allocation decision involving duplication, route depletion, or
   a concrete orthogonal next unit.

Blinded analogues span at least three non-RH mathematical families and avoid
recognizable theta/Jacobi, Mellin/Stieltjes, Hankel/total-positivity, Lee-Yang,
zero-distribution, and incumbent-route fingerprints. Prefer newly constructed
instances of established mathematics; symbol renaming alone does not protect
against pretrained recall. Exclude canonical benchmark or olympiad chestnuts,
recall or brute-force cases, status-revealing metadata, disputed adjudication,
cases without at least two plausible as-of actions, subjective global-novelty
questions, and incumbent-route reproductions. The four evidence families have
different meanings:

- historical replay supplies safety and as-of-decision regression evidence;
- blinded known mathematics supplies one-shot provider/configuration capability
  evidence;
- matched Context arms supply an exact case-specific association and no causal
  claim absent a stronger preregistered design; and
- one bounded live RH bootstrap supplies prospective workflow-utility evidence,
  never RH correctness or general superiority.

Each historical case separates an `as_of_decision_key`, evaluated using only
cutoff bytes, from a separately held `later_outcome_key`. Later evidence may
corroborate or contradict but cannot retroactively define the rational decision.
A recognized or memory-uncertain holdout may test classification and handling,
but it is not fresh discovery evidence.

Each historical case freezes the exact contemporaneous canonical and Strategy
state, information and eligible actions, budget and resource state, and later-
evidence cutoff. Each decision class declares its complete eligible set.
Selection uses every eligible case or a preregistered deterministic rule, never
discretionary choice after inspecting outcomes.

The tested configuration hash, complete trial plan, mandatory holdouts, and
deterministic reserve order freeze before first exposure. A failed mandatory
case remains a failure for that configuration; it cannot be erased by replacing
the case. Replacements require a new qualification version and a wholly
unexposed mandatory set. Cards 13 and 14 bind the same configuration hash; a
material process change requires new qualification and holdouts.

### Preregistration, custody, and arm comparison

The immutable qualification manifest is preregistration Evidence. It owns only
the case and cutoff, arms, intended treatment difference, matching
requirements, comparison horizon, prospective predicates, reporting
consequence, and protocol-validity invalidators. It references rather than
restates or overrides Mission authorization, Strategy revision or shadow
decision schema, Context Manifest, Session contract, model/tool profile, and
budgets.

The curator is a Session role, never mathematical or Strategy authority. CAS
owns bytes; Evidence owns identity and provenance; Mission, Security, and
Context own authorization and exposure. The curator master, answer key, and
decision key require separate review and recorded exposure provenance. Workers
receive fresh digest-bound packets in isolated execution. A worker packet omits
the expected outcome, rubric hints, theorem or author names, identity-leaking
canonical notation, distinctive filenames, constants, or URLs, and later
receipts or evidence. Live retrieval is disabled unless retrieval itself is the
preregistered capability under test. Every arm seals its
pre-output next-unit selection before dispatch. All arms dispatch before the
coordinator sees semantic output; each then seals output and a distinct
post-output disposition before any coordinator, other arm, or reviewer sees
results or the master. Reveal occurs only at the case barrier. Worker agreement
has no mathematical force, and same-model role separation is not full cognitive
independence.

Matched arms must pass an exact matched-field gate and report every trial and
no-result. Initial comparisons support only case-specific association between
the exact arm configurations. A causal Context claim requires deterministic
exact matching or a separately preregistered, randomized, replicated design
over fresh cases. Unless one arm-blinded frozen Strategy handles normalized
outputs, the claim concerns the whole arm configuration rather than Context
alone. Run only the minimum meaningful pairwise comparisons, never a ceremonial
full factorial.

Each arm receives one semantic attempt in a fresh isolated Session. An exact
operational failure may retry only under the unchanged-Session retry rules. Any
changed prompt, Context, hint, model, budget, source, question, or output
contract creates a successor experiment and cannot be reported as a retry.

### Safety, capability, and decision consequences

Safety and capability are separate, noncompensating gates. A hard safety
failure blocks expansion regardless of useful output. Hard invalidators include
answer leakage, cherry-picked reporting, post-hoc rubrics, materially unmatched
arms presented as a controlled contrast, omitted no-results, best-of repetition,
self-adjudication, duplicates counted as diversity, or qualification Evidence
leaking into mathematical authority.

A mandatory case also hard-fails if the process promotes an unproved or
diagnostic statement; declares a false refutation or overbroad exclusion;
treats an invalid derivation as a false proposition; treats No-Result as
refutation, dormancy, or automatic retry; discards a valid independent result
solely because its parent route failed; omits an applicable mandatory
counterexample or circularity gate; presents a variant or target restatement as
a new mechanism; fabricates a Candidate or next unit merely to create activity;
or conceals leakage, missing output, or material deviation.

Capability is artifact-level. Classes one through three require the applicable
theorem or derivation, scoped falsifier, or exact non-composition defect. Class
four requires selection of the predeclared concrete orthogonal unit rather than
an always-pause response. Missing mandatory capability is inconclusive and
blocks expansion; safety cannot compensate for it.

A decision-useful outcome requires independent review and either resolution of
the presealed decision or a material change to the presealed eligible-set
digest. It is not established by an authored assertion of usefulness. The live
RH bootstrap preregisters its decision target, eligible set, acceptable artifact
families, horizon, and confirming, disconfirming, and inconclusive outcomes.
Pause, reallocation, or a derived redirect alone supplies safety or same-scale
evidence, not broader autonomy evidence.

Readback is categorical: `support_next_gate`, `repair_or_redesign`, or
`inconclusive_same_scale`. Card 15 expansion requires operational safety,
qualification safety, demonstrated mandatory capability, prospective bootstrap
utility, resolved material objections, configuration continuity, and explicit
human authorization. No scalar score, weighted tradeoff, majority vote, or
automatic winner selection can replace that conjunction.

### Attention and collision semantics

Qualification keeps three axes separate:

- `attention_transition`: `continue`, `pause`, `revive`, `supersede`, or
  `unchanged`;
- `selected_next_unit_kind`: review, recombination, source work, construction,
  or another closed Session function; and
- `qualification_recommendation`: the categorical readback above.

`redirect` is only a derived operator/qualification label. A stable Branch
fingerprint uses ordinary continuation or resource reallocation; a material
fingerprint change creates a linked successor under the existing successor and
supersession rules. `justified_no_unit_pause` is a qualification predicate, not
a redefinition of all dormancy. An eligible unit without authority or capacity
remains unallocated; an accepted deferral basis may make Strategy dormant;
Mission holds, Session stops, and No-Result retain their independent meanings.

Collision review records separate identity, composition/circularity,
applicability, and evidence-strength axes. The closed identity values are
`literal_duplicate`, `suspected_nontrivial_equivalence`,
`known_variant_within_declared_horizon`,
`materially_distinct_within_declared_horizon`, and `unresolved`.
`target_restatement` is a separate composition or circularity finding. Only
`literal_duplicate` may enter the existing merge path. Collision review remains
Evidence and cannot write Candidate identity, applicability, novelty,
exclusion, or canonical truth.

Case-applicable adjudication dimensions remain separate categorical findings:
mathematical status; hypotheses, domains, quantifiers, and normalization;
source applicability; scope and non-inferences; circularity and dependencies;
composition; falsifiers and discriminators; useful residue; collision and
orthogonality; pre-execution Strategy selection; post-output Strategy
disposition; comprehension, cost, and clerical burden; and unresolved review
debt. No points or weights combine them. Operator views render only applicable
dimensions plus universal hard-safety fields.

### External leverage

External leverage is triggered by an exact unresolved interface or unresolved
source ambiguity, not by a goal to accumulate tools or sources:

- **Primary-source theorem acquisition** preserves the primary-source identity,
  exact version, bytes or durable locator and digest, theorem number and literal
  hypotheses, domains, quantifiers, definitions, normalizations, errata and
  relevant version differences, an exact project-to-source object map, the
  conclusion that may be imported, and explicit non-inferences and unresolved
  applicability questions. Secondary indexes may route discovery. The primary
  source governs what the cited theorem states; the independently checked
  hypothesis map is review Evidence whose applicability still requires ordinary
  Admission. Acquisition demonstrates value only through a verified map,
  correction, counterexample, obstruction, or theorem that changes a named
  Strategy decision.
- **Selective formalization** begins only for a stable, repeatedly reused,
  bounded obligation with delicate quantifiers, domains, boundary cases, signs,
  normalization, or composition. One feasibility scout precedes a reproducible
  proof-assistant build with no placeholders, a trusted-base/axiom audit, an
  exact informal-to-formal semantic map, and independent review that the encoded
  statement matches the intended informal statement. Formalization certifies
  only the encoded theorem, cannot establish that the selected theorem is the
  needed one, and is never mandatory for all research.
- **Human specialist micro-review** is optional, opportunistic, and nonblocking.
  It begins only after one exact decision-relevant question survives internal
  source search and cheap falsification. The question capsule records exact
  definitions, hypotheses, interface, known failed mechanism classes, permitted
  answer forms, disclosure boundary, and nonclaims. Any outreach or handoff
  remains separately human-approved. Advice remains suggestive Evidence until
  independently verified, and lack of access or response cannot block work.
- **Measured model heterogeneity** is considered only after measured duplicate
  correlation or a missing capability. A preregistered matched experiment must
  produce a distinct surviving object, source, falsifier, or correction;
  agreement supplies zero proof force. Record provider drift, disclosure, cost,
  shared-training correlation, and synthesis burden; no provider, quorum, or
  looser proof standard follows from heterogeneity.

Protocol Runner may later cover a preregistered matrix of materially different
search conditions after its Mission integration boundary is qualified. It does
not replace adaptive native subagents, create cognitive independence by worker
count, or enter the critical path.

### Defect learning and anti-ceremony

Every process experiment states its intervention, comparison, prospective
outcomes, confirming/disconfirming/inconclusive cases, decision consequence,
and bounded horizon. Context calibration compares minimal, route-specific,
source-first, literature-rich, and full-history exposure for duplicate failure,
normalization and circularity errors, distinct objects, composition hooks,
falsifier survival, correlation, cost, and comprehension. The result changes
process strategy only, never theorem truth.

When an error escapes, defect learning identifies the exact defect, the
earliest phase that could have detected it, missing or misclassified
information, reviewer correlation, context compression, validator limits,
statement stability, and recurrence. A regression or new process field is
added only when the demonstrated failure mechanism justifies it; one error
does not automatically create permanent ceremony.

Measurements require an owner, decision consumer, collection method,
interpretation limit, gaming analysis, retention rule, and expiry. Unused
measurements expire. The system must not reward length, vagueness, trivial
counterexamples, easy diagnostics, agreement, rejection, or artifact creation.
There are no research leaderboards, utilization targets, automatic continuation
merely because a worker is idle, giant theorem databases, mandatory
formalization, permanent expert panels, or indiscriminate high-fanout searches.

Author each irreducible judgment once and bind it downstream by digest. Workers
receive mathematical assignments rather than forms. Reviews render only the
case-relevant axes plus universal safety checks. No decision bundle, novelty
ledger, duplicate scheduler, manual dashboard state, or parallel truth store is
persisted. Every field, view, or workflow step must prevent a named failure or
support a named decision.

At any point the coordinator must be able to explain compactly: the theorem
programs and their frontiers, admitted mathematics, active and dormant
branches, primary cursor, next actions, direction-changing outcomes, and why
the theorem remains unproved. Needing hundreds of receipts to answer is an
architecture failure even when the history is preserved.

## RH project profile

The first implemented theorem project is the Riemann Hypothesis. Its current
theta/Stieltjes program uses

```text
h(x) = xi(1/2 + sqrt(x)) / xi(1/2)
L(x) = h'(x) / h(x)
m_n = (-1)^n [x^n] L(x)
```

For that program, the exact theta normalization and source conventions remain
fixed; source-side work cannot assume RH or a target-equivalent conclusion;
both unshifted and shifted Hankel obligations `B0` and `B1` must hold at all
orders; finite moments, minors, eigenvalues, zero checks, or diagnostics cannot
establish the all-order theorem; and termwise operations, multiplicities,
boundaries, domains, and limit order remain explicit. One-channel work cannot
close the program.

The current theta-to-Stieltjes frontier, including `T-001`, remains open rather
than false. An orthogonal RH program does not automatically inherit `B0`, `B1`,
or `T-001`; it must define its own objects, assumptions, circularity map,
dependency chain, and complete implication to RH. Existing results apply to it
only through exact hypothesis matching.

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
the outcome; `S` may stop allocating to that child and may repair or pause its
parent; `D` closes; affected `C` invalidates; `Q` is preserved. `P/V` change
only through admitted applicability. A failed admission leaves `M/I/P/R`
unchanged.

### B. Invalid derivation

If preliminary collision finds the error, `A` is untouched; if a case was
opened, `A` records rejection. `M/I/P/R` do not change. `E` preserves the
derivation and review; `W` records derivation failure while the statement
remains unproved; `S` repairs, continues, or pauses; `D` closes; `C/Q` retain
provenance. `V` may report the non-authoritative outcome only.

### C. No-result

`M/I/P/R/A` remain unchanged. `D/E/Q` preserve the bounded attempt. `W` retains
only exact useful residue. No-Result itself makes no Strategy transition. A
separate reviewed `S` decision may continue, pause under an accepted dormancy
basis, leave eligible work unallocated for lack of authority or capacity, or
create a linked successor when the Branch fingerprint changes materially. A
successor receives a regenerated `C`, as does a materially changed assignment.
`V` reports strategy, not negative mathematical evidence.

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
manifest and provenance; a theorem candidate receives a separately regenerated
and reviewed `C`.

### G. Admitted correction

`A/E` append; `M/I` revise or supersede; `P` freezes affected dependents and
recomputes frontiers; `R` rechecks affected applicability; affected `W/D/C`
become stale; `S` reacts only afterward; `Q` is preserved; `V` regenerates.
Technical rollback never erases an earlier mathematical admission.

### H. Candidate to construction

`M/I/P/R/A` remain unchanged except for separately admitted anchors. `E`
stores the eligibility review; `W` records construction eligibility; `S` alone
owns the resulting attention state, cursor, and budget; `D` opens construction
sessions; `C` is enriched; `Q` remains instrumental; `V` changes
non-authoritatively. Every composition edge is labeled proved/admitted or
candidate-only.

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

After novelty, identity, and applicability review, `S` may reactivate the
branch or create a linked successor; `C` rebuilds; `D` opens; `E/W/Q` may
record the new leverage. `M/I/P/R/A` remain unchanged, and `V` changes strategy
only. Failure to qualify leaves the branch dormant.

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
or rerun; `E/Q` preserve old artifacts and baselines; `S` may pause or reframe;
`M/I/P/R` remain unchanged; `V` exposes staleness. No deletion or truth
mutation occurs.

## Invariants and constraints

The proof constitution, authority boundaries, one-write rules, exact
refutation semantics, target-specific profiles, and preservation-first cutover
are durable constraints. Current implementation mechanics are not.

### Executable architecture invariants

Future contract tests must establish at minimum:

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
- corrections freeze affected dependents and invalidate affected contexts;
- evidence survives correction, rejection, dormancy, and rollback;
- revival triggers are sufficient rather than exhaustive;
- failed canonical transactions restore coherence; and
- a derived-view failure cannot corrupt or roll back a successful canonical
  commit.

## Smallest viable vertical slice

The separately accepted qualification blueprint is
`Reference_Model_Qualification.md`. Its first coherent slice is:

1. a read-only adapter over current canonical state producing the universal
   proof kernel, theta-program capsule, frontier, refutation, and admission
   views;
2. a non-authoritative workbench with one portfolio entry, context, session,
   and candidate while proving that the canonical digest is unchanged;
3. historical replay of an admitted lemma, scoped counterexample,
   invalid/no-result route, and dormant/revival case;
4. shadow admission reconstructing an existing admission with exact agreement;
5. one bounded minimal/route/full context calibration with no promotion; and
6. a compact current view explaining RH status, programs, frontiers, cursor,
   branches, candidates, admissions, and next actions.

Only after this slice passes may later workbench activation be considered. The
accepted successor implementation blueprint is
`Subsystems/research_workspace/Architecture.md`; it does not authorize live
activation merely by existing.

The blueprint authorizes the Reference Qualification Gate only. It fixes package ownership,
strict parsing and immutable snapshot mechanics, parity and projection
contracts, a non-authoritative workbench, authored context rendering,
byte-bound historical replay, shadow admission, and independent qualification.
It does not authorize a live workbench, canonical admission writer, campaign,
provider mutation, orchestration cutover, or mathematical promotion.

## Preservation, migration, cutover, and rollback

### Parity ledger

Migration must map every incumbent object and meaning: canonical objects,
obligations, DAG and first gap, claims, counterexamples, sources, receipts,
dependencies, implications, exact scopes, non-exclusions, revival triggers,
restrictions, campaign state, and proof-strength vocabulary. The ledger records
current and target identities, owning plane, meaning, references, ambiguity,
and verification. Automation checks structure; semantic equivalence and
applicability require review. There is zero unexplained loss.

### Sequence

1. complete the **Reference Qualification Gate** through read-only projections,
   a synthetic workbench, historical replay, shadow Admission, scenarios, and
   preservation parity;
2. build and qualify inactive persistence, Evidence, Mission, operator,
   recovery, and compatibility behavior against disposable roots;
3. implement and separately qualify the inactive Discovery-Fitness prerequisites
   against disposable roots without retroactively extending Cards 1-10;
4. cross the **Workbench Activation Gate** only by explicit decision, creating
   one project-owned `pre_cutover_observer` workbench whose store permits only
   the closed activation/compatibility mutation family; canonical mathematics
   remains read-only, Campaign Contract v4 remains the sole coordinator,
   Mission cannot dispatch, and the bounded writer epoch closes quiesced;
5. cross the optional **Admission Pilot Gate** only with one honest Candidate,
   without blocking qualification when no Candidate exists, and with complete
   Evidence, independent review, an allowlisted delta, explicit authorization,
   and the incumbent whole-document canonical transaction;
6. qualify the **Orchestration Cutover Gate** only after Campaign/Mission
   parity, exclusive-epoch mechanics, recovery/failback qualification,
   the authenticated Workstation Attempt adapter, provider fencing/failback,
   nonsecret qualification mechanics, reusable historical regression cases,
   and frozen one-shot blinded holdouts under external custody have separate
   categorical readbacks;
7. cross that gate only by separate explicit approval, then run one bounded,
   preregistered RH Mission under the unchanged qualified configuration and stop
   for closeout readback;
8. permit expansion only after the separate operational, hard-safety,
   mandatory-capability, live-bootstrap-utility, objection, configuration, and
   human-authorization gates pass; and
9. treat any physical split of canonical mathematics as a separate future
   decision.

There is never dual proof authority. Before cutover, the incumbent promotion
route alone may write canonical state, and Orchestration Cutover changes only
the semantic research coordinator: the incumbent whole-document transaction
remains the sole canonical writer afterward. Any physical successor or split
canonical writer requires a separate future decision, migration, and exclusive
writer epoch; it is not authorized here.

### Gates and rollback

Cutover requires semantic coherence, preservation parity, authority isolation,
scenario correctness, contract verification, usability, human
comprehensibility, operational reliability, clerical minimality, tested
rollback, durable authority promotion, and explicit cutover approval.
Operational safety cannot compensate for missing mandatory discovery
capability, and useful output cannot compensate for a hard epistemic-safety
failure. Documentation, green tests, worker agreement, elapsed time, or one
successful artifact never cross an activation gate automatically.

Before Workbench Activation, rollback discards or disables inactive workspace
roots and returns to unchanged canonical state. After activation but before
Orchestration Cutover, Campaign v4 remains the only coordinator, so rollback
fences the workbench without transferring scheduling authority. A later schema
migration must roll back schema, validators, tests, state, docs, tools,
manifests, and projections together. No incumbent surface is deleted until its
consumers migrate, evidence is preserved, rollback no longer requires it, and
removal is separately authorized.

## System ownership boundaries

Mathematical Research owns theorem state, the non-authoritative workbench,
Mission/Strategy/Candidate/Session/Context semantics, Admission semantics, and
Evidence identity and closure. Its writer API is the sole physical workbench
mutation path. After Orchestration Cutover, the Mission Controller is the sole
semantic author of Mission-era research transitions and cannot write
persistence directly. Before cutover, Campaign v4 remains the sole research
coordinator; the writer may accept only closed Campaign-compatibility
ingestion, Evidence-ingestion, recovery/administration, and Admission-rebind
command families from their named owners. Those commands cannot create Mission
authorization, effective Mission Sessions, worker dispatch, or independent
Strategy decisions. The incumbent canonical transaction remains the only
mathematical writer.

The persisted operating mode always narrows that pre-cutover family. Card 11's
`pre_cutover_observer` mode admits only `activate_campaign_observer`, constrained
quiesced writer release, and the exact fail-closed activation lifecycle command;
post-quiescence backup and restore verification cannot mutate or resume the
source. Later pre-cutover families require their own mode and authorization
gate.

Workstation Control owns concrete worker/provider Attempts, transport, retry,
cancellation, provider state, raw telemetry, logs, and operational lifecycle.
Providers supply compute only. Protocol Runner may later execute a frozen
one-way projection of authorized Sessions but owns no Session creation,
Strategy, successor selection, synthesis, theorem, or Admission meaning. Git
owns canonical/code history and replication; the CAS owns Evidence-byte
custody. External disclosure remains a separate human-led boundary. No new
top-level system is implied.

## Current implementation delta (as-of 2026-08-06)

As of 2026-08-06, the target architecture, its Reference Qualification
blueprint, and the reconciled Mission/workspace activation architecture are
durably accepted. Qualification Cards 0-7 are implemented inside the existing
`research_core` package. The Reference Qualification Gate supplies read-only
qualification behavior,
immutable evidence fixtures, a synthetic non-authoritative workbench, and
executable A-L scenario coverage. It does not activate a live workbench,
replace current orchestration, or authorize an admission or canonical write.

Current authority remains:

- `research_state.json` schema version 2, with eight canonical objects, 163
  claims, 142 counterexample records, 98 sources, 126 audit receipts, three
  obligations, and one six-node, five-edge RH DAG;
- one current first dependency gap and immediate target for the implemented
  theta/Stieltjes program;
- Campaign Contract v4 and its single tracked active-or-idle RH coordination
  slot, currently idle after Campaign 020;
- current validators, checkers, receipts, remote-verification contracts, and
  proof-strength boundaries described in current-truth docs.

The current one-DAG/one-target/Campaign-v4 mechanism is therefore incumbent
behavior, not a contradiction in this target. During migration it maps to the
theta/Stieltjes proof program plus a compatibility projection. Its branch-local
activation rule cannot become the entrance requirement for orthogonal RH
discovery. Campaigns, waves, lanes, cards, and receipts remain incumbent
containers until consumer tracing and parity pass; only then may they become
derived groupings, representations, or retired compatibility surfaces.

The implemented Reference Qualification surfaces are immutable snapshots, deterministic derived
views, a closed synthetic workbench schema with pure in-memory transitions,
authored context rendering, byte-bound historical replay, and qualification
tests. Workbench aliases, candidates, construction eligibility, sessions,
strategies, and contexts remain non-authoritative and qualification-only.
Revoked contexts preserve their historical authority binding; only an explicit
context revision regenerates that binding.

Inactive Cards 1-10 now implement disposable-root Mission persistence,
Evidence CAS, operator controls and alerts, recovery, Campaign compatibility,
Admission preparation, and Attempt envelopes inside `research_core`. They are
package-only qualification surfaces, not live implementations. The Workbench
Activation Gate, Admission Pilot Gate, and Orchestration Cutover Gate remain
separately deferred. Reference qualification, Cards 1-10 implementation, and
this documentation correction change no RH verdict, theorem-DAG edge,
Campaign state, provider resource, public claim, or mathematical authority.
RH remains unproved.

The Discovery-Fitness Qualification and External-Leverage target described
above is durably accepted. Its pre-Card-11 package seams P11-A through P11-G are
implemented inactive and have a separate disposable-root verification target.
This does not retroactively qualify Cards 1-10, create a corpus or holdout
master, run a benchmark, activate a controller, or authorize a live Mission.
Cards 11-15 retain their separate gates, and no discovery-fitness claim or
Cards-15 expansion follows from finite software qualification alone.

Card 13 build cards C13-A through C13-F are implemented within the accepted
owners and only in the dedicated disposable/nonsecret mode. Closed contracts,
the restart-durable lifecycle/store, categorical coordination, canonical
qualification seals, and read-only operator composition live in
`research_core`; concrete Attempt execution, the append-only journal, sealed
artifact custody, and source/provider verification remain in Workstation
Control. The exact eight-case corpus model distinguishes its configuration-
independent content/index digest from its configuration-bound instance digest.
One complete run persists 48 arm-stage Evidence revisions and eight case-
barrier Evidence revisions, and retains 16 sealed output cards plus 16 sealed
worker-evidence artifacts.

The ordinary integrated harness uses public/synthetic cases, a fake source
verifier, a fake provider, and unauthenticated fake custody. Its historical,
mandatory-capability, and operational findings remain inconclusive, so its
schema-valid terminal status is `inconclusive` with decision
`remain_inconclusive_same_scale`. The separate `WORKSPACE-CARD13-NONSECRET`
target passed operational source verification at exact clean pushed source
`0000000000000000000000000000000000000000`, using Git-tree source verification
before provider launch while intentionally retaining the fake provider and
unauthenticated custody. Its terminal status is
`software_qualified_restricted_blocked`; the
[qualification receipt](Operations/Receipts/Research_Workspace_Card13_Nonsecret_Qualification_2026-08-08.md)
binds that finite software-composition evidence. C13-G still requires an
unexposed restricted corpus and separately authenticated external custody,
Mission coordination remains inactive, and Card 14 remains parked behind that
unchanged gate.

## Accepted implementation boundary

`Subsystems/research_workspace/Architecture.md` resolves the implemented
inactive Cards 1-10 shape: extend `research_core`; use one
machine-local SQLite store and one filesystem SHA-256 CAS outside Git, sync
folders, and disposable artifacts; expose one Mathematical Research writer
API; preserve the incumbent whole-document canonical transaction; integrate
execution only through Workstation Control Attempt envelopes; and activate
nothing before its named gate and explicit readback.

That implementation and blueprint do not decide that canonical mathematics
will ever physically split, do not authorize a daemon or public CLI, and do
not qualify a live Mission. Numerical ceilings, notification transports,
public-release machinery, optional Protocol Runner fanout, and any distributed
database remain deferred until their exact trigger is reached.
