[Private operational or separate-project material omitted.]

# Mathematical Research Data

## Navigation

- `docs/systems/mathematical_research/INDEX.md` — Routes data ownership through the system entrypoint.
- `systems/mathematical_research/projects/riemann_hypothesis/research_state.json` — This tracked document owns structured RH research state.
- `docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md` — This tracked document owns one current campaign instance or an explicit idle boundary, not mathematical truth.
- `systems/mathematical_research/contracts/schemas/research_state.schema.json`; `docs/systems/mathematical_research/Contracts.md` — Schema and contract define record families and versioning.
- `docs/systems/mathematical_research/Operations/Migrations.md` — Migrations govern future state-version changes.
- `docs/instructions/repo_organization/artifacts_policy_v1.md`; `artifacts/README.md` — Repo policy keeps generated and raw research material non-authoritative.

## Canonical data

The RH project uses one tracked JSON document containing:

- project metadata and status vocabularies
- canonical objects and proof obligations
- theorem DAG nodes and edges
- claims, counterexamples, sources, and audit receipts

The transaction boundary is the whole document. A dependency, verdict,
citation, or target edit must leave every cross-reference valid in the same
change.

## Read-Only Reference-Model Gate A qualification data

Read-Only Reference-Model Gate A adds no live mathematical or orchestration
datastore. Its tracked data
is qualification evidence under the existing `research_core/tests` tree:

- a 557-row preservation-parity ledger covering the document, project, status
  model, eight objects, three obligations, six DAG nodes, five DAG edges, both
  DAG boundary references, 163 claims, 142 counterexamples, 98 sources, 126
  receipts, and the Campaign v4 slot;
- exact historical fixtures for six representative semantic cases, schema v1,
  and the complete Campaign 015 pre/post state transition; and
- one complete synthetic workbench fixture with one branch, strategy, context,
  session, and full-proof candidate; and
- one evidence-only A-L scenario ledger whose executable Read-Only
  Reference-Model Gate A portions are
  tested while every authoritative or live-write portion is explicitly
  deferred and every overall scenario remains `partial_deferred`.

Parity and replay fixtures are migration/qualification evidence, not a second
truth store. Historical missing fields remain unavailable rather than being
backfilled from current semantics. The synthetic workbench is rebound in
memory to the current authority vector and is never persisted as a live project
workbench. Derived packets and views are disposable deterministic values.

Direct binding is limited to the revision-one fixture with no history or
aliases. Later in-memory snapshots carry a validated parent plus replayable
transition metadata; revision history is derived evidence, not caller-authored
authority. Literal duplicate aliases preserve historical records while routing
future explicit resolution to the surviving same-kind identity.

## Research Workspace data

Research Workspace data is non-authoritative operational and evidentiary state.
It may describe Missions, mathematical work, Candidates, and proposed
Admission, but it cannot establish a canonical mathematical verdict.

### Physical ownership

The target workspace uses:

- one deterministic project root selected only by the owning activation route;
- one SQLite database with a single fenced writer and snapshot readers;
- one content-addressed Evidence store with staging, committed metadata,
  closure, quarantine, and verified-read handles;
- append-only Attempt journals and sealed artifacts owned by Workstation
  Control;
- bound backup, restore, closeout, and migration evidence.

A disposable caller-owned root remains disposable. The retained Card 11
pre-cutover observer root remains quiesced and cannot be selected as a Mission
root by inference.

### Core record families

The workspace persists immutable revisions or append-only records for:

- Project, Mission, Executive Epoch, and Continuation Checkpoint;
- Proof Program, Discovery Branch, and Strategy Item;
- Context Manifest and rendered Context reference;
- Research Session and semantic settlement;
- Candidate, Evidence Item, collision, and synthesis result;
- Admission preparation, review role, and decision reference;
- resource reservation and aggregate settlement;
- command, control, alert, hold, acknowledgement, and resolution;
- compatibility observation and canonical rebind;
- backup, restore, recovery, migration, and closeout.

Heads and projections identify the current revision; they do not overwrite
history or become alternate authority. Every derived view is rebuildable from
its owning records.

### Mission authority data

Mission schema v6 records:

- `coordination_mode = bounded_autonomous_control`;
- `authority_source_ref`;
- authority mode `owner_root`, `system_root`, `owner_expansion`,
  `system_expansion`, or `restrictive_descendant`;
- finite objective, ceilings, expiry, providers, tools, network, filesystem,
  interruption, and closeout conditions;
- exact source and schema compatibility.

Authority ancestry is immutable and auditable. Expansion records must name a
valid exact ancestor. Restrictive descendants may only narrow. Effective rights
are derived from the full chain, never copied from a caller-authored summary.

The authority source governs cost and external effects. It is not proof
Evidence and cannot appear as an Admission vote.

### Executive Epoch and continuation data

Mathematical Research owns the stable semantic Executive Epoch identity and
its authority record. Each epoch binds one Mission revision, any predecessor
Continuation Checkpoint, the coordinating Codex Goal/thread identity, bounded
objective and non-goals, validation and stopping conditions, hard limits,
opening disposition, and terminal fact. Its initial semantic view is an
organized Mission panorama with lossless access to the authorized research
corpus; the data model does not require an exhaustive packet or per-record
inclusion and omission partition. Workstation Control owns only the
runtime binding of that semantic identity to a local Goal/thread/process,
lease, wake, and lifecycle observation.

A Continuation Checkpoint is an immutable, CAS-backed Mission-ledger revision.
Its revision binds the SHA-256 digest of one canonical checkpoint document;
transport copies and transcript summaries cannot replace those bytes. It binds
the authoring epoch, current Strategy and rationale, rejected
alternatives, Branch posture, failed mechanisms, strongest Evidence and
objections, proof obligations, Candidates and holds, material Context and
provenance references, resource posture, unresolved risks, next
reassessment, and invalidation conditions. A successor epoch opens as
undecided, reconstructs from these records without requiring the predecessor
transcript, and expresses continuation or stop through ordinary Strategy and
checkpoint work. Only the executive authors checkpoint meaning; the Host may
persist or transport it mechanically. Transcript history is provenance only,
not a prerequisite or gate on useful research.

If a Goal ends after epoch opening but before a checkpoint, its terminal record
identifies the last valid checkpoint and the exact interval of committed
Mission revisions and safely captured native material that followed it. That
interval remains available to a freshly authorized successor for independent
disposition; no recovery path fabricates a checkpoint or reuses the dead Goal's
authority.
These Executive Epoch and Continuation Checkpoint record families are selected
target data and are not yet implemented or qualified.

### Session and Attempt data

A Research Session stores the semantic assignment, Mission and Strategy
bindings, exact Context revision, question, role, expected output, resources,
invalidation rules, Evidence disposition, and exactly-once settlement.

Before provider effect, Workstation Control persists an Attempt that binds the
Session intent to exact source, working location, provider/model profile, tools,
network, filesystem, resources, input artifacts, output contract, retry
lineage, and provider fence. Raw provider lifecycle and telemetry stay in the
Attempt owner. Mathematical Research stores only the Session-relative binding,
result-envelope reference, Evidence interpretation, and settlement.

Unknown-effect, late, mismatched, or unverifiable outputs retain their exact
status. They are never normalized into successful results. Retry lineage does
not reuse Attempt identity.

### Context, Evidence, and Candidate data

Native executive Context records consequential active-view judgments, material
known omissions, permitted lossless retrieval, provenance/independence
treatment, and dependencies that invalidate affected reasoning. It
distinguishes available, actively supplied, inspected, and depended-on
material; it does not require exhaustive per-catalog inclusion/omission or
per-expansion accounting. Frozen formal Sessions retain exact complete Context,
budget, and no-truncation data where that custody property is required.

Evidence bytes are content-addressed. Exact explicit native assignments and
outputs can be preserved first with mechanically established custody and
provenance and no asserted mathematical classification. Append-only executive
interpretations later record subject, scope, strength, independence disclosures,
limitations, material omissions, dependencies, objections, non-inferences, and
Mission use without replacing the captured bytes. Identical bytes do not merge
meaning or independence. A verified-read handle must be issued from current
committed closure and revalidated on every read. This preserve-first lineage is
selected target data and does not claim that automatic boundary capture is
currently implemented.

Candidate records preserve exact statements, objects, hypotheses,
normalizations, dependencies, component Evidence, gaps, objections, genealogy,
smallest falsifiers, and claimed scope. Candidate-local objects never become
canonical by reference.

### Admission data

An Admission Case binds the exact Candidate revision, Evidence, objections,
assumptions, dependencies, claimed scope, proposed canonical delta, reviewer
roles, checker results, and final disposition. Author and admitting roles must
be disjoint for the same Candidate.

The workspace stores preparation and audit Evidence only. The canonical writer
remains the sole owner of the atomic mathematical transaction. A failed,
rejected, or unapplied case changes no canonical state.

### Recovery and retention

Recovery binds the database, Evidence closure, Attempt reconciliation state,
canonical authority vector, schema and migration history, exact source, and
effective Mission authority. It is readback-only until an explicit control
action; it never launches work.

Backup restore is side-by-side and read-only before takeover. A takeover uses a
new writer epoch and verifies that no live writer or Attempt fence conflicts.
Partial or mutually inconsistent records remain retained and blocked for
diagnosis.

[Private operational or separate-project material omitted.]

### Replacement boundary

Obsolete parallel configuration, case, scoring, and disclosure records have no
continuing current owner. Any retained database or
artifact must be inventoried before deletion. Data with continuing generic
value is migrated into the record families above; obsolete data is deleted
with its code, schemas, tests, targets, generated routes, caches, and backups.
No disabled duplicate schema remains.

Current runtime presence and migration progress are reported only in
[Status](Status.md) and [Testing](Testing.md).

## Active operational data

The single tracked Campaign Contract v4 slot is a tagged union. When active it
freezes current coordination data: baseline hashes, discovery or construction
posture, one campaign-local branch scope, route-relative transfer judgments,
prospective predictions or an explicit waiver, closeout semantics, method
lanes, budgets, gates, and ignored output paths. Construction adds a finite
lemma ladder inside this same active variant. When idle it stores only the
project/path/target references, a reason no exact campaign exists, and the rule
for activating one; active-only fields are forbidden. It
references canonical IDs but does not copy or replace their mathematical
definitions. The transfer audit is a current-campaign view over canonical
records, not a historical evidence shelf, branch database, or second ledger.
The slot content is replaced between completed campaigns; Git history and tracked
receipts retain provenance.

## Documentation data

Canonical long-form system intent and current truth live under
`docs/systems/mathematical_research/**`. Tracked audit receipts are
point-in-time evidence summaries; they do not replace current state.

## Non-authoritative data

Raw ZIPs, extracted assistant working notes, prompts, full reports, campaign
discovery cards, assembly logs, virtual environments, caches, and generated
check output remain ignored under `artifacts/**` or local environment paths.
They may be cited by a SHA-256 record but cannot be loaded as canonical state.
Worker-reported transfer compliance, prediction results, and knowledge deltas
remain non-authoritative card data until independently audited and promoted.
Campaign closeout must dispose every atomic result before any independently
audited subset is promoted into a tracked receipt or transactional state edit.

The post-C-148 audit adds C-149, C-150, scoped CE-137, one primary HCIZ source
record, one exact and directed checker, and one tracked receipt. C-149 stores
the finite reserve matrix, incomplete-beta wall kernel, collision-normalized
HCIZ density, reserve probability law, and uniform exterior-error theorem.
C-150 stores collision-safe theta-label multisets, equal-color reserve bounds,
and the exact heterogeneous-error reduction. CE-137 stores only the exact
pointwise grouped one-`n=2` obstruction; it is not an integrated or coefficient
counterexample.

The post-C-150 audit adds C-151, one exact finite checker, and one tracked
receipt. C-151 stores the collision-adapted center/deviation coordinates, the
correct nodal interpolation norm, the perturbed-Chebyshev reserve box, the
uniform `exp(-O(r^2 log r))` normalization, the explicit tube-probability
bound, the fixed-order collision exponent, and the complete collision-stratum
profile. It also records that the earlier tube center is not the full reserve
saddle. No new counterexample, source authority, campaign record, or theorem-
DAG edge is created. The selected next data-producing action is an all-order
confluence-stability and growth bound for the collision-normalized
heterogeneous quotient on the entire deep-collision locus.

The post-C-151 audit adds C-152, one exact finite checker, and one tracked
receipt. C-152 stores the unique two-sided divided-difference continuation of
the heterogeneous quotient, the exact derivative-polynomial recurrence, the
complete Gaussian theta-label majorant, the positive HCIZ denominator, and
the uniform source-supported estimate `|R_r^het|<=r^(30r^2)` for both
diameters at most `r^(-6)`. The record explicitly excludes arbitrary negative
centers, adds no counterexample gate, and makes no crowding, regular-region,
coefficient, Hankel, Stieltjes, or RH claim. The selected next data-producing
action is an all-center reserve-crowding exponent greater than `30` at one
C-152-licensed radius.

The post-C-152 audit adds C-153, one exact finite checker, and one tracked
receipt. C-153 stores the generalized-Vandermonde/Schur expansion of the `J`
alternant, all four collision powers, the global HCIZ center-tail bound, the
uniform reserve-crowding theorem, and its exact composition with C-152. At
radius `r^(-50)`, the deep-collision probability is at most `r^(-49r^2)` and
the weighted heterogeneous contribution is at most `r^(-19r^2)`. No new
counterexample or source record is created. The selected next data-producing
action is the complementary regular-region heterogeneous expectation.

The post-C-153 synthesis adds C-154, scoped CE-138, one exact finite checker,
and one tracked receipt without adding a source or campaign record. C-154
stores the complete color-permutation ledger, the positive permanent-Gibbs
law, the elementary theta-tail constants, and the exact one-`B_2`-column
integral `Lambda_(r,k)`. CE-138 stores only the rank-two one-sided-collision
failure of a uniform pointwise orbital bound; the integrated statistic remains
finite and open. Canonical state now contains 155 claims, 138 counterexample
records, 119 audit receipts, 90 source records, and five unchanged theorem-DAG
edges. The selected next data-producing action is the integrated orbital
one-defect gap with an explicit rate greater than `1/3000`. No Campaign 020
data is created.

The post-C-154 refinement adds C-155, scoped CE-139, one exact finite checker,
and one tracked receipt without adding a source or campaign record. C-155
stores the exact full-cube paired law, signed orientation variable,
free-energy normal form, paired total-collision exponent, Euler and hard-wall
ledgers, the all-r Bernstein/Pascal reduction, and the conditional consequence
of the still-unproved radial sign. CE-139 stores only the balanced
polynomially separated pointwise stress; it does not classify integrated
`Lambda`. Canonical state now contains 156 claims, 139 counterexample records,
120 audit receipts, 90 source records, and five unchanged theorem-DAG edges.
The selected next data-producing action is the all-r Catalan Pascal/Pluecker
derivative-minor discriminator. No Campaign 020 data is created.

The post-C-155 synthesis adds C-156, scoped CE-140, one exact checker, and one
tracked receipt without adding a source or campaign record. C-156 stores the
common-coordinate determinant, exact coefficient identification, both
all-r endpoint signs, the weighted Young-lattice raising law, and the Volterra
monomial action. CE-140 stores only the local independent-color-gate and weak
root-parameter-monotonicity mechanism obstructions. The all-r coefficient
hierarchy remains unproved. Canonical state now contains 157 claims, 140 counterexample
records, 121 audit receipts, 90 source records, and five unchanged theorem-DAG
edges. The C-154 fixed-rate orbital child is dormant; one bounded full
weighted-Pascal total-nonnegativity discriminator is selected before
orthogonal source acquisition. No Campaign 020 data is created.

The weighted-Pascal bounded closeout adds C-157, one extended exact checker,
and one tracked receipt without adding a counterexample, source, or campaign
record. C-157 stores the exact Pascal--bidiagonal factorization, rencontres
initial-minor formulas, all-size pointwise total nonnegativity, and all-size
coefficientwise total nonnegativity for every consecutive selected-column
run. The failed product-binomial tensorization of the first separated example
is stored only as a structural observation because no universality theorem or
predeclared mechanism class justifies a broader gate. The full
arbitrary-gapped coefficientwise theorem remains unproved and unrefuted.
Canonical state now contains 158 claims, 140 counterexample records, 122 audit
receipts, 90 source records, and five unchanged theorem-DAG edges. The
weighted-Pascal, direct C-155, and orbital continuations are dormant; one
bounded orthogonal theta-source acquisition and target-formation pass is
selected. No Campaign 020 data is created.

The post-C-157 theta-source acquisition adds C-158, seven primary-source
records, one exact calibration checker, and one tracked receipt without adding
a counterexample or campaign record. C-158 stores the all-order
fixed-coordinate positive-index PF-infinity theorem, its exact C-56
normalization, and the non-gating order-two obstruction to the naive symmetric
bilateral lift. The source records preserve the exact Hutchinson,
Pólya--Schur, Aissen--Edrei--Schoenberg--Whitney, cyclic heat-kernel, Jacobi,
associated-kernel, and data-augmentation theorem interfaces used in the
branch comparison. Canonical state now contains 159 claims, 140
counterexample records, 123 audit receipts, 97 source records, and five
unchanged theorem-DAG edges. One bounded joint
cyclic-heat/source-differential compression discriminator is selected; no
Campaign 020 data is created.

The post-C-158 cyclic-heat discriminator adds C-159, scoped CE-141, one exact
checker, and one tracked receipt without adding a source or campaign record.
C-159 stores the fixed circle-heat convention, source differential, complete
unequal-modulus C-22 map, primary cyclic-Gaussian confluence interface,
unequal-time Haar Gram, all-pairs mismatch, determinant Leibniz correction,
and fixed-scalar matched-index obstruction. CE-141 stores only the literal
uncorrected entrywise or columnwise cyclic-source inheritance failures; its
non-inferences preserve full-determinant, boundary-corrected, multi-circle,
two-particle, and complete C-22 constructions. Canonical state now contains
160 claims, 141 counterexample records, 124 audit receipts, 97 source records,
and five unchanged theorem-DAG edges. The corrected one-circle child is
dormant, and one bounded two-particle direct/exchange candidate-formation pass
is selected. No Campaign 020 data is created.

The post-C-159 two-particle discriminator adds C-160, scoped CE-142, the
Liechty--Wang primary-source record, one exact checker, and one tracked receipt
without creating a campaign record. C-160 stores the source-normalized
square-root all-pairs lift, exact exchange-sector norms, complete A/B/C fiber
representations, and positive common-total-energy `N=2` cyclic auxiliaries.
CE-142 stores only the failure of the uncorrected free B-ray exchange
identification `B_X=A+C`; all interacting, boundary, color, cross-ray,
mixed-determinant, and broader multi-particle constructions remain outside its
scope. Canonical state now contains 161 claims, 142 counterexample records,
125 audit receipts, 98 source records, and five unchanged theorem-DAG edges.
The free/factorized and standard common-time `N=2` children are dormant, and
one bounded aggregate self-adjoint-semigroup candidate-formation pass is
selected.
No Campaign 020 data is created.

Campaign 020 Wave 1 adds C-161, C-162, one exact checker, and one tracked
closeout receipt without adding a counterexample or source record. C-161
stores the positive-index component heat cocycle, strong-versus-norm
continuity boundary, densely defined unbounded reverse, no-common-scalar
homogenization theorem, and nondegenerate fixed-product counterflow
discriminator. C-162 stores the fixed self-adjoint compression-leakage
identity and reducing-subspace equivalence, plus the domain-corrected
conditional constant-rate raw-heat color witness.

No independently theta-defined common-space semigroup or endpoint sign
survived. The post-hoc fixed-compression subclass creates no counterexample
gate. Lane C's dense-core extension rule and Lane D's abstract semigroup
equivalence merge into existing acceptance and target-equivalence guidance.
Canonical state now contains 163 claims, 142 counterexample records, 126
audit receipts, 98 source records, and five unchanged theorem-DAG edges. The
campaign slot is idle and the aggregate-semigroup subtree is dormant under its
recorded theta/Jacobi cross-index revival trigger.

The initial bundle ZIP hash is:

```text
c5a952c916c664c1074c164def0383f51e38a3a286254cc45ec9b0bcf69572fc
```

## Retention and privacy

Tracked state contains public mathematical claims and literature metadata, not
secrets or personal datasets. Preserve source hashes and audit dates when raw
artifacts are moved or aged out locally.
