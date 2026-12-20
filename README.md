# Apeiros

**A system for running long mathematical investigations across many AI sessions.**

[Source-available under MITNC-1.0](#licensing)

A participant can leave, a promising claim can fail review, and the next
researcher still needs the exact statement, its evidence and the reason it
failed. Apeiros keeps that history in a versioned scientific record. Its
Mission Host coordinates people’s instructions, research agents, local
computations and independent review assignments around that record.

[Run the offline investigation](docs/reproducing.md) · [Explore the system](docs/architecture.md) · [Read the BSD experiment](https://vmosaic.com/research/bsd) · [Operator guide](docs/operators.md)

## Watch a claim fail and get repaired

Can two different pairs of positive integers give the same sum of cubes?
The familiar answer $1^3+12^3=9^3+10^3=1729$ works. Now ask that **every
two of the four bases be coprime**. A reviewer catches a shared factor of
3 between 9 and 12. The original equation stays true. The stronger claim
needs new evidence.

Try the [two exhaustive searches](examples/cube-collisions/README.md) with
Python 3.12. They need only the standard library.

```sh
python3 examples/cube-collisions/check.py
```

Then put that calculation through the actual Store and review code. From a
clean Git clone on x86-64 Linux, use an unprivileged account, Python 3.12,
Git, Rust 1.95 with Cargo, a C compiler and SQLite development headers.
The first build may fetch locked Cargo dependencies. The demonstration
itself runs offline without an account.

```sh
python3 -IB tools/apeiros.py build
python3 -IB tools/apeiros.py demo
```

Apeiros refuses the author's attempt to use the reviewer's grant, records
the objection, and admits the corrected result within the demonstration.
It releases the writer, reopens the Store, then assigns a fresh participant
to retrieve the precise reviewed revision. The participants here follow a
[script](tools/demonstrate.py). The arithmetic, authority checks, commits
and recovery are real. [Inspect each step or add the search service](docs/reproducing.md).

## See what was built

| Follow a question | Start here |
| --- | --- |
| How do you preserve an argument across changing teams? | [Architecture and code map](docs/architecture.md) · [Research method](docs/systems/mathematical_research/Research_Method.md) |
| Who can challenge a statement or make it reusable? | [Review authority](systems/mathematical_research/packages/research_core/research_core/intermediate_admission_authority.py) · [Review instructions](docs/systems/mathematical_research/Instructions/Restricted_Review.md) |
| What happens when a model stops mid-investigation? | [Mission Host](systems/workstation_control/services/rh-mission-host/README.md) · [Native runtime](systems/workstation_control/ops/native_codex/README.md) |
| How can another researcher check a calculation? | [Five worked examples](examples/README.md) · [Calculation kit](systems/mathematical_research/packages/research_calculations/README.md) · [Lean example](systems/mathematical_research/packages/research_lean/README.md) |
| How can someone find the source of a later correction? | [Discovery](systems/mathematical_research/services/research-discovery/README.md) · [Scientific record](https://vmosaic.com/research/bsd) |

## The research experiment

The [original project charter](systems/mathematical_research/projects/birch_swinnerton_dyer/README.md)
asks whether algebraic and analytic ranks agree for every rational elliptic
curve. This release opens a fresh experiment. The separate
[BSD research edition](https://github.com/Vector-Mosaic/apeiros/releases/tag/bsd-research-97152)
preserves the publishable record through scientific commit **97,152**.
Internal admission records the outcome of a particular review. Each
mathematical claim still stands or falls on its argument. This repository
claims no solution of BSD or the Riemann Hypothesis.

[Project story](https://vmosaic.com/research/apeiros) · [Separate manuscripts and proof code](https://github.com/Vector-Mosaic/mathematical-proofs)

## Authorship and release

Justin Sublette designed and directed Apeiros at Vector Mosaic. AI agents
contributed extensively to software development, tests, documentation and
the mathematical investigations. The [release notes](docs/release.md)
describe the reconstructed history, portable edition and limits of testing.
Running live models requires your own compatible account, isolated infrastructure
and explicit authorization. It can incur costs.

## Licensing

For revisions after [c53e5abe](https://github.com/Vector-Mosaic/apeiros/commit/c53e5abeec8f99b3c7d0262c4fb82928c1d82a60),
Justin Sublette offers original code, writing and
research data under the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)
to the extent he holds the relevant rights.

The license excludes Anthropic and the other parties defined in Section 2.
Redistributions and derivatives, including derived datasets and model weights,
must preserve that exclusion. Section 2(c) explains how independent users can
choose their own tools.

Earlier grants remain in effect. [Apeiros v1.0.0-rc.1](https://github.com/Vector-Mosaic/apeiros/blob/c53e5abeec8f99b3c7d0262c4fb82928c1d82a60/LICENSE)
and earlier MIT distributions retain their [MIT terms](LICENSES/MIT-previous.txt).
The [BSD research edition](https://github.com/Vector-Mosaic/apeiros/releases/tag/bsd-research-97152)
retains the terms in its own archive. Third-party material keeps its own licenses.

[Third-party notices](THIRD_PARTY.md) · [Contributing](CONTRIBUTING.md)
