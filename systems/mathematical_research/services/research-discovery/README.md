# Discovery

A research lead is only useful if someone can get back to the exact passage.
Discovery indexes text from outside publications and authorized Mission records.
A second reader can find an earlier edition, inspect a correction and tell which
version a search used. The derived index has no power to admit a claim or change
the Mission Store.

## Try a correction

On Linux, use Rust and Cargo with edition 2024 support, a C toolchain, SQLite
development files with FTS5 and trigram support, and Python 3.12. Run these
commands in this directory. Cargo needs access to its locked dependencies on
the first build. The demo itself needs no network, account, model or corpus.

```sh
cargo build --locked --bin rh-research-discovery
python3 example.py
```

[The cube example](../../../../examples/cube-collisions/README.md) asks whether
four bases are pairwise coprime. Here a draft checks each representation
separately. The correction catches a common factor between representations.
[The demonstration](example.py) opens a temporary index and checks the resulting
behavior through the Rust service.

```text
Draft       At 1729, the bases in each pair are coprime. This should suffice.
Correction  At 1729, the bases 9 and 12 share a factor of 3. Check all six pairs.
Both versions were retrievable. An identical replay added no duplicate.
The reader refused a write. Quarantine also blocked the earlier read.
```

For machine-readable output use `python3 example.py --json`. With another Cargo
target directory, use `--binary /absolute/path/to/rh-research-discovery`.
Run the engine and transport tests with `cargo test --locked`. Their scripted
local model substitutes require `/usr/bin/python3`.

## Index a paper you can use

To experiment on a small, trusted PDF with extractable text, install Poppler's
`pdfinfo`, `pdftotext` and `pdftoppm` on the same Linux machine. The following
private scratch directory holds one copy of the paper, the acquisition
manifests, derived passages and an index. Choose material you have permission
to process. Treat the directory and its contents as private.

```sh
cargo build --locked --bins
umask 077
state=$(mktemp -d /tmp/apeiros-paper.XXXXXXXX)
python3 - "$state" "$HOME/paper.pdf" <<'PY'
import hashlib, json, pathlib, shutil, sys
root = pathlib.Path(sys.argv[1])
library = root / "library"
inventory = library / "_acquisition"
inventory.mkdir(parents=True)
paper = library / "paper.pdf"
shutil.copyfile(sys.argv[2], paper)
with paper.open("rb") as source:
    digest = hashlib.file_digest(source, "sha256").hexdigest()
record = dict(id="local-paper", title="Local paper", status="acquired",
              local_path=str(paper), sha256=digest)
for name in ("open-originals", "paid-originals", "jstor-originals",
             "remaining-originals", "arxiv"):
    records = [record] if name == "open-originals" else []
    (inventory / (name + ".json")).write_text(json.dumps({"records": records}))
(root / "ingest.json").write_text(json.dumps(dict(
    library_root=str(library), output_root=str(root / "derived"),
    index_path=str(root / "index.sqlite"), include_dataset=False)))
(root / "roots.json").write_text(json.dumps(dict(
    external_library_root=str(library), output_root=str(root / "derived"))))
PY
target/debug/rh-literature-ingest prepare --config "$state/ingest.json"
```

Replace `$HOME/paper.pdf` with the PDF you selected. The five filenames are
inputs to the collection importer. An empty list declares no sources from
that channel. It performs no acquisition. For an existing collection use the
corresponding manifest and actual metadata for each work. Keep enrolled paths
under the exact library root without symlinks. The derived output and index
belong outside that root. Inspect the reported completion and failures and
`$state/derived/progress.jsonl`. An identical replay reuses completed work.

Run the next command in the same shell. It opens the index for reading and
sends a single JSON line. Replace the query with words in your paper.

```sh
target/debug/rh-research-discovery serve --database "$state/index.sqlite" \
  --source-config "$state/roots.json" <<'JSON'
{"operation":"search","corpora":["external"],"query":"common factors"}
JSON
```

* Text search uses case-folded terms and double-quoted phrases. By default
  every clause must match. `matching: "literal"` searches for a substring.
  Neither path performs model inference.
* `revision_scope: "current"` selects the latest applicable version. The
  default keeps earlier revisions eligible. For a second request, send
  `operation: "read"` with an item's `handle` and the response's `index_id`
  and `snapshot`. Pagination uses the same index and snapshot with
  `offset` set to the previous `next_offset`. Current restrictions still apply.
* For formulas, inspect the original. `operation: "render_page"` with the
  same handle, index and snapshot and a one-based `page_number` returns a
  PNG rendering of the digest-checked original page. Text extraction can lose
  signs, superscripts or complete equations.

The index records provenance and coverage. A match supplies a passage to
check, while an empty result describes only the selected indexed material.
Keep original papers and the exact manifests if you want to reproduce reads.
The sample's scratch directory is temporary. Finish reading and stop the
service before disposing of that directory.

## Connect a reader to Apeiros

The two interfaces have different responsibilities. The trusted index operator
owns ingestion, source notices and availability. The Host hands the **reader**
socket to Core, which checks current permission, source identity, project,
Mission and scientific revision for internal hits. Keep direct access to
the database and both sockets outside worker sandboxes.

For a read-only service over the example index, keep this command in the
foreground. Choose separate, short, absolute socket paths under a private
directory (mode `0700`).

```sh
target/debug/rh-research-discovery serve --database "$state/index.sqlite" \
  --source-config "$state/roots.json" --socket "$state/reader.sock"
```

In the Host environment set `RESEARCH_SHARED_LIBRARY_SOCKET` to the absolute
reader path for an external-only collection. `RH_RESEARCH_DISCOVERY_SOCKET`
is the separate project binding, and `RESEARCH_ARCHIVE_SOCKET` (paired with
`RESEARCH_ARCHIVE_TARGET_PROJECT_ID`) optionally exposes a read-only prior
scientific archive collection (`mission-archive`). Grouped searches query all
configured collections together with per-reader continuations, exact source
headers, and optional quantized vector search (AVX-512 VPOPCNTDQ on CPU and
token-shaped CUDA batching when embedding inference is configured). Leave unused
bindings unset. Indexing a PDF does not enroll the Mission's internal records.
An internal feed must run through
[Core's authorized projection](../../packages/research_core/research_core/discovery_feed.py).
Each index also needs an operator responsible for its coverage and updates.

Use `SIGINT` or `SIGTERM` to stop. A writable daemon requires both `--writable`
and a separate private `--admin-socket`. In stdio mode `--writable` selects
administrative operations. Requests are newline-delimited JSON. Check the
response's `status` and any `error.code`. Only an explicit `ok` acknowledges a
request. Never make an administrative endpoint available to the model.

## Other entry points

* `rh-research-discovery usage --format json` lists the protocol, including
  the local `fork-index` command for an independent index copy.
* `rh-literature-ingest usage` describes collection preparation, source
  manifests and optional OCR. Enable OCR only with Tesseract installed.
  Dataset import requires a separately acquired collection and manifests.
* `rh-discovery-embed usage` describes resumable indexing with a
  [local embedding recipe](../../packages/research_embeddings/README.md).
  Vector and combined searches require configured numerical inference.
* The scale fixture uses synthetic signatures. Retrieval comparison uses
  operator-supplied queries against an explicitly selected index. Their
  measurements cannot establish mathematical validity.

This distribution includes source and synthetic tests. It excludes library
contents, weights, machine-specific capacity management, deployment units
and maintenance schedules.
