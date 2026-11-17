"""Qualification-only paired reranker execution, never a runtime fallback.

Use the ordinary JSONL Runtime protocol. The operator explicitly pins a historical
runtime file and its SHA256, candidate source identity, and a private output
directory. Both implementations share one loaded model/tokenizer but retain
independent batch-fit state. Exact prepared inputs and per-arm evidence are saved
privately; routine progress contains no source text. Completed requests are never
replayed or presented as new timings. First-load, warmup and bounded diagnostic
work are recorded separately from the alternating timed pairs.

The historical runtime's pinned reranker manifest must remain beside that file.
This small Python boundary directly shares PyTorch model objects and profiles
CUDA kernels; it owns no research index, source selection or scientific judgment.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import copy
import fcntl
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import stat
import sys
import tempfile
import time
from typing import Any

from . import runtime as current


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require_sha256(value: str) -> None:
    if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise current.EmbeddingError("qualification_identity_invalid", "An explicit lowercase SHA256 is required.")


def load_historical(path: Path, expected: str) -> Any:
    require_sha256(expected)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise current.EmbeddingError("qualification_source_invalid", "Historical runtime must be an explicit absolute regular file.")
    source = path.read_bytes()
    if hashlib.sha256(source).hexdigest() != expected:
        raise current.EmbeddingError("qualification_source_mismatch", "Historical runtime failed the supplied SHA256 binding.")
    name = "_rh_qualification_historical_" + expected
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None:
        raise current.EmbeddingError("qualification_source_invalid", "Historical runtime cannot be loaded.")
    module = importlib.util.module_from_spec(spec)
    # Execute the bytes that were verified, not a second read or a stale pyc.
    exec(compile(source, str(path), "exec"), module.__dict__)
    return module


class EvidenceStore:
    def __init__(self, directory: Path, binding: dict[str, Any]) -> None:
        if not directory.is_absolute():
            raise current.EmbeddingError("qualification_output_invalid", "Select an absolute private output directory.")
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise current.EmbeddingError("qualification_output_invalid", "Output directory must be owned by this user and mode 0700.")
        self.directory = directory
        self.lock_fd = os.open(directory / ".writer.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self.lock_fd)
            raise current.EmbeddingError("qualification_output_busy", "Another writer owns this qualification output.") from None
        run = directory / "run.json"
        if run.exists():
            if self.read("run.json") != binding:
                self.close()
                raise current.EmbeddingError("qualification_run_mismatch", "Existing evidence belongs to different source or diagnostic bindings.")
        else:
            self.write("run.json", binding)
        self.sequence = len(list(directory.glob("pair-*.json")))

    def close(self) -> None:
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None

    def read(self, name: str) -> Any:
        path = self.directory / name
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise current.EmbeddingError("qualification_output_invalid", "Evidence must be private regular files owned by this user.")
        return json.loads(path.read_text())

    def write(self, name: str, value: Any) -> None:
        path = self.directory / name
        payload = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2).encode() + b"\n"
        fd, temporary_name = tempfile.mkstemp(prefix="." + name + ".", suffix=".tmp", dir=self.directory)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if temporary.exists():
                temporary.unlink()

    def begin(self, key: str, record: dict[str, Any]) -> str:
        name = "pair-" + key + ".json"
        if (self.directory / name).exists():
            saved = self.read(name)
            raise current.EmbeddingError(
                "qualification_already_recorded",
                "This exact paired input already has evidence; inspect it explicitly instead of replaying or treating cached work as a new timing.",
                evidence_file=name, recorded_state=saved.get("state"))
        self.sequence += 1
        record["sequence"] = self.sequence
        self.write(name, record)
        return name


def score_difference(left: list[float], right: list[float]) -> dict[str, Any]:
    if len(left) != len(right) or not left:
        raise current.EmbeddingError("qualification_score_mismatch", "Paired score extents differ or are empty.")
    deltas = [abs(a - b) for a, b in zip(left, right)]
    order = lambda scores: sorted(range(len(scores)), key=lambda i: (-scores[i], i))
    return {"max_absolute_delta": max(deltas),
            "rms_delta": math.sqrt(sum(d * d for d in deltas) / len(deltas)),
            "baseline_order": order(left), "candidate_order": order(right),
            "exactly_equal_scores": left == right,
            "meaning": "Numerical comparison only; no mathematical relevance or truth threshold is inferred."}


class PairedReranker:
    def __init__(self, candidate: Any, baseline: Any, store: EvidenceStore,
                 binding: dict[str, Any], diagnostic_query: str | None) -> None:
        self.candidate, self.baseline = candidate, baseline
        self.store, self.binding = store, binding
        self.recipe = candidate.recipe
        self.diagnostic_query = diagnostic_query
        self.last_metrics: dict[str, Any] = {}
        self.request: dict[str, Any] | None = None
        self.warmed = False
        self.halted = False

    @property
    def loaded(self) -> bool:
        return self.candidate.loaded

    @property
    def loaded_device(self) -> Any:
        return self.candidate.loaded_device

    def share_loaded_model(self) -> None:
        self.candidate.load()
        # Only numerical custody is shared. Never copy batch_fit or last_metrics.
        for name in ("model", "tokenizer", "torch", "loaded_device", "prefix_tokens", "suffix_tokens", "no_token", "yes_token"):
            setattr(self.baseline, name, getattr(self.candidate, name))
        self.baseline.loaded = True
        if self.baseline.batch_fit is not None and self.baseline.batch_fit is self.candidate.batch_fit:
            raise current.EmbeddingError("qualification_state_shared", "Historical and candidate adaptive fit states must be independent.")

    def select(self, arm: str) -> Any:
        from .packed_attention import ATTENTION_IMPLEMENTATION, register_attention
        backend = self.baseline if arm == "baseline" else self.candidate
        if arm == "candidate":
            register_attention()
        backend.model.set_attn_implementation("sdpa" if arm == "baseline" else ATTENTION_IMPLEMENTATION)
        return backend

    def prewarm(self) -> None:
        started = time.perf_counter()
        self.share_loaded_model()
        self.last_metrics = {"qualification_only": True, "model_load_seconds": time.perf_counter() - started}

    def synchronize(self) -> None:
        self.candidate.torch.cuda.synchronize(0)

    def memory(self) -> dict[str, int]:
        return current.rerank_memory(self.candidate.torch)

    def infer_selected(self, arm: str, encoded: dict[str, Any], indices: list[int]) -> list[float]:
        backend = self.select(arm)
        selected = {k: [rows[i] for i in indices] for k, rows in encoded.items()}
        self.synchronize()
        values = backend.infer(selected)
        self.synchronize()
        if (len(values) != len(indices) or any(type(v) not in (int, float)
                or not math.isfinite(v) or not 0 <= v <= 1 for v in values)):
            raise current.EmbeddingError("qualification_invalid_scores", "Diagnostic inference returned invalid scores.")
        return values

    def profile(self, arm: str, encoded: dict[str, Any], indices: list[int]) -> dict[str, Any]:
        torch = self.candidate.torch
        with torch.profiler.profile(
            activities=[torch.profiler.ProfilerActivity.CPU, torch.profiler.ProfilerActivity.CUDA],
            record_shapes=False, profile_memory=False, with_stack=False, with_flops=False,
        ) as observed:
            values = self.infer_selected(arm, encoded, indices)
        kernels: dict[str, Any] = defaultdict(lambda: {"count": 0, "device_time_total_us": 0.0})
        for event in observed.events():
            if str(event.device_type).endswith(".CUDA"):
                kernels[event.name]["count"] += 1
                kernels[event.name]["device_time_total_us"] += float(event.device_time_total)
        return {"excluded_from_timing": True, "indices": indices, "scores": values,
                "cuda_kernels": [{"name": name, **values} for name, values in sorted(kernels.items())],
                "record_shapes": False, "profile_memory": False, "with_stack": False}

    def diagnostics(self, record: dict[str, Any], name: str, encoded: dict[str, Any], counts: list[int]) -> None:
        shortest = min(range(len(counts)), key=lambda i: (counts[i], i))
        longest = max(range(len(counts)), key=lambda i: (counts[i], -i))
        indices = list(dict.fromkeys((shortest, longest, len(counts) - 1)))
        record["diagnostics"] = {"excluded_from_timing": True, "indices": indices,
                                 "token_counts": [counts[i] for i in indices], "arms": {}}
        for arm in ("baseline", "candidate"):
            result: dict[str, Any] = {}
            record["diagnostics"]["arms"][arm] = result
            record["diagnostics"]["current_step"] = arm + "_independence"
            self.store.write(name, record)
            result["batched_scores"] = self.infer_selected(arm, encoded, indices)
            result["alone_scores"] = []
            for index in indices:
                result["alone_scores"].extend(self.infer_selected(arm, encoded, [index]))
            result["alone_vs_batch"] = score_difference(result["alone_scores"], result["batched_scores"])
            permuted = list(reversed(indices))
            result["permuted_indices"] = permuted
            result["permuted_scores"] = self.infer_selected(arm, encoded, permuted)
            restored = [result["permuted_scores"][permuted.index(index)] for index in indices]
            result["batch_vs_permuted_restored"] = score_difference(result["batched_scores"], restored)
            self.store.write(name, record)
            record["diagnostics"]["current_step"] = arm + "_short_profile"
            self.store.write(name, record)
            result["short_profile"] = self.profile(arm, encoded, [shortest])
            self.store.write(name, record)
            record["diagnostics"]["current_step"] = arm + "_long_mixed_profile"
            self.store.write(name, record)
            result["long_mixed_profile"] = self.profile(arm, encoded, list(dict.fromkeys((longest, shortest))))
            self.store.write(name, record)
        del record["diagnostics"]["current_step"]
        self.store.write(name, record)

    def rerank(self, texts: list[str]) -> tuple[list[float], list[int]]:
        if self.halted:
            raise current.EmbeddingError("qualification_halted", "Qualification stopped after a failure; inspect retained evidence before another run.")
        if self.request is None:
            raise current.EmbeddingError("qualification_request_missing", "Paired work requires the ordinary Runtime request context.")
        request = self.request
        prepared_sha = digest(texts)
        key = digest({"prepared_sha256": prepared_sha, "binding": self.binding})
        record: dict[str, Any] = {
            "schema": "rh-paired-reranker-qualification-v1", "state": "started",
            "source_query_sha256": hashlib.sha256(request["query"].encode()).hexdigest(),
            "request_id": request.get("id"), "request_sha256": digest(request),
            "prepared_texts_sha256": prepared_sha, "prepared_texts": texts,
            "text_sha256": [hashlib.sha256(t.encode()).hexdigest() for t in texts],
            "binding": self.binding, "arms": {}, "started_unix_ns": time.time_ns(),
        }
        name = self.store.begin(key, record)
        stage = "load_shared_model"
        try:
            start = time.perf_counter()
            self.share_loaded_model()
            self.synchronize()
            record["excluded_initialization"] = {"model_load_seconds": time.perf_counter() - start}
            stage = "compare_tokenization"
            encoded, counts = self.candidate.encode(texts)
            historical_encoded, historical_counts = self.baseline.encode(texts)
            if encoded != historical_encoded or counts != historical_counts:
                raise current.EmbeddingError("qualification_token_mismatch", "Historical and candidate complete token sequences differ.")
            record["token_counts"] = counts
            # Transformers returns BatchEncoding (a mapping wrapper), not a
            # JSON-native dict. Preserve every encoded field and token list;
            # normalize only the outer container for private evidence hashing.
            record["token_sequences_sha256"] = digest(dict(encoded))
            record["last_token_ids"] = [row[-1] for row in encoded["input_ids"]]
            self.store.write(name, record)
            shortest = min(range(len(counts)), key=lambda i: (counts[i], i))
            longest = max(range(len(counts)), key=lambda i: (counts[i], -i))
            if not self.warmed:
                stage = "warmup"
                start = time.perf_counter()
                warm = {"excluded_from_timing": True, "indices": list(dict.fromkeys((shortest, longest))), "arms": {}}
                record["excluded_initialization"]["warmup"] = warm
                for arm in ("baseline", "candidate"):
                    warm["arms"][arm] = self.infer_selected(arm, encoded, warm["indices"])
                    self.store.write(name, record)
                warm["seconds"] = time.perf_counter() - start
                self.warmed = True
                self.store.write(name, record)
            if record["source_query_sha256"] == self.diagnostic_query:
                stage = "diagnostics"
                self.diagnostics(record, name, encoded, counts)
            order = ["baseline", "candidate"] if record["sequence"] % 2 else ["candidate", "baseline"]
            record["order"] = order
            for arm in order:
                stage = "timed_" + arm
                backend = self.select(arm)
                self.synchronize()
                observation = {"started_unix_ns": time.time_ns(), "memory_before": self.memory()}
                started = time.perf_counter()
                scores, observed_counts = backend.rerank(texts)
                self.synchronize()
                observation.update({"elapsed_seconds": time.perf_counter() - started,
                                    "finished_unix_ns": time.time_ns(), "memory_after": self.memory(),
                                    "scores": scores, "token_counts": observed_counts,
                                    "metrics": copy.deepcopy(backend.last_metrics)})
                record["arms"][arm] = observation
                self.store.write(name, record)
                if observed_counts != counts or len(scores) != len(texts) or any(
                    type(v) not in (float, int) or not math.isfinite(v) or not 0 <= v <= 1 for v in scores
                ):
                    raise current.EmbeddingError("qualification_result_mismatch", "A timed arm changed input extent or returned invalid scores.")
            stage = "compare_scores"
            baseline, candidate = record["arms"]["baseline"], record["arms"]["candidate"]
            record["comparison"] = score_difference(baseline["scores"], candidate["scores"])
            record["comparison"]["baseline_over_candidate_elapsed"] = baseline["elapsed_seconds"] / candidate["elapsed_seconds"]
            record["state"] = "complete"
            record["finished_unix_ns"] = time.time_ns()
            self.store.write(name, record)
            self.last_metrics = candidate["metrics"]
            sys.stderr.write(json.dumps({"event": "qualification_pair_complete", "sequence": record["sequence"],
                                         "evidence_file": name, "documents": len(texts)}) + "\n")
            sys.stderr.flush()
            return candidate["scores"], candidate["token_counts"]
        except Exception as exc:
            self.halted = True
            record["state"] = "failed"
            record["failure"] = {"stage": stage, "exception_type": type(exc).__name__,
                                 "code": getattr(exc, "code", "qualification_failed")}
            if stage == "diagnostics":
                record["failure"]["diagnostic_step"] = record.get("diagnostics", {}).get("current_step")
            self.store.write(name, record)
            raise current.EmbeddingError("qualification_failed", "Paired qualification stopped; inspect private stage-specific evidence.",
                                         stage=stage, exception_type=type(exc).__name__, evidence_file=name) from None
        finally:
            # Leave the shared object selected for the candidate, never baseline.
            if self.loaded:
                self.select("candidate")


class QualificationRuntime(current.Runtime):
    def __init__(self, model_dir: Path, paired: PairedReranker, backend: Any | None = None) -> None:
        super().__init__(model_dir, backend=backend, device="cuda", reranker_backend=paired)

    def handle(self, request: Any) -> dict[str, Any]:
        if self.reranker.halted and isinstance(request, dict) and request.get("operation") != "describe":
            request_id = request.get("id")
            return {"status": "error", "id": request_id if type(request_id) in (str, int) else None,
                    "error": {"code": "qualification_halted", "message": "Inspect the retained qualification failure before further numerical work."}}
        if isinstance(request, dict) and request.get("operation") == "rerank":
            self.reranker.request = request
        try:
            result = super().handle(request)
        finally:
            self.reranker.request = None
        if isinstance(request, dict) and request.get("operation") == "describe" and result["status"] == "ok":
            result["qualification"] = {"only": True, "historical_is_fallback": False,
                                       "candidate_result_returned": True, "paired_replays": "explicit_refusal",
                                       "binding": self.reranker.binding, "halted": self.reranker.halted}
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("serve", "describe"))
    parser.add_argument("--model-dir", required=True, type=Path)
    parser.add_argument("--reranker-model-dir", required=True, type=Path)
    parser.add_argument("--historical-runtime", required=True, type=Path)
    parser.add_argument("--historical-sha256", required=True)
    parser.add_argument("--candidate-source", required=True, help="Exact admitted candidate commit; file hashes are also retained.")
    parser.add_argument("--output-dir", required=True, type=Path, help="Private owned mode-0700 evidence directory; its parent must exist.")
    parser.add_argument("--diagnostic-query-sha256", help="Exact query SHA256 selecting untimed short/long profiles and alone-versus-batch checks.")
    args = parser.parse_args()
    if len(args.candidate_source) != 40 or any(c not in "0123456789abcdef" for c in args.candidate_source):
        parser.error("--candidate-source must be the exact 40-character commit")
    if args.diagnostic_query_sha256 is not None:
        require_sha256(args.diagnostic_query_sha256)
    historical = load_historical(args.historical_runtime, args.historical_sha256)
    for name in ("RERANK_PREFIX", "RERANK_SUFFIX", "RERANK_INSTRUCTION", "MAX_TOKENS"):
        if getattr(historical, name) != getattr(current, name):
            raise current.EmbeddingError("qualification_format_mismatch", "Historical and candidate input/scoring formats differ.")
    candidate = current.LocalReranker(args.reranker_model_dir, "cuda")
    baseline = historical.LocalReranker(args.reranker_model_dir, "cuda")
    binding = {"schema": "rh-paired-reranker-binding-v1", "candidate_source": args.candidate_source,
               "candidate_runtime_sha256": file_digest(Path(current.__file__)),
               "candidate_packed_attention_sha256": file_digest(Path(__file__).with_name("packed_attention.py")),
               "qualification_wrapper_sha256": file_digest(Path(__file__)),
               "historical_runtime": str(args.historical_runtime), "historical_runtime_sha256": args.historical_sha256,
               "candidate_recipe": candidate.recipe, "candidate_recipe_id": current.recipe_id(candidate.recipe),
               "baseline_recipe": baseline.recipe, "baseline_recipe_id": current.recipe_id(baseline.recipe),
               "embedding_recipe_id": current.recipe_id(current.recipe("cuda")),
               "diagnostic_query_sha256": args.diagnostic_query_sha256}
    store = EvidenceStore(args.output_dir, binding)
    try:
        paired = PairedReranker(candidate, baseline, store, binding, args.diagnostic_query_sha256)
        runtime = QualificationRuntime(args.model_dir, paired)
        if args.command == "describe":
            print(json.dumps(runtime.handle({"operation": "describe"}), indent=2))
        else:
            current.serve(runtime, sys.stdin, sys.stdout)
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
