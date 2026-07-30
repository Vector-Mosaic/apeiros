[Private operational or separate-project material omitted.]

# Mathematical Research Architecture

## Navigation

- `docs/systems/mathematical_research/INDEX.md` — Routes readers to the canonical system docs and implementation.
- `docs/north_star/Project_Charter_Mathematical_Research.md` — The charter sets purpose, non-goals, and epistemic invariants.
- `systems/mathematical_research/system.manifest.json`; `systems/mathematical_research/projects/riemann_hypothesis/research_state.json`; `systems/mathematical_research/packages/research_core/` — Tracked manifests, state, and code establish what exists now.
- `docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md` — The stable slot owns one current lane portfolio or an explicit idle boundary without owning mathematical verdicts.
- `docs/systems/mathematical_research/Status.md`; `docs/systems/mathematical_research/Behavior.md` — Status and behavior distinguish current implementation from target design.
- `docs/systems/mathematical_research/Contracts.md`; `docs/systems/mathematical_research/Data.md`; `systems/mathematical_research/contracts/schemas/research_state.schema.json` — Contracts and schema constrain the state plane.
- `docs/systems/mathematical_research/Testing.md`; `systems/mathematical_research/verification.manifest.json` — Verification targets test structural and epistemic invariants.

## Purpose and scope

The system makes theorem research durable without confusing recorded work with
proved mathematics. Its architecture separates authority, structured state,
campaign coordination, validation, reproducible diagnostics, and disposable
provenance artifacts.

## Target architecture

1. **Intent and doctrine plane** - the charter, architecture, and research
   protocol define ownership and epistemic rules.
2. **Canonical state plane** - one versioned project document contains stable
   IDs for definitions, obligations, DAG nodes/edges, claims,
   counterexamples, sources, and audit receipts.
3. **Campaign coordination plane** - one Campaign Contract v4 slot contains
   either an active packet or an explicit idle boundary. An active packet
   freezes the canonical baseline, declares discovery or construction posture,
   names the exact branch being tested, classifies prior evidence, freezes
   prospective predictions and route-decision semantics, decomposes the sole
   target into bounded method lanes, assigns isolated artifact outputs, and
   defines research/review/closeout gates. Discovery may begin from a frozen
   candidate-formation acceptance contract before one theorem statement has
   survived, provided every source-construction lane names a distinct source
   mechanism and every lane names an exact role, non-overlap boundary, smallest
   discriminator, and finite budget.
   Construction uses this same plane and adds an audited finite lemma ladder
   rather than a parallel program. Idle contains no branch, lanes, or dispatch
   authority.
4. **Validation plane** - a standard-library package checks shape,
   cross-references, sole-gap/target invariants, prohibited proof inputs, and
   proof-strength restrictions, plus the campaign's hash, authority, path,
   evidence-transfer, prediction, lane-input, and closeout boundaries.
5. **Diagnostic plane** - pinned exact symbolic and high-precision numerical
   checks reproduce bounded calculations. They cannot update claim verdicts.
6. **Artifact plane** - raw bundles, model drafts, environments, logs, and
   generated output stay under ignored artifact roots and are referenced by
   cryptographic hashes only.

The state document is transactional: related changes to a claim, dependency,
source, or counterexample land together and are validated together. Long-form
docs explain system-wide current truth; they do not duplicate every claim.

## Boundary decisions

- The system slug is general because the durable job is mathematical research,
  but only `riemann_hypothesis` is implemented.
- No generic proof engine, automated prover, or cross-project framework is
  claimed. Reusable code is limited to state validation.
- Existing `local_proof` packages remain code/security proof harnesses and are
  not wrapped or shared.
- Native subagents specialize the repo's existing investigation and verification
  archetypes. The campaign packet is not another orchestrator or runner.
- Discovery portfolios keep functional evidence coverage stable while allowing
  mathematical methods to change between frozen waves. The default
  candidate-formation coverage is two genuinely distinct source-construction
  lanes, one analytic-legality/both-channel composition lane, and one
  adversarial falsification lane. This is a default portfolio, not four
  permanent method names or a requirement to fill an unproductive lane.
- Lane retention, replacement, addition, merge, and removal occur only during
  serial synthesis under the frozen transition rules. Workers cannot change
  their own assignment, recruit a competing branch, or treat agreement as
  evidence.
- Evidence transfer is campaign-relative. Canonical claims and counterexamples
  continue to own their mathematical meaning; the campaign packet records only
  whether and why they are mandatory, suggestive, inapplicable, or
  non-inferential for the current branch.
- The three research-context shelves are derived views, not another ledger:
  baseline and mandatory inputs are loaded, suggestive material is explicitly
  non-probative, and inapplicable or no-inference material stays searchable but
  outside default lane context.
- Branch IDs are stable semantic route identifiers reused across campaigns only
  when the exact objects and hypotheses match. They remain packet metadata, not
  canonical theorem identities or a second branch registry.
- Repo Reader or Protocol Runner may later consume or execute a frozen lane by
  reference, but they do not own statements, verdicts, proof propagation, or a
  translated campaign copy.

## Invariants

- Exactly one first dependency gap and one immediate target are active per
  research state.
- Exactly one active RH campaign packet may coordinate methods beneath that
  target; lanes never become competing canonical targets.
- Frozen/running campaign revisions are immutable inputs. Workers write only to
  unique ignored artifact paths and cannot promote mathematical truth.
- A candidate-formation campaign may start from one exact acceptance contract
  even when no theorem candidate has survived. The contract must name the
  common objects, source-provenance requirement, composition obligations,
  smallest falsifiers, finite budgets, and the outcome-driven lane transition
  table.
- Successor waves are permitted only when serial synthesis identifies a
  materially distinct source input, representation, composition hook, or
  falsifier. Repeating a coordinate rewrite or an unchanged failed search is
  not a successor.
- A campaign transfer judgment requires an exact object/hypothesis basis.
  Coordinate reformulations are not independent evidence, and structural
  analogy alone may be used only as a suggestive test source.
- Prospective campaign predictions must name a decisive discriminator plus
  confirming, disconfirming, and inconclusive outcomes. They never alter a
  proof verdict automatically.
- Honest forgetting is context routing only. No transfer role may delete,
  deactivate, or conceal an applicable permanent counterexample.
- Mathematical truth, route attention, and campaign productivity are separate
  dimensions. Invalid derivations and bounded no-results cannot create a false
  verdict or an exclusion.
- A paused branch is dormant and mathematically open. It carries a concrete
  revival trigger; it is never consumed as negative mathematical evidence.
- An active exclusion identifies an exact statement or predefined mechanism
  class, a witness or quantified proof, explicit scope, and neighboring methods
  it does not exclude.
- Blocking verdicts cannot be marked usable in the RH-facing chain.
- Both `B0` and `B1` remain active obligations until a general proof is audited.
- Finite certificates and numerical observations require an explicit
  all-order exclusion.
- Candidate bridges must state how they reach the Stieltjes target, directly or
  through both Hankel obligations.
- Source hashes and all semantic references are deterministic and validated.
- Network access is never required to validate canonical local state.

## Current implementation delta

As of 2026-07-15, all six planes have an initial tracked implementation for the
RH project. The first fifteen native campaigns were frozen and dispatched,
independently synthesized, and closed into canonical claims, gates, and
tracked receipts. Campaigns 016 and 017 instead completed unfrozen serial
target-refinement passes; their independent promotion audits were not
exploratory lane dispatches. Campaign 004 was the first complete Campaign Contract v2
exercise; Campaign 005 then exercised a two-wave dependency sequence in which
Lane A first fixed the common causal source, the packet was revised and frozen,
and three independent downstream lanes were dispatched only against that
audited result. The closeout promoted C-28, C-29, and CE-024 while leaving its
finite-measure prediction inconclusive and the RH-facing DAG unchanged.

Campaign 006 then confirmed its local prediction after two independent
existence routes, analytic review, dependency audit, dedicated falsification,
and two promotion audits. C-30 owns the unique finite `q=1` solution only on
the half-open zero-prime interval; CE-025 excludes only the forced ordinary
logarithmic TV series. The independent dependency audit required atom-level
activation and no-certified-implication wording before promotion, exercising
the campaign's correction loop rather than treating reviewer agreement as
authority.

Campaign 007 then confirmed its L1_loc,+ prediction through blind
rederivation, analytic-legality review, dependency audit, dedicated
falsification, and two promotion audits. C-31 owns the unique compatible real
causal solution through every finite arithmetic horizon and regularizes every
locally finite causal signed-Radon solution to the same atomless density.
CE-026 excludes only the ordinary fixed-rate bounded-operator implementation;
global total variation and the C-28 every-rate weighted class remain open.

Campaign 008 then tested finite versus infinite global variation through four
independent method classes. Neither outcome survived. Its closeout promoted an
exact dual gateway and theta-weight bridge, prime-deletion persistence with an
explicit changing-background blocker, a direct unweighted balance, and four
narrow globalization exclusions. This exercised the contract's honest
inconclusive outcome: exact reusable knowledge was promoted without
manufacturing a directional TV verdict.

Campaign 009 then resolved the current-window part of the prime-deleted
comparison exactly. Its signed feedback has a prime-uniform inverse, while the
arithmetic delays have multiplicative geometry, a two-sided deleted-prime gap,
and polynomial coefficient mass for every fixed per-letter amplification. The
complete signed historical forcing remains uncontrolled. Three absolute or
componentwise implementations were excluded at narrow scope, and an invalid
commutation of the local resolvent through translated history was rejected
before promotion. No theorem-DAG edge moved.

Before Campaign 010 freeze, the campaign and canonical-state contracts were
hardened in place to separate truth from attention, add discovery/construction
posture, make pause reversible through objective triggers, and require
proof-carrying scoped exclusions and structured closeout dispositions. This is
an evolution of the existing planes, not a new runner, ledger, schema authority,
or orchestration path.

Campaign 010 then closed the qualitative off-interface question without
overstating the quantitative result. C-35 proves that the distance-weighted
essential supremum `C(T)` is finite on every fixed finite horizon uniformly
over deleted primes, but supplies no exponential growth law. C-36 records the
exact signed continuous-resolvent finite-word skeleton, interface geometry,
and conditional composition hook. CE-029 excludes only two declared scalar
recurrence implications. No RH-facing theorem-DAG edge moved.

Campaign 011 then tested that gap-scaled carry literally. Every individual
frozen homogeneous continuation exists and is bounded, but CE-030 proves that
the universal `1+K Delta` all-history estimate is false. The exact proposition
is excluded while the broader redesigned-carry search is merely dormant.
Independently, C-38 promotes all-depth graph legality, exact function-valued
product packages, and a finite multiplicative-phase reduction. Its all-one
phase is the canonical deleted solution, so an exponential phase-family bound
would imply exponential `C(T)` without the failed carry. No such bound and no
RH-facing edge were proved.

Campaign 012 then proved the positive side of its empty-package discriminator.
C-39 gives a universal exponential bound for the exact base package after the
initial source-sign and local-boundedness gaps were corrected and independently
reaudited. C-40 records the compatible fixed-weight phase equation,
maximizing-phase calculus, and dual-energy reductions; C-41 records the exact
sigma-two divisor energy and its conditional full-space boundary. CE-031
excludes only the constant-one pointwise diagonal collision closure at the
first exact product collision. The sigma-two energy and negative dual-energy
subbranches are paused with objective revival triggers, not declared false.
No RH-facing edge moved.

Campaign 013 then reduced strict feedback to the attained maximizing-phase
base-exposure score. C-42 records the exact Haar deficit, norm-directional,
radial Schur, and collision boundaries and proves that the strictly weaker
eventual profile `beta(T)>=c exp(-rho T)` already yields exponential phase
growth with exponent loss `eta_*+rho`. Uniform strict feedback was superseded
as the active target, not declared false; no new counterexample gate or
RH-facing edge was created.

Campaign 014 then tested that eventual profile through four independent method
lanes. Neither the profile nor its literal negation was proved, so the
prediction is inconclusive. C-43 nevertheless promotes exact finite source-difference,
Fejer-energy, radial reconstruction, and complex graph-face normal forms. They
replace an unspecified exposure search with named source objects but prove no
strict energy gap, exponential phase growth, or Hankel sign. No new
counterexample gate or RH-facing edge was created. Radial-only, graph-face-
only, and literal-negative sidecars are paused with objective revival triggers,
not declared false.

Campaign 015 then found a source-specific bypass of the unresolved exposure
profile. C-44 proves one uniform exponential graph bound for every compatible
complex phase orbit and therefore closes the audited chain through exponential
`M`, `(EG)`, `(IR)`, `(N)`, and infinite total variation of the exact C-31
solution. The C-42/C-43 exposure normal forms remain valid but are superseded
as the active phase-growth route, not declared false. The independent
dependency audit found no composition from this source-growth theorem to
either Hankel channel, so no RH-facing edge moved.

Campaign 016 consolidated the complete residual pair into C-45's signed
full-line parity lift and cross-Hankel normal form. CE-032 excludes only a
pointwise-finite nonnegative Borel mixture of single contiguous interval
features for that complete kernel. No qualifying theta-source identity
survived the serial gate, so no prediction was formed and no packet was frozen
or dispatched. The local factorization refinement branch is paused with a
revival trigger, not declared false, and no RH-facing edge moved.

Campaign 017 then promoted C-46: the complete product-lattice amplitude, its
integrable coupled-origin singularity, and a legal finite-source-horizon
Poisson reconstruction. The transform acts separately on the two lattice
variables, so it is existing C-24 Jacobi content rather than a new coupled
source identity; it supplies neither parity sign. The factorwise product-
Poisson branch is paused with an exact revival trigger, not declared false,
and no packet was frozen or dispatched.

The bounded post-Campaign-017 certificate refinement then diagonalized C-45's
cross-Gram form into an exact compact-core difference of two half-line
energies. A contraction between those half-steps is exactly equivalent to the
unresolved residual sign, and the individual half-step maps are not bounded on
the completed weighted space. CE-033 separately excludes the natural
symmetric reverse-supercharge made from the current C-21 multiplier: `V_0x^2`
is not in `Dom(M^*)`. Folded total positivity survived only as a dormant clue;
its exact two-by-two Andreief formula is signed and supplies no theta-derived
determinant mechanism. No packet was frozen or dispatched.

The next uncampaigned spectral and transport refinement promoted two further
coordinate systems without mistaking either for the missing sign. C-47 is the
exact continuous Fourier Bezoutian for the full C-45 form; its even and odd
spectral folds are precisely `4B0` and `alpha beta B1`. Its de Branges,
Hermite--Biehler, and inner-scattering positivity conditions are equivalent to
T-001/RH, so they are discriminators rather than source premises. C-48 is an
exact midpoint transport and pointwise-positive theta-score lens formula, but
CE-035 proves that its raw finite horizons are not parity-positive increments.
CE-034 separately excludes positive treatment of the natural integer and
half-integer Jacobi parity cosets, and CE-036 excludes PF5 only for the raw
translation kernel. CE-037 excludes only the generic lift from pointwise
multiplier contraction, positive trace-null fibers, Euler orthogonality, and
one successful stress parameter to compressed or uniform Weyl positivity.
Cross-coset, cross-horizon, theta-specific range, restricted-scattering, and
other globally coupled mechanisms remain open.

The subsequent uncampaigned bridge audit promoted C-49. After freezing one
no-`2pi` Fourier/Weyl convention, it derives the complete omega-zero coordinate
kernel, its exact C-45 dilation and unitary parity folds, and the two primitive
signed-source forms on `C_c^infinity(0,infinity)`. The identity extends through
the anchored Sobolev pullback space `V_0={F:F(0)=0,F' in L2}`. Every boundary
term and reflected mixed-derivative sign is explicit, the same-sign Volterra
formula carries the previously missing factor `1/8`, and independent finite
analytic-basis matrices converge to zero discrepancy in both parity sectors.
C-49 is still a target-equivalent representation: it proves neither sign. It
also does not identify the companion archive's separately declared quotient
domain, trace range, or form; that transport remains an analytic gap.

The next uncampaigned certificate-boundary pass promoted C-50, CE-038, and
CE-039.
C-50 integrates the corrected source derivative exactly into one two-sheet
tail block whose parity eigenblocks are `4H_even` and `4H_odd`. The even block
cancels the common source-boundary rank one, while the odd block retains
`-2 Phi_F tensor Phi_F`. It also proves that both compact parity output ranges
have normalized imbalance tending to zero, so a valid range theorem cannot
carry a uniform positive output gap. CE-038 uses the actual theta source to
exclude every construction that keeps each C-45 output position or C-49 ray
independent and only rotates or subdivides theta-index/half-step features
before integrating local squares. CE-039 separately excludes a uniform
positive output-energy gap on either compact parity range. Cross-ray transport
and explicit boundary corrections remain open. Universal one-sided exponential-tilt monotonicity in
even one parity forces vertical Fourier-modulus monotonicity and real zeros of
`Theta`, hence RH through C-47; it is target-plus rather than an admissible
intermediate premise.

The following uncampaigned cross-ray pass promoted C-51, C-52, CE-040, and
CE-041. C-51 rewrites the two C-50 rays as one tail functional evaluated at
interchanged horizon and separation variables, then derives a boundary-neutral
Volterra derivative form. The source boundary cancels exactly in both
parities, while the natural two-state matrices have one positive and one
negative direction. C-52 decomposes the complete source by dyadic valuation
using the exact plus-`log 2` shift and polarizes the full C-50 block across all
scales. CE-040 excludes only nonzero bounded positive full-line stationary
summands; CE-041 excludes only a fixed homogeneous positive reserve in the
natural dyadic Jacobi modulation. Neither gate reaches nonstationary range
identities, moving cutoffs, signed telescoping, or ray-dependent theta
relations.

The next uncampaigned pass promoted C-53, C-54, and CE-042. C-53 proves that
the causal C-51 convolution graph, after normalized parity reconstruction, is
the entire relevant parity sector; Hardy support, the division-free graph, and
an existential contraction are therefore
target-equivalent coordinates rather than smaller range restrictions. C-54
finds a genuinely nonstationary dyadic boundary mechanism: the causal
resolvent has a positive initial-cell defect, the critical theta coefficient
makes its cross-horizon Hankel term an exact square, and the scaled derivative
connection has margin `1-sqrt(2)log 2`. The complete connection remains an
anticommutator with additional Toeplitz and reflected-Hankel terms, so the
standalone block gives neither parity sign.

The following composition pass promoted C-55, CE-043, and CE-044 and widened
CE-042. C-55 expands the complete C-54 substitution into exactly twenty
ordered monomials and gives the exact scalar Bezoutian Leibniz split. No raw
positive defect congruence appears. CE-043 excludes only a source-blind
positive completion on an admissible surrogate class containing its displayed
witnesses; neither witness is the actual theta source. CE-044 proves that the two literal
scalar Leibniz packages are not separately positive for the actual theta
source: the odd-index package has a negative even-fold origin diagonal, while
the dyadic package cancels it in the complete diagonal. CE-042 now excludes
every predetermined strictly positive level-dependent scalar outward schedule
for the unchanged complete even form. These are cancellation requirements,
not counterexamples to either complete parity sign.

The following odd-Jacobi reflection pass widened C-52, CE-015, and CE-043
without creating duplicate ids. Direct mod-two Poisson summation gives the
exact alternating-character transform of the odd-index source, including
annihilation of the dual zero mode. At aggregate-source level it reduces
identically to C-52's dyadic split plus full-source evenness. Its all-pass
derivative involution, positive pointwise metric, q-Toeplitz defects, and
boundary-corrected adjoint identities are therefore generic. The widened
CE-043 real-even symbol with `0<a<1` satisfies the entire package while both
parity operators have strict negative first-cell sectors; smoothing gives a
positive even Schwartz inverse source. This excludes only an aggregate
reflection-only completion on a class containing that witness, not the actual
odd-square theta arithmetic.

The following component-lift pass promoted C-56, CE-045, and CE-046 and
widened CE-017/CE-018. C-56 proves that the complete physical C-50 kernels
have an order-independent, absolutely `L1`-convergent odd-square component
polarization on the compact primitive core. It also gives a common symmetric-
horizon regularization of the complete C-55 operators with two mandatory
boundary cells. CE-045 separates this legal construction from the raw
unregularized componentwise Fourier--Hankel series, which diverges. CE-046
proves that one universal pair profile keyed only by the sum or only by the
absolute difference of squares loses the complementary separation dependence;
complete representation-class sums retaining their internal profiles remain
open. Widened CE-017/CE-018 show
that diagonal and escaping odd-tower packages are still eventually negative
on the `Q=x` gate. Thus the new lift is an exact accounting surface, not a
packagewise Gram theorem.

The following anisotropic-allocation pass promoted C-57, CE-047, and CE-048
and widened CE-021. C-57 applies an exact sixth-order hyperbolic differential
operator to the complete positive-index `(S,Delta)` component profile and
gives its all-moment and Hecke--Bessel shell expansions with the four lattice
axes removed. The result composes exactly into both C-51 parity ledgers but
has a sign-changing wave factor. Widened CE-021 uses exact singleton
square-sum and absolute-difference classes to exclude requiring every full
representation class to be PSD separately. CE-047 proves that the first
positive full-lattice quartic cumulant is supported partly by forbidden axes
and becomes negative after the C-56 source gate. CE-048 proves that actual
component profiles occupy both sides of the wave cone, excluding a fixed
local differential Gram or componentwise spacelike-range repair. These gates
leave an explicit global theta allocation, signed nonlocal cross-class
transport, or equivalent aggregate class-coupled identity logically open but
without a current source-defined formula.

The Green-boundary pass then promoted C-58 and scoped CE-049. C-58 applies
the exact C-57 fourth-order preconditioner before the wave operator, constructs
the multiplier-`u` Green current, retains both reflected sheets, and proves
that the complete C-51 parity kernels are mixed derivatives of one explicit
light-cone companion. The two smooth source traces cancel the odd rank-one
term exactly; the primitive-core companion trace
`(partial_R-partial_r)P_sigma(R,R)` also vanishes. Positivity
of the resulting symmetrized companion is therefore equivalent to the
unresolved parity sign, not a new positive theorem. CE-049 excludes only the
canonical bare current, standard homogeneous-wave Dirichlet-to-Neumann map,
zero-incoming retarded inverse on the unrestricted forcing core,
standard smooth aggregate `U_B(u,0)` symmetry-axis flux, and wrong-degree
squared aggregate field. It does
not exclude a theta-specific corrected current, range restriction, or
cross-sheet transport.

There is currently no active numbered campaign. The complete C-57 arithmetic
shell audit found no explicit global allocation, signed cross-class correction,
or equivalent aggregate class-coupled identity, so that subtree is dormant
rather than false. Its exact revival trigger permits any of those theta-derived
mechanisms with an exact composition in both parities, C-56 absolute
convergence, and the common-horizon two-cell boundary ledger; a signed
transport must additionally prove its zero-sum correction law.

The bounded curvature pass promotes C-59 and C-60 around the term the complete
boundary ledger leaves uncontrolled: the cross-horizon curvature
`mathcal_M_BB` in the two C-58 parity combinations. C-59 gives
the complete reflected characteristic transport, but its actual-theta source
changes sign; its whole-line Fourier transform is exactly the C-47 Bezoutian,
so an ordinary spectral reformulation is target-equivalent. C-60 gives the
exact minimum-dyadic-valuation evolution, but its unweighted connection is
mandatory, sheet exchange and horizon translation do not commute, and CE-050
excludes raw sign-definite characteristic, base-stratum, two-feature local-
Gram packages.

Campaign 018 closed the selected finite-horizon discovery branch without
assuming its missing transfer. C-61 gives the complete one-step regulated
C-55 ledger induced by `g_N=(I-2^(-1/2)T_(log 2))Phi_N`; C-62 gives the
component/valuation reconstruction, both faces and corner, and licensed limit
order; and C-63 gives the fixed-horizon dyadic moment-state telescope. CE-051
excludes literal raw cell-mass zero-sum, while CE-052 excludes interpreting the
lone ordered non-self-adjoint connection factor as the symmetric physical
C-60 connection.

Post-campaign pair refinement resolves the pair-level definitions. C-64 gives
the canonical literal non-even physical pair, its
sorted `M,-m` reflected sheet, and the exact local defect between that pair and
the C-56 aggregate allocation. C-65 gives the canonical Hermitian C-63
polarization and writes its mismatch with the physical pair as the mixed
derivative of one explicit nonlocal ray-orientation defect. Widened CE-052
excludes the ordered or isolated adjoint-averaged shear as the entire physical
connection; CE-053 excludes only the audited termwise adjoint, reflection,
evenization, and unsorted-Hankel repairs.

The N=1, K=1 grouped refinement closes that accounting transfer as C-66. The
complete inverse-filter lifts of all nine C-61 blocks reconstruct `Phi_N`; the
Hermitian C-55 group equals C-64's sorted physical primitive weakly for the
sharp cutoff; the C-62 faces, corner, both sheets, moment shear, and legal
component/valuation/horizon order all survive. CE-054 proves that orientation
does not cancel inside the one-step base before its actual shifted tail is
restored. C-66's complete cancellation is reconstruction plus evenness, not a
positive remainder or parity sign.

The post-C-66 range refinement adds C-67's complete two-sheet derivative
state, exact Krein difference of squares, positive theta-pair Euler covariance
matrices, and full-line unitary scattering normal form. These representations
locate the sign loss but do not repair it: ordinary shift-shear contraction is
indefinite in the parity metric, the remaining C-57 source factors require
cross-index cancellation, and positive-ray compression retains a mandatory
Hankel defect. CE-055 then gives directed-interval negative `N=1` two-point
minors in both channels. Raw finite-horizon PSD, Gram, positive-compression,
and contractive-range-graph architectures are therefore excluded, while the
complete horizon limit remains open.

The limit-first C-22 refinement adds C-68's exact radial-projection,
source-pair-injectivity, and bilateral-Laplace/Loewner normal forms. CE-056
excludes every nontrivial positive conditional-iid source recoupling that
retains the unchanged pair transform and reproduces both complete kernels.
CE-057 excludes a common-feature positive survival/attenuation relation from
`j_0` to `j_1` by an interval-certified negative `A+C` polynomial witness.
The complete Loewner pair becomes a Gram only after supplying the missing
Stieltjes measure, so it is a target-equivalent normal form rather than a sign
proof. Non-iid, signed, operator-valued, and cross-index limiting mechanisms
remain open.

The complete C-22 cross-index refinement adds C-69's legal unordered-pair
folds, score/Fisher transport, strict component order, cumulative Abel ledger,
and marginal reallocation freedom. CE-058 excludes only incrementwise
positivity of that canonical cumulative allocation, and CE-059 excludes only
the uncorrected dyadic Lorentz current as a PSD two-frequency kernel. Bare
ordinary modular regrouping is dormant without an additional source coupling,
range, boundary, or correction identity; nonfactorwise and corrected
cross-index architectures remain open.

The orthogonal coefficient-source refinement adds C-70's exact triangular
source transform, determinant/S-fraction and qd boundary, signed full-line
dyadic projection, positive-half-line boundary enlargement, and quadratic-
tilt hierarchy. CE-060 excludes only the listed generic static scalar source
and coefficient properties, and CE-061 excludes only source-independent
backward invariance under the universal tilt PDE. The coefficient-local
subtree is dormant only without additional actual-theta structure.

The augmented dyadic-state refinement adds C-71's complete positive-half-line
tail, cell, parity, and valuation state. Its Pascal and hyperbolic transfers,
incomplete-gamma component formulas, and super-exponentially vanishing
terminal tails are exact, but the positive Pascal production is generic
measure bookkeeping. CE-062 through CE-064 exclude the literal filtered
scalar total-nonnegativity, dyadic-level scalar Stieltjes, and shellwise
logarithmic-Stieltjes induction routes. C-72 adds a genuinely arithmetic
`chi_8` reflection and an all-valuation companion whose disk multiplier has an
explicit rank-three Pick defect. CE-065 excludes treating the single color
split as a positive half-line production closure. Cross-character,
cross-level, and matrix mechanisms remain open.

The remaining architecture delta is sign-producing all-order mathematics, not
another bookkeeping bridge, coordinate recurrence, or finite-cutoff
positivity claim. A successor must derive from the actual theta source one
non-target-equivalent theta transition, augmented-state production law,
cancellation identity, positive remainder, range restriction, Gram identity,
or other exact mechanism for both complete ladders. It may not reuse the
excluded conditional-iid, common-survival, generic static-scalar, or universal
backward-tilt classes, nor the scoped scalar and colorwise C-71/C-72
production failures. C-88 now owns the complete fixed-horizon corrected
source-to-state residual and proves that C-86's positive skew block controls a
signed-corrected difference of the two `H_N` commutator-slot contributions.
The natural C-64/C-65 two-source polarization is a different type and cannot
serve as the missing state-pair realization. CE-079 excludes only closing the
slot result inside the grading-diagonal channelwise direct-sum class. C-89
now gives the exact doubled-boundary compression with the opposite outward
rotations and exposes its signed range-leakage and rotation defects. CE-080
proves that the attempted next ordering
`D_full=Q_+^(full)-Q_-^(full)>=0` is false for legal causal tests at every
fixed horizon and in the complete limit. The fixed-orientation channel-order
subbranch is excluded, while the broader boundary hook is dormant with a
revival condition requiring a simultaneous or state-coupled theta identity
that permits either sign of `D_full`.

The exact two-channel geometry is `S_full>=abs(D_full)`, but that condition is
target-equivalent and is not an admissible source lemma by itself. The
preferred serial interface is therefore one independently theta-derived
simultaneous block Gram, covariance, state-coupled transport, signed
remainder, or orthogonal aggregate/spectral identity that implies both signs
without imposing a fixed channel order and retains every C-55/C-88 face,
corner, shear, tail, anomaly, residual, domain, and licensed limit. Other
theta-derived operator- or
state-dependent transfers, source-renormalized nonlocal currents, range
identities, arithmetic allocations, or moving-horizon theorems remain eligible
under the same gates.
The campaign slot is idle until one explicit falsifiable sign candidate exists.
No proof object discharges the first dependency gap, and the system has not yet
been exercised by a second theorem project.

The post-C-89 strategic branch selection adds no mechanism or authority plane.
It changes only research attention. The C-86 through C-89 boundary hook, bare
C-69 regrouping, and audited C-70 through C-77 static/local production
subtrees are dormant at their exact scopes. Their receipts remain
conditionally loadable and their revival triggers remain authoritative.

The preferred orthogonal interface is now the source-defined regularized
Mellin interpolation

```text
varphi_theta(u)
  = -(1/2) integral t^(2u-1) rho'(t) dt
      / integral t^(2u) rho(t) dt.
```

Its positive-integer samples are exactly `a_(n-1)/(n a_n)`, so
`Psi=u varphi_theta` gives `J_Psi(t)=h(-t^2)` by telescoping. The external KPS
Bernstein--Pick theorem supplies a conditional route from `varphi_theta in
BP1` to the real-zero conclusion and hence both Hankel ladders. That
membership is an RH-sufficient target-plus condition and remains wholly
unproved; no converse is established in KPS or in this audit, and none is
used. It may not be
inferred from finite differences, auxiliary Pick defects, desired zeros, or
Hankel signs.

C-90 and CE-081 close that exact architecture at its first decisive gate. The
source Mellin calculus is valid, but a directed Arb certificate at the exact
nodes `(1,2,4,6)` gives a negative four-by-four Loewner quadratic form. Thus
the fixed `varphi_theta` cannot be Pick, operator monotone, complete Bernstein,
or KPS `BP1`; its two equivalent positive Stieltjes representations are also
excluded. Ordinary Bernstein status and other interpolations remain open.

The broader interpolation idea is dormant unless a genuinely different
theta-defined interpolant or non-`BP1` theorem supplies new content.

C-91 now fixes Bombieri's additive Weil convention on
`C_c^infinity(R;C)`, including the endpoint cross term, reflected prime
normalization, complete archimedean term, and positive gamma Dirichlet
reserve. Bombieri's local-support theorem supplies a diagonal reserve tending
to infinity as the support width shrinks. C-91 uses that reserve to prove
positivity for every fixed finite configuration of sufficiently narrow,
distinct Weil test tiles, and it records the exact smooth quadratic-partition
localization ledger. A *Weil test tile* is a support piece of the additive
explicit-form test; it is not one of C-61 through C-67's theta-source or
regulator cells.

CE-082 proves that the bare localization residual and an isolated prime edge
have no universal sign: two normalized test bumps separated by `log 2` give a
negative limiting mixed form, and a relative phase flip reverses the residual
sign. This excludes only sign-definite or phase-blind scalar treatment of the
raw correction. It does not exclude local-reserve Schur domination,
phase-sensitive matrix gluing, a nonlocal multi-tile identity, or complete
prime/gamma/endpoint compensation.

C-92 resolves the first Schur/gluing discriminator. The exact prime-power
Poisson resolvents and completed-Euler multiplier are source-defined but
indefinite. CE-083's endpoint-null prime star excludes universal scalar
row/Gershgorin and symmetric absolute-edge charging; its collision matrices
exclude composing pairwise tests without allocating the shared reserve; and
its arbitrary distant-prime witness excludes a sign-definite fixed-range
tail. These are scoped architecture exclusions, not negative witnesses for
the complete Weil form.

The scalar tile-gluing subtree is therefore dormant. Global asymmetric or
matrix Schur allocation, nonstationary prime/gamma/endpoint compensation, and
Suzuki's canonical finite-horizon operators remain open.

C-93 supplies the exact fixed-domain architecture. Every scaled localized form
is the same logarithmic base form plus a bounded self-adjoint source operator,
giving common closed form and operator domains. C-94 adds the legal ground-
cluster topology: compact resolvent, finite multiplicity, compact-horizon graph
and form compactness, norm-resolvent continuity, and a uniform inverse-
logarithmic modulus for every prime autocorrelation, threshold strip, and
complete finite difference.

[Private operational or separate-project material omitted.]

The scalar regularity-only flow architecture is dormant. C-95 completes the
selected cluster experiment. The physical dilation is a proper isometry and
gives an exact positive ground-compression Gram, minimum/trace/maximum
hierarchy, and source projection trace. A relative upper bound on the minimum
leakage would propagate positivity, but trace averaging is identical to the
old scalar defect at ground multiplicity one. Every legal ground-compressed
commutator vanishes; the formal dilation generator has an endpoint-domain
anomaly; and the oriented one-sided `log 4` and `log 6` bulk paths contain no
prime-shift commutator reserve. The full self-adjoint finite-interval prime
operators need not commute because mixed-orientation boundary terms remain.
Trace-only and legal-commutator-only flow are therefore dormant without a new
source-defined noncommuting remainder.

The compact-kernel zero-mode program also has a strict domain boundary.
Suzuki's generalized zero mode lies in a completed energy space that is not
contained in ordinary `L2`. Injectivity of the compact `L2` kernel operator is
therefore insufficient without separately proving zero-mode `H0^1`
regularity, boundary traces, and projected-convolution unique continuation.

C-96 completes that bounded odd-sector formation pass. It splits the gamma
term into a polar rank-one part and a continuous remainder, proves a strict
closed-form reserve for the logarithmic base minus that remainder, and
replaces the discrete von-Mangoldt measure by its exact continuous pole model.
The pole model cancels the polar rank-one term and leaves a positive
Dirichlet kernel. Every remaining arithmetic uncertainty is therefore
collected into one signed prime-versus-continuum discrepancy measure
`mu_a`, with all prime powers, thresholds, reflections, same-side shifts,
scalars, and domains retained.

This is a source-natural compression, not odd positivity. The discrepancy has
no proved sign. CE-086 excludes only four local or separately budgeted
shortcuts: local-potential-only completion, pointwise-kernel-to-operator-PSD,
direct active-atom domination of the polar term, and a norm-only repair using
only the constant and Dirichlet reserves. Joint nonlocal transport, matrix or
mode-sensitive allocation, and source-specific range restrictions remain
open.

C-97 completes that cumulative-discrepancy pass. Its first Stieltjes primitive
is exactly Suzuki's non-archimedean screw component, so the complete primitive
sign is target-equivalent rather than a smaller source lemma. C-97 also derives
an exact prime-power Lyapunov ledger that separates continuous production from
positive-slope jump injection.

C-98 closes the bounded arithmetic discriminator around that ledger. It gives
an exact accumulated-state reserve threshold for every consecutive
prime-power step. Suzuki's weighted-Chebyshev oscillation result excludes
global or eventual nonpositive slope, while CE-088 excludes adjacent
gap/jump-weight-only and normalized along-characteristic-regular local scalar
barriers.
Neither exclusion refutes the actual accumulated-state inequality. That
subtree is therefore dormant, with revival requiring an independent estimate
for the actual entering state or a predefined history-dependent block state
with within-block prefix control.

The post-C-98 strategic synthesis attacks that complete-limit successor before
campaign formation. The covariance midpoint is duplicate C-22, while the
tested marginal recouplings, fiberwise cross-Grams, analytic-unitary
same-diagonal transport, and generic Langevin cone propagation supply no
smaller both-channel theorem. Those exact subbranches are dormant, not false.
CE-089 separately excludes positive-sum closure of PF-infinity kernels and the
paper-specific proof that relies on it; it does not classify a particular
theta sum by another argument.

That bounded finite Lee--Yang experiment is now closed. C-99 gives the exact
conditional source-to-LP+ composition. The source-fixed uniform-dyadic
midpoint family converges locally uniformly to the correct theta transform,
but CE-090 proves that every `N>=2` member violates a necessary unit-circle
root bound; `N=1` is trivial. The linear dyadic selector supplies no nonlinear
ferromagnetic block identity, so the broader Lee--Yang/Griffiths--Simon branch
is dormant rather than false. Its revival requires explicit nonnegative
couplings, positive field scales, source symmetry, and all-order convergence
surviving the smallest finite gates. No earlier route is automatically
revived. Campaign 019 stays idle pending another bounded orthogonal
branch-selection pass or a construction meeting an existing revival trigger.
That orthogonal pass is now complete. C-100 gives the exact adjacent-shift
Jensen coefficient-ratio backstep and a correct conditional propagation
criterion. CE-091 proves that the actual theta ratios are not a universal
diagonal multiplier sequence, and CE-092 proves that the canonical positive
theta dilation average is not a generic hyperbolicity preserver. Direct
Krein-string, Nyman--Beurling, and de Bruijn--Newman comparisons produced no
smaller source theorem. C-101 then proves that the normalized theta score
matrix closes exactly into the two sequences `gamma_k` and `q_k` under a
simultaneous Jensen-shift and moment-index congruence. The selected bounded
serial successor is therefore the narrower boundary-complete stability-
backstep discriminator: repair the missing fixed-degree `j=0` interface,
recover the scalar C-100 backstep, and satisfy a named matrix stability-
preserver theorem. Campaign 019 remains idle until that candidate passes its
degree-three gate. C-91 through C-101 and CE-082 through CE-092 move no
RH-facing theorem-DAG edge.

The later C-102 through C-105 passes completed the boundary-stability,
Brownian-source, and first-prime semilocal discriminators without moving that
edge. The semilocal certification subtree is dormant under its recorded
continuum-pilot revival trigger; the boundary hook remains dormant under its
separate simultaneous-source trigger.

The post-C-105 strategic comparison now adds three narrow gates. CE-095
excludes only the exact premise that the ordinary coefficient-ratio sequence
`(s_n)` is `PF4`; CE-096 excludes only the simple-bridge range Lee--Yang
exhaustion; and CE-097 excludes only association/MTP2 of the first raw
critically tilted Gamma block. Bare canonical omega monotonicity pauses without
a rigorous counterexample gate.

C-106/C-107 supply the stopped-path architecture. The canonical C-02 law is
lifted to two stopped `BES(3)` paths with the mandatory `S^(1/4)` coupling.
Across two independent draws, the right-half cross-swap is quasi-invariant;
its exact likelihood ratio produces a self-adjoint unitary, an orbit
conditional expectation, their exact multiplier bridge, and a weighted
binary matching-variance form. A source-defined anti-orbit carrier embeds any
separable Hilbert space isometrically in the complementary sector without
assuming either C-22 sign.

CE-098 shows why that positive carrier is not itself the missing mechanism.
Assignment-diagonal atom lifts stay local in the C-22 coordinate, bounded
linear pure grade-zero defect pullbacks kill the constant, bounded linear
zero-mode-discarding grade-one pullbacks kill `Q=x`, and the first affine
carrier retains a forced positive `K_epsilon^2/4` reserve. The broader
weighted-swap architecture is dormant, not false. It can revive only through
an independently theta/BES-derived
nonlocal cross-sector response that retains the odd zero mode and reconstructs
both complete kernels without a target-derived square root. Campaign 019
remains idle.

The post-C-107 orthogonal-source synthesis does not reactivate that path or
the earlier boundary route. It extends existing C-70, rather than creating a
parallel claim, with the normalized de Bruijn--Newman evolution of `h`, `L`,
and every logarithmic moment. De Bruijn's `lambda=1/2` endpoint supplies both
finite Hankel signs, but backward propagation still requires a new
theta-defined cone invariant. CE-100 excludes raw Loewner monotonicity and one
fixed diagonal gauge only; other diagonal, non-diagonal, augmented,
cross-degree, and cross-channel invariants remain open. CE-099 separately
excludes four named scalar score Bernstein--Loewner coordinates. A
Karlin--McGregor route remains conditional on deriving an actual C-22
diffusion or network, and abstract Fredholm/Mercer factorization without a
source-defined latent remains target-equivalent. No branch supplied a
freeze-ready theorem, so Campaign 019 stays idle and the first RH-facing gap
is unchanged.

The later C-108/C-109 heat passes close only the audited affine and four
enumerated non-affine mechanism classes. The bounded post-C-109 synthesis then
switches source families instead of continuing local heat parameter search.
C-110 fixes the reciprocal-GGC target-equivalence boundary, the generic and
asymptotic total-positivity composition boundary, and the canonical normalized
finite Suzuki Weyl family. CE-104 excludes only the componentwise geometric-
Thorin repair and the inference from asymptotic PF of every fixed order to the
unshifted logarithmic Hankel ladders.

The finite Weyl functions are valid source-defined Herglotz objects, but their
large-horizon identification with the normalized `Xi/Xi'` function is an
unproved RH-sufficient candidate, not architecture truth. The selected next
unit is one scalar `z=2i` source-limit discriminator. It may justify a later
resolvent/normal-family uniqueness program only after exact agreement; it is
not Campaign 019 activation and moves no theorem-DAG edge. GGC, transformed
total positivity, boundary hook, and other paused programs retain explicit
revival boundaries rather than being declared false.

C-111 corrects that discriminator's target semantics without changing the
finite architecture. Suzuki's arbitrary-shift family depends on
`R_(a,tau)=(A_a-tau I)^(-1)`, and the even/odd matrix elements give an exact
two-shift defect at `z=2i`. C-110's unconditional choice
`tau=lambda_a-1` is a unit-gap shift, whereas Suzuki's formal `Xi/Xi'`
discussion uses `tau=0`. Neither equivalent energy norms, parity, odd
Herglotz structure, nor `m(i)=i` identifies those families. The direct
unit-gap-to-unshifted comparison is therefore dormant pending a theta-specific
shift-transport, shift-aware target, or boundary correction. This correction
does not invalidate the finite Weyl objects or exclude broader spectral,
canonical-system, or de Branges constructions.

C-112 begins a separate single-kernel source branch rather than extending the
unit-gap Weyl family. Suzuki's `theta=2` causal kernel is identified with the
convolution exponential of the dilated C-28 distribution on their common
Laplace half-plane. Multiplication by the independent coordinate removes the
finite-part singularity and yields an ordinary signed Volterra source with
explicit gamma density and prime-power atoms. The absolute-tail condition ST2
is exactly RH-equivalent and remains unproved as a source conclusion; its
RH-to-ST2 zero/contour argument is classification-only. CE-106 forbids only
componentwise-absolute and absolute-source estimates at the required
abscissa. The selected child must instead derive cancellation before absolute
values. Campaign 019 remains idle until one independently source-defined local
cancellation estimate survives preliminary falsification.

C-113 performs that cancellation-first pass. At the critical gauge, the gamma
continuum and prime-power source have an explicit cumulative whose centered
remainder is integrable with every polynomial moment; this yields an exact
compensated renewal identity but no coercive sign. A separate theta-parameter
factorization constructs a causal boundary half-kernel with `K_2=K_1*K_1` and
sharp finite-source `L2` energies. The uniform energy is proved only for
`c>1/2`; `0<c<=1/2` is the frozen Campaign 019 discovery target.
CE-107 excludes one-sign scalar cumulative use and generic finite-feature
closure only. The theorem DAG and all prior dormant-route boundaries remain
unchanged.

C-114 closes Campaign 019 without changing that target boundary. It rewrites
the exact sharp-source horizon evolution as an actual-orbit autocorrelation
flow with modified-Bessel threshold jumps, proves a uniformly bounded
fixed-horizon asymptotic Bohr mean for every `sigma>1/2`, proves compact-
frequency control at `sigma=1`, and shows that complete individual cells are
asymptotically neutral there. These are localization theorems, not UCHE.

The remaining architecture is a moving-frequency, growing-history problem.
The preferred serial target is a source-specific arithmetic inequality giving
uniform dyadic shell mass `O_sigma(2^j)` for
`exp(2D_T(sigma+it))`; quadratic gamma decay would then make the weighted
shells summable. The shell statement itself is unproved and cannot activate a
campaign. Source-blind eventwise, primitive-only, asymptotic-Bohr-only, and
isolated-cell attempts are dormant diagnostics rather than a new post-hoc
counterexample gate. Campaign 020 does not yet exist.

### Current post-C-142 branch boundary

The later coefficient program now culminates in C-142's exact mixed-tail
boundary identity. CE-131 excludes its natural pointwise integrand and uniform
signed-order positivity mechanisms for the actual theta source, while leaving
global cancellation and every canonical determinant open. The coefficient
production child is dormant with a uniform-depth-plus-prefix or independent
theta-oscillation revival trigger. The direct aggregate `P0/P1` and boundary-
hook programs are also dormant until an explicit theta-defined complete-sum
feature supplies new leverage rather than an abstract Gram restatement.

That audit now promotes C-143's independently reconstructed Gate A with
conditions. The source's unrestricted tube lemma is false by CE-132; adding
`0<=nu<pi/8` and the missing geometric-ratio condition repairs every tube
actually used in Gate A. The corrected zero-free saddle disk and all-degree
coefficient estimate survive independent analytic and directed-Arb audits.
They do not prove Gate B, Gate C, the reported cubic wedge, any critical-prefix
coefficient sign, either Hankel ladder, the Stieltjes bridge, or RH.

The active bounded research action is therefore a text-first audit of Gate B's
exact q-Pascal `LDL^T`, dilation/semigroup, and whitened-generator chain. This
continues the selected far-tail source audit; it does not revive the dormant
critical-region coefficient, aggregate `P0/P1`, or boundary-hook programs.
Campaign 020 remains nonexistent and the RH-facing theorem DAG is unchanged.

### Current post-C-143 branch boundary

C-144 now verifies Gate B's fixed-center small-generator and all-degree
polynomial-response theorem. The underlying q-Pascal `LDL^T`, auxiliary
dilation group, and signature whitening are not a new architecture: they are
the same fixed-center comparison model already bounded by C-122/C-123. The new
content is a uniform response estimate under `r*(-log q)<=1/64`, valid for
every polynomial degree. A source-proof equality is corrected to an inequality
without changing the theorem constant.

This result still does not control the actual centered nonlinear defect, move
the coefficient center, or handle the zero-padded prefix. It therefore does
not revive the dormant critical-region coefficient-production, bare aggregate
`P0/P1`, or boundary-hook programs, and it supplies no canonical Hankel sign.

The active bounded research action is the dependency-ordered Gate C audit:
centered expansion, weighted Banach algebra, infinite-series response,
nonlinear majorant, and exact actual-block sign assembly. Campaign 020 remains
nonexistent and the RH-facing theorem DAG is unchanged.

### Current post-C-144 branch boundary

C-145 now verifies the corrected Gate C assembly and the uniform cubic far-
tail theorem

```text
D_(r,k)>0  for every r>=2 and k>=10^18 r^3.
```

The proof uses C-143 and C-144 only in their corrected domains. CE-133 records
that the source's unrestricted centered-expansion and response-calculus
readings omit necessary hypotheses; the cubic wedge supplies those hypotheses.
The explicit geometric normalization also requires the inverse diagonal from
the one printed around the actual block, and one intermediate directed decimal
must be rounded upward. Neither correction changes the inertia or final sign.

This is the first independently verified coefficient theorem uniform in
determinant order, but it is not a finite reduction: the unresolved region
`0<=k<10^18 r^3` grows with `r`. The active bounded action is therefore a
strategic synthesis of that critical cone. It must select a source-defined
propagation, decomposition, oscillation, or boundary-production statement
with a noncircular composition beyond the far-tail boundary. The dormant
aggregate and boundary-hook architectures remain dormant, Campaign 020 does
not exist, and the RH-facing theorem DAG is unchanged.

### Current post-C-145 branch boundary

C-146 records an exact conditional composition from a pointwise sign for
C-142's Hermite--Genocchi derivative current, through C-145's complementary
cubic wedge, to all consecutive coefficient minors and the accepted RH-facing
chain. The implication is correct, but CE-135 proves that its universal
actual-theta pointwise premise is false at `r=5,k=3,y=3`. C-146 therefore has
`conditional_only` chain status and is not an active proof route. The weighted
Hermite--Genocchi average and every actual determinant remain undecided.

CE-134 independently excludes source-free inward propagation from positive
coefficients, order one-half, normalized strict Turan curvature, the standard
curvature window, PF2, far-tail positivity, and Dodgson condensation. It does
not constrain theta-specific mechanisms absent from its witness.

The selected bounded successor is the first unseen case of the diagonal
integer-tail pattern, `-W_10[Psi_6](x)>0` for every `x>=0`, preceded by the
general one-column production ledger. This is a discriminator, not a promoted
all-order architecture: even the full pattern would leave a linearly growing
zero-padded coefficient prefix. Aggregate, boundary-hook, and adjacent-center
routes remain dormant under their existing revival triggers. Campaign 020
does not exist, and the RH-facing theorem DAG is unchanged.

### Current post-C-146 branch boundary

C-147 closes the first unseen diagonal discriminator at one fixed order. Its
general one-column identity transfers strict lower Wronskian signs through a
tail integration, while its order-ten sign comes from an overlapping 635-cell
compact certificate and exact far-ray determinant theorem. With both parts of
C-139 and Nuttall's audited criterion, this gives `K_6 in RR10`; C-124 gives
strict `D(k,10)>0` only for `k>=12`. Zero padding gives `D(0,10)>0`, leaving
the nontrivial prefix `1<=k<=11` open.

The architectural lesson is bounded. The one-column map is uniform, but the
sign proof is not: its partition, Taylor degrees, determinant polynomial, and
far reserve are specific to `(r,m)=(10,6)`. The all-depth diagonal law is
therefore dormant, not excluded. Its revival requires an explicit theorem
uniform in tail depth and a separate production rule for every growing
zero-padded coefficient prefix. Neither another isolated order nor a finite
boundary closure satisfies that trigger.

The preferred next architecture is orthogonal target formation on C-142's
complete ordered-simplex coefficient identity in a joint large-`(r,k)`
scaling. Before any sign claim, it must retain the complete action, all
interior and boundary saddles, Hessian signatures, origin/collision strata,
and competing exponential scales. A uniform source-defined dominance gap
with sign-preserving error would qualify as new leverage; a competing saddle
or degenerate Hessian is its smallest structural falsifier. Campaign 020
remains nonexistent and T-001 remains the sole immediate RH-facing target.

### Current post-C-147 branch boundary

C-148 now supplies the first exact positive reserve inside the joint C-142
architecture. For `k>=r`, the mixed-tail determinant has a balanced two-
simplex representation. The theta identity `Phi=-(partial+1)B/2` converts it,
without origin, collision, or infinity remainder, into an integral of three
determinants: a transformed gamma alternant `J`, the complete theta kernel
`B(u+v)`, and an ordinary gamma alternant.

The transformed `J` family is an extended complete Chebyshev system on the
strict interval `0<u<k-r+1/2`. Its complete ordered determinant is therefore
positive to every order there. The pure first theta component of `B` has the
required reverse determinant sign on every ordered chamber, so their product
defines a strictly positive source-side reserve. This is new leverage rather
than another coordinate-only rewrite.

The reserve is not the complete answer. CE-136 proves that the complete
`B(u+v)` kernel is not globally reverse-sign regular through order eight, and
collision scales prevent one reverse permutation from dominating uniformly.
The architecture must therefore remain collective: it must control the full
mixed-component determinant and the complementary `J` region after collision
normalization.

The selected bounded serial target is the uniform asymptotic

```text
sup_{2r<=k<=3r} (E_theta(r,k) + E_ext(r,k)) / Z_1(r,k) -> 0
as r -> infinity, with integer k.
```

It would eventually imply strict `D(k,r)>0` throughout that linear slab, but
it is unproved and one slab does not cover the critical cone or either Hankel
ladder. The boundary-hook, aggregate, and fixed-order diagonal architectures
remain dormant rather than false. Campaign 020 remains nonexistent, and T-001
remains the sole immediate RH-facing target.

### Current post-C-148 branch boundary

C-149 turns the positive first-component reserve into an explicit
collision-normalized probability ensemble. Two Andreief reductions give a
finite determinant of scalar integrals, the hard wall is isolated by
regularized incomplete beta functions, and normalized-Haar HCIZ exposes every
positive collision factor. This is a source-defined analytic architecture,
not an abstract measure chosen from the desired sign.

The complete outside-`J` chamber is now closed: its theta tail is
superexponentially small, while an explicit interior reserve box loses only
`exp(O(r^4 log r))`. Hence `E_ext/Z_1` vanishes uniformly on
`2r<=k<=3r`.

C-150 then separates theta colors without destroying collisions. All-equal
higher colors are translated copies of the first color and contribute at most
`zeta(r/2)-1` after reserve normalization. Only heterogeneous label multisets
remain. CE-137 proves that these cannot be handled by pointwise positive or
pure-determinant-dominated packages: the grouped one-`n=2` order-eight
confluent quotient is below `-1.92` at an interior point.

The architecture is therefore probabilistic and collective. Its sole live
child is the reserve-weighted `L1` norm of the complete heterogeneous sum,
with all heterogeneous packages combined before the absolute value. The first
bounded discriminator is whether determinantal repulsion makes the CE-137
joint-collision tube exponentially rare. Even success leaves a regular-region
heterogeneous estimate. Campaign 020 remains nonexistent and T-001 remains
the sole immediate RH-facing target.

### Current post-C-151 branch boundary

C-151 proves the literal collision-tube estimate. Its exact center/deviation
law exposes three reserve collision factors, while a perturbed-Chebyshev box
improves the reserve normalization from `exp(-O(r^4 log r))` to
`exp(-O(r^2 log r))`. Together they give an explicit uniform
`exp(-r^2 log r)` probability bound for the earlier tube.

That theorem also corrects the architecture. The tube center
`q=(2r+3)/4` is the saddle only of the confluent pure `B_1` determinant. The
complete reserve collision profile includes the gamma alternants and split
integral and is strictly increasing at that point throughout the slab. A
small probability at this one center therefore does not locate the reserve
saddle. More importantly, probability by itself does not bound the
heterogeneous determinant quotient whose expectation is the actual C-150
target.

The proof-relevant collision child is the reserve-weighted absolute
heterogeneous quotient over the entire deep-collision set. C-152 now proves
its missing all-order confluence-stability half. On the complete nonnegative
safe-support collision closure, every tube of radius at most `r^(-6)` obeys

```text
|R_r^het| <= r^(30r^2).
```

The proof retains the complete theta-label sum, uses two-sided Newton divided
differences through partial and total collisions, and divides only by C-149's
strictly positive real HCIZ denominator. The support qualifier is essential:
an arbitrary negative-center version is false but irrelevant to the reserve
measure.

C-153 now proves that child. The generalized-Vandermonde expansion of the
`J` alternant retains a fourth collision factor, while HCIZ decay integrates
every center. Uniformly in the slab,

```text
mu(C_r(delta)) <= r^(50r^2) delta^(2r^2-2).
```

At `delta=r^(-50)`, the probability is at most `r^(-49r^2)` and C-152
reduces the weighted deep-collision contribution to `r^(-19r^2)`. The
deep-collision child is therefore complete.

The selected child is now the complementary regular-region expectation of the
same complete heterogeneous quotient. Closing it would settle C-150's error
only in the current linear coefficient slab; it would not cover the complete
critical cone or either Hankel ladder. The older one-center discriminator is
superseded in role but retained as a true supporting lemma. Campaign 020
remains nonexistent and T-001 remains the sole immediate RH-facing target.

C-154 now gives the exact positive reduction for that regular child.  Expanding
the determinant by permutations and subtracting every constant theta color
before taking absolute values produces a permanent-Gibbs envelope.  The
complete infinite heterogeneous tail is then bounded by one selected
`n=2` edge:

```text
E_mu[|R_r^het|; regular]
  <= C_theta (1 + tau_pi)^(r-1) Lambda_(r,k),
tau_pi < 1/3000,  C_theta < 5.
```

`Lambda_(r,k)` is exactly the reserve-normalized positive integral of the sum
of permanents obtained by replacing one `B_1` column with `B_2`, with the
factor `1/4` from `B_2/B_1=4 exp(-3q)`.  Thus an integrated orbital
free-energy gap

```text
sup_(2r<=k<=3r) Lambda_(r,k) <= exp(-gamma r),
gamma > 1/3000,
```

would close the current slab.  CE-138 proves that the corresponding pointwise
condition factor diverges at a one-sided rank-two collision even inside the
regular set, so this architecture must remain integrated and must account for
partial collisions.  C-154 proves the reduction, not the orbital gap.
Campaign 020 remains nonexistent because the reduction has neither a complete
critical-cone nor a two-Hankel composition.

### Current post-C-154 branch boundary

C-155 does not add another proof architecture. It unfolds C-154's existing
permanent statistic into one positive paired law and identifies the exact
orientation variable whose expectation recovers the reserve determinant.
Consequently `Lambda` is the ratio of a positive one-defect expectation to a
signed orientation expectation. The equivalent free-energy ledger is
insertion cost minus permanent-to-determinant cancellation gain.

The paired law has two collision powers rather than C-153's four, but its
total-collision mass is still negligible at `r^(-50)`. Exact `v`-Euler and
hard-wall `u`-divergence identities then isolate one radial determinant sign.
C-155 reduces that sign to a node-free Catalan Pascal/Pluecker derivative
family. The reduction is all-r; the sign is proved only at ranks one and two.

If the all-r sign holds, C-155 gives a subexponential lower bound for `Lambda`,
which rules out every fixed-rate exponential upper bound. Therefore the
Pascal/Pluecker family is an adversarial discriminator, not a supporting
premise. CE-139 independently excludes pointwise orbital control even on
balanced polynomially separated configurations, but does not control their
integrated reserve mass.

The active bounded research action is to prove or falsify the all-r
Pascal/Pluecker derivative family. A proof excludes the current fixed-rate
orbital target. A negative coefficient minor excludes only this sufficient
certificate; the radial sign may still hold through compensation among the
positive Bernstein evaluation terms and would become the next direct target.
The integrated `Lambda` verdict, complete critical cone, both Hankel ladders,
Stieltjes bridge, and RH remain open. Campaign 020 does not exist.

### Post-C-155 strategic branch boundary

C-156 repairs the selected derivative discriminator without claiming its
missing sign. After reversing both axes, every C-155 derivative polynomial is
the `x`-linear slice of one determinant

```text
F_S(x,y)
 = det[(a_l+x) binom(2l,s_i)
       +(a_l+y) binom(2l,s_i-1)].
```

The first and last required coefficients are nonnegative at every rank. The
interior coefficients expose genuine `x-y` cancellation, an exact weighted
Young-lattice raising law, and a positive Volterra action whose required
first-variation or compound-positivity theorem remains unproved. CE-140 proves
that neither independent local colored gates nor weak monotonicity of the
tested real-root parameters alone supplies the missing theorem.

The stronger full weighted-Pascal matrix received the one bounded closure
pass authorized for this subtree. C-157 proves pointwise total nonnegativity
of the complete matrix at every size and coefficientwise total
nonnegativity for every minor whose selected columns form one consecutive
run. The first separated example has a negative coefficient in the canonical
product-binomial tensor extension of the one-run proof. This is retained as
an exact structural observation, not as a general network or Gram exclusion.
The arbitrary-gapped coefficientwise statement survived but remains unproved
and unrefuted.

The full weighted-Pascal candidate, its common-marker lift, the direct
selected-minor hierarchy, and the C-154 fixed-rate orbital upper-gap child are
dormant, not false. Their exact revival triggers require new gap-coupled,
odd-column, or integrated theta content rather than another repetition of
the bounded pass.

The active serial architecture is now a bounded orthogonal theta-source
acquisition and target-formation pass at the unchanged first RH-facing edge.
It must acquire an independently theta-defined identity with complete
domains, a smallest actual-source falsifier, and separate exact compositions
to both channel signs or another accepted RH-facing bridge. It creates no
campaign authority until such a statement exists. Campaign 020 remains
nonexistent.

### Post-C-157 theta-source acquisition boundary

The bounded orthogonal acquisition pass promotes C-158 as new source-side
leverage. At each fixed nonnegative physical C-56 coordinate, the actual
positive-index theta-component sequence is PF-infinity in its discrete
component index. This is an all-order theorem obtained from Hutchinson
real-rootedness, an explicit Pólya--Schur multiplier, and the
Aissen--Edrei--Schoenberg--Whitney characterization.

The theorem is intentionally one-sided and pointwise. Its naive symmetric
bilateral Toeplitz lift fails already at order two because the source
differential kills the zero mode while leaving the first modes positive. That
failure is a discriminator, not a broad route exclusion: cyclic,
boundary-corrected, determinant-before-confluence, signed, and operator-valued
transports remain eligible.

No audited primary-source theorem transports C-158, cyclic Gaussian
Pólya-frequency positivity, Jacobi product identities, or abstract
data-augmentation positivity through the complete C-22 differential, unequal
moduli, moving boundaries, and both parity folds. The next serial architecture
is therefore one bounded joint cyclic-heat/source-differential compression
discriminator. It must construct the complete two-sheet block from
independently theta-defined data before positivity is invoked and pass the
constant, sheet-odd, bilateral, boundary, and convergence gates.

This is a refined return to the global latent-factorization direction, now
with a new source theorem and a concrete cyclic-confluence interface. It is
not a frozen conjecture or campaign. Campaign 020 remains nonexistent, the
boundary-hook and weighted-Pascal continuations remain dormant under their
recorded triggers, and the first RH-facing theorem-DAG edge is unchanged.

### Post-C-158 cyclic-heat compression boundary

C-159 completes the selected discriminator. With the normalized circle heat
kernel and the independently defined source differential
`L_tau=2 tau partial_tau^2+3 partial_tau`, it reproduces the actual C-22
source factors at the unequal heat times

```text
tau_+ = pi exp(2p+2u),  tau_- = pi exp(2p-2u).
```

This exposes the complete moving-face, fixed-ratio, and fixed-product
geometries of `A`, `B`, and `C`. It also supplies a genuine all-size
unequal-time Haar Gram. That Gram is useful source structure, but it conserves
one Fourier index; the C-22 source product requires all independent `(n,m)`
pairs.

CE-141 excludes only the preselected literal inheritance obtained by applying
the source differential independently to the canonical integer and
half-integer cyclic Gaussian entries or columns. The integer kernel fails
cyclic PF at order one and the half-integer companion fails its order-two
confluent test. Full-determinant differentiation with mixed Leibniz terms,
zero-mode or boundary corrections, multi-circle constructions, and
post-integration identities remain open.

The broader corrected one-circle child is dormant, not false. Its revival
requires a fully specified theta-derived correction with the complete C-22
normalization and smallest parity falsifiers. The next bounded architecture-
formation pass may seek a genuinely theta-derived two-particle
direct/exchange identity because two component labels survive there. It must
add a transition, coupling, semigroup, or equivalent source identity beyond
the existing component-pair ledgers before it can become a theorem target.

Campaign 020 remains nonexistent. Both C-22 parity signs, T-001, the
Stieltjes bridge, and RH remain open, and no RH-facing theorem-DAG edge moves.

### Post-C-159 two-particle discriminator boundary

C-160 retains every independent positive theta-component pair through the
source-normalized square-root state

```text
v_(tau,sigma)(n,m) = 2 sqrt(c_n(tau)c_m(sigma)).
```

Its symmetric and antisymmetric coordinate-exchange sectors are exact positive
fiber norms, and the C-159 substitutions reproduce each raw `A`, `B`, and `C`
integral. These states depend jointly on both external variables, however, so
they are not separate-variable kernel Grams.

CE-142 excludes only the uncorrected free exchange transport. Its exchange
integral `B_X` would have to equal `A+C`; at every `x=y>0`, instead, `B_X=B`
while strict C-11/C-22 score gain gives `B-A-C=8j_1>0`. Interacting, boundary,
color, matrix, cross-ray, mixed-determinant, multi-Haar, and higher-particle
corrections remain open.

The standard `N=2` cyclic noncollision semigroup supplies a valid positive
common-total-energy source differential on the forced half-integer exterior
sector. It does not reproduce the independent integer energies, repeated
labels, or moving C-22 geometries. The free/factorized and unmodified standard
noncollision children are therefore dormant rather than broadly false.

The selected next bounded architecture-formation pass is aggregate and
orthogonal: seek an explicitly theta-defined self-adjoint semigroup of the
complete residual operators `P_0` and `P_1`. An abstract logarithm, square
root, or semigroup derived from the desired sign is circular and does not
qualify. That selected architecture became Campaign 020; the result is
recorded in the following boundary. The first RH-facing theorem-DAG edge
remained unchanged at selection.

### Campaign 020 semigroup-discriminator boundary

Campaign 020 tested that aggregate architecture under one frozen four-role
Wave-1 packet. No independently theta-defined common-space semigroup survived.

C-161 identifies the exact portion of C-159/C-160 heat evolution that does
work. The positive-index source coefficients have a bounded positive
self-adjoint forward cocycle on their component space. It transports both
legs forward along the A and B rays, but the C fixed-product segment sends one
heat time forward and the other backward. The backward diagonal inverse is
unbounded, and one common scalar heat-time reparameterization cannot
homogenize every component rate. This is a component-space discriminator, not
an endpoint semigroup.

C-162 gives the complementary augmented-state boundary. If a bounded
self-adjoint ambient semigroup is compressed through one fixed isometry, its
compression defect is exactly the positive norm square of the leaked
orthogonal state. Exact compressed composition therefore forces the physical
subspace to reduce the ambient evolution. Under explicit common-domain
hypotheses, an exchange-symmetric color interaction cannot cancel an
unequal-assignment off-color generator term.

The constant-rate raw-heat witness is conditional and does not classify every
future C-159/C-160 construction. Its exact fixed-compression subclass was not
prospectively frozen, so C-162 is supporting mathematics rather than a new
mechanism-exclusion gate.

Together these claims rule out neither direct common-space nor non-diagonal,
exchange-odd, parameter-dependent, nonhomogeneous, or post-integration
constructions. They provide no P0 or P1 factorization. The aggregate-semigroup
subtree is dormant until a theta/Jacobi cross-index identity independently
defines a non-diagonal post-integration half-step, carries the fixed-product
counterflow, and composes separately to both complete parity endpoints. The
campaign slot is idle and the first RH-facing theorem-DAG edge is unchanged.
