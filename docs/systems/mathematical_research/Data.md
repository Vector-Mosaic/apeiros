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

## Gate A qualification data

Gate A adds no live mathematical or orchestration datastore. Its tracked data
is qualification evidence under the existing `research_core/tests` tree:

- a 557-row preservation-parity corpus covering the document, project, status
  model, eight objects, three obligations, six DAG nodes, five DAG edges, both
  DAG boundary references, 163 claims, 142 counterexamples, 98 sources, 126
  receipts, and the Campaign v4 slot;
- exact historical fixtures for six representative semantic cases, schema v1,
  and the complete Campaign 015 pre/post state transition; and
- one complete synthetic workbench fixture with one branch, strategy, context,
  session, and full-proof candidate; and
- one evidence-only A-L scenario ledger whose executable Gate A portions are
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

## Inactive Research Workspace data

Cards 1-10 add a package implementation for disposable qualification data, not
a live or canonical datastore. Tests and package callers must supply a temporary
root containing one `workspace.sqlite3`, its colocated WAL/SHM files when open,
one SHA-256 CAS, staging, backups, and side-by-side recovery trees. No default
project root is created or opened by the current implementation.

SQLite owns inactive workbench identity revisions and heads, project commits,
writer fencing and command replay, resource reservations and settlement,
Evidence metadata/closure/provenance/independence, recovery and migration
bindings, Admission preparations, inactive Attempt envelopes, alerts, and
holds. It also owns an append-only complete Mission-bundle snapshot for every
topology-bearing commit. The current snapshot is the durable source for
authorization and auxiliary meaning used by Mission and Attempt transitions;
its exact row and bundle digests are part of integrity and recovery validation.
Campaign observations and operator views remain deterministic derived
values rather than a second authority store. These records and values are
non-authoritative operational data. They do not copy or supersede claim
verdicts, theorem-DAG edges, Campaign coordination authority, or the canonical
whole-document transaction.

The CAS owns bytes only after digest verification. Physical installation and
metadata commitment are distinct: an interrupted install may leave a safe
`installed_pending_metadata` orphan for store-derived reconciliation, while a
normal read requires the committed closure and a store-issued verified handle.
Backups bind the exact database, required CAS closure, authority vector, schema
and migration history, and reconciliation state. Restored trees remain
verified read-only until a separately authorized, fenced takeover.

All current workspace data is disposable test evidence. The integrated
qualification compares canonical-state bytes, Campaign state, the absence of
any active dispatch-capable row or path, public-delivery counts, and proof-status
projections before and after each run. There is no provider adapter whose
effects could be measured independently in Cards 1-10. The
[exact-commit qualification receipt](Operations/Receipts/Research_Workspace_Cards_1_10_Qualification_2026-08-05.md)
qualifies only this inactive disposable-data scope; no Cards 11 or later live
data root exists.

P11-A through P11-G retain that same data boundary. Mission v3 uses the
existing append-only revision rows; SQLite schema v3 adds only the typed
`resolution_requirement` relation through migration 0003. Requirement
satisfaction, Mission occupancy, and backpressure are derived rather than
stored as a mutable flag or queue. The pinned research-control snapshot is a
store-issued projection, not a second store. Immutable qualification-custody
values carry only digests, opaque attestation references, role/exposure
bindings, excluded horizons, arm seals, and case-barrier metadata; the
qualification controller owns no storage and does not authenticate external or
human custody. Restricted masters remain outside the workspace and CAS.
Complete-route intake reuses ordinary Evidence/CAS plus existing inert task-only
delivery-intent and hold rows.

Card 11's disposable implementation extends that same store through additive
migration 0004. `workspace_metadata.operating_mode` distinguishes the existing
`inactive_foundation` data from the new `pre_cutover_observer` mode, and the
root-digest version records the stronger Card 11 integrity chain. New immutable
tables own genesis/source-quiesced/failure records, the exact activation and
Campaign-observation bindings, and one-use capability consumption. The sole
research mutation is the closed eight-row auxiliary package: one Blob, one
Evidence revision and Blob relation, provenance, independence disclosure,
closure manifest, activation binding, and Campaign observation.

The parent-scope activation-control directory stores append-only `started` and
terminal closeout receipts outside the workspace root so absent, partial,
incomplete, ambiguous, and completed bootstrap states can be distinguished.
One successful disposable generation retains the quiesced source, the complete
bound backup, and the side-by-side `verified_read_only` restore. The atomic
store snapshot and terminal readback bind the permit/grant/lease/source chain,
physical base/parent/root identities, exact pushed commit and source digests,
schema/mode/lifecycle, all record counts, and zero-effect attestations.

The software-only Card 11 cohort additionally uses one external JSONL attempt
journal outside every disposable root. Preregistration create-exclusive writes
the first record, then every start and terminal event is flushed and fsynced as
a module-authenticated hash chain binding the exact cohort, slot, plan, permit,
operation, and root. Failure, interruption, or completion seals the cohort
against another start. Later validation rereads the journal and retained roots
only as point-in-time qualification evidence. The journal supplies no human,
C11-G, C11-H, canonical, coordination, or mathematical-proof authority.

These are disposable operational records, not a live-root registry or a second
mathematical source of truth. The retained C11-G evidence is accepted only for
the disposable zero-effect boundary at exact commit
`0000000000000000000000000000000000000000`; it grants no native assurance or
later authority. C11-H cannot select, resume, publish, or delete any retained
generation.

The implemented C11-H path adds one deterministic parent control
scope, not a selectable root registry. Each operation owns two separately
immutable Math references: `preauthorization-reference.json` records the exact
task-explicit parent, plan, source, root, and opaque task evidence before any
workspace effect; `authorization-reference.json` is written only after the
strict-descendant Workstation capability and Math permit are bound. Started,
readback, and closeout receipts remain distinct. The independent verifier
reopens these records together with exact Git and canonical inputs, the released
lease, live workspace, bound backup, and verified-read-only restore. The sole
operation at exact source `0000000000000000000000000000000000000000`
created those artifacts and closed quiesced. Its one parent and one descendant
capability are terminally consumed and nonreusable. The original outer failure
record remains immutable beside one append-only independent reconciliation
receipt; neither record is an alternate workspace or authority store.

The planned local-human boundary persists one complete Math-owned C11-G parent
envelope, not a derived summary or executable leaf. Its canonical JSON SHA-256
must equal the v2 parent subject before Workstation Control writes the exact
canonical body as the approval artifact. The broker rereads and byte-verifies
that artifact before native display. An immutable terminal checkpoint and
separate monotone revocation record remain Workstation-owned.

The later strict descendant is a distinct closed record binding the parent
request and envelope, exact v1 plan packet, plan digest, source, stable parent
identity, fresh process-attestation identity, operation, expiry, one-child and
zero-retry ceilings, and every no-effect assertion. Capability issuance and
consumption evidence additionally bind that proof digest and the parent
terminal checkpoint. A rejected, expired, revoked, consumed, widened, equal,
or mismatched parent cannot mint or validate a leaf. Failed setup removes
partial request artifacts, while authenticated terminal, revocation, issuance,
consumption, and failed-operation evidence remain retained.

Card 13 A-F add immutable proof-neutral values inside the existing package
boundary; they do not add a database, benchmark ledger, master store, or second
mathematical authority. A frozen configuration and manifest bind the exact
source, profiles, tools/network ceilings, budget, case and arm set, reserve
order, reporting contract, and no-effect assertions. The exact corpus carries
two distinct digests:

- `corpus_content_digest` identifies the configuration-independent canonical
  case/action/material-digest index and immutable reserve order; the
  configuration schema's `corpus_sha256` binds this value; and
- `corpus_digest` identifies the complete corpus instance, including the
  frozen configuration digest. It is preserved separately in arm and Attempt
  collection evidence and is not interchangeable with the content digest.

Case records contain digests and public/synthetic fixture material only. A
historical case keeps separate as-of and later-outcome digests; a blinded case
keeps only opaque restricted-material digests. Worker packets contain one exact
cutoff digest, eligible actions, budget/output/hygiene digests, and denied
network/retrieval settings. They reject master, key, rubric, outcome, locator,
path, URL, secret, and reserved-metadata leakage. Role/exposure plans and arm,
output, disposition, and barrier seals are immutable values rather than a new
queue.

Each integrated C13-F run uses 16 Workstation-owned Attempt identities and
sealed terminal artifact sets. Every set contains one output card and one
worker-evidence artifact whose name, path, SHA-256, and size are reread before
Mathematical Research accepts them. The existing Evidence owner persists three
canonical qualification-seal revisions per arm--preselection, output, and
post-disposition--and one case-barrier revision per case. The resulting 48 arm
references plus eight barrier references are unique, immutable Evidence
references; they are not another qualification ledger.

The canonical Card-13 lifecycle and its transition history are stored inside
the same disposable WorkspaceStore. Existing OPERATOR tables own class-D
diagnostics, A2 alerts, inert task-only delivery intents, holds, and hold
resolutions. Research-control and operator-control snapshots carry the same
project/commit/root/canonical/writer revision vector and are composed only in a
derived task view. Neither snapshot stores proof authority.

The ordinary C13-F harness writes only task-owned disposable Attempt-journal
and fake-provider output data and uses a fake source verifier. The exact-source
target instead verifies the clean pushed Git commit and tree for all 16 Attempts
before accepting those same sealed outputs; it still uses a fake provider. Both
use fake custody documents and synthetic adjudication payloads that are
explicitly unauthenticated. No restricted master, answer key, rubric,
decryption material, external credential, or actual holdout content is stored
in Git, the workspace, CAS, transcript, or fixture. C13-G data does not exist,
and the accepted
[Card-13 A-F receipt](Operations/Receipts/Research_Workspace_Card13_Nonsecret_Qualification_2026-08-08.md)
records only point-in-time digests and safe assertions from disposed disposable
qualification data; it creates no live benchmark or restricted-material store.

The current RH state includes independently audited primary-source records for
the raw de Bruijn--Newman PF5 counterexample, the externally audited
Weyl/Volterra preprint, the KPS Bernstein--Pick implication, and the standard
complete-Bernstein equivalences. It also records Bombieri's primary-source
Weil-functional convention and local-support estimate (Theorems 2 and 12),
Suzuki's canonical finite-horizon Friedrichs operator, proved small-horizon
results, and explicitly conjectural global-limit boundary (Theorems 1.1, 1.3,
1.4, and 1.5; formulas (1.7)-(1.9) and (4.1)-(4.9); Corollary 1.6), including
C-93's source-side bounded-perturbation domains, finite differences, and
threshold strips; Chen--Weth's logarithmic Dirichlet form and domain;
Feulefack--Jarohs--Weth's pure-eigenfunction regularity boundary; and the sharp
bounded-solution boundary theorem of Hernandez-Santamaria--Lopez Rios--Saldana,
including C-94's applicability restrictions. C-95 adds the audited Suzuki
dilation-compression, ground-projection trace, legal-commutator,
continuous-kernel energy-space, and odd-sector source ledgers. C-96 adds the
exact gamma-polar split, strict odd logarithmic reserve, positive Dirichlet
remainder, signed prime-versus-continuum discrepancy ledger, and narrowly
scoped CE-086 mechanisms. C-97 adds the exact cumulative-discrepancy primitive,
non-archimedean screw identification, closed-domain boundary, and prime-power
Lyapunov ledger. C-98 adds the exact accumulated-state reserve and
characteristic-envelope ledgers, Suzuki's weighted-Chebyshev oscillation route
gate, scoped CE-087/CE-088 exclusions, and the finite directed Arb certificate.
The post-C-98 synthesis adds scoped CE-089 against positive-sum closure of
PF-infinity translation kernels, the audited Watson primitive-cycle source
record, and explicit dormant dispositions for the tested complete-limit and
Langevin subbranches. The bounded successor adds conditional C-99, four
primary Lee--Yang and ferromagnetic block-spin source records, and scoped
CE-090. C-99 is a proved composition criterion only; no theta-derived finite
ferromagnet satisfies its hypotheses. CE-090 excludes the exact
uniform-dyadic midpoint family for `N>=2`, preserves the `N=1` single-cosh
exception, and leaves other source models open. The broader branch is dormant
under an explicit nonlinear theta-to-Ising revival trigger. The post-C-99
orthogonal pass adds primary Polya--Schur and eventual-Jensen source records,
the two Baez-Duarte Nyman comparison records, conditional C-100, exact C-101,
rigorous CE-091, and exact CE-092. C-100 owns the adjacent-shift Jensen
backstep only. C-101 owns the finite score-matrix factorization and shifted
congruence only. CE-091 excludes the universal diagonal multiplier premise,
while CE-092 excludes generic positive theta dilation-average preservation.
None excludes a boundary-complete score-retaining theta matrix transport.
C-102 records the two exact fixed-degree boundary completions and scalar
recovery; CE-093 excludes only their canonical universal full-cone stability
uses. C-103 records the exact Biane--Pitman--Yor Brownian-range and
Gamma-series representation of the canonical C-02 law, with the corrected
normalization `R^2 = (pi/2) Sigma_2`. CE-094 records the Arb-certified negative
fourth cumulant and excludes only direct classical infinite-divisibility and
centered Gaussian scale-mixture realizations of that tilted logarithmic
variable. Six primary-source records ground the Brownian/Gamma,
infinite-divisibility, archimedean Weil, semilocal scaling, semilocal Sonin,
and one-prime moment statements. C-104 records the exact normalized `Q=3`,
`S={infinity,2}` Hilbert space, nonunitary Euler-factor range map, native
orthogonal Sonin projection, positive trace-class scaling compression,
norm-convergent inverse path expansion, C-91 sign bridge, and complete defect.
C-105 adds a rational polynomial approximation to the true Sonin projection
with certified operator- and trace-norm error below `6e-23`, the explicit
physical-to-spectral unitary needed by the finite-Gram trace lower bound, the
compact-interior polynomial-filter identity, and an exact legal six-bump test
with complete support, transform-zero, norm, and prime-autocorrelation ledgers.
It supplies no defect sign. No independently frozen continuum finite-Gram span
has a stable supercritical trace margin, so the earlier periodic calculation
remains diagnostic and the semilocal certification subtree is dormant with a
continuum-pilot revival condition. The post-C-105 synthesis adds C-106's exact
critically tilted `BES(3)` path law, cross-swap likelihood ratio,
self-adjoint-unitary sectors, and orbit conditional-expectation projection.
It also adds three distinct scoped gates: CE-095 for `PF4` of the ordinary
coefficient-ratio sequence, CE-096 for the simple-bridge range Lee--Yang
exhaustion, and CE-097 for association/MTP2 of the first raw tilted Gamma
block. Three new primary-source records ground the Pitman--Yor excursion
decomposition and the audited Suzuki canonical-system comparison. No C-22
compression, Hankel sign, or theorem-DAG edge is added.
The post-C-106 discriminator adds C-107's exact weighted matching variance,
the multiplier bridge between the orbit and weighted-unitary projections, and
the source anti-orbit carrier. CE-098 records four literal weighted-swap
mechanism exclusions at exact scope. These records add no C-22 sign; the
broader spatially nonlocal and operator-valued path branch remains dormant and
revivable.
The post-C-107 synthesis extends C-70 with the normalized de Bruijn--Newman
flow and records the primary de Bruijn, Newman, Rodgers--Tao, and
Karlin--McGregor sources. CE-099 excludes only the four named scalar
theta-score Bernstein/Pick coordinates and their stated Stieltjes
consequences. CE-100 excludes only raw backward Hankel monotonicity and one
fixed diagonal endpoint gauge; all other diagonal, non-diagonal, augmented,
cross-degree, and cross-channel heat invariants remain unclassified. The
diffusion and Fredholm screens are dormant no-result dispositions, not
counterexamples.
The affine heat-rigidity follow-up adds C-108 and the D.H.J. Polymath and DLMF
Kummer source records. CE-101 excludes only coherent cutoff-independent
affine-in-index diagonal heat gauges. CE-102 excludes only raw monotonicity of
the normalized coupled Hausdorff block and its exact `m_0^(-2)` scalar repair.
Cutoff-dependent, nonlinear diagonal, non-diagonal, augmented, and broader
cross-channel fields remain unclassified. The new records add no RH-facing
edge.
The post-C-108 non-affine pass adds C-109's exact finite Toeplitz heat ledger,
source-coefficient Bezoutians, and connected-source mixed-coefficient formulas,
together with scoped CE-103. CE-103 excludes only the enumerated scalar
product-ordering, normalized one-Toeplitz orientation, raw or `B_00`-neutral
Bezoutian, and direct uncorrected connected-log coefficient mechanisms. The
normalized orientation family passes
both `N=1` gates for one rational parameter before its rigorous all-parameter
`N=2` failure. Degree-dependent, differently normalized, wider-band,
augmented, cross-degree, cross-channel, and theta-corrected mechanisms remain
unclassified. The selected heat child is dormant with a revival trigger; no
RH-facing edge is added.
The post-C-109 synthesis adds C-110, scoped CE-104, the Polson literature
record, and its target-refinement receipt. C-110 stores the exact reciprocal-
GGC equivalence, the transformed-total-positivity and asymptotic-PF boundaries,
the normalized finite Suzuki Weyl family, and the exact `z=2i` discriminator.
The Weyl limit and scalar limit remain unproved fields of mathematical content,
not promoted conclusions. CE-104 excludes only its two enumerated bridge
mechanisms; cross-component Thorin, theta-specific finite-prefix transport,
and other spectral or source-defined programs remain unclassified. No
RH-facing edge is added.

The post-C-110 discriminator adds C-111, scoped CE-105, the scalar Herglotz
representation source record, and its correction receipt. C-111 stores the
arbitrary-shift even/odd resolvent matrix elements, the exact unit-gap versus
unshifted scalar discrepancy, and the positive normalized Herglotz defect.
CE-105 stores only the generic counterexample to identifying a Weyl target
from oddness, Herglotz positivity, parity interlacing, and `m(i)=i`. No actual
theta-family limit is stored as proved or refuted. The direct C-110 unit-gap
comparison with the unshifted `Xi/Xi'` target is dormant under its explicit
revival condition; the broader spectral program remains unclassified.

The post-C-111 synthesis adds C-112, scoped CE-106, Suzuki's 2020 single-
kernel source record, and its target-refinement receipt. C-112 stores the exact
C-28 dilation, signed ordinary Volterra measure, arithmetic recurrence,
archimedean origin gate, and the target-side equivalence between the
all-epsilon absolute tail ST2 and RH. ST2 is stored only as an unproved source
conclusion inside C-112; its reverse zero/contour proof is classification-only,
not a new DAG edge or source premise. CE-106 stores only the failure of
componentwise triangle and standard fixed-exponential global absolute-`q`
convolution majorants for `0<epsilon<=1/2`. Signed global
cancellation and the complete `K_2` tail remain unclassified.

The post-C-112 pass adds C-113, scoped CE-107, the Johnston--Yang PNT source,
and one target-refinement receipt. C-113 stores the critical cumulative source,
its explicit limiting constant and integrable remainder, the compensated
renewal identity, the separately constructed theta-one boundary half-kernel,
the exact convolution square, and finite-source Plancherel energies. The
uniform energy record is proved only for `c>1/2`; the difficult range is stored
as an unproved candidate, never as a claim conclusion. CE-107 stores only the
first-prime sign obstruction and a generic finite-source-data insufficiency
class. Complete theta arithmetic and UCHE remain unclassified.

Campaign 019 adds C-114 and one campaign-closeout receipt without adding a
counterexample record. C-114 stores the exact weighted horizon evolution,
Bessel jumps, common PNT-remainder normalization, uniform fixed-horizon Bohr
mean, `c=1/2` compact-frequency theorem, complete one-cell comparison, and the
unproved dyadic-shell composition hook. The campaign prediction is stored as
inconclusive with no mathematical inference. Generic diagnostic witnesses and
the one-cell theorem are preserved inside the receipt and claim boundaries,
not converted into a post-hoc permanent exclusion. The active campaign slot is
idle and contains no Campaign 020 data.

The post-C-114 strategic synthesis adds C-115, CE-108, two primary-source
records, and one audit receipt. C-115 stores the exact weighted dyadic-shell
criterion for fixed-parameter UCHE, the automatic far-tail estimate, and the
Rankin--Montgomery--Vaughan moving-core localization. CE-108 excludes only
uniform classical BMOA for the actual source family. It does not classify
UCHE, a derivative-Carleson formulation for the continuum component, or any
weighted or source-specific substitute. The
common-frequency core child and the independently screened direct-Hankel,
Weil/Suzuki, and Weyl/canonical-system programs are dormant under explicit
revival conditions. The campaign slot remained idle and contained no Campaign
020 data; the selected source-acquisition action is recorded below.

The post-C-115 source-acquisition pass adds C-116, CE-109 through CE-111,
seven primary-source records, and one target-refinement receipt. C-116 stores
the exact signed convolution exponential, Cauchy-resolvent Gram, positive
half-line tail decomposition, Hardy-space normal form, and conditional
zero-free-half-plane implication for the C-115 energy. CE-109 excludes only a
full unrestricted coefficient-`l2` log-ratio embedding; CE-110 excludes only
treating the literal positive-horizon convolution exponential as a positive
Levy or QID law (the degenerate `T=0` measure is `delta_0`);
and CE-111 excludes only generic control from input `H^{-1}` norm alone. The
actual theta-source family remains unclassified. Primary-source screens found
no theorem satisfying the common-frequency, direct-Hankel, Weil/Suzuki,
Weyl/canonical-system, Nyman--Beurling, or boundary-hook revival conditions.
Those programs remain dormant rather than false, and no Campaign 020 data is
created.

The post-C-116 target-formation pass adds C-117 through C-119, CE-112 through
CE-116, six source records, and one target-refinement receipt. C-117 stores
the exact Cayley--Laguerre coefficient norm, source coefficients, and row-finite
exponential recurrence. C-118 stores the exact Poisson product, Cox survival,
signed-spin, OU-square, and nested-source martingale lifts. C-119 stores the
finite-at-each-point continuum Bessel shifts, collision-safe prime composition,
critical tilt covariance, singular-inner factor, autocorrelation, and complete
causal energy identity. These claims are representation-local supporting data,
not uniform estimates.

CE-112 through CE-116 store only the literal scalar-accelerant, raw-coefficient,
unrenormalized Lebedev--Milin, factorwise Cauchy-decoupling, and finite-Bessel or
positive-cutoff failures. Their non-exclusions preserve altered, matrix, signed,
renormalized, grouped, nonlocal, operator-valued, and complete infinite
cancellation. Complete monotonicity of the literal continuum exponential is
kept as a duplicate witness under CE-110 rather than a new gate. The analytic
target-formation child and every unmet orthogonal route are dormant, no
Campaign 020 data is created, and no theorem-DAG edge changes.

The post-C-119 strategic-synthesis pass adds C-120, CE-117, one primary-source
record, and one target-refinement receipt. C-120 stores the exact normalization
between Hedenmalm's theta source and the canonical C-52 source, the complete
complex-parameter differential-pencil boundary spectrum, and the conditional
positive-form composition. It does not store or assert a positive form.
CE-117 stores two scoped metric exclusions: scalar local weighted-`L2` pair
symmetry on the full compact core, and closed full-space dilation-invariant
pullback forms containing the theta null vector. Its non-exclusions preserve
nonlocal, non-invariant, matrix, augmented, moving-horizon, and restricted
forms that fail at least one named Class-B hypothesis. The source record supplies provenance for
Hedenmalm's Theorems 3.3.1, 3.3.3, and 4.2.2 and Corollary 4.2.3; it does not
promote the paper's zero-spanned `H_finite` as a legal source premise.

The same receipt records no-qualifier transfer audits for the theta-production
and Fourier/Lee--Yang programs, corrects the non-transfer from CE-081 to every
possible interpolation, and retains CE-089 against only the positive-PF-sum
closure step. One bounded zero-independent metric target-formation experiment
is selected, but no Campaign 020 data is created and no theorem-DAG edge
changes.

The post-C-120 metric target-formation pass adds C-121, CE-118, three
primary-source records, and one target-refinement receipt. C-121 stores the
right-inverse gauge ambiguity, causal Volterra kernel and trace wedge,
orthogonal Green kernel and strict real-mode residual, autocorrelation
coefficient, and canonical positive augmented block. The augmentation is
self-adjoint in source coordinates but retains the universal `(0,-i)` forcing,
so it does not make the C-120 modes eigenvectors.

CE-118 excludes only its pre-promotion-frozen scalar-section, causal-closability,
orthogonal-Green, local-two-state, endpoint-only, and direct-trace completion
classes. Its non-exclusions preserve genuinely nonlocal scalar or matrix
non-section metrics, noncanonical or multicoordinate Green augmentations, new
auxiliary bulk dynamics, singular or restricted domains, C-89 simultaneous or
state-coupled work, other source representations, both Hankel targets, and RH. The new source records
document the exact assumptions in the nearest Krein-pencil, boundary-triple,
and quasi-Hermitian theorems; none supplies the missing theta symmetrizer. The
Hedenmalm and boundary-hook subtrees are dormant under explicit revival
conditions, no Campaign 020 data exists, and no theorem-DAG edge changes.

The post-C-121 strategic-synthesis pass adds C-122, five primary-source
records, and one target-refinement receipt. C-122 stores the exact positive
normalization between the ordinary xi coefficients in arXiv:2607.16795v1 and
the canonical coefficients of `h`, the resulting consecutive-Toeplitz-minor
sign transfer, the fixed-center interpretation of the paper's q-Pascal
comparison semigroup, the exact first centered defect, and its directed
actual-theta `k=1` enclosure. The paper's reported uniform tail theorem is
literature provenance only because its computer-assisted ancillary suite was
not present in the retrieved source package and was not independently rerun.

The same receipt stores the bounded coefficient, spectral, and arithmetic
transfer audit. It leaves every prior exclusion at exact scope, keeps the
boundary-hook, metric, canonical-system, and common-frequency routes dormant,
and selects one bounded serial coefficient-critical-wedge source-cancellation
formation pass. No new counterexample record or Campaign 020 data is created,
and no theorem-DAG edge changes.

The post-C-122 coefficient closeout adds C-123, CE-119, one primary-source
record, and one target-refinement receipt. C-123 stores the exact discrete
third-difference telescope for the actual centered coefficient remainder, its
real Mellin-cumulant and theta-score identities, the odd-square component and
Peano representations, and the interior signature-whitened parity ledger.
CE-119 excludes only the universal scalar implication from Hausdorff complete
monotonicity of `-log q_n` to legal coefficient-minor positivity. The local
scalar and one-step Schur child becomes dormant while the broader coefficient
program stays open. One bounded Nuttall iterated-tail-kernel source-acquisition
pass is selected; no Campaign 020 data is created and no theorem-DAG edge
changes.

The post-C-123 Nuttall source-acquisition pass adds C-124 through C-126,
CE-120 through CE-122, one stronger primary-source record, and one target-
refinement receipt. C-124 stores the exact iterated-tail and ordered-compound
composition, corrected determinant orientation, threshold
`k_L(r,m)=r-1+ceil(m/2)`, and odd-`m` endpoint limit. C-125 stores the strict
order-five reverse-sign-regularity proof for every individual square-indexed
theta component. C-126 stores the complete first tail's positive arithmetic
Laplace density, mixed-jet and endpoint identities, and asymmetric `J_p`
component allocation.

CE-120 excludes only bare-kernel `RR5` and proof architectures requiring its
fifth Wronskian or the corresponding near-diagonal first-tail density to be
pointwise nonnegative. CE-121 excludes only ordinary scalar multiplicative
total-positivity closure of C-126's density. CE-122 excludes only
coefficientwise-positive homogeneous component expansion at the first
two-component fifth-order origin package. At that checkpoint the complete
first-tail `RR5` statement remained open and its mixed complete-local/single-
remote `J_p` inequality became the selected serial target. The following
post-C-126 pass resolves that finite-order target.

The post-C-126 mixed-column pass adds C-127, CE-123, one rigorous checker,
and one audit receipt. C-127 proves the strict asymmetric inequalities
`epsilon_p J_p(x,s)>0` for `2<=p<=5` and `s>=x>=0` by a global gamma-endpoint
reduction, 40,800 directed compact Taylor enclosures, and a complete
first-component-dominance estimate on the far ray. C-126 then sums these
strict signs to the complete first tail, and Nuttall's sufficient criterion
proves `K_1(u,v)=Psi_1(u+v)` is `RR5`. C-124 consequently supplies the
fifth-order coefficient tail nonnegatively. CE-123 excludes only tuplewise-
positive individually labeled local columns inside `J_5`; the aggregate
theorem remains positive. The following post-C-127 pass closes the remaining
strict coefficient boundary.

The post-C-127 coefficient-closure pass adds C-128, CE-124, one rigorous
checker, and one audit receipt. C-128 proves `D(k,5)>0` for every integer
`k>=0`: C-124/C-127 give a strict positive-compound tail for `k>=5`, while
directed complete-theta moment enclosures certify `k=0,...,4`. The exact dual
Jacobi--Trudi identity records the finite boundary structurally without
pretending it supplies positivity by itself. CE-124 shows that the literal
uniform complete-local/single-remote `J_6` extension is false at the actual
remote component `n=2`, while a positive complete origin `W_6` discriminator
leaves signed cross-component cancellation open. The selected serial target
is therefore the explicit sixth-order first-component dominance inequality,
not another local boundary rewrite. This remains finite-order, creates no
Campaign 020 data, and moves no theorem-DAG edge.

The post-C-128 dominance pass adds C-129, one rigorous checker, and one audit
receipt. C-129 proves the selected inequality
`c_1(Q)>sum_(n>=2)|c_n(Q)|` on the full ray `Q>=pi` by combining sharpened
incomplete-gamma endpoints, whole-cell directed Taylor models, an exact
cofactor remote-tail majorant, and a normalized far-ray proof. C-126 then
gives the strict complete sixth Wronskian sign; with C-127's lower signs and
Nuttall's audited criterion, the complete first-tail kernel is `RR6`. CE-124
remains active because its negative individual `n=2` package is dominated,
not reclassified. The next finite target is strict order-six coefficient
closure, beginning with `D(k,6)>0` for `0<=k<=5`. C-129 remains finite-order,
creates no Campaign 020 data, and moves no theorem-DAG edge.

The post-C-129 coefficient-closure pass adds C-130, one rigorous checker, and
one audit receipt. C-124/C-129 give strict `D(k,6)>0` for `k>=6` through the
positive gamma compounds, complete first-tail `RR6`, and a confluent
nonvanishing argument. Directed complete-theta moment enclosures for
`A_0,...,A_10` certify the remaining centers `0<=k<=5` through direct,
expanded-polynomial, and reciprocal-dual determinant routes; an independent
positive-half-line integration with different cutoffs reproduces every sign.
Thus C-130 proves `D(k,6)>0` for every integer `k>=0`. This remains a single
finite coefficient order. The next bounded discriminator is whether C-129's
arithmetic-dominance mechanism survives at the complete seventh Wronskian;
no Campaign 020 data or RH-facing theorem-DAG edge is created.

The post-C-130 dominance pass adds C-131, one rigorous checker, and one audit
receipt. It derives the exact seventh-order complete-local / single-remote
ledger using `S_0,...,S_11`, `P_0,...,P_5`, and `epsilon_7=-1`. A 100-cell
directed Taylor certificate proves strict first-component dominance on
`pi<=Q<=pi+31`; exact `Q^48 u^21` normalization and a complete cofactor-tail
bound prove the same dominance on `Q>=34`. The regions overlap, so C-131
proves the complete seventh Wronskian sign and, through the previously audited
Nuttall interface and lower signs, complete first-tail `RR7`. It creates no
coefficient-order-seven, higher-order, Hankel, Stieltjes, campaign, or
RH-facing DAG data.

The post-C-131 coefficient-closure pass adds C-132, one rigorous checker, and
one audit receipt. C-124/C-131 prove the strict `D(k,7)>0` tail on `k>=7`.
Directed enclosures of exactly `A_0,...,A_12`, with complete left,
omitted-theta, and right tails, prove the seven remaining boundary signs by
direct, expanded-polynomial, and dual Jacobi--Trudi routes. Two independent
positive-half-line integrations and complete 5,040-permutation sums reproduce
every sign. Thus C-132 proves `D(k,7)>0` for every integer `k>=0`. It creates
no order-eight, all-order, Hankel, Stieltjes, campaign, or RH-facing DAG data.

The post-C-132 first-tail transition pass adds C-133, scoped CE-125, one
rigorous checker, and one audit receipt. Its exact order-eight allocation uses
`S_0,...,S_13`, `P_0,...,P_6`, and `epsilon_8=+1`. At `Q=pi`, exact parity and
a complete remote-tail certificate prove strict first-component dominance.
At exact `Q=9/2`, complete local and remote enclosures instead prove the
aggregate eighth Wronskian has the wrong sign. The necessary two-sided
confluent limit therefore proves that the complete first-tail kernel is not
`RR8`. CE-125 excludes only that fixed-first-tail order-eight composition;
`D(k,8)`, the second-tail order-eight sign, and every third-or-later tail
classification remain undetermined. The exact mixed-tail determinant identity
and C-131 already imply all strict `Psi_2` Wronskian signs through order seven.
The next serial data target is therefore the exact two-remote-column allocation
and remaining order-eight sign for the second tail `Psi_2`. No Campaign 020 or
RH-facing DAG data is created.

The post-C-133 synthesis pass adds C-134, scoped CE-126, one rigorous checker,
and one audit receipt. C-134 stores the exact one-column, two-remote, and
ordered double-Phi representations of `W_8[Psi_2]`, including complete
convergence hypotheses. Directed complete-theta and integrated incomplete-
gamma bounds certify the positive target sign at `Q=pi` and exact `Q=9/2`.
CE-126 stores the distinct negative/positive raw-density witnesses and the
opposite-sign labeled-component witnesses; its scope excludes only raw
pointwise or componentwise-positive implementations. The all-`Q` integrated
sign remains an unproved serial target. No Campaign 020 or RH-facing DAG data
is created.

The post-C-134 construction adds C-135, one complete-ray checker, and one audit
receipt. C-135 stores the strict all-`Q` second-tail eighth Wronskian sign, its
finite `RR8` composition, and strict `D(k,8)>0` for `k>=8`. The checker stores
165 compact whole-cell certificates plus a complete overlapping far-ray
certificate with every analytic and theta-tail remainder. It does not store or
infer the eight coefficient-boundary signs, any higher order, either complete
logarithmic Hankel ladder, the Stieltjes bridge, or RH. No counterexample,
Campaign 020, or RH-facing DAG record is added.

The post-C-135 closure adds C-136, one directed boundary checker, and one audit
receipt. C-136 stores strict `D(k,8)>0` for every integer `k>=0`: C-124/C-135
supply `k>=8`, while directed `A_0` through `A_14` moment balls and five exact
determinant routes certify `0<=k<=7`. Two independent source integrations use
different variables, component cutoffs, partitions, and determinant algorithms
and reproduce all eight signs. The record is finite-order only; it does not
store an order-nine sign, an all-order coefficient theorem, either logarithmic
Hankel ladder, the Stieltjes bridge, or RH. No counterexample, Campaign 020, or
RH-facing DAG record is added.

The post-C-136 discriminator adds C-137, scoped CE-127, one directed checker,
and one audit receipt. C-137 stores the exact order-nine sequence
`(T_2,-T_1,S_0,...,S_14)` and complete-source signs showing that
`B(Q)^(-9)W_9[Psi_2](x_Q)` changes sign. CE-127 excludes only the literal
complete-second-tail `K_2 in RR9` continuation. It does not store or infer a
sign for `D(k,9)`, any third-or-later tail, an all-order coefficient theorem,
either logarithmic Hankel ladder, the Stieltjes bridge, or RH. Campaign 020 and
the RH-facing DAG remain unchanged.

The post-C-137 discriminator adds C-138, scoped CE-128, one directed checker,
and one audit receipt. C-138 stores the exact sequence
`(T_3,-T_2,T_1,-S_0,...,-S_13)` and complete-source signs proving that
`B(Q)^(-9)W_9[Psi_3](x_Q)` changes sign. CE-128 excludes only the literal
complete-third-tail `K_3 in RR9` continuation. It does not infer a sign for
`D(k,9)`, the fourth or any later tail, either Hankel ladder, Stieltjes, or RH.

The post-C-138 construction adds C-139, one complete-ray checker, and one audit
receipt. C-139 stores 325 continuous compact cells, the exact 21-monomial far
ledger, all 511 theta-tail determinant perturbations, and the audited analytic
tail-lift composition. It proves `K_4 in RR9` and strict `D(k,9)>0` only for
`k>=10`. At the C-139 checkpoint, the ten boundary centers `0<=k<=9` were
still unproved; the following C-140 paragraph records their closure. Order ten,
all orders, both Hankel ladders, the Stieltjes bridge, and RH remain unproved.
No new counterexample, Campaign 020, or RH-facing DAG edge is added by C-139.

The post-C-139 construction adds C-140, two independent complete-source
boundary checkers, and one audit receipt. The primary checker stores the
byte-exact exhaustive order-nine determinant ledgers and proves all ten
zero-padded signs through five mutually checked Arb routes. The independent
checker rederives the source bounds from the positive-`u` theta formula and
also checks the hardest center with the complete `362880`-term Leibniz sum.
Together with C-139's disjoint `k>=10` tail, C-140 proves
`D(k,9)>0` for every integer `k>=0`. This is order-nine closure only: order
ten, induction, an all-order coefficient theorem, both logarithmic Hankel
ladders, the Stieltjes bridge, and RH remain unproved. No new counterexample,
Campaign 020, or RH-facing DAG edge is added.

The post-C-140 strategic synthesis adds C-141, scoped CE-129/CE-130, one exact
symbolic checker, and one audit receipt. C-141 stores the exact component-tail
normal form, half-log theta translation, normalized Volterra recurrence, and
the universal fixed-`(r,m)` shifted-Touchard far asymptotic. It proves only
that every fixed depth has the correct eventual Wronskian sign; it stores no
global `RR_r`, critical-depth formula, order-ten sign, or all-order coefficient
theorem. CE-129 excludes generic fractional-semigroup order raising, while
CE-130 excludes source-free Dodgson order raising; both retain explicit
theta-specific non-exclusions. The surviving distributional identity
`<I_s,Psi_m>=Psi_(m+s)` is recorded only as a serial target-formation
interface. Campaign 020 and the RH-facing DAG remain unchanged.

The post-C-141 pass adds C-142, scoped CE-131, one exact checker, and one audit
receipt. C-142 stores the entire Riemann--Liouville distribution family, safe
full-orthant exterior pairing, classical one-simplex mixed-tail identity,
exact zero padding, and forced-zero quotient ledger. CE-131 stores two
complete-source directed actual-theta witnesses excluding pointwise classical-
integrand positivity and uniform favorable signed-order orientation only. The
coefficient program and bare aggregate `P0/P1` Gram request are dormant rather
than false, with explicit revival conditions.

The post-C-142 source audit adds C-143, scoped CE-132, one directed-Arb
checker, one audit receipt, and the primary CNV source record. C-143 stores the
corrected Gate A zero-free saddle disk, uniform factorization, all-degree
coefficient bound, and exact CNV normalization. CE-132 excludes only the
paper's tube lemma under its unrestricted printed hypotheses; every operative
Gate A tube satisfies the repaired first-sector and geometric-ratio conditions.
The advertised author certificate suite remains absent, but the promoted
statement rests on the project's independent reconstruction. Gate B, Gate C,
the full cubic wedge, the critical coefficient prefix, both Hankel ladders,
the Stieltjes bridge, and RH remain unproved. At that checkpoint canonical
state contained 144 claims, 132 counterexample records, 109 audit receipts,
89 source records, and
five unchanged theorem-DAG edges. No Campaign 020 data was created; the next
bounded data-producing action at that checkpoint was the Gate B source audit.

The post-C-143 source audit adds C-144, one exact symbolic checker, and one
audit receipt without adding a counterexample or source record. C-144 stores
the fixed-center small-generator and all-degree polynomial-response theorem;
its q-Pascal factorization, auxiliary dilation, and bare whitening are merged
with C-122/C-123 as duplicate algebra. The source proof's endpoint equality is
corrected to an inequality while its constants remain valid. Gate C, the full
cubic wedge, the critical coefficient prefix, both Hankel ladders, the
Stieltjes bridge, and RH remain unproved. Canonical state now contains 145
claims, 132 counterexample records, 110 audit receipts, 89 source records, and
five unchanged theorem-DAG edges. No Campaign 020 data is created; the next
bounded data-producing action is the Gate C source audit.

The post-C-144 source audit adds corrected C-145, scoped CE-133, one exact
checker, and one audit receipt without adding a source record. C-145 stores
strict `D_(r,k)>0` for every `r>=2` and `k>=10^18 r^3`; CE-133 excludes only
the under-scoped centered-expansion and response-calculus readings. The
corrected wedge, diagonal orientation, directed nonlinear envelope, and sign
assembly are independently reconstructed. The complementary critical cone,
both Hankel ladders, the Stieltjes bridge, and RH remain unproved. At that
checkpoint canonical state contained 146 claims, 133 counterexample records,
111 audit receipts,
89 source records, and five unchanged theorem-DAG edges. No Campaign 020 data
is created; the next bounded data-producing action is critical-cone strategic
synthesis.

The post-C-145 strategic synthesis adds C-146, scoped CE-134 and CE-135, one
exact directed checker, and one audit receipt without adding a source record.
C-146 stores a correct conditional Hermite--Genocchi composition but has
`conditional_only` chain status because CE-135 certifies an actual-theta
negative point at `r=5,k=3,y=3`. CE-134 separately stores the exact generic
curvature-plus-far-tail counterexample. Neither record decides a weighted
Hermite--Genocchi average or an actual xi determinant. At that checkpoint
canonical state contained 147 claims, 135 counterexample records, 112 audit
receipts, 89 source records, and five unchanged theorem-DAG edges. No Campaign
020 data was created; the next bounded data-producing action at that checkpoint
was the diagonal integer-tail discriminator `-W_10[Psi_6](x)>0` for `x>=0`.

The post-C-146 construction adds C-147, one exact complete-ray checker, and
one audit receipt without adding a counterexample or source record. C-147
stores the complete sixth-tail tenth-Wronskian sign, `K_6 in RR10`, strict
`D(k,10)>0` for `k>=12`, and the elementary zero-padded sign
`D(0,10)=A_0^10>0`. It also stores the exact non-inference that `k=1,...,11`,
every higher order, both Hankel ladders, Stieltjes, and RH remain open. The
all-depth diagonal law is attention-paused with a uniform-theorem-plus-prefix
revival trigger; no false or counterexample record is created. Canonical state
now contains 148 claims, 135 counterexample records, 113 audit receipts, 89
source records, and five unchanged theorem-DAG edges. No Campaign 020 data is
created; the next bounded data-producing action is target formation for the
joint large-`(r,k)` saddle structure in C-142's complete ordered-simplex
identity.

The post-C-147 strategic synthesis adds C-148, scoped CE-136, one exact and
directed checker, and one audit receipt without adding a source record. C-148
stores the balanced two-simplex C-142 representation, its exact `J/B` theta
transmutation, all-order strict `J`-alternant positivity on the explicit open
chamber, and a positive pure first-component reserve. CE-136 stores the
directed actual-theta obstruction to global complete-`B` reverse sign through
order eight; it does not constrain localized or integrated domination. The
uniform reserve-dominance asymptotic is stored in canonical state and the
receipt only as an unproved prospective target, not as a promoted theorem.
Canonical state now contains 149
claims, 136 counterexample records, 114 audit receipts, 89 source records, and
five unchanged theorem-DAG edges. No Campaign 020 data is created; the next
bounded data-producing action is a collision-normalized uniform estimate of
the mixed-component and outside-chamber errors against the positive reserve in
the slab `2r<=k<=3r` as `r` tends to infinity.

The source set also retains the
exact ball-arithmetic interfaces used by CE-081. A
literature or software record supplies provenance only; it does not promote a
theorem, computation, or proof status without a separate claim and receipt
audit.

Schema version 2 makes exclusions and attention state explicit. Counterexamples
carry kind, exact scope, evidence basis, route effect, non-exclusions, and a
revival trigger where paused. False claims carry a structured refutation.
Campaign closeout receipts store scoped route dispositions separately from
mathematical verdicts.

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
