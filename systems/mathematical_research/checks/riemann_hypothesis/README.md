# Riemann Hypothesis checks

This directory promotes the reproducible checks used in the 2026-07-10 audit.

- `run_exact_checks.py` runs finite exact symbolic identities, elementary
  counterexamples, and promoted directed-interval certificates, including the
  Fourier-interval feature identities, pairwise factor-one route exclusions,
  and all tracked native-campaign exact check modules.
- `check_native_campaign_010.py` checks only the finite signed-resolvent
  factorization, retained-interface count and finite gap pattern,
  multiplicative word origins, the operator factor `2^j`, and finite cases of
  the exact aggregate word-multiplicity formula. It does not verify the
  weighted-space proof, exponential growth of `C(T)`, `(IR)`, or a theorem-DAG
  edge.
- `check_native_campaign_011.py` checks only the two retained consecutive-gap
  families, the Gamma cumulative integrand algebra, finite product-package
  recurrences, the first exact package collisions, and a finite causal
  commutator sign/order. It does not verify the Bielecki continuation theorem,
  the infinite CE-030 family, exponential `mathcal M(T)`, `(EG)`, or a
  theorem-DAG edge.
- `check_native_campaign_012.py` checks only Gamma cumulative and edge-leading
  algebra, the sigma-two package recurrence, the strict scalar-mass
  certificate, finite Haar and phase-admissibility identities, and the first
  collision cross term. It does not verify the arbitrary-horizon maximum
  principle, the base-response exponential theorem, support-edge asymptotics,
  exponential phase growth, or a theorem-DAG edge.
- `check_native_campaign_013.py` checks only finite Haar phase-deficit,
  radial/Julia rearrangement, nilpotent-surrogate, first collision, and
  exposure-profile exponent bookkeeping. It does not prove a positive
  base-exposure profile, strict feedback, exponential phase growth, or a
  theorem-DAG edge.
- `check_native_campaign_014.py` checks only finite source first-difference
  factors, the strict depth-one cutoff, a degree-two scalar limitation,
  radial Taylor and Julia rearrangements, both collision-commutator
  orientations, one finite common graph-face selector, and diagonal-threshold
  bookkeeping. It does not verify a quantitative source-alignment estimate,
  eventual exposure, exponential phase growth, either Hankel channel, or a
  theorem-DAG edge.
- `check_native_campaign_015.py` checks only source and Gamma-regularization
  factors, the Euler weight exponent, literal prime versus prime-square
  deletion, the first ordered collision, and exponential shell/split/
  unweighting bookkeeping. It does not verify the complex reverse maximum,
  Hahn--Banach/Riesz object map, all-horizon graph theorem, infinite total
  variation, either Hankel channel, or a theorem-DAG edge.
- `check_native_campaign_016.py` checks only the signed full-line parity and
  coordinate factors, the finite signed-segment involution, the
  exponential-tilt derivative, and the theta-summand tail-sign algebra. It
  does not prove full-line kernel positivity or the CE-032 random-interval
  no-go, nor any Hankel sign, T-001, Stieltjes bridge, or RH conclusion.
- `check_native_campaign_017.py` checks only the Hermite-Gaussian
  self-Fourier identity, continuous theta scaling, the coupled-origin Gamma
  coefficients, diagonal overlap, and finite tail-coordinate algebra. It
  does not verify the L1/distributional proof, Poisson legality, a
  nonfactorwise theta transform, either operator sign, T-001, the Stieltjes
  bridge, or RH.
- `check_native_campaign_018.py` checks only the finite four-block source
  polarization, nine ordered interior/cell C-55 blocks, twenty templates per
  block, shifted first moment and filter coordinates, two-face-plus-corner
  cutoff identity, unweighted connection coefficient, and valuation weight.
  It does not prove the physical C-60-to-C-55 intertwiner, self-adjointness of
  partial blocks, any operator-limit passage, either parity sign, T-001, the
  Stieltjes bridge, or RH.
- `check_two_source_intertwiner_refinement.py` checks only the finite
  two-source ray derivative, literal-physical versus C-56 boundary ledger,
  two-sheet parity signs, adjoint-complete shear order, formal scalar boundary
  identities, and the disjoint-sheet and N=1 direct/exchanged ledgers. It
  does not prove the analytic source bounds, physical-to-C-55 orientation
  transport, operator limits, either parity sign, T-001, the Stieltjes bridge,
  or RH.
- `check_n1k1_sorted_orientation_group.py` checks only the exact retained-tail
  inverse-filter algebra, Hermitian grouping of all nine C-61 blocks, aggregate
  orientation-defect bookkeeping, two-face-plus-corner allocation, direct and
  exchanged `N=1` images, cross-source shear factor, fixed-horizon support
  gate, and CE-054 base/tail normalization. It does not prove the `X_1` inverse
  estimate, Hilbert--Schmidt primitive extension, weak cutoff passage,
  component or horizon limits, either parity sign, T-001, the Stieltjes bridge,
  or RH.
- `check_post_c66_range_refinement.py` checks C-67's finite shift-shear,
  parity-metric, Krein, theta-pair covariance, and source-factor algebra, then
  reruns CE-055's 128-panel directed-interval `N=1` minor certificate in both
  channels with geometric component tails and midpoint remainders. It does not
  prove positivity after the horizon limit, either Hankel sign, T-001, the
  Stieltjes bridge, or RH.
- `check_c22_limit_first_refinement.py` checks C-68's C-22 sum/difference,
  polynomial-moment, bilateral-Laplace parity-fold, and conditional Stieltjes
  feature algebra, then interval-certifies CE-057's strict negative
  `H[1-6x,1-6x]` witness with explicit theta-component and post-horizon tails.
  It does not construct a Stieltjes measure, prove either limiting operator
  sign, T-001, the Stieltjes bridge, or RH.
- `check_c22_cross_index_refinement.py` checks C-69's legal unordered-pair
  folds, ordered-pair pole cancellation, score/Fisher and finite Abel
  identities, theta likelihood-ratio derivative, dyadic Lorentz algebra, and
  the finite CE-058/CE-059 discriminators. It does not prove infinite Abel
  convergence, an analytic positive coupling, either complete limiting sign,
  T-001, the Stieltjes bridge, or RH.
- `check_coefficient_source_induction_refinement.py` checks C-70's triangular
  coefficient/source-moment transform, determinant-pivot formulas, bounded
  Kummer continued-fraction pattern, exact CE-060 witness, signed dyadic and
  shifted-qd interfaces, quadratic-tilt hierarchy, and CE-061 two-atom
  falsifier. It does not prove the all-order Kummer fraction from finite
  symbolic depth, an actual-theta invariant, either complete Hankel ladder,
  T-001, the Stieltjes bridge, or RH.
- `check_augmented_dyadic_state_refinement.py` checks C-71's cell/Pascal
  identities, the exact filtered-transfer obstruction, scale diagnostic,
  hyperbolic threshold,
  and deep-tail first pivot, plus C-72's mod-eight Gauss sum, color matrix,
  signed dual coefficient, and auxiliary disk Pick Gram identity. It does not
  prove analytic convergence, a cross-color/cross-level intertwiner, either
  complete Hankel ladder, T-001, the Stieltjes bridge, or RH.
- `check_color_level_intertwiner_refinement.py` checks C-73's exact color
  sectors, matrix Pick defect, selector qualification, separable-filter and
  logarithmic-mixture algebra, and even-extension cocycle, plus C-74's
  higher-degree Pick formulas and exact mod-16 tensor convolutions. It does
  not prove the full Poisson/convergence arguments, a positive boundary
  current, either complete Hankel ladder, T-001, the Stieltjes bridge, or RH.
- `check_boundary_cocycle_tensor_refinement.py` checks the finite C-75/C-76
  shift factorization, physical valuation and terminal-horizon coefficients,
  Pascal and cell-current algebra, basis-correct color commutators, Pick
  boundary exhaustion, Fisher-current factors, mod-16 normalization, the
  corrected symmetric same-conjugate versus skew correlation allocation
  matrices, and exact collision labels. It does not prove the analytic
  theta-tail bounds, an operator-domain composition, either logarithmic Hankel
  ladder, T-001, the Stieltjes bridge, or RH.
- `check_orientation_current_refinement.py` checks C-77's corrected imaginary
  tensor involutions, fiber reversal, `O` and `A` identities, norm-saturated
  complex-structure Gram, shift-Wronskian reduction, component-ratio
  derivative, cross-sheet and horizon algebra, collision invisibility, and
  CE-070's finite determinants. It does not identify the Gram with C-55/C-70,
  prove a Hankel sign, T-001, the Stieltjes bridge, or RH.
- `check_c77_feature_composition_refinement.py` checks C-78's C-50
  central/contrast split, universal C-77 feature parametrization, canonical
  Volterra wrong-sign reserve, Fisher split, and finite-dimensional shadow of
  the bounded common two-parity transport cone. It does not construct the
  theta transport, prove its range or horizon limits, establish either Hankel
  sign, T-001, the Stieltjes bridge, or RH.
- `check_c78_transport_obstruction.py` checks C-79's sheet reconstruction,
  theta first-moment/source-position split, forced C-78 first row, simple-zero
  packet scaling, formal source quotient, and signed finite-horizon residual
  algebra. The analytic boundedness obstruction, multiplier domains, and
  weak-limit argument remain written mathematics; the checker proves no
  channel sign, T-001, Stieltjes bridge, or RH.
- `check_c79_unbounded_form_domain.py` checks C-80's sheet-parity
  conjugation, physical two-legged form, parity reduction, safe-core boundary
  commutator, augmented graph block, simple-zero second-iterate pole, and
  shifted finite-horizon quotient algebra. Weighted Paley-Wiener density,
  graph-core completeness, domain-trace witnesses, form closability, every
  Hankel sign, and all RH-facing conclusions remain written mathematics.
- `check_c80_tikhonov_regularization.py` checks C-81's scalar Tikhonov masks,
  exact transport/residual reconstruction, strict least-squares minimizer,
  logarithmic/arctangent potentials, signed one-over-pi mixed Bezoutians,
  simple-zero transport sign, two-channel Lyapunov blocks, residual
  determinant limit, shifted q-shear slots, and exact recombination. It does
  not prove completed-zeta decay, a zero theorem, graph-core density,
  continuous-kernel Hankel indefiniteness, Hardy reconstruction, operator
  limits, either parity sign, T-001, the Stieltjes bridge, or RH.
- `check_c81_two_scale_matrix_refinement.py` checks C-82's generic
  base/tail Hadamard reflection, Fourier-state frame and Wronskian, complete
  pointwise color-transport family, Tikhonov color residual, invariant jet
  metric, factorwise tensor, and anisotropic collision discriminators. It
  does not prove analytic theta convergence, operator domains, finite-horizon
  limits, either parity sign, T-001, the Stieltjes bridge, or RH.
- `check_c82_second_feature_refinement.py` checks C-83 through C-85's binary theta
  covariance and strict Schur reserve, label-log covariance, logarithmic
  zero-mode coefficient, nonquotient anti-invariant-jet coordinate change,
  dyadic log cocycle, renormalized-moment obstruction, tower-star diagonal
  completion gate, collision discriminators, and the `x=1` directed
  theta/digamma enclosure with explicit component, quadrature, and horizon
  tails. It does not prove the Mellin continuation, negative-ray asymptotic,
  common-horizon commutator limit, either parity sign, T-001, the Stieltjes
  bridge, or RH.
- `check_c85_gamma_boundary_refinement.py` checks C-86/C-87's completed-gamma
  pole and directed-weight algebra, half-line parity matrix and positive skew
  rotation, same-parity sign witnesses, one-atom gamma folds, continuum-anomaly
  bookkeeping, and the nonzero shifted-mask coefficient inside CE-078's
  defect. It does not prove
  the tempered-distribution limit, Carleman bound, noncompactness, graph-domain
  convergence, theta component limits, face/corner composition, either parity
  sign, T-001, the Stieltjes bridge, or RH.
- `check_c87_corrected_intertwiner_refinement.py` checks C-88/CE-079's nested
  commutator, complete source-label reconstruction, valuation tail, shifted-log
  shear, first-anomaly cancellation and retained higher current,
  commutator-slot difference normalization, source/state type discriminator,
  channel-grading obstruction, slot-to-target and quantitative full-form
  companion discriminators, and two-boundary orientation matrices.
  It does not prove the logarithmic graph estimates, component or horizon
  limits, an orientation-defect or residual sign, composition with the
  remaining source ledger, either Hankel channel, T-001, the Stieltjes bridge,
  or RH.
- `check_c89_boundary_order_refinement.py` checks C-89/CE-080's exact C-53
  channel sum and difference factors, translated-probe sign integrand,
  finite-horizon support reduction, simultaneous-channel `S>=abs(D)`
  criterion, doubled-boundary compression, outward rotation, and signed
  compression-defect algebra. It does not prove theta positivity or decay,
  sharp-mask graph passage, either complete channel sign, T-001, the
  Stieltjes bridge, or RH.
- `check_post_c89_strategic_synthesis.py` checks only the factor normalization
  between C-70's theta moments and coefficients and the finite symbolic
  telescoping `W_Psi(n+1)=1/a_n`. It does not prove the regularized integral
  domain, a Bernstein or Pick property, meromorphic one-separation, either
  Hankel channel, T-001, the Stieltjes bridge, or RH.
- `check_c90_mellin_loewner_obstruction.py` uses python-flint/Arb to enclose
  the exact four-node Loewner matrix for the fixed theta Mellin interpolation.
  It integrates a finite theta sum and adds proved left-endpoint,
  omitted-component, and positive-ray tails before certifying one exact
  integer-vector quadratic form as negative. It proves CE-081 only; it does
  not disprove ordinary Bernstein status, another interpolation, either
  Hankel sign, T-001, the Stieltjes bridge, or RH.
- `check_c91_weil_localization.py` checks C-91/CE-082's finite exact algebra:
  reflected-prime normalization, equivalent archimedean kernel factors, the
  quadratic-partition sign, the gamma factor and quarter value, phase-reversed
  prime-2 limiting signs, and finite row-diagonal dominance. It does not prove
  Bombieri's theorems, the compact-bump limit, analytic integrability or
  boundedness, global Weil positivity, either Hankel sign, T-001, the
  Stieltjes bridge, or RH.
- `check_c92_weil_schur_obstruction.py` checks C-92/CE-083's finite exact
  algebra: the Poisson-resolvent identity, endpoint Krein split, negative
  zero-frequency completed-Euler normalization, two-block Schur determinant,
  prime-power collision spectrum and scalar discriminator, distinct-prime
  tensor spectrum, and relative-phase tail reversal. The endpoint-null
  prime-star asymptotic, Bombieri and Suzuki theorem inputs, operator domains,
  horizon-flow candidate, global Weil positivity, either Hankel sign, T-001,
  the Stieltjes bridge, and RH remain written-proof obligations.
- `check_c93_suzuki_flow_obstruction.py` checks C-93/CE-084's finite exact
  algebra: the removable `r''(0)` value, the first three prime-power threshold
  coefficients, `Lambda(6)=0`, the normalized prime-2 phase-flip loss, and the
  elementary asymptotic scales behind the common-form and finite-log-energy
  shell obstructions. It does not prove Suzuki's theorem inputs, common-domain
  closure, logarithmic-symbol or packet estimates, ground-state regularity or
  flow, global Weil positivity, either Hankel sign, T-001, Stieltjes, or RH.
- `check_c94_suzuki_ground_regular.py` checks one finite-dimensional instance
  of C-94/CE-085's finite-rank spectral-lift construction, sampled finite
  logarithmic-hierarchy scale separation, and first-zero sign logic. It does
  not prove compactness, norm-resolvent continuity, Fourier or boundary-tail
  tightness, packet
  separation, a source-cluster identity, either Hankel sign, T-001, the
  Stieltjes bridge, or RH.
- `check_c95_suzuki_ground_cluster.py` checks finite exact analogues of C-95's
  ground-compression Gram identity, minimum/trace/maximum hierarchy,
  ground-compressed commutator cancellation, affine spectral-bottom
  concavity, oriented one-sided `log 4` and `log 6` bulk path-collision
  algebra, and reflection indefiniteness. It does not test commutation of the
  complete self-adjoint finite-interval prime operators and does not prove the infinite-dimensional form covariance
  or domains, a source-relative leakage bound, odd-sector positivity,
  energy-space zero-mode regularity, either Hankel sign, T-001, the Stieltjes
  bridge, or RH.
- `check_post_campaign_017_refinement.py` checks only the C-45 half-step
  diagonalization factors and the finite C-21 `x^2` reverse-multiplier
  algebra. It does not verify the completed-space domain proof, total
  positivity, either operator sign, T-001, the Stieltjes bridge, or RH.
- `check_post_campaign_017_spectral_refinement.py` checks only the finite
  Fourier-Bezoutian folds, de Branges numerator, a diagonal-Turan
  discriminator, the rational arithmetic after the parity-coset moment
  enclosures, the midpoint/heat-flow obstruction factors, and the CE-037
  finite quotient and exact stress-parameter algebra. It does not
  prove the analytic Fourier transform, the moment enclosures, the PF5
  interval certificate, either operator sign, T-001, the Stieltjes bridge,
  or RH.
- `check_c51_hardy_dyadic_refinement.py` checks only the finite parity-collapse
  factors, Gaussian folded-kernel arithmetic, mandatory dyadic derivative
  connection, rank-two cell spectrum, critical square coefficient,
  scaled-connection margin, L/N shift weight, and CE-042 asymptotic
  coefficient. It does not verify Hardy density, operator-domain closure,
  actual-theta Laplace asymptotics, a complete dyadic composition, either
  operator sign, T-001, the Stieltjes bridge, or RH.
- `check_c54_composition_refinement.py` checks only the complete twenty-term
  noncommutative ledger, its base/connection grouping, the source-blind cell
  obstruction, the scalar Bezoutian Leibniz origin calculation, and the finite
  product coefficient in the widened CE-042 gate. It does not verify the
  actual-theta moment certificate, operator domains, continuity-to-core
  passage, large-ray asymptotic, either operator sign, T-001, the Stieltjes
  bridge, or RH.
- `check_odd_jacobi_reflection_refinement.py` checks only the differentiated
  odd-lattice constants, exact zero-mode cancellation, aggregate reflection,
  all-pass logarithmic-derivative algebra, derivative involution metric, and the finite-cell
  reflection-only obstruction. It does not prove Poisson summation,
  convergence or operator-domain passage, either operator sign, T-001, the
  Stieltjes bridge, or RH.
- `check_component_lift_refinement.py` checks only the Freedman-coordinate
  component scaling, derivative and Mellin/Fourier factors, symmetric-horizon
  boundary correction, pair multiplicities and origin gates, and the first
  anisotropic representation-number collisions used in C-56/CE-045/CE-046.
  Its analytic convergence and divergence statements remain written proofs in
  the component-lift receipt.
- `check_anisotropic_allocation_refinement.py` checks only the C-57 component
  Euler-operator factorization, two-invariant profile, hyperbolic Fourier
  symbol, first angular split, quartic-axis discriminator, Hecke-shell sample
  multiplicities, and singleton-class algebra used in widened CE-021,
  CE-047, and CE-048. Endpoint Laplace estimates, shell convergence, operator
  domains, either parity sign, T-001, the Stieltjes bridge, and RH remain
  outside the checker.
- `check_green_boundary_refinement.py` checks only the C-58 theta
  preconditioner, smooth wave potential, multiplier-u current, score-curvature
  formula, exact odd-trace cancellation, reflected-sheet orientation, CE-049
  finite-strip DtN and two-cell retarded-Green discriminators, the generic
  modular odd-origin gate, and the two C-56 cell signs. Primitive-core
  integrations by parts, analytic decay, the common-horizon operator limit,
  either companion-kernel sign, T-001, the Stieltjes bridge, and RH remain
  written mathematics outside the checker.
- `check_curvature_candidate_refinement.py` checks only the corrected C-58
  origin formula and theta-component polynomial envelope, frozen two-channel
  ledger, C-59 light transport and reflected chain rule, and
  Fourier-Bezoutian collapse, C-60 base-stratum and unweighted-connection
  recurrence, generic exact sign discriminators, and the natural corrected-
  current family. Analytic convergence, theta tail asymptotics, finite-horizon
  operator topology, either parity sign, T-001, the Stieltjes bridge, and RH
  remain written mathematics outside the checker.
- `check_curvature_candidate_numerical.py` interval-certifies the negative
  C-58 origin curvature by a first-component plus absolute-tail enclosure and
  reproduces an actual-theta `C_-` sign transition with two non-interval
  quadratures plus cutoff refinement. Only the origin enclosure is a proof
  certificate.
- `check_c96_odd_prime_continuum.py` checks C-96's exact odd gamma/polar
  split, polar/Dirichlet kernel algebra, `f=1` continuous-prime-surrogate
  normalization, reflection-shell discriminator, and directed interval
  certificates for the logarithmic-form and digamma-multiplier bounds. It
  does not sign the von-Mangoldt discrepancy, prove odd Weil positivity,
  either Hankel channel, T-001, the Stieltjes bridge, or RH.
- `check_post_c98_strategic_synthesis.py` checks only CE-089's exact rational
  order-two translation minor and the finite C-22 covariance-midpoint and
  `M=2m` normalization algebra. It does not classify any theta kernel as
  PF-infinity, prove a Lee--Yang approximation, either complete channel sign,
  T-001, the Stieltjes bridge, or RH.
- `check_c99_lee_yang_candidate_formation.py` checks only the exact
  positive-addition discriminant, a sampled finite normalization of the
  uniform-dyadic midpoint polynomial's top coefficient gap, and the elementary
  all-level logarithmic cell-ratio inequality used by CE-090. The general
  top-gap identity, finite Lee--Yang theorem, local-uniform theta
  convergence, analytic cell comparison, any other theta-to-Ising model,
  either complete channel sign, T-001, the Stieltjes bridge, and RH remain
  written mathematics outside the checker.
- `check_c100_jensen_backstep_obstruction.py` checks a representative exact
  coefficientwise Jensen backstep and reuses C-90's rigorous Arb moment balls
  to certify that the actual-theta degree-three multiplier-test symbol has
  strictly negative discriminant. It also checks CE-092's exact degree-two
  dilation-average discriminant reduction; strict Cauchy--Schwarz is a written
  proof. It checks C-101's exact two-sequence score-matrix collapse and shift
  congruence, C-102's principal and minimal fixed-degree boundary completions,
  and their exact scalar C-100 recovery. It also certifies CE-093's
  actual-theta degree-two negative discriminant for the minimal action. It
  excludes only the universal diagonal coefficient-ratio, scalar positive-
  dilation-average, and canonical universal boundary-preserver mechanisms.
  The general backstep derivation, Stein endpoint argument, Borcea--Branden
  theorem interface, independently theta-defined actual-orbit cone,
  source-specific preservation on the Jensen family, either complete channel
  sign, T-001, the Stieltjes bridge, and RH remain written mathematics outside
  the checker.
- `check_c103_brownian_semilocal_synthesis.py` checks the exact critical-tilt
  normalization, the Arb-certified negative fourth cumulant used by CE-094,
  and the minimal four-translate triple-zero constraints. It does not verify
  the Brownian theorem or any semilocal operator statement.
- `check_c104_q3_semilocal_projection.py` checks the exact `p=2` Euler weight,
  coercivity and inverse coefficient, a noncommuting closed-range projection
  and trace-orientation model, and the minimal probe's unique prime-2
  correlation. The primary-source infinite-dimensional theorems and the sign
  of the Q=3 defect remain written mathematics.
- `check_c105_q3_certificate_framework.py` certifies the explicit rational
  prolate filter in operator and trace norm below `6e-23`, including every
  rational-root head leakage and the complete source tail. It also checks
  finite exact models of the compact-interior polynomial-filter identity and
  the correctly oriented inverse-Gram positive-trace theorem, plus the exact
  six-bump support, transform-zero, norm, and prime-autocorrelation ledger. It
  does not select a continuum trial span, compute the semilocal trace for that
  span, determine a defect sign, or prove a theorem-DAG edge.
- `check_post_c105_strategic_synthesis.py` interval-certifies CE-095's negative
  ordinary-ratio solid `PF4` Toeplitz minor and checks CE-096's four-step
  bridge-range zero line, CE-097's first tilted-Gamma-block covariance and
  mixed log-curvature, and C-106's generic two-point weighted-swap unitary and
  orbit-projection matrices exactly. It does not verify the Brownian/BES(3)
  path-law literature input, construct either C-22 intertwiner, prove either
  complete channel sign, or prove a theorem-DAG edge.
- `check_post_c106_weighted_swap_discriminator.py` checks C-107's generic
  two-point orbit bridge, source anti-orbit carrier, affine `K^2/4` reserve,
  scalar-Gram boundary, assignment-diagonal locality, and the constant/`Q=x`
  feature normalizations exactly. It does not derive the path law, certify the
  strict theta-kernel inequalities, construct either C-22 compression, prove
  either complete channel sign, or prove a theorem-DAG edge.
- `check_post_c107_orthogonal_source_synthesis.py` checks C-70's normalized
  `h` and logarithmic-derivative heat flows, the formal all-order `m_n`
  recurrence on finite symbolic jets, the exact scalar-variance obstruction,
  and the fixed diagonal-gauge residual. Reusing C-90's audited Arb moment
  balls, it certifies CE-100's negative `B1,N=2` residual quadratic. It does
  not verify the cited heat-flow or nonintersection theorems, exclude other
  diagonal or non-diagonal invariants, construct a C-22 diffusion or latent,
  prove either complete channel sign, or prove a theorem-DAG edge.
- `check_post_c107_affine_heat_rigidity.py` checks C-108's coherent affine
  residual, local double-pole coefficient, and forced Kummer coefficient
  recurrence; it also checks CE-102's normalized coupled-block recurrence and
  reuses C-90's audited Arb moment balls to certify `dot(p_1)>0` and the
  positive `N=1` scalar-repair witness. It does not prove the compact
  Hamburger/Cauchy-transform step, entire-function order comparison, cited
  heat-flow literature, any `N`-dependent or non-affine no-go, either Hankel
  sign, the Stieltjes bridge, or RH.
- `check_post_c108_nonaffine_heat_discriminators.py` checks C-109's exact
  Toeplitz--Hankel convolution and finite-cutoff residual, the scalar-ordering
  zero-row formulas, CE-103's directed `N=1` feasibility and all-real-parameter
  `N=2` orientation obstructions, the source Bezoutian and scale-neutral
  raw-moment defect, and the normalized connected-log germ's exact odd/even
  mixed coefficients and negative smallest even diagonal coefficient. It does
  not classify degree-dependent, differently normalized,
  wider-band, augmented, or cross-channel heat fields, prove either Hankel
  sign, the Stieltjes bridge, or RH.
- `check_post_c109_orthogonal_target_formation.py` checks C-110's exact
  Jensen/component-Thorin defect, CE-002's first logarithmic-moment failure,
  CE-104's `h_*` moments and its first seven exact tail coefficients, and the
  parity plus deficiency-point normalization of the selected finite Weyl
  ratio. Generic Andreief total nonnegativity, all-order `APF_m`, the analytic
  GGC equivalence, and the unproved large-horizon Weyl limit remain written
  mathematics outside the checker.
- `check_post_c110_weyl_shift_discriminator.py` checks C-111's exact
  even/odd resolvent reduction, the two-shift scalar discrepancy, the
  normalized odd-Herglotz positive defect, and CE-105's one-parameter
  normalization counterexample. It does not certify a large-horizon Weyl
  limit, a theta-specific shift cancellation, either Hankel sign, or RH.
- `check_post_c111_suzuki_tail_selection.py` checks C-112's exact C-28-to-
  Suzuki dilation, ordinary signed Volterra source, first arithmetic
  coefficients, archimedean origin slope, and CE-106's exponential-weight
  boundary. It does not prove ST2, a signed global cancellation estimate,
  either Hankel sign, the Stieltjes bridge, or RH.
- `check_post_c112_compensated_half_parameter.py` checks C-113's critical-
  gauge source algebra, explicit cumulative constant, rigorous first-prime
  sign change, CE-107 finite-data source transform, theta-one convolution
  square, and sharp finite-source transform. It does not prove UCHE for
  `0<c<=1/2`, ST2, either Hankel sign, the Stieltjes bridge, or RH.
- `check_native_campaign_019.py` is a finite normalization/regression surface
  for C-114's weighted-source factors, Bessel coefficients through its stated
  finite orders, shift-train and primitive-only witnesses, shared
  PNT-remainder factor of two, finite-prime torus second moment, generic
  Bohr-versus-anchor arithmetic witness, one-cell exponents, and dyadic-shell
  composition factor. It does not independently verify the PNT remainder
  theorem, the Bohr limit, the analytic one-cell bounds, the dyadic shell
  bound, UCHE, ST2, either Hankel sign, the Stieltjes bridge, or RH.
- `check_post_c119_strategic_synthesis.py` checks C-120's exact
  Hedenmalm-to-C-52 component normalization, the Freedman factor two, the C-01
  correction of Hedenmalm's missing Fourier factor two, the
  first-order pencil and theta-null-vector identities, CE-117's scalar local
  coefficient ledger and theta-asymptotic contradiction, and a finite cyclic
  multiplier analogue. It does not prove the boundary-spectrum theorem,
  strong commutation, form closability, a legal zero-independent domain, a
  positive metric, either Hankel sign, the Stieltjes bridge, or RH.
- `check_post_c120_metric_target_formation.py` checks C-121/CE-118's exact
  commutator and right-inverse gauge algebra, causal trace wedge, Green mode
  residual, retained augmented forcing, local two-state coefficient equations,
  divergence-pencil bulk anomaly, and direct trace-augmentation dichotomy. It
  does not prove density, nonclosability, the Green kernel, theta
  autocorrelation monotonicity, the half-period sine argument, endpoint-domain
  completeness, a different positive metric, either Hankel sign, the
  Stieltjes bridge, or RH.
- `check_post_c121_strategic_synthesis.py` checks C-122's representative exact
  canonical coefficient-minor rescaling, a rational fixed-center q-Pascal
  bidiagonal step, the centered-defect and C-100 ratio algebra, and the
  directed actual-theta `H_(1,2)>0` enclosure. It does not reproduce the
  primary paper's missing ancillary certificate suite, verify its uniform
  analytic tail theorem, propagate into the critical wedge, prove all
  Toeplitz minors, either Hankel sign, the Stieltjes bridge, or RH.
- `check_post_c122_coefficient_critical_wedge.py` checks C-123's representative
  centered-remainder telescopes, fixed-center q-Pascal LDL signature, exact
  generic signature-aware Schur congruence used in the written parity-block
  derivation, legal interior order-three formula, and
  CE-119's rational Hausdorff-CM scalar counterexample. It proves no
  actual-theta CM theorem, recursive factorization, Nuttall sign regularity,
  coefficient boundary, PF-infinity, either Hankel sign, the Stieltjes bridge,
  or RH.
- `check_post_c123_nuttall_tail_source.py` checks C-124 through C-126's
  normalized one-component first-tail Wronskian formulas, exact polynomial
  sign comparisons, complete-tail endpoint squares, arithmetic density
  inequalities, CE-120's directed-Arb bare order-five failure, CE-121's scalar
  jump obstruction, and CE-122's directed-Arb negative first homogeneous
  mixed-component coefficient. It does not prove the complete theta tail is RR5,
  the mixed `J_p` candidate, an all-order coefficient theorem, either Hankel
  sign, the Stieltjes bridge, or RH.
- `check_post_c126_jp_certificate.py` rigorously certifies C-127's strict
  mixed `J_p` inequalities for `2<=p<=5` on the complete domain
  `s>=x>=0`. It checks the exact gamma-endpoint gap polynomials, all
  one-component coefficients, 40,800 directed compact Taylor enclosures with
  explicit derivative tails, the normalized far-ray cofactor-error bound,
  and CE-123's two negative labeled `J_5` packages. Together with C-126 and
  Nuttall's independently audited sufficient criterion, this proves the
  complete first-tail kernel is `RR5`. This checker alone proves no strict
  `k=4` coefficient endpoint, one-sided coefficient prefix, order above five,
  Hankel sign, Stieltjes bridge, or RH; the separate C-128 checker supplies the
  order-five coefficient closure.
- `check_post_c127_fifth_order_boundary.py` certifies C-128's complete strict
  order-five consecutive-coefficient result. It checks the zero-padded
  canonical scaling and dual Jacobi--Trudi reduction, encloses `A_0` through
  `A_8` from the complete theta integral with explicit endpoint,
  theta-component, and superexponential-tail errors, and evaluates every
  `D(k,5)` for `0<=k<=4` by two directed routes. It also certifies CE-124's
  negative actual `n=2` normalized `J_6` package and a positive aggregate
  origin `W_6` discriminator. The checker does not prove the written strict
  C-124/C-127 tail composition, `RR6`, any order above five, either Hankel
  sign, the Stieltjes bridge, or RH.
- `check_post_c128_sixth_order_dominance.py` certifies C-129's complete
  first-tail sixth-order arithmetic dominance theorem. It verifies the exact
  C-126 normalization, sharpened five/six-term incomplete-gamma bounds, 440
  whole-cell directed Taylor enclosures on `[pi,pi+22]`, exact remote indices
  two through four, every omitted Gaussian tail, and a normalized cofactor-
  error proof on `Q>=25`. Together with C-127 and Nuttall's audited sufficient
  criterion, this proves the complete first-tail kernel is `RR6`. It proves no
  order-six coefficient boundary by itself, order above six, Hankel sign,
  Stieltjes bridge, or RH; the separate C-130 checker supplies the order-six
  coefficient closure.
- `check_post_c129_sixth_order_boundary.py` certifies C-130's complete strict
  order-six consecutive-coefficient result. It checks the zero-padded
  canonical scaling, exact C-124 threshold/orientation, and dual Jacobi--Trudi
  reduction; encloses `A_0` through `A_10` with explicit left, omitted-theta,
  and superexponential-right error ledgers; and evaluates every `D(k,6)` for
  `0<=k<=5` through direct Arb, exact expanded-polynomial, and reciprocal-dual
  routes. The strict `k>=6` composition remains a separately audited analytic
  proof. This checker proves no order above six, all-order coefficient
  theorem, Hankel sign, Stieltjes bridge, or RH.
- `check_post_c130_seventh_order_dominance.py` certifies C-131's exact
  seventh-order allocation and strict first-component dominance for every
  `Q>=pi`. It uses 100 whole-cell directed Taylor certificates on
  `[pi,pi+31]`, corrected `Q^48 u^21` normalization on `Q>=34`, exact dominant
  theta indices, complete omitted-index tails, and both incomplete-gamma
  endpoints. The compact and far regions overlap. The checker itself stops
  before the separately audited composition to the complete seventh
  Wronskian and `RR7`; it proves no order-seven coefficient theorem, Hankel
  sign, Stieltjes bridge, or RH.
- `check_post_c131_seventh_order_boundary.py` certifies C-132's complete
  strict order-seven coefficient boundary. It checks zero-padded canonical
  scaling, the exact C-124 threshold/orientation, the dual Jacobi--Trudi
  reduction, the exact `A_0,...,A_12` input range, and complete
  `{left,theta,right}` error ledgers. Direct Arb, exact expanded-polynomial,
  and directed dual determinants are individually positive for every
  `D(k,7)`, `0<=k<=6`. The strict `k>=7` composition remains a separately
  audited analytic proof. This checker proves no order above seven, all-order
  coefficient theorem, Hankel sign, Stieltjes bridge, or RH.
- `check_post_c132_eighth_order_transition.py` certifies C-133 and CE-125.
  It derives the exact complete-local/single-remote order-eight ledger,
  proves strict first-component dominance at `Q=pi` using exact parity and a
  complete remote tail, and separately proves the complete eighth Wronskian
  has the wrong sign at exact `Q=9/2`. The latter certificate retains all
  local theta tails, the actual incomplete-gamma entries through remote index
  four, and every omitted remote index. The written exponent-56 confluent
  argument therefore excludes complete first-tail `RR8`. It does not
  determine `D(k,8)`, any higher iterated tail, either Hankel sign, the
  Stieltjes bridge, or RH.
- `check_post_c133_second_tail_synthesis.py` certifies C-134's two frozen
  second-tail order-eight signs and CE-126's raw local/componentwise
  obstruction witnesses. It checks the exact one-column orientation,
  two-remote source factor, `Y` Jacobian, derivative range, complete theta
  tails, and integrated incomplete-gamma bounds. It proves no all-`Q`
  second-tail sign, `RR8`, `D(k,8)`, all-order theorem, either Hankel sign,
  the Stieltjes bridge, or RH.
- `check_post_c134_second_tail_global.py` certifies C-135's complete all-`Q`
  second-tail eighth Wronskian sign. It combines 165 rigorous whole-cell
  Taylor enclosures on `[pi,pi+55]` with an overlapping `Q>=58` symbolic
  one-component expansion, complete analytic remainders, and all 255
  nonempty normalized theta-tail column subsets. The checker passed
  independent 180- and 240-digit audits. The separately audited C-133,
  Nuttall, and C-124 interfaces compose this finite sign to second-tail `RR8`
  and strict `D(k,8)>0` only for `k>=8`; the eight boundary cases, every
  higher order, both Hankel ladders, the Stieltjes bridge, and RH remain open.
- `check_post_c135_eighth_order_boundary.py` certifies C-136's eight remaining
  zero-padded coefficient determinants `D(k,8)>0` for `0<=k<=7`. It computes
  directed theta-moment balls through `A_14`, retains left, omitted-index, and
  right-tail errors, and requires agreement and strict positivity from direct,
  transposed, subset-DP, exact expanded-polynomial, and dual Jacobi--Trudi
  evaluations. Combined with the separately audited C-124/C-135 tail, this
  closes order eight for every center only. It proves no order nine, all-order
  coefficient theorem, Hankel ladder, Stieltjes bridge, or RH conclusion.
- `check_post_c136_order_nine_discriminator.py` certifies C-137 and CE-127.
  It builds the exact sequence `(T2,-T1,S0,...,S14)`, retains theta components
  one through eight, encloses every later component, and evaluates the ninth
  Wronskian by Arb LU and division-free subset DP. Strict positive values on
  both sides of a strict negative `Q=109/27` witness prove that the complete
  second-tail ninth Wronskian changes sign and exclude only literal `K_2 in
  RR9`. The checker determines no `D(k,9)`, later tail, all-order theorem,
  Hankel ladder, Stieltjes bridge, or RH conclusion.
- `check_post_c137_third_tail_discriminator.py` certifies C-138 and CE-128.
  It derives the exact `(T3,-T2,T1,-S0,...,-S13)` sequence, evaluates the
  logarithmic-square incomplete-gamma source with complete theta tails, and
  requires agreement of Arb LU and subset DP. The strict negative `Q=4`
  witness excludes only literal `K_3 in RR9`; `D(k,9)`, the fourth tail, and
  every all-order or RH-facing conclusion remain open at this checkpoint.
- `check_post_c138_fourth_tail_global.py` certifies C-139's complete-ray fourth-
  tail ninth Wronskian sign. It combines 325 closed-cell Taylor certificates
  through `pi+77` with an overlapping `Q>=63` proof using exact `Q^-33`
  Volterra remainders, the full 21-monomial pure ledger, and all 511 nonempty
  theta-tail column subsets. Separately audited tail inheritance, Nuttall, and
  C-124 interfaces give `K_4 in RR9` and strict `D(k,9)>0` for `k>=10`. The
  ten boundary centers were still open at the C-139 checkpoint and are closed
  by the following two C-140 checkers. Order ten, all orders, both Hankel
  ladders, the Stieltjes bridge, and RH remain open.
- `check_post_c139_ninth_order_boundary.py` certifies C-140's ten zero-padded
  order-nine boundary determinants with the pinned canonical moment source.
  It exhaustively aggregates each exact `9!` permutation ledger, checks the
  positive coefficient scaling and the `1/H(-z)` dual orientation, and proves
  all ten signs through Arb LU, transpose, subset DP, exact collected
  polynomials, and dual determinants with complete source errors.
- `check_post_c139_ninth_order_boundary_independent.py` rederives the same ten
  signs without the canonical moment helper. It integrates the positive-`u`
  theta source on seventeen rational cells with twelve retained components,
  derives independent endpoint and omitted-index bounds, and certifies the
  hardest center again by the complete `362880`-term Leibniz sum. Together
  with C-139's disjoint `k>=10` tail these checkers prove `D(k,9)>0` for every
  integer `k>=0`, but no order ten, induction, all-order coefficient theorem,
  Hankel ladder, Stieltjes bridge, or RH conclusion.
- `check_post_c140_order_raising_synthesis.py` reproduces the exact finite
  algebra supporting C-141's theta-component tail normal form and fixed-order
  far-sign theorem. It checks representative shifted-Touchard determinants,
  the C-135/C-139 leading constants, CE-129's generic fractional-smoothing
  obstructions, CE-130's source-free order-raising obstruction, the factorial
  boundary half-wedge, and the signed Riemann--Liouville calibration. The
  arbitrary-order dominated asymptotic remains a written proof, and the
  checker proves no global `RR_r`, critical-depth law, boundary theorem,
  order-ten sign, Hankel ladder, Stieltjes bridge, or RH conclusion.
- `check_post_c141_mixed_tail_boundary.py` certifies the finite algebra behind
  C-142's mixed-tail continuation: negative-integer traces and zero padding,
  row reversal through order six, the even Vandermonde and factorials through
  order four, and forced-zero quotient normalization through order six. It
  also gives directed complete-source Arb certificates for CE-131's opposite
  signed-order origin orientation and strict negative `r=4,k=0` interior
  pointwise integrand. The arbitrary-order distributional/Andreief statements
  remain written proofs, and no determinant sign, all-order theorem, Hankel
  ladder, Stieltjes bridge, or RH follows.
- `check_post_c142_michalowski_gate_a.py` uses directed Arb arithmetic to
  certify C-143's corrected operative theta tubes, saddle-continuation margins,
  global and local sector gates, phase/contour error budget, zero-free reserve,
  and all-degree coefficient constant. It also certifies CE-132's exact
  counterexample to the unrestricted printed tube lemma. Gate B, Gate C, the
  reported cubic wedge, coefficient boundaries, Hankel ladders, the Stieltjes
  bridge, and RH remain outside this checker's authority.
- `check_post_c143_michalowski_gate_b.py` certifies representative exact
  q-Pascal `LDL^T`, auxiliary group, signature-whitening, and all-degree
  response identities, together with the rational scalar margins behind
  C-144's written uniform generator proof. It merges duplicate fixed-center
  algebra with C-122/C-123 and proves no Gate C nonlinear estimate, cubic
  wedge, coefficient sign, Hankel ladder, Stieltjes bridge, or RH conclusion.
- `check_post_c144_michalowski_gate_c.py` certifies C-145's centered and model-
  assembly identities, CE-133's two exact missing-domain discriminators, the
  corrected geometric normalization, reversal-sign parity, and directed
  nonlinear envelope for `k>=10^18 r^3`. The arbitrary-order theorem also
  depends on the written analytic derivation in the Gate C receipt. It proves
  nothing in the complementary critical cone and no Hankel, Stieltjes, or RH
  conclusion.
- `check_post_c145_critical_cone_synthesis.py` verifies C-146's conditional
  Hermite--Genocchi sign/factorial composition, CE-134's exact generic
  curvature-plus-far-tail obstruction, and CE-135's directed actual-theta
  counterexample `F_(5,3,0)^(4)(3)<0` with explicit left, theta-component,
  and right tails. It does not decide the weighted Hermite--Genocchi average,
  any unresolved coefficient determinant, either Hankel ladder, Stieltjes, or
  RH.
- `check_post_c146_diagonal_tail_order_ten.py` certifies C-147's complete-ray
  sixth-tail tenth-Wronskian sign. It combines 635 exact rational whole-cell
  Taylor certificates through `pi+125` with an overlapping `Q>=128` theorem
  using a 64-term Volterra ledger, the exact degree-418 determinant of
  valuation 45, the determinant-one Pascal congruence, and all 1023 nonempty
  perturbed-column subsets. Separately audited one-column inheritance,
  Nuttall, and C-124 interfaces give `K_6 in RR10` and strict `D(k,10)>0` for
  `k>=12`; zero padding gives `D(0,10)>0`. The eleven centers `1<=k<=11`,
  every higher order, both Hankel ladders, the Stieltjes bridge, and RH remain
  open.
- `check_post_c147_joint_saddle_target.py` calibrates C-148's balanced moment
  indexing, row reversal, `J/B` adjoint factor, Darboux coefficient recurrence,
  strict open-chamber boundary, and pure first-component reverse orientation.
  It also gives CE-136's directed complete-theta certificate
  `epsilon_8 W_8[B](1/10)<0`, retaining twelve components and enclosing the
  complete omitted Gaussian tail. The arbitrary-order Andreief, integration-
  by-parts, Chebyshev, and sign-regularity results remain written proofs. The
  checker proves no uniform reserve-dominance asymptotic, unresolved
  coefficient sign, Hankel ladder, Stieltjes bridge, or RH conclusion.
- `check_post_c148_reserve_ensemble.py` calibrates C-149's beta-convolution and
  normalized-Haar HCIZ constants, C-150's collision-safe multiset grouping,
  equal-color translation, and Charlier--Laguerre coefficient, and gives
  CE-137's directed order-eight one-`n=2` quotient below `-1.92`. The
  arbitrary-order exterior estimate and equal-color theorem remain written
  proofs. The checker proves no heterogeneous mixed-color estimate, complete
  slab, Hankel ladder, Stieltjes bridge, or RH conclusion.
- `check_post_c150_collision_profile.py` calibrates C-151's exact
  center/deviation Jacobian, interpolation factorization and nodal conjugation,
  uniform and fixed-r collision exponents, full-reserve saddle bookkeeping,
  and the exact order-six/order-eight one-`n=2` sign comparison. The
  arbitrary-order Chebyshev perturbation, normalization lower bound, tube upper
  bound, and confluence asymptotic remain written proofs. The checker proves no
  heterogeneous-quotient amplification bound, all-center crowding estimate,
  complete slab, Hankel ladder, Stieltjes bridge, or RH conclusion.
- `check_post_c151_confluence_stability.py` calibrates C-152's exact
  derivative-polynomial formula, confluent `B_1` Hankel determinant,
  total-collision heterogeneous color ledger, Gaussian-tail constants, and
  final `r^(30r^2)` power bookkeeping. The written audit owns the arbitrary-
  order Hermite--Genocchi, theta-tail, HCIZ, and quotient-supremum proof. The
  checker proves no crowding estimate, regular-region bound, complete slab,
  Hankel ladder, Stieltjes bridge, or RH conclusion.
- `check_post_c152_all_center_crowding.py` calibrates C-153's generalized-
  Vandermonde/Schur factorization, exact `J` column expansion, four-factor
  collision exponent, selected radius composition, and conservative center-
  integral constants. The written audit owns the arbitrary-order Schur,
  HCIZ-tail, all-center integration, and probability proof. The checker proves
  no regular-region estimate, complete slab, Hankel ladder, Stieltjes bridge,
  or RH conclusion.
- `check_post_c153_orbital_reduction.py` calibrates C-154's finite
  heterogeneous color-permutation ledger, exact single-`B_2`-column permanent
  factor, rational theta-tail budgets, exponential threshold, shifted-`I`
  insertion ratio, and CE-138's rank-two `coth(D/2)` pointwise obstruction.
  The written audit owns the arbitrary-order infinite-color, marked-cell,
  Tonelli, integrability, and conditional composition arguments. The checker
  proves no orbital free-energy estimate, regular-region limit, complete slab,
  Hankel ladder, Stieltjes bridge, or RH conclusion.
- `check_post_c154_paired_radial.py` calibrates C-155's single-factorial
  paired-cube orientation, Euler degrees, paired collision exponent,
  Bernstein/Pascal reconstruction, exact low-rank radial signs, complex-root
  shortcut obstruction, bounded derivative-minor diagnostics through `r=5`,
  CE-139 balanced separated stress, and the arithmetic after the explicitly
  unproved radial premise. The written audit owns the arbitrary-order chamber
  unfolding, center integration, hard-wall divergence, and conditional
  virial implication. The checker proves no all-r Pascal/Pluecker sign,
  integrated orbital verdict, complete slab, Hankel ladder, Stieltjes bridge,
  or RH conclusion.
- `check_post_c155_global_cancellation.py` calibrates C-156's exact
  common-coordinate derivative reduction, both all-r endpoint formulas,
  weighted Young-lattice raising law, Volterra monomial action, and CE-140's
  local-gate and weak root-parameter-monotonicity obstructions. It also
  calibrates C-157's exact Pascal--bidiagonal factorization, rencontres
  initial-minor formulas, and consecutive-column positive regrouping, plus
  the non-gating separated-run product-binomial tensor observation. The default mode checks
  every full weighted-Pascal minor through `n=5`; `--extended` reaches `n=6`;
  `--exhaustive-original` reproduces every positively scaled original
  derivative polynomial through rank eleven with byte-exact hashes; and
  `--exhaustive-weighted-pascal` checks all `58,785` strict irreducible
  weighted-Pascal minors at `n=10`. The written proof, not finite checking,
  owns C-157's all-size pointwise and consecutive-run theorems. These checks
  prove no full arbitrary-gapped coefficientwise theorem, all-r C-155 sign,
  radial inequality, orbital verdict, Hankel ladder, Stieltjes bridge, or RH
  conclusion.
- `check_post_c158_cyclic_heat_discriminator.py` calibrates C-159's circle
  heat/source multiplier, C-22 and C-56 factors, unequal-modulus heat-time
  map, determinant mixed Leibniz term, CE-141's directed integer and
  half-integer cyclic witnesses, the matched-index/all-pairs decomposition,
  and the exact two-time negative direction against a fixed-scalar
  matched-index PSD-remainder repair. The written receipt and primary cyclic
  Gaussian theorem own the analytic and all-order scope. The checker proves
  no complete C-22 sign, Hankel ladder, Stieltjes bridge, or RH conclusion.
- `check_post_c159_two_particle_discriminator.py` calibrates C-160's
  square-root all-pairs norm, symmetric and antisymmetric exchange-sector
  factors, the A/B/C heat-coordinate substitutions, the exact transport
  discrepancy required by the natural free B-ray exchange architecture, the
  single- and two-interval common-total-energy source multipliers, and the
  four-term compression forced by unequal tensor assignments. The written
  receipt and primary noncollision theorem own the infinite-dimensional,
  chamber-normalization, strict-diagonal, and analytic scope. The checker
  proves no parity-complete C-22 transport, aggregate semigroup or dilation,
  Hankel ladder, Stieltjes bridge, or RH conclusion.
- `check_native_campaign_020.py` calibrates C-161's component heat derivative,
  two-mode no-homogenization ratio, A/B forward rays, and C fixed-product
  counterflow, together with C-162's finite compression-leakage identity and
  smallest unequal-assignment color coefficient. The written closeout receipt
  owns the infinite-dimensional, domain, continuity, and route-disposition
  proofs. The checker constructs no endpoint semigroup and proves no C-22
  sign, Hankel ladder, Stieltjes bridge, or RH conclusion.
- `diagnose_post_c122_signature_blocks.py` reproduces the actual-theta
  order-five through order-seven signature-block spectra after explicitly
  discarding the input Arb radii. Its output is diagnostic only.
- `diagnose_c104_q3_semilocal.py` uses three odd periodic log grids and
  floating SVD constraints to reproduce a negative finite-model approximation
  to an intended legal 17-common-bump triple-zero family. Its exact continuum
  witness, projection, mode, window, and inverse-trace tails are uncontrolled,
  so it has no counterexample or proof authority.
- `run_numerical_diagnostics.py` runs truncated theta quadrature, finite
  Hankel diagnostics, finite integer complete-alternation diagnostics for the
  selected Mellin-ratio candidate, the CE-036 five-by-five PF5 interval reproduction with
  an explicit super-exponential theta-tail perturbation bound, and the C-58
  curvature diagnostic, and the explicitly non-rigorous C-104 Q=3 periodic
  Sonin diagnostic.
- `requirements.lock.txt` records the exact audited dependency versions.

Install the pinned packages into an ignored environment, activate it, then run
the `SYS-FULL` verification target. The directed C-90 enclosure is proof
evidence only for CE-081's finite counterexample; the C-91 checker has only
the finite-algebra scope stated above; and the C-96 directed enclosure
certifies only the stated finite Schur and scalar bounds. Passing output is
never an all-order proof or a proof of RH.
