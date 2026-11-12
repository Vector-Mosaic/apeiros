"""Persistent JSON-lines adapter. Model acquisition is deliberately separate.

The owning Rust discovery engine controls source units, indexing and resumability.
This process performs only pinned local tensor inference, returning one complete
batch or an error. It never writes scientific state or logs input text.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import sys
from typing import Any, TextIO


MODEL_ID = "Qwen/Qwen3-Embedding-8B"
MODEL_REVISION = "0000000000000000000000000000000000000000"
DIMENSIONS = 4096
MAX_TOKENS = 32768  # Published embedding context; not the larger base config.
DEPENDENCIES = {
    "torch": "2.11.0+cpu", "transformers": "5.22.2", "numpy": "2.3.5",
    "tokenizers": "0.23.3", "safetensors": "0.8.0",
}
QUERY_INSTRUCTION = (
    "Given a mathematical research query, retrieve relevant mathematical results, "
    "constructions, proof methods, restrictions, and counterexamples."
)
DOCUMENT_INSTRUCTION = (
    "Represent this mathematical passage for retrieval by a mathematical research query."
)


class EmbeddingError(Exception):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code, self.message, self.details = code, message, details


def recipe(device: str = "cpu") -> dict[str, Any]:
    if device != "cpu":
        raise EmbeddingError("unsupported_device", "This runtime recipe selects CPU.")
    return {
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
        "libraries": DEPENDENCIES.copy(),
    }


def recipe_id(value: dict[str, Any]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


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


class LocalModel:
    def __init__(self, model_dir: Path) -> None:
        self.model_dir = model_dir
        self.loaded = False

    def load(self) -> None:
        if self.loaded:
            return
        # Set before importing either library; every loader also requires local files.
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        for name, expected in DEPENDENCIES.items():
            try:
                actual = importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError as exc:
                raise EmbeddingError("runtime_unavailable", "A pinned inference dependency is missing.", library=name) from exc
            if actual != expected:
                raise EmbeddingError("runtime_mismatch", "An inference dependency differs from the pinned recipe.", library=name, expected=expected, actual=actual)
        verify_model_files(self.model_dir)
        import torch
        from transformers import AutoModel, AutoTokenizer

        torch.set_num_threads(len(os.sched_getaffinity(0)))
        self.torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(
            str(self.model_dir), local_files_only=True, trust_remote_code=False, padding_side="left"
        )
        self.model = AutoModel.from_pretrained(
            str(self.model_dir), local_files_only=True, trust_remote_code=False,
            use_safetensors=True, dtype=torch.bfloat16, attn_implementation="sdpa",
        ).to("cpu").eval()
        if self.model.config.hidden_size != DIMENSIONS:
            raise EmbeddingError("model_dimensions_mismatch", "The model dimensions differ from the pinned recipe.")
        self.loaded = True

    def embed(self, texts: list[str]) -> tuple[list[list[float]], list[int]]:
        self.load()
        encoded = self.tokenizer(texts, padding=False, truncation=False, add_special_tokens=True)
        token_counts = [len(ids) for ids in encoded["input_ids"]]
        too_long = [i for i, count in enumerate(token_counts) if count > MAX_TOKENS]
        if too_long:
            raise EmbeddingError("input_too_long", "Input exceeds the embedding context; no text was truncated or inferred.", indices=too_long, token_counts=token_counts, max_tokens=MAX_TOKENS)
        inputs = self.tokenizer.pad(encoded, padding=True, return_tensors="pt")
        with self.torch.inference_mode():
            output = self.model(**inputs, use_cache=False)
            vectors = pool_and_normalize(output.last_hidden_state, inputs["attention_mask"], self.torch)
        return vectors.cpu().tolist(), token_counts


class Runtime:
    def __init__(self, model_dir: Path, backend: Any | None = None) -> None:
        self.recipe = recipe()
        self.recipe_id = recipe_id(self.recipe)
        self.backend = backend if backend is not None else LocalModel(model_dir)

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
                for name in DEPENDENCIES:
                    try:
                        installed[name] = importlib.metadata.version(name)
                    except importlib.metadata.PackageNotFoundError:
                        installed[name] = None
                return {"status": "ok", "id": request_id, "recipe_id": self.recipe_id, "recipe": self.recipe,
                        "model_revision": MODEL_REVISION, "dimensions": DIMENSIONS, "device": "cpu", "dtype": "bfloat16",
                        "model_loaded": self.backend.loaded, "installed_libraries": installed}
            if operation != "embed":
                raise EmbeddingError("invalid_operation", "operation must be embed or describe.")
            expected = request.get("recipe_id")
            if expected is not None and expected != self.recipe_id:
                raise EmbeddingError("recipe_mismatch", "Requested recipe differs from the configured recipe.", actual_recipe_id=self.recipe_id)
            if "recipe" in request and request["recipe"] != self.recipe:
                raise EmbeddingError("recipe_mismatch", "Requested recipe differs from the configured recipe.", actual_recipe_id=self.recipe_id)
            if "dimensions" in request and request["dimensions"] != DIMENSIONS:
                raise EmbeddingError("dimensions_mismatch", "Requested dimensions differ from the configured recipe.")
            texts = prepare_texts(request.get("kind"), request.get("texts"))
            vectors, counts = self.backend.embed(texts)
            if len(vectors) != len(texts) or len(counts) != len(texts):
                raise EmbeddingError("invalid_vectors", "Inference output count does not match the request.")
            if any(type(count) is not int or not 0 < count <= MAX_TOKENS for count in counts):
                raise EmbeddingError("invalid_token_counts", "Inference token counts violate the selected context contract.")
            for vector in vectors:
                if len(vector) != DIMENSIONS or any(not math.isfinite(x) for x in vector):
                    raise EmbeddingError("invalid_vectors", "Inference output has wrong dimensions or nonfinite values.")
                if abs(sum(x * x for x in vector) - 1.0) > 1e-4:
                    raise EmbeddingError("invalid_vectors", "Inference output is not normalized.")
            return {"status": "ok", "id": request_id, "recipe_id": self.recipe_id, "model_revision": MODEL_REVISION,
                    "dimensions": DIMENSIONS, "vectors": vectors, "token_counts": counts, "truncated": [False] * len(texts)}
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
    args = parser.parse_args()
    runtime = Runtime(args.model_dir)
    if args.command == "describe":
        print(json.dumps(runtime.handle({"operation": "describe"}), indent=2))
    else:
        serve(runtime, sys.stdin, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
