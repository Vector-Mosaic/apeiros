"""Persistent JSON-lines adapter. Model acquisition is deliberately separate.

The owning Rust discovery engine controls source units, indexing and resumability.
This process performs only pinned local tensor inference, returning one complete
batch or an error. It never writes scientific state or logs input text.
"""

from __future__ import annotations

import argparse
from array import array
import base64
from collections import OrderedDict
from contextlib import nullcontext
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import sys
import time
from typing import Any, TextIO

if __package__:
    from . import packed_attention
else:  # Direct invocation of the installed runtime.py remains supported.
    import packed_attention


MODEL_ID = "Qwen/Qwen3-Embedding-8B"
MODEL_REVISION = "1d8ad4ca9b3dd8059ad90a75d4983776a23d44af"
DIMENSIONS = 4096
FUSED_EXECUTION = "fused-rms-rope-v1"
VECTOR_ENCODINGS = ("json", "f32-le-base64")
QUERY_REUSE_ENTRIES = 128  # Disposable CPU results, about 2.7 MiB on the compact wire.
MAX_TOKENS = 32768  # Published embedding context; not the larger base config.
DEPENDENCIES = {
    "torch": "2.11.0+cpu", "transformers": "5.22.2", "numpy": "2.3.5",
    "tokenizers": "0.23.3", "safetensors": "0.8.0",
}
# The CPU recipe is retained verbatim. CUDA is a separately identified numerical
# recipe; its wheel closure reuses the owned Model Training cu128 foundation.
CUDA_DEPENDENCIES = {
    **DEPENDENCIES, "torch": "2.11.0+cu128",
    "cuda-bindings": "12.9.8", "cuda-pathfinder": "1.8.2", "cuda-toolkit": "12.8.1",
    "nvidia-cublas-cu12": "12.8.4.1", "nvidia-cuda-cupti-cu12": "12.8.90",
    "nvidia-cuda-nvrtc-cu12": "12.8.93", "nvidia-cuda-runtime-cu12": "12.8.90",
    "nvidia-cudnn-cu12": "9.19.0.56", "nvidia-cufft-cu12": "11.3.3.83",
    "nvidia-cufile-cu12": "1.13.1.3", "nvidia-curand-cu12": "10.3.9.90",
    "nvidia-cusolver-cu12": "11.7.3.90", "nvidia-cusparse-cu12": "12.5.8.93",
    "nvidia-cusparselt-cu12": "0.7.1", "nvidia-nccl-cu12": "2.28.9",
    "nvidia-nvjitlink-cu12": "12.8.93", "nvidia-nvshmem-cu12": "3.4.5",
    "nvidia-nvtx-cu12": "12.8.90", "triton": "3.6.0",
}
QUERY_INSTRUCTION = (
    "Given a mathematical research query, retrieve relevant mathematical results, "
    "constructions, proof methods, restrictions, and counterexamples."
)
DOCUMENT_INSTRUCTION = (
    "Represent this mathematical passage for retrieval by a mathematical research query."
)
RERANK_INSTRUCTION = (
    "Given a mathematical research need, retrieve passages that provide useful results, "
    "constructions, proof methods, restrictions, counterexamples, or precise analogies. "
    "Consider the mathematical relationships and stated hypotheses, not just shared terminology. "
    "A useful partial result or an explicitly different analogous setting can be relevant."
)
RERANK_PREFIX = ('<|im_start|>system\nJudge whether the Document meets the requirements based on '
                 'the Query and the Instruct provided. Note that the answer can only be "yes" '
                 'or "no".<|im_end|>\n<|im_start|>user\n')
RERANK_SUFFIX = '<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n'


class EmbeddingError(Exception):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code, self.message, self.details = code, message, details


def recipe(device: str = "cpu") -> dict[str, Any]:
    if device not in ("cpu", "cuda"):
        raise EmbeddingError("unsupported_device", "Select cpu or cuda explicitly; automatic device selection is unavailable.")
    value = {
        "schema": "rh-mathematical-embedding-v1",
        "model_id": MODEL_ID,
        "model_revision": MODEL_REVISION,
        "query_instruction": QUERY_INSTRUCTION,
        "document_instruction": DOCUMENT_INSTRUCTION,
        "format": "Instruct: {instruction}\nQuery:{text}",
        "dimensions": DIMENSIONS,
        "max_tokens_including_instruction_and_special_tokens": MAX_TOKENS,
        "add_special_tokens": True,
        "padding_side": "left",
        "pooling": "last_unmasked_token",
        "normalization": "float32_l2",
        "dtype": "bfloat16",
        "device": device,
        "attention_implementation": "sdpa",
        "truncation": "reject",
        "libraries": (DEPENDENCIES if device == "cpu" else CUDA_DEPENDENCIES).copy(),
    }
    if device == "cuda":
        value["cuda_policy"] = {
            "runtime": "12.8", "compute_capability": [12, 0],
            "logical_device": "cuda:0",
            "matmul_fp32_precision": "ieee",
            "bf16_reduced_precision_reduction": False,
            "math_sdpa_reduced_precision_reduction": False,
            "sdpa_backends": ["FLASH_ATTENTION", "EFFICIENT_ATTENTION", "CUDNN_ATTENTION", "MATH"],
            "sdpa_priority": "pinned_library_default",
        }
    return value


def recipe_id(value: dict[str, Any]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def reranker_manifest() -> dict[str, Any]:
    try:
        pin = json.loads(Path(__file__).with_name("reranker-model-files.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EmbeddingError("reranker_pin_unavailable", "The source-owned reranker manifest is unavailable.") from exc
    if (pin.get("model_id") != "Qwen/Qwen3-Reranker-4B"
            or not isinstance(pin.get("revision"), str) or len(pin["revision"]) != 40
            or any(c not in "0123456789abcdef" for c in pin["revision"])
            or not isinstance(pin.get("files"), list) or not pin["files"]):
        raise EmbeddingError("reranker_pin_invalid", "The reranker manifest does not identify the selected exact model.")
    return pin


def reranker_recipe(device: str = "cuda", *, execution: str = "standard") -> dict[str, Any]:
    if execution != "standard" and (execution != FUSED_EXECUTION or device != "cuda"):
        raise EmbeddingError("reranker_execution_invalid", "The selected reranker execution is unavailable for this device.")
    pin = reranker_manifest()
    numerical = recipe(device)
    value = {
        "schema": "rh-mathematical-reranker-v1", "model_id": pin["model_id"],
        "model_revision": pin["revision"], "instruction": RERANK_INSTRUCTION,
        "format": "<Instruct>: {instruction}\n<Query>: {query}\n<Document>: {document}",
        "prefix": RERANK_PREFIX, "suffix": RERANK_SUFFIX,
        "max_tokens_including_instruction_and_special_tokens": MAX_TOKENS,
        "add_special_tokens": False, "padding_side": "left", "truncation": "reject",
        "scoring": "float32_softmax_of_last_token_no_yes_logits",
        "score_meaning": "query-document relevance; not truth, applicability, or absence",
        "dtype": "bfloat16", "device": device, "attention_implementation": "sdpa",
        "libraries": numerical["libraries"],
        **({"cuda_policy": numerical["cuda_policy"]} if device == "cuda" else {}),
    }
    if device == "cuda":
        value.update({
            "schema": "rh-mathematical-reranker-v2",
            "attention_implementation": packed_attention.ATTENTION_IMPLEMENTATION,
            "padding_side": "none_packed_sequences",
            "input_layout": "complete_independent_sequences_packed_in_token_order",
            "position_ids": "zero_based_within_each_sequence_default_rope",
            "scoring": "float32_softmax_of_each_sequence_final_token_no_yes_logits",
        })
        value["cuda_policy"] = {
            key: val for key, val in numerical["cuda_policy"].items()
            if key not in ("sdpa_backends", "sdpa_priority")
        }
        value["cuda_policy"].update({
            "attention_kernel": "torch.nn.attention.varlen.varlen_attn",
            "causal_window": [-1, 0], "native_grouped_query_heads": True,
            "sequence_isolation": "explicit_int32_cumulative_sequence_boundaries",
            "fallback": "forbidden",
        })
        if execution == FUSED_EXECUTION:
            value.update({
                "schema": "rh-mathematical-reranker-v3",
                "pointwise_execution": "qwen3_bf16_rms_rope_triton_v1",
                "normalization": "torch_fp32_mean_rsqrt_bf16_before_weight",
                "rotation": "bf16_round_each_product_before_add",
            })
    return value


def prepare_rerank_texts(query: Any, texts: Any) -> list[str]:
    if not isinstance(query, str) or not query.strip():
        raise EmbeddingError("invalid_query", "Reranking requires a nonblank query.")
    if not isinstance(texts, list) or not texts or any(not isinstance(t, str) or not t.strip() for t in texts):
        raise EmbeddingError("invalid_texts", "Reranking texts must be a nonempty list of nonblank strings.")
    return [f"<Instruct>: {RERANK_INSTRUCTION}\n<Query>: {query}\n<Document>: {text}" for text in texts]


def prepare_texts(kind: Any, texts: Any) -> list[str]:
    if kind not in ("query", "document"):
        raise EmbeddingError("invalid_kind", "kind must be query or document.")
    if not isinstance(texts, list) or not texts or any(not isinstance(t, str) or not t.strip() for t in texts):
        raise EmbeddingError("invalid_texts", "texts must be a nonempty list of nonblank strings.")
    instruction = QUERY_INSTRUCTION if kind == "query" else DOCUMENT_INSTRUCTION
    return [f"Instruct: {instruction}\nQuery:{text}" for text in texts]


def verify_model_files(model_dir: Path) -> dict[str, Any]:
    """Bind local custody to the source-owned pinned manifest before loading."""
    pin_path = Path(__file__).with_name("model-files.json")
    try:
        pin = json.loads(pin_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EmbeddingError("model_pin_unavailable", "The source-owned model file manifest is unavailable.") from exc
    if pin.get("model_id") != MODEL_ID or pin.get("revision") != MODEL_REVISION:
        raise EmbeddingError("model_pin_mismatch", "The model manifest does not match the recipe.")
    if not model_dir.is_dir():
        raise EmbeddingError("model_unavailable", "The explicitly selected local model directory is unavailable.")
    for entry in pin["files"]:
        relative = Path(entry["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise EmbeddingError("model_pin_invalid", "The model manifest contains an invalid relative path.")
        path = model_dir / relative
        if path.is_symlink() or not path.is_file() or path.stat().st_size != entry["bytes"]:
            raise EmbeddingError("model_file_mismatch", "A pinned model file is missing or has the wrong size.", file=str(relative))
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(8 * 1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != entry["sha256"]:
            raise EmbeddingError("model_file_mismatch", "A pinned model file failed its SHA256 check.", file=str(relative))
    return pin


def pool_and_normalize(hidden: Any, attention_mask: Any, torch: Any) -> Any:
    positions = torch.arange(attention_mask.shape[1], device=attention_mask.device)
    indices = positions.unsqueeze(0).expand_as(attention_mask).masked_fill(attention_mask == 0, -1).max(dim=1).values
    if bool((indices < 0).any()):
        raise EmbeddingError("invalid_tokens", "Tokenizer produced an input without a token.")
    vectors = hidden[torch.arange(hidden.shape[0], device=hidden.device), indices].float()
    norms = torch.linalg.vector_norm(vectors, dim=1, keepdim=True)
    if not bool(torch.isfinite(vectors).all()) or not bool(torch.isfinite(norms).all()) or bool((norms <= 0).any()):
        raise EmbeddingError("invalid_vectors", "Inference produced a nonfinite or zero vector.")
    return vectors / norms


def configure_cuda(torch: Any) -> dict[str, Any]:
    """Check the selected CUDA boundary before loading any model weights."""
    if torch.version.cuda != "12.8":
        raise EmbeddingError("cuda_runtime_mismatch", "The loaded torch CUDA runtime differs from the pinned recipe.", expected="12.8", actual=torch.version.cuda)
    if not torch.cuda.is_available():
        raise EmbeddingError("cuda_unavailable", "The explicitly selected CUDA device is unavailable; CPU fallback is forbidden.")
    torch.cuda.set_device(0)
    capability = list(torch.cuda.get_device_capability(0))
    if capability != [12, 0]:
        raise EmbeddingError("cuda_device_mismatch", "The admitted device architecture differs from the CUDA recipe.", expected=[12, 0], actual=capability)
    if not torch.cuda.is_bf16_supported(including_emulation=False):
        raise EmbeddingError("cuda_dtype_unavailable", "The selected CUDA device does not support native BF16.")
    torch.backends.cuda.matmul.fp32_precision = "ieee"
    torch.backends.cuda.matmul.allow_bf16_reduced_precision_reduction = False
    torch.backends.cuda.allow_fp16_bf16_reduction_math_sdp(False)
    verify_cuda_precision(torch)
    properties = torch.cuda.get_device_properties(0)
    return {"logical_device": "cuda:0", "name": properties.name,
            "compute_capability": capability, "total_memory_bytes": properties.total_memory,
            "torch_cuda": torch.version.cuda,
            "compiled_architectures": torch.cuda.get_arch_list()}


def verify_cuda_precision(torch: Any) -> None:
    if (torch.backends.cuda.matmul.fp32_precision != "ieee"
            or torch.backends.cuda.matmul.allow_bf16_reduced_precision_reduction
            or torch.backends.cuda.fp16_bf16_reduction_math_sdp_allowed()):
        raise EmbeddingError("cuda_precision_mismatch", "CUDA precision controls do not match the pinned recipe.")


def cuda_memory(torch: Any) -> dict[str, int]:
    free, total = torch.cuda.mem_get_info(0)
    return {"allocated_bytes": torch.cuda.memory_allocated(0),
            "reserved_bytes": torch.cuda.memory_reserved(0),
            "peak_allocated_bytes": torch.cuda.max_memory_allocated(0),
            "free_bytes": free, "total_bytes": total}


def input_metrics(counts: list[int]) -> dict[str, int]:
    return {"input_tokens": sum(counts), "padded_tokens": len(counts) * max(counts)}


def causal_prefix_layout(inputs: dict[str, Any], lengths: list[int], torch: Any) -> tuple[dict[str, Any], Any]:
    """Execute left-padded Qwen rows with the valid tokens first in storage.

    Keep the original RoPE position of *every* token. In a full, causal
    decoder with no cache, no real query can see a trailing pad. The last
    unmasked state can therefore use SDPA's causal flag without expanding
    the padding mask or repeating the KV heads. Never infer the layout from
    token values (the pad id itself can occur in a document).
    """
    if set(inputs) != {"input_ids", "attention_mask"} or not lengths or min(lengths) < 1:
        raise EmbeddingError("invalid_tokens", "Expected complete Qwen token rows and a padding mask.")
    ids, mask = inputs["input_ids"], inputs["attention_mask"]
    width = max(lengths)
    if ids.shape != (len(lengths), width) or mask.shape != ids.shape:
        raise EmbeddingError("invalid_tokens", "Padded dimensions disagree with the encoded lengths.")
    offsets = width - torch.tensor(lengths, device=ids.device, dtype=torch.long).unsqueeze(1)
    columns = torch.arange(width, device=ids.device).unsqueeze(0)
    if not torch.equal(mask, columns >= offsets):
        raise EmbeddingError("invalid_tokens", "Expected contiguous left padding on complete token sequences.")
    positions = (columns + offsets).remainder(width)
    return {
        "input_ids": ids.gather(1, positions),
        "position_ids": positions,
        # The pinned Qwen3 implementation accepts a mask per layer type.
        # Passing a bare None with nonmonotone physical positions can invoke
        # packed-sequence detection, which would split the sequence again.
        "attention_mask": {"full_attention": None},
    }, mask.gather(1, positions)


class LocalModel:
    def __init__(self, model_dir: Path, device: str = "cpu") -> None:
        self.model_dir = model_dir
        self.recipe = recipe(device)
        self.device = device
        self.loaded = False
        self.loaded_device = None
        self.last_metrics: dict[str, Any] = {}

    def load_tokenizer(self) -> None:
        if hasattr(self, "tokenizer"):
            return
        # Set before importing either library; every loader also requires local files.
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        for name, expected in self.recipe["libraries"].items():
            try:
                actual = importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError as exc:
                raise EmbeddingError("runtime_unavailable", "A pinned inference dependency is missing.", library=name) from exc
            if actual != expected:
                raise EmbeddingError("runtime_mismatch", "An inference dependency differs from the pinned recipe.", library=name, expected=expected, actual=actual)
        self.verify_files()
        from transformers import AutoTokenizer
        self.tokenizer = AutoTokenizer.from_pretrained(
            str(self.model_dir), local_files_only=True, trust_remote_code=False, padding_side="left"
        )

    def verify_files(self) -> None:
        verify_model_files(self.model_dir)

    def load(self) -> None:
        if self.loaded:
            return
        self.load_tokenizer()
        import torch
        from transformers import AutoModel

        torch.set_num_threads(len(os.sched_getaffinity(0)))
        self.torch = torch
        if self.device == "cuda":
            self.loaded_device = configure_cuda(torch)
        self.model = AutoModel.from_pretrained(
            str(self.model_dir), local_files_only=True, trust_remote_code=False,
            use_safetensors=True, dtype=torch.bfloat16, attn_implementation="sdpa",
        ).to("cuda:0" if self.device == "cuda" else "cpu").eval()
        if self.model.config.hidden_size != DIMENSIONS:
            raise EmbeddingError("model_dimensions_mismatch", "The model dimensions differ from the pinned recipe.")
        if self.device == "cuda":
            config = self.model.config
            if (config.model_type != "qwen3" or config._attn_implementation != "sdpa"
                    or config.layer_types != ["full_attention"] * config.num_hidden_layers
                    or not all(layer.self_attn.is_causal for layer in self.model.layers)):
                raise EmbeddingError("cuda_model_mismatch", "Expected full causal Qwen3 SDPA for embedding.")
            for parameter in self.model.parameters():
                if parameter.device != torch.device("cuda:0") or parameter.dtype != torch.bfloat16:
                    raise EmbeddingError("cuda_model_mismatch", "Model parameters do not reside on the selected CUDA device in BF16.")
        self.loaded = True

    def encode(self, texts: list[str]) -> tuple[Any, list[int]]:
        self.load_tokenizer()
        encoded = self.tokenizer(texts, padding=False, truncation=False, add_special_tokens=True)
        token_counts = [len(ids) for ids in encoded["input_ids"]]
        too_long = [i for i, count in enumerate(token_counts) if count > MAX_TOKENS]
        if too_long:
            raise EmbeddingError("input_too_long", "Input exceeds the embedding context; no text was truncated or inferred.", indices=too_long, token_counts=token_counts, max_tokens=MAX_TOKENS)
        return encoded, token_counts

    def tokenize(self, texts: list[str]) -> list[int]:
        started = time.perf_counter()
        _, counts = self.encode(texts)
        elapsed = time.perf_counter() - started
        self.last_metrics = {**input_metrics(counts), "tokenization_seconds": elapsed, "total_seconds": elapsed}
        return counts

    def prewarm(self) -> None:
        """Load the selected model without creating a synthetic text/vector."""
        started = time.perf_counter()
        try:
            self.load()
            if self.device == "cuda":
                verify_cuda_precision(self.torch)
            loaded = time.perf_counter()
            memory = self.release_unused_cuda() if self.device == "cuda" else None
            self.last_metrics = {"model_load_seconds": loaded - started,
                                 "total_seconds": time.perf_counter() - started}
            if self.device == "cuda":
                self.last_metrics["cuda_memory"] = memory
        except Exception as exc:
            if (self.device == "cuda" and hasattr(self, "torch")
                    and isinstance(exc, self.torch.cuda.OutOfMemoryError)):
                exc.__traceback__ = None
                self.model = None
                self.loaded = False
                self.torch.cuda.empty_cache()
                raise EmbeddingError("cuda_out_of_memory", "CUDA could not fit the selected model prewarm; no fallback was used.",
                                     phase="model_load", token_counts=[], padded_tokens=0,
                                     retryable=False, cuda_memory=cuda_memory(self.torch)) from None
            raise

    def release_unused_cuda(self) -> dict[str, int]:
        """Release this process's idle allocator blocks, keeping live tensors.

        Call only after the numerical operation has returned CPU results and
        its inference frame has released GPU temporaries. Synchronization makes
        their completion explicit. Model parameters and reranker fit state stay
        owned by the loaded instances; empty_cache cannot free live tensors.
        """
        started = time.perf_counter()
        try:
            before = cuda_memory(self.torch)
            self.torch.cuda.synchronize(0)
            self.torch.cuda.empty_cache()
            after = cuda_memory(self.torch)
        except Exception as exc:
            sys.stderr.write(json.dumps({"event": "cuda_allocator_release", "status": "error",
                                         "exception_type": type(exc).__name__}) + "\n")
            sys.stderr.flush()
            raise EmbeddingError("cuda_allocator_release_failed",
                                 "The numerical request reached cleanup, but releasing unused CUDA buffers did not complete; no release success or fallback was reported.",
                                 exception_type=type(exc).__name__) from None
        sys.stderr.write(json.dumps({"event": "cuda_allocator_release", "status": "complete",
                                     "reserved_before_bytes": before["reserved_bytes"],
                                     "reserved_after_bytes": after["reserved_bytes"],
                                     "allocated_after_bytes": after["allocated_bytes"],
                                     "released_reserved_bytes": max(0, before["reserved_bytes"] - after["reserved_bytes"]),
                                     "elapsed_seconds": time.perf_counter() - started}) + "\n")
        sys.stderr.flush()
        return after

    def embed(self, texts: list[str]) -> tuple[Any, list[int]]:
        started = time.perf_counter()
        encoded, counts = self.encode(texts)
        tokenized = time.perf_counter()
        phase = "model_load"
        try:
            self.load()
            if self.device == "cuda":
                verify_cuda_precision(self.torch)
                self.torch.cuda.synchronize(0)
                self.torch.cuda.reset_peak_memory_stats(0)
            loaded = time.perf_counter()
            phase = "inference"
            vectors = self.infer(encoded)
            finished = time.perf_counter()
            memory = self.release_unused_cuda() if self.device == "cuda" else None
            self.last_metrics = {**input_metrics(counts), "tokenization_seconds": tokenized - started,
                                 "model_load_seconds": loaded - tokenized, "inference_seconds": finished - loaded,
                                 "total_seconds": time.perf_counter() - started}
            if self.device == "cuda":
                self.last_metrics["cuda_memory"] = memory
            return vectors, counts
        except Exception as exc:
            # No exception text is reflected. OOM is actionable pressure, not
            # permission to switch model/dtype/device or retry invisibly.
            if (self.device == "cuda" and hasattr(self, "torch")
                    and isinstance(exc, self.torch.cuda.OutOfMemoryError)):
                exc.__traceback__ = None
                if phase == "model_load":
                    self.model = None
                self.torch.cuda.empty_cache()
                raise EmbeddingError("cuda_out_of_memory", "CUDA could not fit this request; no partial vectors or CPU fallback were returned.",
                                     phase=phase, token_counts=counts, padded_tokens=input_metrics(counts)["padded_tokens"],
                                     retryable=phase == "inference", cuda_memory=cuda_memory(self.torch)) from None
            raise

    def infer(self, encoded: Any) -> Any:
        """Keep batch tensors local to release failed-forward allocations."""
        inputs = self.tokenizer.pad(encoded, padding=True, return_tensors="pt")
        attention_context = nullcontext()
        if self.device == "cuda":
            inputs = {name: tensor.to("cuda:0") for name, tensor in inputs.items()}
            from torch.nn.attention import SDPBackend, sdpa_kernel
            attention_context = sdpa_kernel([getattr(SDPBackend, name) for name in self.recipe["cuda_policy"]["sdpa_backends"]])
        with self.torch.inference_mode(), attention_context:
            pooling_mask = inputs["attention_mask"]
            if self.device == "cuda":
                lengths = [len(row) for row in encoded["input_ids"]]
                if len(set(lengths)) > 1:
                    inputs, pooling_mask = causal_prefix_layout(inputs, lengths, self.torch)
            output = self.model(**inputs, use_cache=False)
            if self.device == "cuda" and (output.last_hidden_state.device != self.torch.device("cuda:0")
                                           or output.last_hidden_state.dtype != self.torch.bfloat16):
                raise EmbeddingError("cuda_output_mismatch", "Inference output differs from the selected CUDA device or BF16 dtype.")
            vectors = pool_and_normalize(output.last_hidden_state, pooling_mask, self.torch)
            # Retain the already-computed float32 values. Representation is
            # selected later; compact callers never allocate Python float lists.
            result = vectors.cpu()
        if self.device == "cuda":
            self.torch.cuda.synchronize(0)
        return result


def _validate_vector_lists(vectors: list[list[float]], count: int, dimensions: int) -> None:
    if len(vectors) != count:
        raise EmbeddingError("invalid_vectors", "Inference output count does not match the request.")
    for vector in vectors:
        if len(vector) != dimensions or any(not math.isfinite(x) for x in vector):
            raise EmbeddingError("invalid_vectors", "Inference output has wrong dimensions or nonfinite values.")
        if abs(sum(x * x for x in vector) - 1.0) > 1e-4:
            raise EmbeddingError("invalid_vectors", "Inference output is not normalized.")


class RerankBatchFit:
    """Learn an allocation fit, not a model/context limit or a GPU reservation.

    Packed work uses actual token totals without padding or a dense mask term;
    the CPU padded path retains its corresponding estimate. Neither a past fit
    guarantees a future allocation: allocator state, kernels and other device
    consumers can change. Normalize observations by actual available bytes so
    that a learned failure does not become a fixed batch or token ceiling.
    """

    def __init__(self, linear_bytes_per_token: int, *, packed: bool = False) -> None:
        self.linear_bytes_per_token = linear_bytes_per_token
        self.packed = packed
        self.proposed_load = 1.0
        self.successful_load = 0.0
        self.failed_load: float | None = None

    def work(self, amount: int, length: int, tokens: int | None = None) -> int:
        if self.packed:
            return (amount * length if tokens is None else tokens) * self.linear_bytes_per_token
        return amount * length * (self.linear_bytes_per_token + length)

    def amount(self, remaining: int, length: int, available: int,
               *, lengths: list[int] | None = None) -> int:
        load = self.proposed_load
        if self.failed_load is not None:
            load = (self.successful_load + self.failed_load) / 2
        if self.packed and lengths is not None:
            budget = max(0, available) * load
            tokens = amount = 0
            for size in lengths[:remaining]:
                tokens += size
                if self.work(amount + 1, length, tokens) > budget:
                    break
                amount += 1
            return max(1, amount)
        return max(1, min(remaining, int(max(0, available) * load / self.work(1, length))))

    def observe(self, amount: int, length: int, available: int, *, succeeded: bool,
                allocated_peak: int = 0, tokens: int | None = None) -> None:
        work = self.work(amount, length, tokens)
        load = work / max(1, available)
        if not succeeded:
            self.failed_load = load if self.failed_load is None else min(self.failed_load, load)
            # A previously successful estimate can become too large when an
            # input shape or the allocator changes. It is evidence, not a promise.
            if self.successful_load >= self.failed_load:
                self.successful_load = 0.0
            return
        if self.failed_load is not None and load >= self.failed_load:
            self.failed_load = None
        self.successful_load = max(self.successful_load, load)
        if allocated_peak > 0:
            self.proposed_load = work / allocated_peak
        # Do not discard an observed allocation failure merely because a smaller
        # batch succeeded. While bracketed, amount() uses both observations.


def rerank_memory(torch: Any) -> dict[str, int]:
    state = cuda_memory(torch)
    state["peak_reserved_bytes"] = torch.cuda.max_memory_reserved(0)
    state["inactive_split_bytes"] = torch.cuda.memory_stats(0).get("inactive_split_bytes.all.current", 0)
    return state


class LocalReranker(LocalModel):
    """Pinned joint scorer in the same capacity-owned process as embeddings."""

    def __init__(self, model_dir: Path, device: str = "cuda", *, execution: str = "standard") -> None:
        super().__init__(model_dir, device)
        self.recipe = reranker_recipe(device, execution=execution)
        self.pointwise_exact: dict[str, bool] | None = None
        self.fusion = None
        if execution == FUSED_EXECUTION:
            if not all(Path(__file__).with_name(name).is_file() for name in ("fused_rerank.py", "fused_kernels.py")):
                raise EmbeddingError("reranker_fusion_unavailable", "Selected fused reranker sources are incomplete.")
            if __package__:
                from . import fused_rerank
            else:
                import fused_rerank
            self.fusion = fused_rerank
        self.batch_fit: RerankBatchFit | None = None

    def verify_files(self) -> None:
        pin = reranker_manifest()
        if not self.model_dir.is_dir():
            raise EmbeddingError("reranker_unavailable", "The explicitly selected reranker directory is absent.")
        for entry in pin["files"]:
            relative = Path(entry["path"])
            if relative.is_absolute() or ".." in relative.parts:
                raise EmbeddingError("reranker_pin_invalid", "The reranker manifest contains an invalid relative path.")
            path = self.model_dir / relative
            if path.is_symlink() or not path.is_file() or path.stat().st_size != entry["bytes"]:
                raise EmbeddingError("reranker_file_mismatch", "A pinned reranker file is missing or has the wrong size.", file=str(relative))
            digest = hashlib.sha256()
            with path.open("rb") as source:
                for block in iter(lambda: source.read(8 * 1024 * 1024), b""):
                    digest.update(block)
            if digest.hexdigest() != entry["sha256"]:
                raise EmbeddingError("reranker_file_mismatch", "A pinned reranker file failed its checksum.", file=str(relative))

    def load_tokenizer(self) -> None:
        if hasattr(self, "tokenizer"):
            return
        super().load_tokenizer()
        self.prefix_tokens = self.tokenizer.encode(RERANK_PREFIX, add_special_tokens=False)
        self.suffix_tokens = self.tokenizer.encode(RERANK_SUFFIX, add_special_tokens=False)
        self.no_token = self.tokenizer.encode("no", add_special_tokens=False)
        self.yes_token = self.tokenizer.encode("yes", add_special_tokens=False)
        if len(self.no_token) != 1 or len(self.yes_token) != 1 or self.no_token == self.yes_token:
            raise EmbeddingError("reranker_token_mismatch", "The pinned answer tokens are not distinct single tokens.")

    def load(self) -> None:
        if self.loaded:
            return
        self.load_tokenizer()
        import torch
        from transformers import AutoModelForCausalLM
        torch.set_num_threads(len(os.sched_getaffinity(0)))
        self.torch = torch
        if self.device == "cuda":
            self.loaded_device = configure_cuda(torch)
            packed_attention.register_attention()
        self.model = AutoModelForCausalLM.from_pretrained(
            str(self.model_dir), local_files_only=True, trust_remote_code=False,
            use_safetensors=True, dtype=torch.bfloat16,
            attn_implementation=self.recipe["attention_implementation"],
        ).to("cuda:0" if self.device == "cuda" else "cpu").eval()
        if self.device == "cuda" and any(
            p.device != torch.device("cuda:0") or p.dtype != torch.bfloat16
            for p in self.model.parameters()
        ):
            raise EmbeddingError("cuda_model_mismatch", "Reranker parameters differ from the selected CUDA device or BF16 dtype.")
        if self.device == "cuda":
            packed_attention.validate_model(self.model)
            if self.fusion is not None:
                self.prepare_fusion()
        self.batch_fit = None
        self.loaded = True

    def prepare_fusion(self) -> None:
        """Compile and check the selected pointwise operators before reporting warm."""
        self.pointwise_exact = None
        try:
            self.pointwise_exact = self.fusion.check_primitives(self.model, self.torch)
            if (self.pointwise_exact.keys() != self.fusion.CHECKS
                    or not all(value is True for value in self.pointwise_exact.values())):
                raise EmbeddingError("reranker_pointwise_mismatch",
                                     "Fused normalization or rotation differs from the pinned CUDA operators.")
        except Exception as exc:
            self.model = None
            self.loaded = False
            if isinstance(exc, (EmbeddingError, self.torch.cuda.OutOfMemoryError)):
                raise
            raise EmbeddingError("reranker_fusion_unavailable",
                                 "Fused device preparation failed. No other implementation was used.",
                                 exception_type=type(exc).__name__) from None

    def encode(self, texts: list[str]) -> tuple[Any, list[int]]:
        self.load_tokenizer()
        encoded = self.tokenizer(texts, padding=False, truncation=False, add_special_tokens=False)
        encoded["input_ids"] = [self.prefix_tokens + row + self.suffix_tokens for row in encoded["input_ids"]]
        encoded["attention_mask"] = [[1] * len(row) for row in encoded["input_ids"]]
        counts = [len(row) for row in encoded["input_ids"]]
        too_long = [i for i, count in enumerate(counts) if count > MAX_TOKENS]
        if too_long:
            raise EmbeddingError("input_too_long", "Query-document pair exceeds the selected reranker context; no text was truncated or scored.",
                                 indices=too_long, token_counts=counts, max_tokens=MAX_TOKENS)
        return encoded, counts

    def packed_logits(self, encoded: Any) -> Any:
        if self.fusion is not None:
            return self.fusion.packed_logits(self.model, encoded, self.torch)
        return packed_attention.infer_logits(self.model, encoded, self.torch)

    def infer(self, encoded: Any) -> list[float]:
        with self.torch.inference_mode():
            if self.device == "cuda":
                logits = self.packed_logits(encoded)
            else:
                inputs = self.tokenizer.pad(encoded, padding=True, return_tensors="pt")
                output = self.model(**inputs, use_cache=False, logits_to_keep=1)
                logits = output.logits[:, -1, :]
            if self.device == "cuda" and (logits.device != self.torch.device("cuda:0")
                                           or logits.dtype != self.torch.bfloat16):
                raise EmbeddingError("cuda_output_mismatch", "Reranker output differs from the selected CUDA device or BF16 dtype.")
            pair = logits[:, [self.no_token[0], self.yes_token[0]]].float()
            scores = self.torch.softmax(pair, dim=1)[:, 1].cpu().tolist()
        return scores

    def rerank(self, texts: list[str]) -> tuple[list[float], list[int]]:
        started = time.perf_counter()
        encoded, counts = self.encode(texts)
        tokenized = time.perf_counter()
        phase = "model_load"
        try:
            self.load()
            if self.device == "cuda":
                verify_cuda_precision(self.torch)
                self.torch.cuda.synchronize(0)
                self.torch.cuda.reset_peak_memory_stats(0)
            loaded = time.perf_counter()
            phase = "inference"
            order = sorted(range(len(texts)), key=lambda i: (-counts[i], i))
            scores = [0.0] * len(texts)
            completed = batches = memory_retries = padded = peak_allocated = 0
            if self.batch_fit is None:
                config = self.model.config
                self.batch_fit = RerankBatchFit(2 * (8 * config.hidden_size + 3 * config.intermediate_size),
                                               packed=self.device == "cuda")
            while completed < len(order):
                remaining = order[completed:]
                length = counts[remaining[0]]
                if self.device == "cuda":
                    memory_before = rerank_memory(self.torch)
                    available = memory_before["free_bytes"] + memory_before["reserved_bytes"] - memory_before["allocated_bytes"]
                    amount = self.batch_fit.amount(len(remaining), length, available,
                                                   lengths=[counts[i] for i in remaining])
                else:
                    amount = len(remaining)
                selected = remaining[:amount]
                batch_tokens = sum(counts[i] for i in selected)
                batch = {key: [values[i] for i in selected] for key, values in encoded.items()}
                attempt_started = time.perf_counter()
                try:
                    if self.device == "cuda":
                        self.torch.cuda.reset_peak_memory_stats(0)
                    values = self.infer(batch)
                except Exception as exc:
                    if self.device != "cuda" or not isinstance(exc, self.torch.cuda.OutOfMemoryError):
                        raise
                    # Retry only a failed tensor microbatch after demonstrated
                    # device pressure. Completed scores are retained in this
                    # request; their mathematical inputs/recipe do not change.
                    exc.__traceback__ = None
                    memory_after = rerank_memory(self.torch)
                    peak_allocated = max(peak_allocated, memory_after["peak_allocated_bytes"])
                    self.batch_fit.observe(amount, length, available, succeeded=False, tokens=batch_tokens)
                    self.log_batch("cuda_out_of_memory", amount, length, available, memory_before,
                                   memory_after, attempt_started, tokens=batch_tokens)
                    if amount == 1:
                        raise
                    self.torch.cuda.empty_cache()
                    memory_retries += 1
                    continue
                if len(values) != amount or any(not math.isfinite(v) or not 0.0 <= v <= 1.0 for v in values):
                    raise EmbeddingError("invalid_scores", "Reranker output has wrong count or nonfinite/out-of-range scores.")
                for i, score in zip(selected, values):
                    scores[i] = score
                batch_padded = batch_tokens if self.device == "cuda" else amount * counts[selected[0]]
                padded += batch_padded
                completed += amount
                batches += 1
                if self.device == "cuda":
                    memory_after = rerank_memory(self.torch)
                    observed_peak = memory_after["peak_allocated_bytes"]
                    peak_allocated = max(peak_allocated, observed_peak)
                    self.batch_fit.observe(amount, length, available, succeeded=True,
                                           allocated_peak=max(0, observed_peak - memory_before["allocated_bytes"]),
                                           tokens=batch_tokens)
                    self.log_batch("complete", amount, length, available, memory_before, memory_after, attempt_started,
                                   tokens=batch_tokens)
                sys.stderr.write(json.dumps({"event": "rerank_progress", "completed_documents": completed,
                                             "total_documents": len(texts), "batches": batches,
                                             "memory_retries": memory_retries,
                                             "peak_allocated_bytes": peak_allocated,
                                             "elapsed_seconds": time.perf_counter() - started}) + "\n")
                sys.stderr.flush()
            finished = time.perf_counter()
            memory = self.release_unused_cuda() if self.device == "cuda" else None
            self.last_metrics = {"input_tokens": sum(counts), "padded_tokens": padded,
                                 "tokenization_seconds": tokenized - started, "model_load_seconds": loaded - tokenized,
                                 "inference_seconds": finished - loaded, "total_seconds": time.perf_counter() - started,
                                 "batches": batches, "memory_retries": memory_retries}
            self.last_metrics["execution_layout"] = "packed_independent_sequences" if self.device == "cuda" else "left_padded"
            if self.device == "cuda":
                self.last_metrics["cuda_memory"] = memory
                self.last_metrics["cuda_memory"]["peak_allocated_bytes"] = peak_allocated
            return scores, counts
        except Exception as exc:
            if (self.device == "cuda" and hasattr(self, "torch")
                    and isinstance(exc, self.torch.cuda.OutOfMemoryError)):
                exc.__traceback__ = None
                if phase == "model_load":
                    self.model = None
                    self.loaded = False
                    self.batch_fit = None
                self.torch.cuda.empty_cache()
                raise EmbeddingError("cuda_out_of_memory", "The selected reranker cannot fit an indivisible input; no inputs were truncated or substituted.",
                                     phase=phase, token_counts=counts, padded_tokens=input_metrics(counts)["padded_tokens"],
                                     retryable=phase == "inference", cuda_memory=cuda_memory(self.torch)) from None
            raise

    def log_batch(self, outcome: str, amount: int, length: int, available: int,
                  before: dict[str, int], after: dict[str, int], started: float, *, tokens: int) -> None:
        sys.stderr.write(json.dumps({"event": "rerank_batch", "outcome": outcome,
                                     "documents": amount, "max_tokens": length,
                                     "input_tokens": tokens, "padded_tokens": tokens if self.device == "cuda" else amount * length,
                                     "execution_layout": "packed_independent_sequences" if self.device == "cuda" else "left_padded",
                                     "available_bytes": available, "memory_before": before, "memory_after": after,
                                     "successful_fit_load": self.batch_fit.successful_load,
                                     "failed_fit_load": self.batch_fit.failed_load,
                                     "elapsed_seconds": time.perf_counter() - started}) + "\n")
        sys.stderr.flush()


def serialize_vectors(vectors: Any, count: int, dimensions: int, encoding: str) -> dict[str, Any]:
    """Represent the same CPU float32 values; never recompute or renormalize.

    The numerical backend returns its normalized CPU tensor. List support keeps
    existing owned fixtures/backends and the array wire behavior intact.
    """
    if encoding not in VECTOR_ENCODINGS:
        raise EmbeddingError("unsupported_vector_encoding", "Select json or f32-le-base64 explicitly; no transport fallback is available.")
    if encoding == "json":
        rows = vectors if isinstance(vectors, list) else vectors.tolist()
        _validate_vector_lists(rows, count, dimensions)
        return {"vector_encoding": "json", "vectors": rows}
    if isinstance(vectors, list):
        _validate_vector_lists(vectors, count, dimensions)
        values = array("f", (value for row in vectors for value in row))
        if values.itemsize != 4:
            raise EmbeddingError("unsupported_float_layout", "Compact vectors require IEEE754 float32 storage.")
        if sys.byteorder != "little":
            values.byteswap()
        payload = values.tobytes()
    else:
        import numpy as np
        import torch
        if not isinstance(vectors, torch.Tensor) or vectors.dtype != torch.float32 or vectors.device.type != "cpu":
            raise EmbeddingError("invalid_vectors", "Compact output requires the computed CPU float32 tensor.")
        values = vectors.detach().numpy()
        if values.shape != (count, dimensions) or not np.isfinite(values).all():
            raise EmbeddingError("invalid_vectors", "Inference output has wrong dimensions or nonfinite values.")
        # Validation only: float64 squared norms do not alter the float32 data.
        squared_norms = np.square(values.astype(np.float64)).sum(axis=1)
        if np.any(np.abs(squared_norms - 1.0) > 1e-4):
            raise EmbeddingError("invalid_vectors", "Inference output is not normalized.")
        payload = values.astype("<f4", copy=False).tobytes(order="C")
    expected = count * dimensions * 4
    if len(payload) != expected:
        raise EmbeddingError("invalid_vectors", "Compact vector byte extent differs from count and dimensions.")
    return {"vector_encoding": "f32-le-base64", "vector_count": count, "vector_bytes": expected,
            "vectors_base64": base64.b64encode(payload).decode("ascii")}


def _query_payload(encoded: dict[str, Any]) -> dict[str, Any]:
    # The compact fields are immutable. Detach the sole JSON row from both
    # the backend's list on insert and each new response on lookup.
    if "vectors" in encoded:
        return {**encoded, "vectors": [list(encoded["vectors"][0])]}
    return encoded


class Runtime:
    def __init__(self, model_dir: Path, backend: Any | None = None, device: str = "cpu",
                 reranker_model_dir: Path | None = None, reranker_backend: Any | None = None,
                 reranker_execution: str = "standard", *, reuse_queries: bool = False) -> None:
        if reranker_execution != "standard" and (reranker_backend is not None or reranker_model_dir is None):
            raise EmbeddingError("reranker_execution_invalid",
                                 "An explicit device implementation requires the configured local reranker.")
        self.recipe = recipe(device)
        self.recipe_id = recipe_id(self.recipe)
        self.backend = backend if backend is not None else LocalModel(model_dir, device)
        self.reranker = (reranker_backend if reranker_backend is not None
                         else LocalReranker(reranker_model_dir, device, execution=reranker_execution)
                         if reranker_model_dir is not None else None)
        self.reranker_recipe = self.reranker.recipe if self.reranker is not None else None
        self.reranker_recipe_id = recipe_id(self.reranker_recipe) if self.reranker_recipe is not None else None
        # serve serializes requests from this one admitted numerical peer.
        # Dropping the process drops every entry alongside the selected model.
        self._queries: OrderedDict[tuple[str, str, bytes], tuple[int, dict[str, Any]]] | None = (
            OrderedDict() if reuse_queries else None
        )

    def prepare_texts(self, kind: str, texts: list[str]) -> list[str]:
        return prepare_texts(kind, texts)

    def _embed(self, texts: list[str], encoding: str, single_query: bool) -> tuple[dict[str, Any], list[int], dict[str, Any]]:
        cache = self._queries if single_query else None
        if cache is not None:
            started = time.perf_counter()
            key = (self.recipe_id, encoding, hashlib.sha256(texts[0].encode("utf-8")).digest())
            if self.backend.loaded and key in cache:
                count, encoded = cache[key]
                cache.move_to_end(key)
                counts = [count]
                payload = _query_payload(encoded)
                return payload, counts, {**input_metrics(counts), "query_embedding_reuse": 1,
                                         "tokenization_seconds": 0.0, "model_load_seconds": 0.0,
                                         "inference_seconds": 0.0, "serialization_seconds": 0.0,
                                         "total_seconds": time.perf_counter() - started}
        vectors, counts = self.backend.embed(texts)
        if len(vectors) != len(texts) or len(counts) != len(texts):
            raise EmbeddingError("invalid_vectors", "Inference output count does not match the request.")
        if any(type(count) is not int or not 0 < count <= MAX_TOKENS for count in counts):
            raise EmbeddingError("invalid_token_counts", "Inference token counts violate the selected context contract.")
        started = time.perf_counter()
        encoded = serialize_vectors(vectors, len(texts), DIMENSIONS, encoding)
        metrics = {**getattr(self.backend, "last_metrics", {}), "serialization_seconds": time.perf_counter() - started}
        if cache is not None:
            cache[key] = counts[0], _query_payload(encoded)
            cache.move_to_end(key)
            if len(cache) > QUERY_REUSE_ENTRIES:
                cache.popitem(last=False)
            metrics["query_embedding_reuse"] = 0
        return encoded, counts, metrics

    def handle(self, request: Any) -> dict[str, Any]:
        request_id = request.get("id") if isinstance(request, dict) else None
        try:
            if not isinstance(request, dict):
                raise EmbeddingError("invalid_request", "Request must be a JSON object.")
            if request_id is not None and type(request_id) not in (str, int):
                request_id = None
                raise EmbeddingError("invalid_id", "Request id must be a string, integer or null.")
            operation = request.get("operation")
            if operation == "describe":
                installed = {}
                for name in self.recipe["libraries"]:
                    try:
                        installed[name] = importlib.metadata.version(name)
                    except importlib.metadata.PackageNotFoundError:
                        installed[name] = None
                return {"status": "ok", "id": request_id, "recipe_id": self.recipe_id, "recipe": self.recipe,
                        "model_revision": MODEL_REVISION, "dimensions": DIMENSIONS, "device": self.recipe["device"], "dtype": "bfloat16",
                        "supported_vector_encodings": list(VECTOR_ENCODINGS),
                        "model_loaded": self.backend.loaded or bool(self.reranker and self.reranker.loaded),
                        "all_models_loaded": self.backend.loaded and (self.reranker is None or self.reranker.loaded),
                        "embedding_model_loaded": self.backend.loaded,
                        "reranker_model_loaded": bool(self.reranker and self.reranker.loaded),
                        "reranker_recipe_id": self.reranker_recipe_id, "reranker_recipe": self.reranker_recipe,
                        "installed_libraries": installed, "loaded_device": getattr(self.backend, "loaded_device", None)}
            if operation not in ("embed", "tokenize", "prewarm", "rerank"):
                raise EmbeddingError("invalid_operation", "operation must be embed, tokenize, prewarm, rerank or describe.")
            expected = request.get("recipe_id")
            if expected is not None and expected != self.recipe_id:
                raise EmbeddingError("recipe_mismatch", "Requested recipe differs from the configured recipe.", actual_recipe_id=self.recipe_id)
            if "recipe" in request and request["recipe"] != self.recipe:
                raise EmbeddingError("recipe_mismatch", "Requested recipe differs from the configured recipe.", actual_recipe_id=self.recipe_id)
            if "dimensions" in request and request["dimensions"] != DIMENSIONS:
                raise EmbeddingError("dimensions_mismatch", "Requested dimensions differ from the configured recipe.")
            if operation == "rerank":
                if self.reranker is None:
                    raise EmbeddingError("reranker_unavailable", "No reranker is selected; no cosine-only fallback was used.")
                if (set(request) - {"id", "operation", "recipe_id", "dimensions", "reranker_recipe_id", "query", "texts"}
                        or request.get("recipe_id") != self.recipe_id or request.get("dimensions") != DIMENSIONS
                        or request.get("reranker_recipe_id") != self.reranker_recipe_id):
                    raise EmbeddingError("reranker_recipe_mismatch", "Reranking requires the exact selected embedding and reranker identities.")
                texts = prepare_rerank_texts(request.get("query"), request.get("texts"))
                scores, counts = self.reranker.rerank(texts)
                if (len(scores) != len(texts) or len(counts) != len(texts)
                        or any(type(v) not in (float, int) or not math.isfinite(v) or not 0 <= v <= 1 for v in scores)
                        or any(type(n) is not int or not 0 < n <= MAX_TOKENS for n in counts)):
                    raise EmbeddingError("invalid_scores", "Reranker output counts or scores violate the selected contract.")
                return {"status": "ok", "id": request_id, "recipe_id": self.recipe_id, "dimensions": DIMENSIONS,
                        "reranker_recipe_id": self.reranker_recipe_id, "scores": scores,
                        "all_models_loaded": self.backend.loaded and self.reranker.loaded,
                        "token_counts": counts, "truncated": [False] * len(texts),
                        "metrics": getattr(self.reranker, "last_metrics", {})}
            if operation == "prewarm":
                if (set(request) - {"id", "operation", "recipe_id", "dimensions", "reranker_recipe_id"}
                        or request.get("recipe_id") != self.recipe_id or request.get("dimensions") != DIMENSIONS):
                    raise EmbeddingError("invalid_request", "Prewarm requires only the exact recipe and dimensions; no text or vector input is accepted.")
                if request.get("reranker_recipe_id") != self.reranker_recipe_id:
                    raise EmbeddingError("reranker_recipe_mismatch", "Prewarm must bind the exact selected reranker, if any.")
                self.backend.prewarm()
                if self.reranker is not None:
                    self.reranker.prewarm()
                if self.backend.loaded is not True or (self.reranker is not None and self.reranker.loaded is not True):
                    raise EmbeddingError("model_unavailable", "The selected prewarm did not establish a loaded model.")
                return {"status": "ok", "id": request_id, "recipe_id": self.recipe_id,
                        "model_revision": MODEL_REVISION, "dimensions": DIMENSIONS,
                        "prewarm_state": "warm", "model_loaded": True,
                        "all_models_loaded": True,
                        "reranker_recipe_id": self.reranker_recipe_id,
                        "reranker_model_loaded": bool(self.reranker and self.reranker.loaded),
                        "metrics": getattr(self.backend, "last_metrics", {}),
                        "reranker_metrics": getattr(self.reranker, "last_metrics", {})}
            encoding = request.get("vector_encoding", "json")
            if operation == "embed" and encoding not in VECTOR_ENCODINGS:
                raise EmbeddingError("unsupported_vector_encoding", "Select json or f32-le-base64 explicitly; no transport fallback is available.")
            texts = self.prepare_texts(request.get("kind"), request.get("texts"))
            if operation == "tokenize":
                counts = self.backend.tokenize(texts)
                if len(counts) != len(texts) or any(type(count) is not int or not 0 < count <= MAX_TOKENS for count in counts):
                    raise EmbeddingError("invalid_token_counts", "Tokenizer counts violate the selected context contract.")
                return {"status": "ok", "id": request_id, "recipe_id": self.recipe_id,
                        "model_revision": MODEL_REVISION, "dimensions": DIMENSIONS, "token_counts": counts, "truncated": [False] * len(texts),
                        "metrics": getattr(self.backend, "last_metrics", {})}
            single_query = (request.get("kind") == "query" and len(texts) == 1
                            and expected == self.recipe_id and request.get("dimensions") == DIMENSIONS)
            encoded_vectors, counts, metrics = self._embed(texts, encoding, single_query)
            return {"status": "ok", "id": request_id, "recipe_id": self.recipe_id, "model_revision": MODEL_REVISION,
                    "dimensions": DIMENSIONS, **encoded_vectors, "token_counts": counts, "truncated": [False] * len(texts),
                    "all_models_loaded": self.backend.loaded and (self.reranker is None or self.reranker.loaded),
                    "metrics": metrics}
        except EmbeddingError as exc:
            return {"status": "error", "id": request_id, "error": {"code": exc.code, "message": exc.message, **exc.details}}
        except Exception as exc:
            # Library exceptions can include tokenized/input text; never reflect them.
            return {"status": "error", "id": request_id, "error": {"code": "inference_failed", "message": "Local inference failed; no alternative provider was attempted.", "exception_type": type(exc).__name__}}


def serve(runtime: Runtime, source: TextIO, destination: TextIO) -> None:
    for line in source:
        try:
            request = json.loads(line, parse_constant=lambda value: (_ for _ in ()).throw(ValueError("nonfinite JSON number")))
        except (ValueError, UnicodeError):
            result = {"status": "error", "id": None, "error": {"code": "invalid_json", "message": "Input line is not valid JSON."}}
        else:
            result = runtime.handle(request)
        destination.write(json.dumps(result, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n")
        destination.flush()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("serve", "describe"))
    parser.add_argument("--model-dir", type=Path, required=True, help="Explicit previously acquired local model directory; never a model URL.")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu", help="Explicit numerical recipe; CUDA never falls back to CPU. Default preserves the original CPU recipe.")
    parser.add_argument("--reranker-model-dir", type=Path, help="Optional exact pinned local joint reranker; shares the selected device and process lifetime.")
    parser.add_argument("--reranker-execution", choices=("standard", FUSED_EXECUTION), default="standard",
                        help="Explicit joint ranking implementation. Fusion requires CUDA and its own pinned recipe.")
    args = parser.parse_args()
    if args.reranker_execution == FUSED_EXECUTION and (args.device != "cuda" or args.reranker_model_dir is None):
        parser.error("Fused reranking requires --device cuda and --reranker-model-dir.")
    runtime = Runtime(args.model_dir, device=args.device, reranker_model_dir=args.reranker_model_dir,
                      reranker_execution=args.reranker_execution, reuse_queries=args.command == "serve")
    if args.command == "describe":
        print(json.dumps(runtime.handle({"operation": "describe"}), indent=2))
    else:
        serve(runtime, sys.stdin, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
