from __future__ import annotations

import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from systems.mathematical_research.packages.research_embeddings import qualification_formats as q
from systems.mathematical_research.packages.research_embeddings import runtime as r


class FakeBackend:
    loaded = False

    def __init__(self):
        self.calls = []

    def tokenize(self, texts):
        self.calls.append(("tokenize", texts))
        return [len(text) for text in texts]

    def embed(self, texts):
        self.calls.append(("embed", texts))
        return [[1.0] + [0.0] * (r.DIMENSIONS - 1) for _ in texts], [10] * len(texts)


class QualificationFormatTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeBackend()
        self.current = q.QualificationRuntime(Path("/not-a-model"), "instructed", self.backend)
        self.raw = q.QualificationRuntime(Path("/not-a-model"), "raw", self.backend)

    def request(self, runtime, kind, texts, operation="embed", **extra):
        return {"id": "batch", "operation": operation, "kind": kind, "texts": texts,
                "recipe_id": runtime.recipe_id, "dimensions": r.DIMENSIONS, **extra}

    def test_baseline_is_exact_production_recipe_and_only_raw_preparation_differs(self):
        current = r.recipe("cuda")
        self.assertEqual(self.current.recipe, current)
        self.assertEqual(self.current.recipe_id, r.recipe_id(current))
        self.assertNotEqual(self.raw.recipe_id, self.current.recipe_id)
        self.assertEqual({key for key in current if current[key] != self.raw.recipe[key]},
                         {"document_instruction", "format"})
        self.assertEqual(self.raw.recipe["format"], {"query": current["format"], "document": "{text}"})
        self.assertIsNone(self.raw.recipe["document_instruction"])
        # The production CPU recipe has an existing exact pin as well.
        self.assertEqual(r.recipe_id(r.recipe()), "77e9a765f68a5eb57305f393e1287b98cbe20a7c6bdc2009a19a67b234aae313")

    def test_queries_are_identical_and_document_math_bytes_are_preserved(self):
        text = "  ∀n≥1: \\sum_{k=0}^n a_k x^k ≥ 0.\nSubject to x ∈ ℝ.\n"
        for runtime in (self.current, self.raw):
            self.assertEqual(runtime.handle(self.request(runtime, "query", [text]))["status"], "ok")
        self.assertEqual(self.backend.calls[0], self.backend.calls[1])
        self.assertEqual(self.backend.calls[0][1], r.prepare_texts("query", [text]))
        for runtime in (self.current, self.raw):
            result = runtime.handle(self.request(runtime, "document", [text]))
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["truncated"], [False])
        self.assertEqual(self.backend.calls[2][1], r.prepare_texts("document", [text]))
        self.assertEqual(self.backend.calls[3][1], [text])
        # A source that itself contains instruction-looking text stays unchanged.
        wrapped_source = r.prepare_texts("document", [text])[0]
        self.raw.handle(self.request(self.raw, "document", [wrapped_source]))
        self.assertEqual(self.backend.calls[-1][1], [wrapped_source])

    def test_tokenization_measures_actual_format_without_model_load(self):
        text = "f(x) = exp(-x)"
        current = self.current.handle(self.request(self.current, "document", [text], "tokenize"))
        raw = self.raw.handle(self.request(self.raw, "document", [text], "tokenize"))
        self.assertEqual(current["token_counts"], [len(r.prepare_texts("document", [text])[0])])
        self.assertEqual(raw["token_counts"], [len(text)])
        self.assertEqual([kind for kind, _ in self.backend.calls], ["tokenize", "tokenize"])
        self.assertFalse(self.backend.loaded)

    def test_explicit_candidate_and_preparation_identity(self):
        current = self.current.handle({"id": "describe", "operation": "describe"})
        raw = self.raw.handle({"id": "describe", "operation": "describe"})
        self.assertTrue(raw["qualification_only"])
        self.assertEqual(current["query_preparation_id"], raw["query_preparation_id"])
        self.assertNotEqual(current["document_preparation_id"], raw["document_preparation_id"])
        for runtime, description in ((self.current, current), (self.raw, raw)):
            for kind in ("query", "document"):
                result = runtime.handle(self.request(runtime, kind, ["x"], vector_encoding="f32-le-base64"))
                self.assertEqual(result["recipe_id"], description["recipe_id"])
                self.assertEqual(result["input_preparation_id"], description[f"{kind}_preparation_id"])
                self.assertEqual(result["kind"], kind)
                self.assertEqual(result["vector_encoding"], "f32-le-base64")
                self.assertEqual(result["vector_count"], 1)

    def test_missing_or_wrong_pin_and_extra_fields_fail_before_inference(self):
        base = self.request(self.raw, "document", ["x"])
        for change in ({"recipe_id": None}, {"recipe_id": self.current.recipe_id},
                       {"dimensions": None}, {"dimensions": float(r.DIMENSIONS)},
                       {"document_format": "instructed"}, {"command": "arbitrary"}, {"recipe": {}}):
            result = self.raw.handle({**base, **change})
            self.assertEqual(result["status"], "error")
        self.assertEqual(self.backend.calls, [])
        for texts in ([], [""], ["  "], ["x", 4], "not a list"):
            self.assertEqual(self.raw.handle(self.request(self.raw, "document", texts))["error"]["code"], "invalid_texts")
        with self.assertRaises(r.EmbeddingError):
            q.QualificationRuntime(Path("/not-a-model"), "automatic", self.backend)
        self.assertEqual(self.backend.calls, [])

    def test_standard_production_input_preparation_remains_unchanged(self):
        runtime = r.Runtime(Path("/not-a-model"), self.backend, "cuda")
        for kind in ("query", "document"):
            result = runtime.handle({"operation": "embed", "kind": kind, "texts": ["x"]})
            self.assertEqual(result["status"], "ok")
            self.assertEqual(self.backend.calls[-1][1], r.prepare_texts(kind, ["x"]))
            self.assertNotIn("qualification_only", result)
            self.assertEqual(result["recipe_id"], self.current.recipe_id)

    def test_errors_remain_sanitized_without_fallback_and_stream_stays_aligned(self):
        request = self.request(self.raw, "document", ["private source"])
        with patch.object(self.backend, "embed", side_effect=RuntimeError("private source")) as embed:
            result = self.raw.handle(request)
        self.assertEqual(result["error"]["code"], "inference_failed")
        self.assertNotIn("private source", json.dumps(result))
        embed.assert_called_once()
        source = io.StringIO("bad-json\n" + json.dumps(request) + "\n")
        destination = io.StringIO()
        r.serve(self.raw, source, destination)
        results = [json.loads(line) for line in destination.getvalue().splitlines()]
        self.assertEqual([result["status"] for result in results], ["error", "ok"])
        self.assertEqual(results[1]["recipe_id"], self.raw.recipe_id)


if __name__ == "__main__":
    unittest.main()
