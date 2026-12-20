# Apeiros 1.0.0-rc.1

This is a **source release candidate** for evaluating how research
responsibility, arguments, evidence and corrections can survive across
model sessions. The shortest path into the work is the
[offline investigation](reproducing.md). The [architecture guide](architecture.md)
connects its events to the implementation.

## What is being released

**Software.** The portable tree retains Research Core, its native index,
Mission Host, role instructions and local provider build, together with
Discovery, computation tools and five examples. A few names still reflect
the original Riemann Hypothesis project and the internal component layout.
The supported opening uses the [BSD charter](../systems/mathematical_research/projects/birch_swinnerton_dyer/README.md).
Its wording records the goal at the outset of the experiment. References
to Justin in the original non-goals describe the project's decision to
make routine mathematical strategy and review the researchers' responsibility.
They confer no access or control over another person's installation.

**History.** [About this history](../HISTORICAL_SOURCE.md) explains
selection, omissions and changed Git identities. The release adapts the
selected sources for independent use, including a new local launcher,
clean build inputs, private operator setup and a reproducible review
exercise. Many historical revisions rely on systems outside this edition.
Use the current release to run the examples. The
[earlier RH specimen](../systems/mathematical_research/projects/riemann_hypothesis/README.md)
comes from the separate public example project.

**Scientific record.** The [BSD research edition](https://github.com/Vector-Mosaic/apeiros/releases/tag/bsd-research-97152)
has its own scope and identifier. The number 97,152 is a cut in a
scientific workspace. It is neither a count of theorems nor a software
version. The private running database, account state and third-party
literature stay outside this checkout. Separate
[manuscripts and formal material](https://github.com/Vector-Mosaic/mathematical-proofs)
describe their own statements, hypotheses and verification limits.

## What was exercised

The following checks used Linux x86-64. Counts describe individual
suites. Several paths overlap, and adding them together would give a
misleading measure of coverage.

| Component | Observed result | Scope |
| --- | --- | --- |
| [Core](../systems/mathematical_research/packages/research_core/README.md) | 274 Python checks passed | Selected tests for authority, organization, storage, evidence, admission, project setup and runtime integrity |
| Native index | 335 Rust tests passed | Four explicit large-scale calibration cases remained ignored |
| [Offline investigation](reproducing.md) | 34 scientific and organizational commits, then an exact source read through Discovery | Real Store and two exhaustive searches with scripted participant decisions |
| [Mission Host](../systems/workstation_control/services/rh-mission-host/README.md) | 889 unit and 45 Linux integration tests passed | Local interfaces, participant control, bridge, shutdown, restart and continuation with simulated provider events |
| [Native Codex](../systems/workstation_control/ops/native_codex/README.md) | Rebuilt from pinned source, interrupted and resumed the build, passed 43 primary checks and 19 additional cases, plus 16 installer checks | Local protocol fixtures for tools, helpers, cancellation, waits, recovery and scheduling |
| Private assembly | Local input check and read-only sandbox probe passed on a sealed installation | Fresh stopped workspace, recovery from a first-commit interruption, duplicate refusal and replay of a completed opening |
| [Discovery](../systems/mathematical_research/services/research-discovery/README.md) | 127 Rust checks passed | Local retrieval, source handling and indexing |
| [Optional model components](../systems/mathematical_research/packages/research_embeddings/README.md) | 57 CPU tests passed | Test fixtures and local runtime logic, without supplying external model weights |
| [Calculations](../systems/mathematical_research/packages/research_calculations/README.md) | 178 Python checks passed, one optional external comparison skipped | A stopped job preserved 129 of 1,825 ranges. Resumption completed the rest and checked 706 resulting forms. |
| [Lean example](../systems/mathematical_research/packages/research_lean/README.md) | Lean 4.36 checked three theorems and reported no axioms for them | Two finite witnesses and their coprimality properties. The exhaustive search establishes minimality separately. |

The integrated checkout ran with Python 3.12, SQLite 3.45.1, a C11 compiler,
Rust 1.95 for the Store index, Rust 1.97.1 for Discovery, Node 20.19.6
and pnpm 10.14.0. The native Codex recipe specifies its own toolchain.
Its compilation produced warnings in unchanged upstream files. Builds
from the same patched source can produce different binary digests. Check
the local build's own receipt and behavior before relying on it.

## What remains outside these checks

The qualification ran without live model inference. It leaves provider
entitlement, quotas, costs, a particular machine's isolation, prolonged
operation, scientific productivity and mathematical validity for separate
evaluation. A local provider catalog was tested privately and is excluded
from this source tree. An independently hosted installation needs its own
[preflight and launch decision](operators.md).

Justin Sublette directed the engineering and research at Vector Mosaic.
AI agents assisted implementation, testing, evaluation and writing, and
conducted the agent research recorded in the experiment. The examples
distinguish scripted demonstrations from earlier research activity. Cite
the exact [software version](../CITATION.cff), project revision and
scientific evidence relevant to the result you use.
