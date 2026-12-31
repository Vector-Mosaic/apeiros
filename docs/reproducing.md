# Run an investigation offline

Four entry points let you test different claims about Apeiros. Start with
the shortest one that answers your question. No command on this page signs
in, starts a live model, publishes a result or opens someone else's data.
Package managers may use the network to obtain locked dependencies.

## 1. Check the mathematics

From a source tree with Python 3.12 run

```sh
python3 examples/cube-collisions/check.py
python3 examples/cube-collisions/check.py --json
```

This also works in a source ZIP. Compare the JSON with the
[retained result](../examples/cube-collisions/checker-output.json).
The two exact searches account for 12,748 pairs of positive bases $a<b$
whose sum of cubes is at most 5,000,000. They agree on 103 collisions
and the first one passing all six pairwise tests. The
[example](../examples/cube-collisions/README.md) explains completeness.
[Four earlier research episodes](../examples/README.md) have separate
checks and dependency requirements.

### Two more exercises with Python alone

```sh
python3 -IB systems/mathematical_research/packages/research_calculations/engineering/finite_test.py
python3 -B -m unittest discover -s systems/mathematical_research/checks/research_comparison
```

The [finite guide](../systems/mathematical_research/packages/research_calculations/engineering/finite.md)
shows how to find the single amount a new method adds to an earlier test.
Its second example finds different triples with the same sum and product.
The [comparison guide](../systems/mathematical_research/checks/research_comparison/README.md)
explains how to prepare a paired exercise, hide later evidence and follow
unpaired assignments at different horizons. Both use local examples.

## 2. Reproduce the review and handoff

Use a **clean, trusted Git checkout** on x86-64 Linux as an unprivileged
user. The demo binds its workspace to a real Git commit. These instructions
were exercised on Ubuntu 24.04 with a standard SHA-1 checkout, Python
3.12, SQLite with loadable extensions, a C11 compiler, SQLite development
headers (`sqlite3ext.h`), and Rust 1.95 with Cargo. On Ubuntu the relevant
system packages include `git`, `python3`, `build-essential` and
`libsqlite3-dev`. Use a Rust toolchain with edition 2024 support.

```sh
git clone https://github.com/Vector-Mosaic/apeiros.git
cd apeiros
python3 -IB tools/apeiros.py --help
python3 -IB tools/apeiros.py build
python3 -IB tools/apeiros.py demo
```

The build compiles the [locked native library](../systems/mathematical_research/packages/research_core/native_index_engine/Cargo.toml),
loads it through Core and records the commit, toolchain and library digest
under `.apeiros-build/`. For an isolated build after caching the dependencies,
use `build --offline`. Rerun the build after changing commits. A local
digest detects a changed build. The operator still needs to trust the source
and the machine doing the build.

The demonstration creates a temporary Store for a **teaching exercise**
under the BSD charter. Its role actions and reviews are scripted. The
[driver](../tools/demonstrate.py) calls Core directly and checks all
of the following.

| Scientific commit | Observation |
| ---: | --- |
| 14 | An executive has assigned the finite question. |
| 16 | The author files 1729 under the stronger condition. |
| 20–22 | Core denies use of someone else's review grant. A reviewer records a material objection. The intermediate claim remains absent. |
| 24 | The second candidate cites both exhaustive searches and their exact report digest. |
| 28–30 | A different reviewer evaluates the correction. The bounded claim becomes available internally. |
| 34 | After the writer closes, a new reader obtains exactly the reviewed revision and digest from the reopened Store. |

You can inspect identifiers, digests and the scope of the result in JSON.
Write reports **outside the checkout** so they cannot dirty the source
during the run.

```sh
umask 077
reports=$(mktemp -d)
python3 -IB tools/apeiros.py --json demo > "$reports/demo.json"
python3 -m json.tool "$reports/demo.json"
```

A successful run returns exit code 0 and `status` equal to `passed`.
Runtime-specific identifiers can differ. The demo removes its temporary
Store on normal exit and leaves the report you requested. To inspect a
persistent, inactive BSD or Collatz foundation, see the [Core guide](../systems/mathematical_research/packages/research_core/README.md).

## 3. Add retrieval from the same investigation

The optional Rust search service also needs SQLite with FTS5 and the
trigram tokenizer. Build the named executable from the checkout root.

```sh
cargo build --locked --bin rh-research-discovery --manifest-path systems/mathematical_research/services/research-discovery/Cargo.toml
python3 -IB tools/apeiros.py demo --discovery
```

The driver starts a private, temporary Discovery database and two Unix
sockets, indexes authorized records, searches for `4,342,914` and reads
the matching source passage. It checks that the original reviewed revision
appears and the scientific commit has remained fixed. The process exits
before the temporary files are removed. No embedding weights are needed.

The [Discovery guide](../systems/mathematical_research/services/research-discovery/README.md)
also demonstrates corrections, quarantine and separate access for a reader.
[Local embedding and reranking models](../systems/mathematical_research/packages/research_embeddings/README.md)
are optional and require separately obtained model files.

## 4. Exercise the Host and participant lifecycle

Use Node 20.19.6 and pnpm 10.14.0 for the TypeScript workspace. Keep
the same Core build. Work in a short, private temporary directory outside
Git projects so that Store boundaries and Unix socket path lengths work.

```sh
umask 077
export TMPDIR=$(mktemp -d /tmp/apeiros.XXXXXXXX)
pnpm install --frozen-lockfile --ignore-scripts
pnpm build
pnpm test
python3 -IB tools/apeiros.py run -- pnpm test:host
```

The [Host integration suite](../systems/workstation_control/services/rh-mission-host/README.md#exercise-the-full-lifecycle-offline)
uses scripted provider sessions with the actual bridge and control socket.
It tests participant stop, inspection, restart and same-thread recovery.
The patched [native provider runtime](../systems/workstation_control/ops/native_codex/README.md)
has a separate source build and local protocol checks. Neither is required
for steps 1–3.

### Follow a correction

After `pnpm build`, run just the scripted [delivery cases](../systems/workstation_control/services/rh-mission-host/src/participant-decision-delivery.test.ts)
and the [supervision case](../systems/workstation_control/services/rh-mission-host/src/participant-supervision.test.ts).

```sh
host=systems/workstation_control/services/rh-mission-host
node --test "$host/dist/participant-decision-delivery.test.js" "$host/dist/participant-supervision.test.js"
```

One fixture records an objection and checks who received it. Another
simulates a missed receipt, reopens the reader and checks for duplicate
delivery. The tests also distinguish a bare mention from reliance and
check a held recipient after a transfer. These scripted tests use the
real delivery logic with synthetic records and recipients. They measure
routing behavior. They cannot tell us whether a person or model would
correct the argument.

### Replay a change of supervision

After the build, run the two [leadership scenarios](../systems/workstation_control/services/rh-mission-host/src/participant-leadership-rehearsal.test.ts)
and their smaller [team placement cases](../systems/workstation_control/services/rh-mission-host/src/participant-team-balance.test.ts).

```sh
host=systems/workstation_control/services/rh-mission-host
node --test "$host/dist/participant-leadership-rehearsal.test.js" "$host/dist/participant-team-balance.test.js" "$host/dist/participant-scientific-reading.test.js"
```

The first scenario starts with 71 of 76 researchers in a waiting state inherited
from earlier software. Watch the checks on the original thread identities,
the two suspended participants and the independent opening. The second
scenario tests which work needs another look after a change of context.
The test supplies the model responses and organization records. It makes
no estimate of production recovery time.

## More checks

Run the included Core tests after building the index.

```sh
python3 -IB tools/apeiros.py run -- python3 -B -m unittest discover -s systems/mathematical_research/packages/research_core/tests
```

`run --` selects the checked local index and executes the exact command
you give it with your ordinary permissions. It provides no sandbox.

Run the Rust tests from the same checkout. The native index suite leaves
four opt-in tests ignored by default.

```sh
cargo test --locked --manifest-path systems/mathematical_research/packages/research_core/native_index_engine/Cargo.toml --lib
cargo test --locked --manifest-path systems/mathematical_research/services/research-discovery/Cargo.toml
```

To check a growing search collection separately, run the optional
[retained-source comparison](../systems/mathematical_research/services/research-discovery/tests/semantic_cache.rs)
on an isolated machine. It compares incremental and full selection on
synthetic data through 32,768 rows. Allow several minutes.

```sh
cargo test --locked --manifest-path systems/mathematical_research/services/research-discovery/Cargo.toml --test semantic_cache retained_source_growth_matches_full_selection -- --ignored --exact --nocapture
```

- [Recover an interrupted arithmetic job](../systems/mathematical_research/packages/research_calculations/README.md)
- [Check finite witnesses with Lean](../systems/mathematical_research/packages/research_lean/README.md)
- [Inspect release scope and qualification](release.md)
- [Decide whether to start a live experiment](operators.md)

## If a check fails

| Symptom | What to check |
| --- | --- |
| Missing commit, dirty checkout or changed build | Review `git status` and the selected revision. Save unrelated edits separately. Use a fresh clone for comparison. |
| Cargo cannot resolve a locked dependency offline | Populate the trusted local cache with a normal build. Keep the lockfile intact. |
| Extension loading or native index refusal | Check architecture, Python's SQLite support, headers, extension permissions and recorded digest. Rebuild from the same clean revision. |
| Workspace or Unix socket path refused | Use a short, owner-only `TMPDIR` outside every Git tree and other workspaces. |
| A source or mathematical assertion differs | Save the output, exact commit and environment. Compare the stated contract with the evidence before relying on the result. |
