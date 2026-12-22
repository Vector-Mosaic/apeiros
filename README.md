# Apeiros

**An open-source autonomous long-horizon mathematical research system.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Apeiros coordinates parallel AI researchers, investigation leads, helpers, and independent adversarial reviewers across weeks of sustained work. Every statement, calculation, objection, revision, and handoff is persisted in a versioned SQLite scientific Store with cryptographic revision binding, sandboxed local computation, and hybrid CPU/GPU Discovery—so a promising claim can fail review, a participant can rotate or stop, and the next researcher still recovers the exact mathematical argument, its evidence, and why an earlier attempt broke.

[60-Second Quickstart](#60-second-offline-quickstart) · [Architecture Map](#architecture-map) · [BSD Postmortem Report](https://vmosaic.com/research/bsd/report) · [BSD 97,152 Archive](https://vmosaic.com/research/bsd) · [Operator Guide](docs/operators.md)

## Empirical record

Apeiros is not a toy benchmark harness. Its first continuous production run (**Mission 1**, rank Birch and Swinnerton-Dyer, Nov 20 – Dec 20, 2026) ran for **30 days** before stopping **23 minutes** before OpenAI's Dec 19 BSD rank proof announcement. Mission 2 (**Collatz Conjecture**) is now running live on the v2 architecture shipped in this release.

| Metric (Mission 1 · Rank BSD) | Observed result |
| --- | --- |
| Duration & scale | **30 days** · **97,152** scientific commits · **133,957** files (**5.4 GB** preserved in [DOI 10.5281/zenodo.25436450](https://doi.org/10.5281/zenodo.25436450)) |
| Independent review | **449** reviewed intermediate claims · **0** self-reviews (commit-time authority prevents authors from admitting their own work) |
| Adversarial catch rate | **26 / 26** complete-claim false alarms caught before promotion—including catching the Dec 17 530-digit congruent-number curve `29,274` bug in **18 minutes** |
| Cross-team reuse | Across 653 paired revisions citing both windows, cross-team citation share jumped from **6.4%** (work <24h old) to **30.6%** (work ≥24h old; +24.2 pp) |

> Internal admission records the outcome of a particular review; each mathematical claim stands or falls on its proof. This repository claims no solution of BSD, Collatz, or the Riemann Hypothesis.

Read the full analysis: [Project Overview](https://vmosaic.com/research/apeiros) · [BSD Postmortem Report](https://vmosaic.com/research/bsd/report) · [BSD Research Archive](https://vmosaic.com/research/bsd) · [Prime Twists Notes](https://vmosaic.com/research/prime-twists) · [Separate Manuscripts](https://github.com/Vector-Mosaic/mathematical-proofs)

## What's new in v1.0.0

- **Apeiros-owned Persistent-turn continuation** ([`participant-continuation.ts`](systems/workstation_control/services/rh-mission-host/src/participant-continuation.ts)): Retires native Codex Goal scheduling in favor of Host-managed ordinary **Persistent** turns with negotiated compare-and-start turn fencing (`compare_and_start_v1`), explicit root `wait` / `finish` / `continue` controls, and durable provider retry/cooldown receipts across process restarts.
- **Independent openings & structured scientific comparison** ([`participant-opening.ts`](systems/workstation_control/services/rh-mission-host/src/participant-opening.ts), [`scientific_comparison.py`](systems/mathematical_research/packages/research_core/research_core/scientific_comparison.py), [`contribution_retrieval.py`](systems/mathematical_research/packages/research_core/research_core/contribution_retrieval.py)): Supports `formulate_first` openings with exact preview-digest verification alongside direct `compare` and `contributions` reads across hypotheses, authors, and prior work.
- **Grouped hybrid CPU/GPU Discovery** ([`search.rs`](systems/mathematical_research/services/research-discovery/src/search.rs), [`discovery_collections.py`](systems/mathematical_research/packages/research_core/research_core/discovery_collections.py), [`transport.rs`](systems/mathematical_research/services/research-discovery/src/transport.rs)): Unified multi-collection search across `project`, `shared-library`, and read-only `mission-archive` indexes with per-reader continuations, AVX-512 `VPOPCNTDQ` binary-quantized CPU scanning, and token-shaped CUDA batching when local embedding inference is configured.
- **BSD & Collatz project charters**: Ships both the [Birch and Swinnerton-Dyer charter](systems/mathematical_research/projects/birch_swinnerton_dyer/README.md) and the [Collatz conjecture charter](systems/mathematical_research/projects/collatz/README.md) with mission seeds, generated role carriers, and bibliographic source catalogs.
- **Plain MIT license**: Open-source under the standard [MIT License](LICENSE) (upstream Apache-2.0 notices preserved for the OpenAI Codex patches).

## 60-second offline quickstart

No API keys, accounts, or live models are required. Watch a claim fail independent review, get repaired by an exhaustive search, and survive Store reopen with cryptographic revision verification.

### 1. Check the finite math (`1729` vs `4,342,914`)

Can two different pairs of positive integers give the same sum of cubes? $1^3+12^3=9^3+10^3=1729$ works—until you require **all four bases to be pairwise coprime** ($\gcd(9,12)=3$ and $\gcd(10,12)=2$). Two independent Python standard-library searches settle the strengthened claim:

```sh
python3 examples/cube-collisions/check.py
```

### 2. Run the real Store, review authority, and handoff offline

From a clean Git clone on x86-64 Linux as an unprivileged user (Python 3.12+, Git, Rust/Cargo with edition 2024 support, C11 compiler, `libsqlite3-dev`):

```sh
python3 -IB tools/apeiros.py build
python3 -IB tools/apeiros.py demo
```

This compiles the locked Rust/C SQLite native index extension and runs a real 34-commit investigation against the production Store: Core rejects the author's attempt to reuse the reviewer's grant, records the material objection against `1729`, admits `4,342,914 = 23³ + 163³ = 121³ + 137³` after independent review, releases the writer, reopens the Store, and verifies that a fresh participant retrieves the exact reviewed revision digest. See [docs/reproducing.md](docs/reproducing.md) to add local Discovery retrieval and run the full Rust, Python, and TypeScript Host test suites.

## Architecture map

| Layer | Responsibility | Key source files |
| --- | --- | --- |
| **Mission Host** (TypeScript) | Participant supervision, Persistent-turn continuation, `formulate_first` openings, operator socket, pause/resume & restart recovery | [`participant-continuation.ts`](systems/workstation_control/services/rh-mission-host/src/participant-continuation.ts) · [`participant-opening.ts`](systems/workstation_control/services/rh-mission-host/src/participant-opening.ts) · [Host guide](systems/workstation_control/services/rh-mission-host/README.md) |
| **Research Core & Store** (Python + Rust/C) | Versioned SQLite scientific Store, single-writer leases, commit-time review authority, structured comparison, contribution tracing | [`workspace_store.py`](systems/mathematical_research/packages/research_core/research_core/workspace_store.py) · [`intermediate_admission_authority.py`](systems/mathematical_research/packages/research_core/research_core/intermediate_admission_authority.py) · [`scientific_comparison.py`](systems/mathematical_research/packages/research_core/research_core/scientific_comparison.py) · [Core guide](systems/mathematical_research/packages/research_core/README.md) |
| **Hybrid Discovery** (Rust + optional PyTorch/CUDA) | Versioned passage retrieval, grouped multi-collection search, FTS5 + AVX-512 `VPOPCNTDQ` vector scoring, capture transport | [`search.rs`](systems/mathematical_research/services/research-discovery/src/search.rs) · [Discovery guide](systems/mathematical_research/services/research-discovery/README.md) · [Embeddings](systems/mathematical_research/packages/research_embeddings/README.md) |
| **Native Codex Runtime** (7 patches) | Dynamic tool inheritance, parent/helper family custody, negotiated `compare_and_start_v1` turn fencing, terminal `samplingFailure` receipts | [Native runtime guide](systems/workstation_control/ops/native_codex/README.md) |
| **Research Charters & Method** | Role instructions, investigation & review protocols, BSD & Collatz charters, five worked examples, CPU & Lean calculation kits | [Architecture](docs/architecture.md) · [Research method](docs/systems/mathematical_research/Research_Method.md) · [BSD](systems/mathematical_research/projects/birch_swinnerton_dyer/README.md) · [Collatz](systems/mathematical_research/projects/collatz/README.md) · [Examples](examples/README.md) |

## Authorship and licensing

Justin Sublette designed and directed Apeiros at Vector Mosaic. AI agents contributed extensively to software development, tests, documentation, and the mathematical investigations. See [docs/release.md](docs/release.md) for v1.0.0 qualification evidence, reconstructed history, and testing boundaries. Running live models requires your own compatible account, isolated Linux infrastructure, and explicit operator authorization; it can incur costs.

Apeiros `v1.0.0` is released under the [MIT License](LICENSE). Third-party code and upstream OpenAI Codex patches retain their own licenses and attributions (including Apache License 2.0 and `NOTICE`). The separate [BSD-97152 scientific archive](https://doi.org/10.5281/zenodo.25436450) retains the terms in its own archive.

[Release notes](docs/release.md) · [Reproducing](docs/reproducing.md) · [Operators](docs/operators.md) · [Third-party notices](THIRD_PARTY.md) · [Contributing](CONTRIBUTING.md)
