# Mathematical discovery embedding boundary

This package performs local mathematical passage/query embedding and optional
joint query–passage relevance ranking for the owning Research Workspace discovery
engine. It does not select scientific work, infer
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
normalization, BF16 inference and SDPA implementation. The explicit `cpu` and
`cuda` backends have separate SHA256 recipe identities, calculated from
canonical JSON and returned by `describe`. The original CPU recipe remains
`77e9a765f68a5eb57305f393e1287b98cbe20a7c6bdc2009a19a67b234aae313`;
existing vectors retain that identity. Changing device never relabels those
vectors or makes them interchangeable with vectors from the CUDA recipe.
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
python -m systems.mathematical_research.packages.research_embeddings.runtime serve --model-dir /absolute/pinned/model --device cuda
```

`--help` describes the command. The persistent `serve` process accepts one JSON
object per input line and flushes one JSON response per line. Use `operation:
"describe"` for the configured recipe, installed library versions and whether
the model is loaded. Description does not import torch, initialize CUDA or load
weights. `loaded_device` is null before model loading and records the actual
device observation afterward. Description alone does not qualify availability.
The default remains `--device cpu`; there is no automatic device selection.

`operation:"prewarm"` with exact `recipe_id` and `dimensions` verifies and loads
that same model without accepting texts or producing vectors. When a reranker
is selected, the request also binds its exact `reranker_recipe_id` and loads both
models. It returns
`model_loaded:true`, `prewarm_state:"warm"` and preparation timing. The host
capacity adapter may instead return `model_loaded:false`,
`prewarm_state:"deferred"` when optional residency cannot fit; it does not queue
that warmup as demand that could displace training. Pressure release belongs to
the host worker and happens between completed operations. It disposes only the
reconstructible numerical process, preserving the guest's vectors and reader.

Embedding request:

```json
{"id":"batch-1","operation":"embed","kind":"document","texts":["The exact mathematical passage."],"recipe_id":"expected SHA256","dimensions":4096}
```

`kind` is `query` or `document`. An optional exact `recipe` object can be supplied
instead of/in addition to `recipe_id`; mismatches fail before inference. The
engine pins the expected recipe and dimensions, passes actual source text and
keeps its provenance outside this numerical process.

Successful responses contain `status`, echoed `id`, `recipe_id`,
`model_revision`, `dimensions`, `vector_encoding`, `token_counts`, and `truncated`
(always false), plus `metrics`: `input_tokens`, `padded_tokens` (batch size times the
largest token count), `tokenization_seconds`, `model_load_seconds`,
`inference_seconds`, and `total_seconds`. CUDA timing synchronizes the device and
includes input transfer, forward inference, normalization and vector readback;
it does not mistake asynchronous submission for completed computation.
`metrics.cuda_memory` contains process `allocated_bytes`, `reserved_bytes`,
numerical-work `peak_allocated_bytes` (across all rerank microbatches), and observed
device `free_bytes`/`total_bytes`. Current allocation/reservation is sampled after
successful request-boundary allocator cleanup; the numerical peak is preserved.
These observations are not exclusive reservations or permission to evict
another workload.

The default response encoding is `"json"`, with a `vectors` array. Existing
engine configurations omit the request selector and retain that behavior;
the decoder also accepts the older unlabeled array response. For compact
transport, explicitly set `"vector_encoding":"f32-le-base64"` in the trusted
Rust `EmbeddingConfig`. The engine first requires that encoding in the runtime's
`describe.supported_vector_encodings`, then sends the same explicit selector on
each embed request. Unsupported selection or a mismatched response fails; there
is no automatic fallback between formats.

Compact replies replace `vectors` with `vectors_base64`, `vector_count` and
`vector_bytes`. The payload is row-major IEEE754 float32, little endian, exactly
`vector_count * dimensions * 4` bytes before canonical base64 encoding. It copies
the already computed CPU float32 tensor bytes without creating Python float
lists. Both formats retain the same recipe, dimensions, input counts, truncation
and numerical metadata. The engine validates the selected format and extents,
rejects nonfinite or zero-norm vectors and uses the same existing normalization
for both. Encoding changes neither the model calculation nor the recipe identity.

[Private operational or separate-project material omitted.]

`operation: "tokenize"` accepts the same kind, texts and expected recipe fields.
It returns exact `token_counts`, `truncated`, recipe/model identity and
input/padded-token and tokenization/total-time metrics without loading model
weights or initializing CUDA. It validates the local dependency and tokenizer
custody first. The engine can measure a selected candidate batch without
tokenizing the entire pending corpus on each request. It rejects overlength
input exactly as `embed` does.

Errors contain `status: "error"`, echoed `id` and an `error` with a stable
`code` and non-content-bearing message. Failed requests do not switch providers
or return partial vectors. Inputs and unfiltered library exceptions are not
written to ordinary logs.

`cuda_out_of_memory` reports `phase` (`model_load` or `inference`), actual
`token_counts`, `padded_tokens`, `cuda_memory` and `retryable`. Only an inference
OOM is retryable in this process: the owning scheduler can deliberately reduce
the next batch in response to observed pressure. The adapter does not retry,
return partial vectors, truncate text or switch device/dtype/model. Loading OOM
requires resolving capacity and restarting the process. Other failures remain
explicit; a fatal CUDA context error requires process replacement by its owner.

The process loads each selected model once and batches the supplied texts. It uses all CPUs
eligible in its actual affinity; no fixed thread or rate ceiling is added. The
engine owns useful batch sizing, index checkpoints, completed-unit reuse and
SIGTERM recovery. Completed response batches can be durably saved before the
next batch; process interruption loses only the uncommitted in-flight batch.
Large indexing requires measured throughput and qualified resumability under
the system's long-operation owner before launch.

## Optional joint relevance ranking

`--reranker-model-dir` selects the separately acquired, hash-pinned
Qwen3-Reranker-4B snapshot in `reranker-model-files.json`. `describe` returns its
separate recipe and identity; the embedding recipe and all existing vectors are
unchanged. The reranker consumes the query and each complete candidate together,
using the pinned instruction, official prefix/suffix and final `no`/`yes` logits.
Its score orders candidate relevance. It is not a probability of mathematical
truth, applicability or completeness, and does not generate an answer.

```json
{"id":"rank-1","operation":"rerank","query":"The mathematical need.","texts":["The complete source-linked candidate."],"recipe_id":"embedding SHA256","dimensions":4096,"reranker_recipe_id":"reranker SHA256"}
```

The successful reply contains one finite score and token count per input, in
input order, plus numerical timing and memory metrics. Missing or mismatched
model selection fails explicitly. Full pairs exceeding 32768 tokens are rejected;
the runtime never silently truncates a statement or drops a candidate. Source
grouping, fragment formation and result provenance belong to the Rust engine.

CUDA reranking packs complete query-document pairs into independent sequences,
without padding or a dense attention mask. The source-owned `packed_attention`
adapter uses the installed PyTorch `varlen_attn` primitive through Transformers'
registered attention interface. Exact cumulative sequence boundaries and a
causal window `(-1,0)` prevent cross-document attention. Position IDs restart at
zero for each sequence under the pinned Qwen3 default RoPE. Qwen3 still owns
its original weights, projections, normalization, RoPE, MLP and vocabulary head;
native grouped-query attention retains the original KV heads. The vocabulary
head receives only each sequence's final hidden state. Every token and candidate
is preserved, including the existing prompt prefix/suffix and no/yes scoring.
There is no kernel, model, precision or device fallback. The CUDA reranker v2
recipe names this numerical path; it leaves the embedding recipe and stored
vectors unchanged. Explicit CPU reranking retains its independently identified
padded SDPA path and is never a CUDA fallback.

Reranking sorts work by input length and sizes microbatches from actual free and
reusable device memory. CUDA work estimates use actual packed token totals and
linear block tensors, without charging padding or a dense mask. An actual CUDA
OOM supplies a failed fit; smaller
successful attempts supply successful fits. Subsequent batches refine the
interval between those observations instead of forgetting the failure after a
successful retry. The loaded model retains this learning across requests.
Concrete batch sizes scale with current available memory and input length, with
no fixed document/token ceiling or reserved GPU share. These measurements are
estimates: changing shapes, allocator state or other consumers can cause another
OOM, which revises the fit. Already computed scores remain intact. An indivisible
failed input fails the request. This differs from the embedding operation's
caller-owned batching; neither path returns partial success or changes model,
precision or device. Progress and per-attempt diagnostics report counts, shapes,
timings, allocated/reserved peaks and allocator split bytes without source text.
`execution_layout` distinguishes packed CUDA from padded CPU. `padded_tokens`
records the executed token count and equals `input_tokens` for packed execution.

Qualification compares the same complete inputs and selected model against the
previous numerical path. Check real kernel dispatch, sequence isolation under
regrouping and permutation, per-input score differences, resulting retrieval
order, useful throughput and memory. Default RoPE makes per-sequence position
translation mathematically invariant, but changed kernels, padding and batch
shapes can change floating-point results; do not require or claim bit identity.
The active selected recipe and completed evidence belong in system Status.

Both models share the existing capacity-owned numerical process. Description and
tokenization do not initialize CUDA; `all_models_loaded` distinguishes complete
warm readiness from only one loaded model. Pressure release reaps that same
process and therefore releases both models. Admission forecasts describe useful
residency/work, not VRAM partitions or permission to evict another consumer.

Successful embedding, reranking and prewarm operations synchronize and release
unoccupied CUDA allocator blocks before returning. Inference has already returned
CPU results and its temporary GPU tensors have left scope. Model parameters stay
resident, and the reranker's learned fit remains intact. This is not model unload
or release of the capacity allocation. Microbatches within one rerank request keep
allocator reuse; cleanup happens once at that request's successful boundary.
The next request may pay fresh allocation costs, but does not reload warm weights
merely because idle buffers were returned for other GPU consumers. There is no
free-memory threshold, fixed reserve or workload ceiling.

`cuda_allocator_release` journal events report actual before/after reservation,
allocated bytes and release duration without input text. `total_seconds` includes
cleanup; `inference_seconds` retains its numerical meaning. Cleanup failure is a
sanitized `cuda_allocator_release_failed` request error, not a successful release,
model substitution or automatic retry. CPU operations do not touch the CUDA
allocator. Real post-request residency and device headroom still require native
observation; freeing unused buffers does not guarantee another workload fits.

## Dependencies and staging

`requirements-cpu.txt` pins the CPU numerical runtime; `requirements-cpu.lock`
contains the acquired Linux x86_64 CPython 3.12 dependency closure and wheel
SHA256 values for `pip install --require-hashes -r requirements-cpu.lock`.
Acquire public wheels
into a `build-user`-owned environment, separate from provider-free execution.
Do not install globally or infer GPU access from workstation's physical hardware.

`requirements-cuda.txt` and `requirements-cuda.lock` select torch
`2.11.0+cu128` and its complete Linux x86_64 CPython 3.12 wheel closure. Common
Qwen dependencies reuse the CPU closure; CUDA hashes reuse the owned Model
Training template's qualified cu128 foundation. The official torch wheel's
metadata requires the pinned `cuda-toolkit` extras, `cuda-bindings`, cuDNN,
cuSPARSELt, NCCL, NVSHMEM and Triton recorded in this lock. These are project-local
runtime wheels; no system-wide CUDA toolkit/compiler installation follows.
Acquire/install the closure separately with
`pip install --require-hashes -r requirements-cuda.lock`, then use the existing
exact model snapshot. Foundation qualification does not qualify Qwen inference.

The CUDA recipe selects CUDA 12.8, compute capability 12.0 (the RTX PRO 6000
Blackwell workstation architecture), native BF16 and logical `cuda:0`. The
execution owner selects the actual physical device through its confined visible
device binding; that identity and host driver belong in execution evidence.
The runtime rejects missing/wrong CUDA, architecture, dependencies, native BF16,
precision controls and model placement. It moves every batch tensor to that
same device and checks the output's device. It never loads a CPU substitute.

Float32 matrix multiplication uses IEEE precision; BF16 GEMM reduced-precision
reductions and reduced-precision math SDPA are disabled. SDPA can select among
the pinned library's Flash, efficient, cuDNN and math CUDA implementations for
the actual shapes/masks. GPU math SDPA remains CUDA execution. The recipe names
this dispatch policy; it does not falsely claim every shape uses one fused
kernel. Qualify actual kernel choice and useful throughput on real passage
lengths. No extra FlashAttention package or model compiler is introduced.
This SDPA dispatch policy remains the embedding recipe. The CUDA reranker's
separately identified packed attention path is described above; it uses the
same pinned PyTorch dependency rather than a new FlashAttention package.

PyTorch documents that CPU/GPU, batch shape and SDPA kernel choices may change
floating-point results. The separate CUDA recipe therefore requires numerical
and retrieval comparison, not bit identity. Relevant pinned-library owners are
[numerical accuracy](https://docs.pytorch.org/docs/2.11/notes/numerical_accuracy.html),
[SDPA dispatch](https://docs.pytorch.org/docs/2.11/generated/torch.nn.attention.sdpa_kernel.html)
and [CUDA precision controls](https://docs.pytorch.org/docs/2.11/backends.html).
NVIDIA's [driver/runtime compatibility guidance](https://docs.nvidia.com/deploy/cuda-compatibility/minor-version-compatibility.html)
supports selecting the existing newer driver with CUDA 12.8; actual Qwen
execution still supplies the workload evidence.

[Private operational or separate-project material omitted.]

```sh
python -m unittest systems.mathematical_research.packages.research_embeddings.tests.test_runtime
```

The test covers mathematical text preservation, distinct representation sides,
recipe refusal, oversize refusal, vector validity, stream recovery and real
tensor pooling. Actual model inference and retrieval quality have separate
evidence; source presence or mocked protocol results do not establish either.

## CUDA numerical and throughput qualification

Use the exact admitted source and selected execution owner. CPU/protocol tests
run on RH staging; GPU execution uses only the explicitly authorized shared
worker route. Source preparation alone is not installation or execution evidence.

1. Run the focused changed-boundary tests on staging: unchanged CPU recipe,
   explicit CUDA failure/precision checks, tokenization without model loading,
   batch-device movement, sanitized OOM and no retry/fallback. Reuse unaffected
   existing CPU source-custody, pooling and retrieval evidence.
2. On the admitted GPU worker, bind the actual driver/device, hashed environment
   and original model snapshot. Confirm parameters and outputs are CUDA BF16,
   finite 4096-dimensional vectors meet the existing normalization tolerance,
   and describe reports the actual device after loading. Capture a bounded
   kernel profile for a real short and long passage batch without input text,
   token IDs or private source content in profiler output.
3. Re-embed the retained 89-passage qualification cohort and its eight fixed
   mathematical queries under the new recipe. Preserve every CPU vector and
   provenance row. Report CPU/GPU cosine distribution, score differences and
   affected rank margins; investigate any corresponding-vector cosine below
   0.99 as a material discrepancy rather than declaring the GPU equivalent.
   This is a screening threshold, not a proof of mathematical fidelity. Compare
   batch/single execution on representative short and long inputs as well.
   Read the original intended hits: the same useful hypotheses, obstructions,
   quantifiers and source relations must remain discoverable. Exact ordering
   of nearly tied candidates is not required. Preserve the original cohort's
   limitation: this does not establish full-corpus recall or mathematical truth.
4. Measure warm batches from the actual dataset token distribution and retained
   lossless long fragments, including theorem bodies, slogans and bibliographic
   metadata. Measure useful and padded tokens, elapsed time, peak VRAM and
   concurrent host pressure. Increase useful batches while actual capacity and
   measured benefit permit; no fixed unused reserve or invented throughput cap.
   Inspect shape-dependent kernel/long-input cost before extrapolating from
   short inputs. Use the actual source counts and token profile to estimate
   remaining wall time, including ingestion, serialization and commits.
5. Exercise the owning engine's real batch commit and interruption/resume through
   the selected worker. Completed vectors retain their exact text/recipe keys;
   interruption repeats at most the uncommitted in-flight batch. Test a bounded
   pressure/failure case without allocating against another workload's needed
   resources; protocol-injected OOM checks do not replace observed recovery.
   Verify both guest clients reach their independently selected worker instances
   using the same qualified implementation and recipe. Each instance releases
   its numerical child when its useful consumers finish; two active instances
   may legitimately load separate models and must account for that actual
   demand. Transport/lifecycle verification belongs to the worker owner, not
   this adapter.

The initial real-model comparison is bounded by the retained cohort and selected
representative batches; measure its actual duration before extending it. A full
index job exceeding one hour needs useful file progress, practical completion
evidence and demonstrated stoppable/resumable work before launch. Do not infer
GPU corpus duration from the earlier CPU estimate or a four-text smoke test.

The bounded staging fixture is `qualify_cuda.py` (`python -m
systems.mathematical_research.packages.research_embeddings.qualify_cuda --help`).
Its `--worker-config` uses fixed `argv`, absolute `cwd` and expected `recipe_id`
for the installed private worker client. It reads the original CPU evidence
directory through SQLite read-only, reuses its 89 document vectors and eight
fixed queries, and writes protected per-request results/progress under an
explicit `--output`. Existing matching completed requests are reused after an
interruption. Changed source/input/worker bindings refuse that output directory.
No service control, capacity administration, index mutation or CPU inference
occurs in this fixture. Experimental batch sizes select bounded comparisons;
they are not runtime throughput ceilings.

`--mode evaluate` requires the ordinary unprofiled numerical runtime. It reports
all corresponding CPU/GPU document cosines, GPU-query scores on both document
matrices, archived CPU top-ten score/rank changes, and exact retained target or
adjacent-context reach. Original CPU query vectors were not retained, so it
does not invent a query-vector cosine comparison. `retrieval-review.json`
contains exact leading passages, their same-record neighbors and the prior
substantive target interpretation for actual mathematical assessment. Optional
retained dataset/token-profile and lossless-fragment inputs supply corpus-shaped
throughput groups; measured timestamps and reused-result status remain visible.

`--mode profile` sends only two bounded short/long document requests and requires
the separate fixed qualification entrypoint:

```sh
python -m systems.mathematical_research.packages.research_embeddings.profile_serve --model-dir /absolute/pinned/model
```

That wrapper uses the unchanged Runtime/LocalModel and profiles every embed only
in its explicitly selected qualification lifetime. It returns CUDA kernel
names/counts and SDPA operator observations in `metrics.kernel_profile`, without
shapes, stacks, text, token IDs or trace files. Switch the staging worker's fixed
configuration only at the owner's closed idle boundary, then restore the exact
ordinary configuration before throughput measurement or indexing. Profiled
responses are explicitly rejected by the ordinary measurement mode. The fixture
does not create another worker, bypass the transport, or perform that switch.

## Bounded input-format qualification

`qualification_formats.py` compares the current instructed document preparation
with unchanged raw document text. Its explicitly selected `instructed` recipe
is identical to `runtime.py`'s CUDA recipe. The `raw` recipe changes only
`document_instruction` to null and `format` to the explicit query/document
mapping. Both use the same query instruction, exact acquired model snapshot,
dependency pins, token limit and numerical implementation. A raw document is
not cleaned, shortened, summarized or wrapped. Source/page/span construction
belongs to the caller and must retain its exact source binding.

From an admitted source root, with the same pinned numerical environment:

```sh
python -m systems.mathematical_research.packages.research_embeddings.qualification_formats describe --model-dir /absolute/pinned/model --document-format instructed
python -m systems.mathematical_research.packages.research_embeddings.qualification_formats serve --model-dir /absolute/pinned/model --document-format raw
```

There is no default document format or device fallback. This entrypoint is CUDA
only. `describe` does not load the model; it returns the full selected `recipe`
and its `recipe_id`, the production CUDA identity, `qualification_only:true`,
`document_format`, and both exact `input_preparations`. Their separate
`query_preparation_id` and `document_preparation_id` make clear that query
preparation is identical across candidates while document preparation differs.
Input-preparation identities describe text preparation only; the full recipe
identity also binds the model and numerical configuration.

The ordinary JSONL `embed`, `tokenize` and `prewarm` request shapes apply, but
this adapter requires the exact `recipe_id` and integer `dimensions:4096` on
each request. Unsupported fields and mismatches fail before inference. Successful
responses retain the ordinary vector/token/timing fields and add qualification,
format and preparation identities; embed/tokenize also identify the selected
`kind` and `input_preparation_id`. Request `id` remains the caller's exact batch
correlation. The caller must preserve query/document IDs and content hashes in
its durable request/result evidence; this process does not own a corpus.

The existing protected host worker and capacity adapter each pin one recipe per
process. Use isolated qualification configuration and two sequential fixed-format
lifetimes; do not change the selected staging or candidate instance. Each
capacity config fixes this module's argv, exact admitted cwd, pinned environment,
model directory and matching recipe. The matching worker config retains the
existing closed JSONL protocol and capacity-managed child. Give qualification
its own state directory, socket, operation identity and systemd unit prefix so
an earlier or live lifetime cannot be mistaken for this one. Confirm native
exit and capacity release before changing that qualification configuration.
No arbitrary command, format selector or new execution authority is accepted
from research clients.

A trusted operator may connect the staging qualification controller's stdio
directly to the fixed root-owned capacity configuration through an operator
relay. The capacity component still owns admission, unprivileged numerical
dispatch and release. This does not give a research client capacity access or
create a new guest credential or arbitrary-command endpoint.

The adapter reuses ordinary `LocalModel` loading, encoding, inference, vector
serialization and sanitized errors. One fixed-format lifetime loads one model.
It has no retries or resumable state of its own: the bounded caller saves every
completed response before sending the next batch, logs progress and resumes
only missing exact requests. Existing worker interruption/capacity custody
applies; interruption can repeat only the uncommitted in-flight batch. A returned
vector does not establish that a candidate finds useful mathematics. Assess
retrieval separately, without mutating the live corpus/index or interpreting a
format comparison as an adopted production recipe.

Focused no-model checks run on RH staging:

```sh
python -m unittest systems.mathematical_research.packages.research_embeddings.tests.test_qualification_formats
```
