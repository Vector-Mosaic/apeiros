# Mathematical discovery embedding boundary

This package performs local mathematical passage/query embedding for the owning
Research Workspace discovery engine. It does not select scientific work, infer
proof status, generate descriptions, acquire literature, own an index, or change
Mission reasoning/model/account policy.

The owned discovery engine and corpus lifecycle remain Rust. This small Python
boundary uses PyTorch and Transformers because the selected published Qwen
weights require their specialist Qwen architecture, tokenizer and BF16 tensor
execution. Reimplementing those kernels and weight-loading semantics would not
preserve the evaluated model merely by using its name. No hosted inference,
general agent framework or repository-intelligence appliance is adopted.

## Exact recipe and source custody

`runtime.py` owns the pinned model revision, separate mathematical query/document
instructions, 4096 dimensions, last unmasked token pooling, float32 L2
normalization, BF16 inference, CPU device and SDPA implementation. Its SHA256
recipe identity is calculated from canonical JSON and returned by `describe`.
This broad mathematical discovery recipe is not claimed to reproduce the
TheoremSearch paper's equivalent-theorem-only evaluation.

`model-files.json` pins every original file of the public model snapshot. Weight
and tokenizer LFS digests are checked against upstream SHA256; other original
files are checked against upstream Git blob identities during acquisition and
then pinned here by SHA256. The loader verifies file sizes and SHA256 once before
loading the model. Original files are acquired separately, never by an `embed`
request. Only safetensors and the installed built-in Qwen implementation are
loaded; remote code is disabled. Offline loader options and environment controls
are explicit. Runtime failures have no provider/model fallback.

The selected embedding context is 32768 tokens including instructions and special
tokens. Tokenization is untruncated. Overlength inputs return an explicit error;
the discovery owner can form additional source-linked passages. The runtime does
not remove mathematical premises to fit. Model similarity remains a discovery
heuristic, never proof, equivalence or applicability.

## Interface

From the exact admitted source root, using the selected environment:

```sh
python -m systems.mathematical_research.packages.research_embeddings.runtime describe --model-dir /absolute/pinned/model
python -m systems.mathematical_research.packages.research_embeddings.runtime serve --model-dir /absolute/pinned/model
```

`--help` describes the command. The persistent `serve` process accepts one JSON
object per input line and flushes one JSON response per line. Use `operation:
"describe"` for the configured recipe, installed library versions and whether
the model is loaded. Description alone does not qualify model availability.

Embedding request:

```json
{"id":"batch-1","operation":"embed","kind":"document","texts":["The exact mathematical passage."],"recipe_id":"expected SHA256","dimensions":4096}
```

`kind` is `query` or `document`. An optional exact `recipe` object can be supplied
instead of/in addition to `recipe_id`; mismatches fail before inference. The
engine pins the expected recipe and dimensions, passes actual source text and
keeps its provenance outside this numerical process.

Successful responses contain `status`, echoed `id`, `recipe_id`,
`model_revision`, `dimensions`, `vectors`, `token_counts`, and `truncated` (always
false). Errors contain `status: "error"`, echoed `id` and an `error` with a stable
`code` and non-content-bearing message. Failed requests do not switch providers
or return partial vectors. Inputs and unfiltered library exceptions are not
written to ordinary logs.

The process loads one model once and batches the supplied texts. It uses all CPUs
eligible in its actual affinity; no fixed thread or rate ceiling is added. The
engine owns useful batch sizing, index checkpoints, completed-unit reuse and
SIGTERM recovery. Completed response batches can be durably saved before the
next batch; process interruption loses only the uncommitted in-flight batch.
Large indexing requires measured throughput and qualified resumability under
the system's long-operation owner before launch.

## Dependencies and staging

`requirements-cpu.txt` pins the selected numerical runtime; `requirements-cpu.lock`
contains the acquired Linux x86_64 CPython 3.12 dependency closure and wheel
SHA256 values for `pip install --require-hashes -r requirements-cpu.lock`.
Acquire public wheels
into a `build-user`-owned environment, separate from provider-free execution.
Do not install globally or infer GPU access from workstation's physical hardware. The
current staging guest has no NVIDIA device. This CPU recipe supports a focused
real-model qualification; such a check does not establish full-corpus throughput
or authorize another execution host.

[Private operational or separate-project material omitted.]

```sh
python -m unittest systems.mathematical_research.packages.research_embeddings.tests.test_runtime
```

The test covers mathematical text preservation, distinct representation sides,
recipe refusal, oversize refusal, vector validity, stream recovery and real
tensor pooling. Actual model inference and retrieval quality have separate
evidence; source presence or mocked protocol results do not establish either.
