# Optional local models for Discovery

[Discovery](../../services/research-discovery/README.md) can find terms, phrases
and literal text with no model installed. Vector search lets a reader look for
a mathematical idea phrased differently from the source. An optional reranker
scores a query and a candidate passage together. A high score does not establish
that a theorem applies to the question.

## Select a recipe

The inference package expects a **separately acquired local snapshot** for each
selected model. The manifests list the exact repository, revision, original
paths, byte lengths and hashes.

| Use | Model | Files |
| --- | --- | --- |
| Embed queries and passages | Qwen3-Embedding-8B | [Pinned embedding model](model-files.json) |
| Optionally rerank candidates | Qwen3-Reranker-4B | [Pinned reranker](reranker-model-files.json) |

Obtain the original files under the models' own terms. The loader checks the
files against these manifests before loading weights. It expects regular files
at those paths, including the small metadata files. A model name, a cache
of symlinks or a different revision will not suffice. This repository supplies
no model files. The runtime uses the built-in model implementation and local
safetensors. It has no hosted inference fallback.

Run the examples below from the **repository root**. For the CPU recipe use a
separate Linux x86-64 CPython 3.12 virtual environment. Installing dependencies
requires access to the pinned wheels. The unit tests exercise tensors with
synthetic inputs and require no weights or provider account.

```sh
pkg=systems/mathematical_research/packages/research_embeddings
python3.12 -m venv "$HOME/.venvs/apeiros-embeddings"
py="$HOME/.venvs/apeiros-embeddings/bin/python"
"$py" -m pip install --require-hashes --only-binary=:all: -r "$pkg/requirements-cpu.lock"
"$py" -m unittest discover -s "$pkg/tests"
```

The CUDA recipe uses a different environment and `requirements-cuda.lock`.
It requires CUDA 12.8, native BF16 and a device of compute capability 12.0
visible as `cuda:0`. It checks placement and precision settings and does not
switch to CPU on error. The CUDA reranker uses
[packed causal attention](packed_attention.py) with separate sequence
boundaries and position resets. The CPU and CUDA recipes have distinct
identities. Test the intended configuration and its numerical behavior on
your hardware before relying on it.

## Connect the model

Set `model` to the directory containing the embedding snapshot. Use an
owner-only `state` directory, such as the one in the
[paper walkthrough](../../services/research-discovery/README.md#index-a-paper-you-can-use).
Keep the interpreter, checkout, model and configuration under trusted control.
The configuration selects a local executable.

```sh
model="$HOME/models/qwen3-embedding-8b"
umask 077
"$py" - "$model" "${state:?set the private index directory}" <<'PY'
import json, pathlib, subprocess, sys
model, state = map(pathlib.Path, sys.argv[1:])
command = [sys.executable, "-m", "systems.mathematical_research.packages.research_embeddings.runtime"]
options = ["--model-dir", str(model.absolute()), "--device", "cpu"]
identity = json.loads(subprocess.check_output([*command, "describe", *options]))
if identity["status"] != "ok" or identity["installed_libraries"] != identity["recipe"]["libraries"]:
    raise SystemExit("Check the selected numerical environment against the locked recipe")
config = dict(argv=[*command, "serve", *options], cwd=str(pathlib.Path.cwd()),
              recipe_id=identity["recipe_id"], dimensions=identity["dimensions"],
              vector_encoding="f32-le-base64")
if identity["reranker_recipe_id"]:
    config["reranker_recipe_id"] = identity["reranker_recipe_id"]
with (state / "embedding.json").open("x") as f:
    json.dump(config, f, indent=2)
PY
```

`describe` reports the recipe and installed dependency versions without
loading weights. It cannot qualify inference. For optional reranking, add
`"--reranker-model-dir", "/absolute/path/to/reranker"` to the Python
`options` list before creating the configuration. Identity includes both
the selected model revision and how inputs are prepared.

Pass `--embedding-config "$state/embedding.json"` to
`rh-research-discovery serve`. To prepare vectors for the acquired external
texts, first read the index's `status` response and select its exact
`index_id` and `snapshot`. The following command enumerates eligible passages
and checkpoints the population. It performs no numerical inference.

```sh
bin=systems/mathematical_research/services/research-discovery/target/debug
"$bin/rh-discovery-embed" --database "$state/index.sqlite" \
  --embedding-config "$state/embedding.json" --population-id paper-demo \
  --index-id "${index_id:?supply the index identity}" \
  --snapshot "${snapshot:?supply its generation}" \
  --log "$state/population.jsonl" --prepare-only --format json
```

Check the reported population, available memory and storage before running
that same command without `--prepare-only`. Reuse the same identity to resume
interrupted batches. Use a new population for a new scope or recipe. For
details run `rh-discovery-embed usage`. The reader can now request
`matching: "description"` for vector search or `matching: "combined"` to
include text evidence. Check coverage in the response. Only compatible
vectors can participate.

The embedding recipe uses distinct document and query instructions, pools the
last unmasked token and normalizes 4,096 dimensions in float32. Its input limit
of 32,768 tokens includes the prompt. Preserve source links when splitting
long passages. Overlength input is rejected so a lost premise cannot silently
change the text being scored.
