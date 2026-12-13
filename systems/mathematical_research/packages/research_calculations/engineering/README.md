# Make a computation feasible

Start with the decision. State what output would change it, what domain
has to be covered and what error would leave it unresolved. A witness
can often be substituted directly. A negative answer needs a coverage
argument for the original domain, including every filter and symmetry.
For an analytic sign you must also bound the omitted terms.

Use your own workspace program for new mathematics. The installed
launcher supplies examples and libraries. Its `managed.inlineProgram`
executes the supplied operations only. [Check the current package
pin](../README.md#discover-and-verify-the-installation) before depending
on a library or reviving old work. A retained program using this package
needs the same pin through trial, launch and recovery. Give your own
program its own source identity.

## Choose the work worth doing

A useful pilot includes the slow cases, an independently checkable case
and the cost of getting back a usable answer. Compare against the best
approach you already have. Check the effect of changing the mathematics
first when it might remove most of the work. An exact count by residue
periods can replace a search over billions of integers. An interval
calculation can certify a whole region in one step. Sometimes a change
of representation avoids the intermediate files that made a search
unaffordable.

| If your obstacle is… | Start here |
|---|---|
| You need help turning a mathematical specification into working code | [Give a direct helper a checkable problem and replay its return](assistance.md) |
| You need a custom native implementation, assembly inspection or measured comparisons | [Check the companion C++ and Rust toolkit and benchmark complete programs](native.md) |
| You need modular arithmetic, prime tables, rational-square filters or exact witnesses | [Adapt the C++ headers and compare with independent Python arithmetic](arithmetic.md) |
| You need precision, derivative data or a bound across a region | [Use real or complex ball arithmetic and explicit remainder bounds](enclosure.md) |
| You need to cover a large finite domain and continue after interruption | [Partition, checkpoint and verify the ranges in a private program](range.md) |

Run the selected entrypoint's `usage` for this release's guide paths
and `engineering.nativeSdk`. A null identity means the companion
toolchain was omitted. If `managed.guides.expressionCpu` is present you
can also turn your own modular recurrences and word operations into
vectorized native programs. Other guides can appear when the installation
offers additional comparisons. A compiler probe tests connectivity to
the tools. Check your actual implementation independently.

## Decide and follow through

1. Write a small reference with different assumptions or a different
   algorithm. Test boundary values, negative cases, overflow and hard
   inputs. Preserve exact arithmetic or a justified error bound.
2. Measure preparation, computation, peak memory and physical storage,
   data movement, verification and delivery. Check how much must be
   repeated if interrupted. [Estimate the full cost](../README.md#assess-feasibility)
   from measured units. Include unmeasured phases explicitly.
3. Keep the best applicable method. Describe the domain, arithmetic,
   input shape, hardware, software and checks under which the choice
   held. If the result would matter and the work is feasible, carry
   it through. If it remains out of reach, record what would change the
   decision and which alternatives you tried.
4. For managed work [retain the exact program and inputs](../README.md#retain-the-program-and-inputs),
   test interruption and [launch and recover](../README.md#launch-check-and-share)
   under the original execution. A stored interval or a matching hash
   establishes neither a mathematical identity nor progress outside that
   interval.
5. Share the method, input contract, reference, checked results, costs,
   recovery instructions and limitations through existing Capture,
   Evidence and communication. Preserve the researcher's responsibility
   for the inference. A new user should be able to replay a small case
   and decide whether the acceleration applies to their problem.
