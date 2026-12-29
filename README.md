# Apeiros

**An open-source autonomous long-horizon mathematical research system.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Apeiros coordinates AI researchers, investigation leads, helpers and reviewers over many sessions. A versioned SQLite Store connects mathematical statements to the exact revisions that used, challenged or corrected them. You can follow a claim through a failed review and a successful repair on your own computer, offline.

[Offline quickstart](#offline-quickstart) · [Architecture Map](#architecture-map) · [Collatz 82,318](https://github.com/Vector-Mosaic/apeiros/releases/tag/collatz-research-82318) · [BSD Postmortem Report](https://vmosaic.com/research/bsd/report) · [BSD 97,152 Archive](https://vmosaic.com/research/bsd) · [Operator Guide](docs/operators.md)

## Empirical record

**Collatz · December 28, 2026.** The [snapshot at scientific commit 82,318](https://github.com/Vector-Mosaic/apeiros/releases/tag/collatz-research-82318) covers all 212 intermediate cases at that point. AI reviewers recorded one material objection and the system admitted 211 statements for internal use. The five filings claiming a full solution all failed review. The archive includes 420 links from admitted cases to earlier admitted claims. [Follow nine successive results](https://vmosaic.com/research/collatz/report#nine-generations) to see how one estimate changed over eight days. This evidence predates v1.2.0.

[Download the offline reader](https://github.com/Vector-Mosaic/apeiros/releases/download/collatz-research-82318/apeiros-collatz-2026-12-28-82318.html) and open it in a browser. It starts with a disputed estimate. Follow the other case for that claim to see how the hypotheses changed. You can also trace how an argument depends on previous results, or inspect the specific defects in a proposed disproof. The [ZIP](https://github.com/Vector-Mosaic/apeiros/releases/download/collatz-research-82318/apeiros-collatz-2026-12-28-82318.zip) includes the same reader, structured data, citation information and a local verifier.

**Rank Birch and Swinnerton-Dyer.** The first production investigation ran for 29.3 elapsed days, including pauses.

| Metric (Mission 1 · Rank BSD) | Observed result |
| --- | --- |
| Duration & scale | **29.3 days** · **97,152** scientific and organizational commits · **133,957** files (**5.4 GB** preserved in [DOI 10.5281/zenodo.25436450](https://doi.org/10.5281/zenodo.25436450)) |
| Independent review | **449** reviewed intermediate claims · **0** self-reviews (commit-time authority prevents authors from admitting their own work) |
| Review of complete claims | All **26** proposed solutions failed review. For curve `29,274`, a reviewer spotted missing coefficients within **18 minutes** |
| Cross-team reuse | Across 653 paired revisions citing both windows, cross-team citation share jumped from **6.4%** (work <24h old) to **30.6%** (work ≥24h old; +24.2 pp) |

> Internal admission records the outcome of a particular review. Each mathematical claim stands or falls on its proof. This repository claims no solution of BSD, Collatz, or the Riemann Hypothesis.

[Project Overview](https://vmosaic.com/research/apeiros) · [BSD Postmortem Report](https://vmosaic.com/research/bsd/report) · [BSD Research Archive](https://vmosaic.com/research/bsd) · [Prime Twists Notes](https://vmosaic.com/research/prime-twists) · [Separate Manuscripts](https://github.com/Vector-Mosaic/mathematical-proofs)

## What's new in v1.2.0

One researcher improves an estimate. Another needs it for a different proof. They can [exchange the precise step directly](docs/systems/mathematical_research/Instructions/Researcher.md) while both keep working. When the second researcher tries the estimate, a failed hypothesis or a weaker condition that would suffice can change what the first researcher tries next. [Try three uses of one Collatz estimate](https://vmosaic.com/research/math#sharing).

Now suppose someone finds a flaw. Who needs to check their work?

Apeiros can [trace the exact revision](systems/mathematical_research/packages/research_core/research_core/scientific_connections.py) and [notify the people using it](systems/workstation_control/services/rh-mission-host/src/participant-decision-delivery.ts). A background citation stays searchable. The recipient checks which steps survive. A change of supervisor keeps the original researcher, helpers and calculations together.

- [Replay the objection](docs/reproducing.md#follow-a-correction). Test delivery to the current holder, a lost receipt, an independent opening and an interruption.
- [Find the gain](systems/mathematical_research/packages/research_calculations/engineering/finite.md). Compare two methods on the same cases, list what only the new one settles and look for counterexamples to a proposed implication.
- [Run a blinded comparison](systems/mathematical_research/checks/research_comparison/README.md). Give one solver prior work, keep later answers out of both packets and preserve missing responses in the results.
- [Read the release notes](docs/release.md) for storage, search, calculation planning and interrupted helpers.

## Offline quickstart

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

This compiles the locked Rust/C SQLite native index extension and runs a scripted 34-commit investigation in a temporary local Store: Core rejects the author's attempt to reuse the reviewer's grant, records the material objection against `1729`, admits `4,342,914 = 23³ + 163³ = 121³ + 137³` after independent review, releases the writer, reopens the Store, and verifies that a fresh participant retrieves the exact reviewed revision digest. See [docs/reproducing.md](docs/reproducing.md) to add local Discovery retrieval and run the full Rust, Python, and TypeScript Host test suites.

## Architecture map

| Layer | Responsibility | Key source files |
| --- | --- | --- |
| **Mission Host** (TypeScript) | Participant supervision, Persistent-turn continuation, `formulate_first` openings, operator socket, pause/resume & restart recovery | [`participant-continuation.ts`](systems/workstation_control/services/rh-mission-host/src/participant-continuation.ts) · [`participant-opening.ts`](systems/workstation_control/services/rh-mission-host/src/participant-opening.ts) · [Host guide](systems/workstation_control/services/rh-mission-host/README.md) |
| **Research Core & Store** (Python + Rust/C) | Versioned SQLite scientific Store, single-writer leases, commit-time review authority, structured comparison, contribution tracing | [`workspace_store.py`](systems/mathematical_research/packages/research_core/research_core/workspace_store.py) · [`intermediate_admission_authority.py`](systems/mathematical_research/packages/research_core/research_core/intermediate_admission_authority.py) · [`scientific_comparison.py`](systems/mathematical_research/packages/research_core/research_core/scientific_comparison.py) · [Core guide](systems/mathematical_research/packages/research_core/README.md) |
| **Hybrid Discovery** (Rust + optional PyTorch/CUDA) | Versioned passage retrieval, grouped multi-collection search, FTS5 + AVX-512 `VPOPCNTDQ` vector scoring, capture transport | [`search.rs`](systems/mathematical_research/services/research-discovery/src/search.rs) · [Discovery guide](systems/mathematical_research/services/research-discovery/README.md) · [Embeddings](systems/mathematical_research/packages/research_embeddings/README.md) |
| **Native Codex Runtime** (7 patches) | Dynamic tool inheritance, parent/helper family custody, negotiated `compare_and_start_v1` turn fencing, terminal `samplingFailure` receipts | [Native runtime guide](systems/workstation_control/ops/native_codex/README.md) |
| **Research Charters & Method** | Role instructions, investigation & review protocols, BSD & Collatz charters, five worked examples, CPU & Lean calculation kits | [Architecture](docs/architecture.md) · [Research method](docs/systems/mathematical_research/Research_Method.md) · [BSD](systems/mathematical_research/projects/birch_swinnerton_dyer/README.md) · [Collatz](systems/mathematical_research/projects/collatz/README.md) · [Examples](examples/README.md) |

## Authorship and licensing

Justin Sublette designed and directed Apeiros at Vector Mosaic. AI agents contributed extensively to software development, tests, documentation, and the mathematical investigations. See [docs/release.md](docs/release.md) for v1.2.0 qualification evidence, reconstructed history, and testing boundaries. Running live models requires your own compatible account, isolated Linux infrastructure, and explicit operator authorization. It can incur costs.

Apeiros `v1.2.0` is released under the [MIT License](LICENSE). Third-party code and upstream OpenAI Codex patches retain their own licenses and attributions (including Apache License 2.0 and `NOTICE`). The [Collatz archive](https://github.com/Vector-Mosaic/apeiros/releases/tag/collatz-research-82318) includes a separate license and scope statement. The [BSD-97152 scientific archive](https://doi.org/10.5281/zenodo.25436450) retains the terms in its own archive.

[Release notes](docs/release.md) · [Reproducing](docs/reproducing.md) · [Operators](docs/operators.md) · [Third-party notices](THIRD_PARTY.md) · [Contributing](CONTRIBUTING.md)
