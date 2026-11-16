"""Qualification-only comparison of instructed versus raw document inputs.

The launch fixes one document format and its recipe for this process lifetime.
Queries, model files, dependency pins and numerical inference remain unchanged.
This adapter owns no corpus, index, retry policy or scientific interpretation.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from .runtime import (
    DIMENSIONS, DOCUMENT_INSTRUCTION, EmbeddingError, QUERY_INSTRUCTION,
    Runtime, recipe, recipe_id, serve,
)

DOCUMENT_FORMATS = ("instructed", "raw")


def input_preparation(kind: str, document_format: str) -> dict[str, Any]:
    """Identify preparation separately, making unchanged queries comparable."""
    if document_format not in DOCUMENT_FORMATS:
        raise EmbeddingError("invalid_document_format", "Select instructed or raw documents explicitly.")
    if kind not in ("query", "document"):
        raise EmbeddingError("invalid_kind", "kind must be query or document.")
    raw = kind == "document" and document_format == "raw"
    return {
        "schema": "rh-embedding-input-preparation-v1",
        "kind": kind,
        "instruction": None if raw else QUERY_INSTRUCTION if kind == "query" else DOCUMENT_INSTRUCTION,
        "format": "{text}" if raw else "Instruct: {instruction}\nQuery:{text}",
        "text_transform": "none",
    }


def format_recipe(document_format: str) -> dict[str, Any]:
    input_preparation("document", document_format)  # Validate before forming any recipe.
    value = recipe("cuda")
    if document_format == "raw":
        value["document_instruction"] = None
        value["format"] = {
            "query": value["format"],
            "document": "{text}",
        }
    return value


class QualificationRuntime(Runtime):
    def __init__(self, model_dir: Path, document_format: str, backend: Any | None = None) -> None:
        selected = format_recipe(document_format)
        super().__init__(model_dir, backend, "cuda")
        self.document_format = document_format
        self.recipe = selected
        self.recipe_id = recipe_id(selected)
        self.preparations = {kind: input_preparation(kind, document_format) for kind in ("query", "document")}

    def prepare_texts(self, kind: str, texts: list[str]) -> list[str]:
        # Retain the ordinary input validation and exact query instruction.
        prepared = super().prepare_texts(kind, texts)
        return list(texts) if kind == "document" and self.document_format == "raw" else prepared

    def handle(self, request: Any) -> dict[str, Any]:
        # Closed fixed-format requests fit the existing protected host worker.
        # Missing pins must not silently select the candidate recipe.
        if isinstance(request, dict) and request.get("operation") in ("embed", "tokenize", "prewarm"):
            allowed = {"id", "operation", "recipe_id", "dimensions"}
            if request["operation"] != "prewarm":
                allowed |= {"kind", "texts", "recipe"}
            if request["operation"] == "embed":
                allowed.add("vector_encoding")
            if (set(request) - allowed or request.get("recipe_id") != self.recipe_id
                    or type(request.get("dimensions")) is not int or request["dimensions"] != DIMENSIONS):
                request_id = request.get("id")
                return {"status": "error", "id": request_id if type(request_id) in (str, int) else None,
                        "error": {"code": "qualification_request_mismatch",
                                  "message": "Qualification requests must pin the configured recipe and dimensions and use only supported fields.",
                                  "actual_recipe_id": self.recipe_id}}
        if isinstance(request, dict) and request.get("operation") == "describe" and set(request) - {"id", "operation"}:
            return {"status": "error", "id": None, "error": {
                "code": "qualification_request_mismatch", "message": "Description accepts only id and operation."}}
        result = super().handle(request)
        if result["status"] == "ok":
            result["qualification_only"] = True
            result["document_format"] = self.document_format
            result["query_preparation_id"] = recipe_id(self.preparations["query"])
            result["document_preparation_id"] = recipe_id(self.preparations["document"])
            if request["operation"] == "describe":
                result["input_preparations"] = self.preparations
                result["production_cuda_recipe_id"] = recipe_id(recipe("cuda"))
            elif request["operation"] in ("embed", "tokenize"):
                result["kind"] = request["kind"]
                result["input_preparation_id"] = recipe_id(self.preparations[request["kind"]])
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("serve", "describe"))
    parser.add_argument("--model-dir", required=True, type=Path)
    parser.add_argument("--document-format", required=True, choices=DOCUMENT_FORMATS)
    args = parser.parse_args()
    runtime = QualificationRuntime(args.model_dir, args.document_format)
    if args.command == "describe":
        print(json.dumps(runtime.handle({"operation": "describe"}), indent=2))
    else:
        serve(runtime, sys.stdin, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
