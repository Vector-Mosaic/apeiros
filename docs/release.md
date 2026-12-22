# Apeiros v1.0.0

Apeiros **v1.0.0** is an open-source (**MIT**) release of the v2 autonomous
long-horizon mathematical research architecture. The shortest path into the
system is the [offline investigation](reproducing.md). The
[architecture guide](architecture.md) connects its events to the
implementation.

## What changed since v1.0.0-rc.1

- **Apeiros-owned Persistent-turn continuation.** Retires native Codex Goal
  scheduling for Role1, investigation executives, and researchers. The Host now
  manages ordinary Persistent turns with compare-and-start turn fencing
  (`compare_and_start_v1`), explicit root `wait` / `finish` / `continue`
  controls, and durable provider retry/cooldown receipts across process
  restarts (`participant-continuation.ts`, `apeiros-research.ts`).
- **Independent openings and structured scientific comparison.** Adds
  `formulate_first` participant openings with exact preview-digest binding
  (`participant-opening.ts`) alongside direct `compare` and `contributions`
  reads across revisions and authors (`scientific_comparison.py`,
  `contribution_retrieval.py`).
- **Grouped hybrid Discovery.** Unifies queries across `project`,
  `shared-library`, and optional read-only `mission-archive` collections with
  per-reader continuations (`discovery_collections.py`), capture transport
  projections (`transport.rs`), AVX-512 `VPOPCNTDQ` binary-quantized CPU
  search, and token-shaped CUDA batching when embedding inference is
  configured.
- **Collatz and BSD charters.** Ships complete project charters, mission seeds,
  generated role carriers, and reference bibliographic catalogs for both the
  [Birch and Swinnerton-Dyer conjecture](../systems/mathematical_research/projects/birch_swinnerton_dyer/README.md)
  and the [Collatz conjecture](../systems/mathematical_research/projects/collatz/README.md).
- **Plain MIT License.** Released under the standard [MIT License](../LICENSE),
  preserving upstream Apache License 2.0 and `NOTICE` attributions for the
  seven OpenAI Codex patches.

## What is being released

**Software.** The portable tree contains Research Core, its native Rust/C
SQLite index, the TypeScript Mission Host, role instructions, local native
Codex build recipe and patches, Discovery, CPU/Lean calculation kits, and five
worked examples. A few names still reflect the original Riemann Hypothesis
project and internal component layout. Supported live openings cover both the
[BSD charter](../systems/mathematical_research/projects/birch_swinnerton_dyer/README.md)
and the [Collatz charter](../systems/mathematical_research/projects/collatz/README.md).
References to Justin in the original mission seed non-goals record the
project's decision to make routine mathematical strategy and review the
researchers' responsibility; they confer no access or control over another
person's installation.

**History.** [About this history](../HISTORICAL_SOURCE.md) explains
selection, omissions, and changed Git identities. This release builds on
`v1.0.0-rc.1` (`MIT`, DOI `10.5281/zenodo.25436423`) and adapts the Dec 20–21
v2 architecture for independent open-source use. The
[earlier RH specimen](../systems/mathematical_research/projects/riemann_hypothesis/README.md)
comes from the separate public example project.

**Scientific record.** The [BSD research edition](https://github.com/Vector-Mosaic/apeiros/releases/tag/bsd-research-97152)
([DOI 10.5281/zenodo.25436450](https://doi.org/10.5281/zenodo.25436450)) has its
own scope and identifier. The number 97,152 is a cut in a scientific workspace
(30 days, 133,957 files, 5.4 GB, 449 reviewed intermediate claims, 0
self-reviews, 26/26 complete-claim false alarms caught). It is neither a count
of theorems nor a software version. The private running databases, account
state, and third-party literature stay outside this checkout. Separate
[manuscripts and formal material](https://github.com/Vector-Mosaic/mathematical-proofs)
describe their own statements, hypotheses, and verification limits.

## What was exercised

The following checks were run on Linux x86-64 against the assembled v1.0.0
standalone tree. Counts describe individual suites; several paths overlap.

| Component | Observed result | Scope |
| --- | --- | --- |
| [Independent math checker](../examples/cube-collisions/README.md) | Exact JSON match (`1729` vs `4,342,914`) | Exhaustive standard-library search across 12,748 pairs and 103 collisions |
| [Core](../systems/mathematical_research/packages/research_core/README.md) | 300 Python checks passed | Selected tests for authority, organization, storage, evidence, admission, participant facade, project setup and runtime integrity |
| Native index | 335 Rust tests passed (4 ignored) | Locked Rust/C SQLite extension (`cargo test --locked`); four explicit large-scale calibration cases remained ignored |
| [Offline investigation](reproducing.md) | 34 scientific and organizational commits, then exact source read through Discovery (`sources_processed: 20`, `snapshot: 35`) | Real Store, review authority, reopen recovery and temporary Discovery index with scripted participant decisions |
| [Mission Host](../systems/workstation_control/services/rh-mission-host/README.md) | 928 unit and 45 Linux integration tests passed | Local interfaces, Persistent-turn continuation, Collatz and BSD charters, runtime failure receipts, bridge, shutdown, restart and continuation with simulated provider sessions |
| [Discovery](../systems/mathematical_research/services/research-discovery/README.md) | 145 Rust tests passed | Local retrieval, grouped search, capture transport, source handling and indexing (`cargo test --locked`) |

The assembled v1.0.0 tree was qualified on x86-64 Linux (Ubuntu 24.04) with
Python 3.12.3, SQLite 3.45.1, GCC 13.3.0, Rust/Cargo 1.97.1 (`8bab26f4f`),
Node.js v20.19.6, and pnpm 10.14.0. The [native Codex recipe](../systems/workstation_control/ops/native_codex/README.md)
specifies its own upstream toolchain pin (`1.99.1`). Builds from the same
patched source can produce different binary digests; check the local build's
own receipt and behavior before relying on it.

## What remains outside these checks

Qualification ran without live model inference. It leaves provider entitlement,
quotas, costs, a particular machine's isolation, prolonged operation,
scientific productivity, and mathematical validity for separate evaluation. No
live provider catalog or credentials are included in this source tree. An
independently hosted installation needs its own
[preflight and launch decision](operators.md).

Justin Sublette directed the engineering and research at Vector Mosaic.
AI agents assisted implementation, testing, evaluation, and writing, and
conducted the agent research recorded in the experiment. Cite the exact
[software version](../CITATION.cff), project revision, and scientific evidence
relevant to the result you use.
