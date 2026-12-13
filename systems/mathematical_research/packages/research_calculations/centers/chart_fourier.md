# Sharing Fourier expansions within a 106-coefficient center

[chart_fourier.py](chart_fourier.py) is a staging experiment for the
Cartesian, identity-sheet [level-90 plan](README.md). It compares two cold
ways to generate the rows of **one** center. The literal path uses the
existing 180-point Cauchy chart and Python transport. The candidate
samples one Fourier expansion at each occupied cusp, shares it among
secondary charts at different positions and heights, then applies a
native 320-bit transport and Q144 encoder. Both paths materialize all
requested rows in the original wire order. No cache survives the process.

The experiment runs separately from installed calculations. It shares the
[exact sheet-orbit lookup](sheet_orbits.py) with the
[13-coefficient disk calculation](disk_atlas.md).
That calculation's disk coordinates, jet order, Fourier truncation, sampled precision
and numerical allowances do not transfer to this experiment.

## Compare on staging

Use the staged centers source, its research Python environment and FLINT
development and runtime paths as in [the staging guide](../STAGING.md).
Select a fresh output directory for each command. PLAN names a private
level90-plan.v1 file. The library and outputs belong under the private
staging work directory A.

~~~sh
g++ -std=c++20 -O3 -march=native -Wall -Wextra -Werror -fopenmp -fPIC -shared \
  -Wl,-z,defs -I"$D/include" -I"$D/include/x86_64-linux-gnu" chart_fourier.cpp \
  -L"$D/lib/x86_64-linux-gnu" -lflint -lmpfr -lgmp -o "$A/libchart_fourier.so"
export CHART_FOURIER_LIBRARY="$A/libchart_fourier.so"
python3 -B -m unittest -v test_chart_fourier
python3 -B chart_fourier.py --library "$CHART_FOURIER_LIBRARY" \
  --plan "$PLAN" --samples 256 --out "$A/charts-prefix"
python3 -B chart_fourier.py --library "$CHART_FOURIER_LIBRARY" \
  --plan "$PLAN" --out "$A/charts-full"
~~~

The sample option selects the first 8 through 64,512 wires. The first
eight span all HNF strata. A prefix omits plan contraction and bounds
only the rows checked. The default uses all 64,512 rows and evaluates
the plan through the existing exact integer control. Different centers
must be supplied in separate runs. The native trial accepts coordinates
that reduce to six numerators and a common denominator fitting signed
512-bit integers. Unsupported inputs fail before producing a result.

The benchmark keeps both sets of rows and native scratch in memory.
One complete matrix occupies 328,237,056 bytes. Allow additional space
for the periods, chart tables, transport buffers, per-worker scratch
and the actual plan. Pricing a large character list also requires the
selector and independent control costs in [the plan guide](README.md).
A prefix can still reference every cusp period and many of its bands.
The experiment is for bounded, short staging comparisons. An interrupted
run repeats the comparison in a fresh directory. No partial result is
reused. The progress file identifies the current phase and the final
report is published after the checks pass.

## What is shared

Write h_σ = g|₂σ for the slash of the checked level-90 form by a reduced
sheet representative. The form, four eta quotients, exact cusp checks,
point-count prefix, weight-two slash bound and original chart are owned
by [jet_inputs.py](jet_inputs.py). Keep its hypothesis identifying g with
the normalized modular form of the selected conductor-90 curve.

The [sheet lookup](sheet_orbits.py) partitions 216 representatives into
16 translation orbits. For a representative with bottom row (c,d),
the width W is 90/gcd(90,c²). Indeed the lower left entry of
σ Tʷ σ⁻¹ is −wc². For every chart the driver checks that the selected
sheet times the inverse of its proposed translate belongs to Γ₀(90).
Translation shifts the argument of h_σ by an integer with no automorphy
factor. The widths sum to 216. No two physical rows are merged.

At most 96 × 216 = 20,736 eta evaluation points are needed to sample
all periods. A literal set of 7,695 secondary charts would take
180 × 7,695 = 1,385,100 points before any repeated construction by
different workers. Each point uses twelve eta factors. This count
excludes geometry, Fourier bands, polynomial transport, checking,
process costs and storage.

At a secondary center x+iY set X = Y/W and H(v) = Y h_σ(x+iY+Yv).
Let A_n denote the Fourier coefficients of h_σ at infinity, in its
width-W coordinate. The nth mode contributes

~~~text
Y A_n exp(2πin(x+iY)/W) (2πinX)^j / j!
~~~

to its Cartesian coefficient of degree j. A normalized DFT at height
1/4 with N = 96W equally spaced points gives the attenuated coefficient
of n and all n+tN aliases. Shift this coefficient to height Y and to
the first column midpoint. The remaining positions in the band are
equally spaced in the period. For C columns, fold n modulo WC and use
one inverse-sign DFT for each degree. The desired position is
translation × C + column. The [native code](chart_fourier.cpp) multiplies
successive terms by 2πinX, producing j! Hⱼ at degree j. It retains
degrees 0 through 179 and modes 1 through K = ceil(60/X). For each
degree the shared transform checks every selected position for finiteness.
The 320-bit transport copies each ball unchanged into slot 179−j of
its chart for the shift convolution. The [fixed transport](chart_fixed.md)
checks and encodes the corresponding ordinary coefficient at slot j
while that same degree's transform output is available. Each transport
constructs only its own chart representation.

## Error of the Cartesian charts

The translation argument and all estimates below concern the exact
analytic functions. Arithmetic radii are accounted for separately.
The [executable rational check](chart_fourier.py) uses the conservative
invariant bound Im(z) |h_σ(z)| ≤ 90³ proved for the literal chart.
Fourier coefficient extraction at height W/(2πn) gives

~~~text
|A_n| ≤ 2πe · 90³ n / W < 12,500,000 n / W.
~~~

The vanishing constant term follows from cuspidality. On |v| ≤ p = 0.528,
put q = exp(−2πX(1−p)) and a = exp(−2πN/(4W)). Tail modes n > K
and aliases t ≥ 1 at modes 1 through K together cost at most

~~~text
E = 12,500,000 X [
  q^(K+1) / (1−q) · (K+1+q/(1−q))
  + q / (1−q)^2 · a/(1−a)
  + N q / (1−q) · a/(1−a)^2 ].
~~~

The alias terms sum (n+tN) q^n a^t over all positive n,t. The first
term sums n q^n from K+1. Here Y ≥ 3897/4000, W ≤ 90 and
X ≥ 3897/360000. Thus K ≤ 5,543 and K < N because Y > 60/96.
Use 2π(1−p) > 2.96, 1/(1−q) < 33, Xq/(1−q) ≤ 1/2.96,
q^K ≤ exp(−177), a < exp(−150) and N ≤ 8,640. These inequalities
use exp(t) ≥ 1+t and require no upper limit on Y. They give
E < 2.67 × 10⁻⁵⁵.

By Cauchy's estimate on the p-circle, replacing the first 180
coefficients costs at most 180E on that disk. The true H has magnitude
at most 90³/(1−R) on |v| ≤ R = 0.995. Its remaining coefficients
cost at most 90³/(1−R) times (p/R)^180/(1−p/R). These are separate
terms. The tail uses the actual form and the finite-coefficient error
uses the Fourier approximation.

At a primary center z₀ = x₀+iY₀ the exact rational transport has the form

~~~text
J(s) = λ/(1+μs)^2 · H(β + λs/(1+μs)).
~~~

For the reduced HNF image x+iy and chart center x′+iY, β equals
((x−x′)+i(y−Y))/Y. With C,D the lower row of the reducing matrix
times the HNF, set d = C z₀+D, μ = Im(d)/d and λ = 51128 Y₀/(Y d²).
The [worker](chart_fourier_transport.hpp) checks |β|² ≤ 2/81,
0 < |λ| ≤ 10/9, |μ| ≤ 1, Im(μ) = −|μ|² and
λ = (1+Im β)(1−2iμ) by exact integer products. These imply the
image of |s| ≤ 1/4 lies inside p. The prefactor has magnitude at
most (10/9)/(1−1/4)². Applying Cauchy at radius 1/4 and summing the
106 errors weighted by 4⁻ʲ gives the total bound

~~~text
106 · (10/9)/(1−1/4)^2 · [
  180E + 90³/(1−R) · (p/R)^180/(1−p/R)
] < 1.901762 × 10⁻³⁹.
~~~

This fits the existing per-occurrence model allowance of 1.93 × 10⁻³⁹.
Neither this estimate nor the literal chart charge includes the actual
terms of J above degree 105. The full plan uses the existing separate
Taylor tail at each evaluation radius, including repeated occurrences.

## Arithmetic, independent checks and interpretation

All chart generation, spectral folding, translation and two truncated
polynomial convolutions use 320-bit FLINT balls. The transport forms
the same 106 coefficients of J as the literal method in its finite
polynomial model. Each real and imaginary component is scaled by
2¹⁴⁴/4ʲ and rounded to a signed 192-bit integer of magnitude below 2¹⁷⁴.
The worker subtracts that actual integer from its ball, sums absolute
errors, and rounds outward in Q192. The experiment rejects a propagated
arithmetic error above 256 Q144 units per row. The model allowance is
rounded up in Q192 and added once to that row.

The two approximants can legitimately round to different integers.
For every row the checker sums the complex distances of the scaled
coefficients, rounding each square root up by integer arithmetic in
Q192. This sum must fit the combined error of the two rows before any
weighting or cancellation. On the selected check wires a direct
384-bit evaluation of the original HNF slash bypasses secondary charts.
A 512-point DFT at radius 3/8 has a weighted alias bound of
4·90³·(3/4)^512/(1−(3/4)^512), by Cauchy at radius 1/2. Both methods
also enclose the direct value at s = (3+4i)/20 with the omitted Taylor
tail included. For a full plan, the two signed results are compared by
exact integer distances at their Q879 denominator and combined absolute
error at Q192. No conclusion extends to unlisted centers or a complete
scientific decision.

The report separates literal and Fourier generation, coefficient
checking and plan evaluation. Cold generation includes the respective
geometry, process schedules, native calls, quantization and in-memory
ordering. The literal run comes first and uses the original chart
blocks. The second method also changes transport and encoding to native
FLINT. Their ratio measures the combined implementation change.

Within the native call, `sample` covers the period arrays and eta
evaluations. The `spectrum` phase covers the normalized period transforms.
The `horizontal` phase includes chart allocation, folding, the per-degree
transforms, finiteness checks and storage in convolution order. The
`transport` phase applies the exact coordinate checks, both convolutions
and the final encoding with arithmetic radii. The native phase timers
start after input validation and end before the final table cleanup.
The full call measurement also covers setup, cleanup and Python unpacking.

CPU seconds include parent and completed child user and system time.
Aggregate shard durations can include contention. The parent and largest
child high-water marks are separate observations. Do not add them or
use them as simultaneous physical RAM. This experiment excludes durable
per-block saves, package invocation, input transfer and worker-side
dispatch. Measure those through the installed path separately.
