# Fixed-point Cartesian transport on staging

[chart_fixed.py](chart_fixed.py) measures the arithmetic cost of producing
a complete 106-coefficient jet per HNF at one center. It retains the
original literal method and the [320-bit Fourier control](chart_fourier.md).
The candidate shares the same spectral samples and chart formulas.
It replaces both factorial-weighted convolutions with polynomial recurrences
on groups of eight rows. Each physical row keeps its own coefficients,
rounding error, identity and share of the analytic allowance.

## Reproduce the comparison

Use the workstation staging environment from [the Cartesian benchmark](chart_fourier.md)
on an x86-64-v4 CPU exposing AVX-512 IFMA. Use the explicit ISA below
to match the library's CPU check. Build only the translation unit
below. It includes the original Cartesian source so both native entry
points use the same validation, eta and Fourier routines. Set PLAN to a
private level90-plan.v1 and use a fresh directory per invocation.

~~~sh
g++ -std=c++20 -O3 -march=x86-64-v4 -mavx512ifma -mtune=znver4 \
  -Wall -Wextra -Werror -fopenmp -fPIC -shared \
  -Wl,-z,defs -I"$D/include" -I"$D/include/x86_64-linux-gnu" chart_fixed.cpp \
  -L"$D/lib/x86_64-linux-gnu" -lflint -lmpfr -lgmp -o "$A/libchart_fixed.so"
export CHART_FIXED_LIBRARY="$A/libchart_fixed.so"
python3 -B -m unittest -v test_chart_fixed
python3 -B chart_fixed.py --library "$CHART_FIXED_LIBRARY" \
  --plan "$PLAN" --out "$A/check-prefix" --samples 257 --rounds 1
python3 -B chart_fixed.py --library "$CHART_FIXED_LIBRARY" \
  --plan "$PLAN" --out "$A/check-full" --rounds 2
~~~

The 257-row example exercises a partial SIMD group. The full run evaluates
the signed plan independently from each complete matrix. The program
checks every wire, then compares signed results. The direct controls
evaluate the original form and include a boundary point. Use the original
calculation if the processor lacks the needed instructions or the input
lies outside the experimental coordinate, coefficient or accuracy limits.
The staging program fails a violated bound and never substitutes a zero.

As in the 320-bit comparison, this is a bounded, in-memory experiment.
Three complete matrices together occupy 984,711,168 bytes. During repeated
trials account for a fresh matrix, the native working tables, forked
preparation, the signed control and any other guest activity. Each
completed report has a plan, source and library identity. Interrupting
a short comparison loses the uncommitted run. An experiment needing a
long-running job or continued batches requires separate recovery design.
The [installed option](README.md#optional-cartesian-fourier-charts)
uses the same fixed kernel and [sheet orbits](sheet_orbits.py), with
durable groups, selective recovery and a tighter analytic certificate.
The standalone comparison here retains its original common model charge.

## Chart storage and timings

For each band and degree j the [shared transform](chart_fourier.cpp)
computes the finite 320-bit ball for j! Hⱼ. Each chart index belongs
to exactly one band. Before the next transform overwrites those balls,
the thread running that band checks both components and encodes Hⱼ
in slot j of the target chart. Its private [preparation worker](chart_fixed_prepare.hpp)
multiplies by a ball for 2¹⁸⁰/j! and checks the full rounding discrepancy
described below. All threads finish their checks before any transport.
A failed band or nonfinite ball returns code 4. An out-of-range or
insufficiently accurate fixed conversion returns code 5.

The fixed chart table takes 180 × 64 bytes per chart, or 88,876,800
bytes for 7,715 charts. It requires no parallel table of all 320-bit
chart coefficients. The sample and spectrum arrays, the temporary
folded modes and transform outputs on active threads, the wire matrix
and the other working storage still contribute to peak memory. The
independent 320-bit transport retains its own full ball table.

Read the following times in report.json.

* The literal control runs once. The native trials alternate which method
  runs first. The native spectrum and charts are regenerated on each call.
  The same exact mapping of HNFs to charts is computed once.
* The native `sample` and `spectrum` phases evaluate the cusp samples
  and form their normalized Fourier coefficients. The `horizontal`
  phase includes chart allocation, folding, transforms and checked
  chart storage. In the fixed path this includes removing the factorials,
  verifying the balls and encoding Q180. The control copies the weighted
  balls in reverse degree order for its convolution.
* The median `transport` time covers coordinate preparation, the
  polynomial transform and the final Q144 integers and Q192 radii.
  It starts with a ready chart table. For comparisons against a method
  that converts a whole ball table during transport, add `horizontal`
  and `transport` within each trial before computing a median. Compare
  full calls to include setup, final cleanup and Python unpacking.
* The method median including geometry adds the entire shared geometry
  cost to each median call time. The CPU totals include completed child
  work. External measurement of publication, filesystem checkpoints or
  package invocations is separate. The experiment claims no performance
  for unmeasured densities or other CPUs.

## The change of variables

The [Fourier derivation](chart_fourier.md) supplies the same finite
degree-179 secondary polynomial H in both methods. Let t = 4s with
|t| ≤ 1. The normalized primary polynomial through degree 105 is

~~~text
J(t/4) = λ H(β + λt/(4+μt)) / (1 + μt/4)².
~~~

Define γ = λ/2, d = −μ/4. Compute modulo t¹⁰⁶ and use the sum of
complex coefficient magnitudes as the polynomial norm.

1. Apply Horner to form P(u) = H(β+u/2). Multiplying by β+u/2
   contracts this norm by a factor at most |β|+1/2 < 2/3.
2. Use P(γt/(1−dt)). For each Horner step the old polynomial R is
   multiplied by γt/(1−dt). Its product has constant zero and successive
   coefficients Uₖ = γ Rₖ₋₁ + d Uₖ₋₁. Add the next coefficient of P
   at degree zero. The operator norm is at most |γ|/(1−|d|) < 3/4.
   The substitution has zero constant, so P above degree 105 is never
   needed. In contrast, the first step includes all 180 terms of H.
3. Apply the inverse linear factor twice. Each pass solves
   Vₖ = Rₖ + d Vₖ₋₁, starting from V₀ = R₀. Multiply by λ.

Truncation in this algebra retains all contributions to the requested
coefficients. The use of t already scales degree j by 4⁻ʲ.
The [preparation worker](chart_fixed_prepare.hpp) checks the same exact
geometry as the 320-bit control, including |β|² ≤ 2/81, |μ| ≤ 1 and
|λ| ≤ 10/9. Multipliers are computed from their exact rational
numerators and common denominator. Each real part is floored in Q180
after applying the proper factor and sign. The gate on each converted
real or imaginary chart component requires magnitude strictly below
2¹⁸ and a discrepancy no larger than 2⁻¹⁶⁴ including uncertainty in the
source ball, inverse factorial and Q180 rounding.

## Integer arithmetic and range proof

Write B = 2⁵², ε = 2⁻¹⁸⁰. Each signed Q180 integer is stored in
four radix-B digits. The low three are ordinary residues and the top
one is sign extended. Each vector carries the same digit of eight
independent rows. The native [kernel](chart_fixed.cpp) uses 52-bit
integer multiply-add instructions. Each product of two digits contributes
its low part at position i+j and its high part at position i+j+1.

For signed operands x,y, the four unsigned digits represent x+Iₓ B⁴
and y+Iᵧ B⁴ with the negative indicators I. Subtract Iₓ times the
unsigned y shifted by four digits and the symmetric correction for x.
The result is xy modulo B⁸. Using the sign-extended top digit in the
last correction has the same residue. The sign of a negative imaginary
multiplier is applied before multiplication.

To compute degrees 3 through 7 of the product we omit the terms of
digit pairs with i+j < 2 and the low halves with i+j = 2. Their total
is nonnegative and below B² + 2B³ + 3B³ < 6B³. There are at most four
products per real dot. Any additional chart component or previous
coefficient, including the factor 1/2, is injected exactly. Each retained
accumulator has fewer than 64 digit magnitudes before normalization,
so its signed sum fits in 64 bits. The 180-bit shift drops three full
digits and 24 more bits. The implementation adds each carry to the
next unnormalized digit and forms each result slice by an arithmetic
right shift and a wrapping left shift. Working modulo B⁸ cannot affect
the low 208 result bits. After the 180-bit shift, even the full 64-bit
upper storage word is unaffected by that modular reduction.

The final floor in each dot gives absolute error below
(1 + 24/2²⁴) ε per real component. A complete 106-term polynomial step
therefore has local error less than L = 512ε. Multiplier error is below
2ε in complex magnitude. The [rational proof check](chart_fixed.py)
bounds intermediate norms M and total discrepancies E from the exact
finite Fourier polynomial. All bounds below apply to computed partial
polynomials, allowing induction on their lengths and on prefixes of a
linear solve.

* The encoded β multiplier still gives a contraction below 2/3. Each
  encoded complex H coefficient has magnitude below 2¹⁹. Thus
  M₁ ≤ 3(2¹⁹+L) < 2²¹. Using the latter upper bound,
  E₁ ≤ 3(2⁻¹⁶³ + 2ε·2²¹ + L) < 2⁻¹⁵⁵.
* Put D = 1/4 and G = 5/9. The second substitution has computed operator
  norm at most (G+2ε)/(1−D−2ε) < 3/4. Consequently
  M₂ ≤ 4(2²¹ + L/(1−D−2ε)) < 2²⁴. The product tail U is the nonconstant
  part of the resulting polynomial and obeys the same norm bound.
  Against the exact substitution this gives
  E₂ ≤ 4(2⁻¹⁵⁵ + (4ε·2²⁴ + L)/(1−D)).
* For each inverse linear factor take
  M′ = (M+L)/(1−D−2ε) and E′ = (E+2ε M′+L)/(1−D).
  Finally use M′ = (10/9+2ε) M+L and E′ = (10/9) E+2ε M+L.

Every intermediate magnitude is strictly below 2²⁷, within the signed
208-bit range at Q180. The transport discrepancy is below 2⁻¹⁴⁶ per
row. Rounding to Q144 uses floor(x/2³⁶+1/2) on signed integers.
Each component's absolute residual comes from its actual low 36 bits.
In Q192 add the residual sum times 2¹² to the transport allowance 2⁴⁶.
The same [analytic chart allowance](chart_fourier.md) then applies once
per occurrence. Complete plan values also include their Taylor tails.

## Checks

The two Fourier implementations must agree within their arithmetic
allowances **after removing the entire common analytic charge**.
Each must also agree with literal charts within the respective full
row enclosures. A comparison uses the sum of complex differences,
rounded outward in Q192 at every degree. Checking final signed values
alone could hide two errors of opposite sign.

The [component tests](test_chart_fixed.py) independently expand the
rational transform by exact Gaussian-integer binomial sums. They
exercise all lanes, final incomplete vectors, coordinate extrema,
nonbinary denominators, both signed half ties and coefficients just
inside the allowed magnitude. A separate scalar calculation on unbounded
integers emulates the discarded products, negative carries, final
rounding and radius. Malformed fixed digits, unsupported coordinates,
invalid row selectors and an error hidden by the common analytic
allowance must be detected. A physical multi-band test compares the
two Fourier paths after reordering and repeating wires. A synthetic
oversized Fourier coefficient must fail before transport.
