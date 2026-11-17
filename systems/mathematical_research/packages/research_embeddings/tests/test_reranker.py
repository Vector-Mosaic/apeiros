from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import io
import json
import unittest

from systems.mathematical_research.packages.research_embeddings import runtime as r


class Embeddings:
    loaded = False

    def prewarm(self):
        self.loaded = True


class Reranker:
    loaded = False
    recipe = {"model_id": "fixture", "model_revision": "exact", "scoring": "yes-no"}

    def __init__(self):
        self.calls = []

    def prewarm(self):
        self.loaded = True

    def rerank(self, texts):
        self.calls.append(texts)
        self.loaded = True
        return [0.25 + i / 4 for i in range(len(texts))], [100] * len(texts)


class CUDAFitFixture:
    """Tensor-free allocator fixture; real GPU qualification remains separate."""

    class OutOfMemoryError(Exception):
        pass

    def __init__(self):
        self.available = 12_200
        self.capacity_tokens = 60
        self.resident = 1_000
        self.peak = self.resident
        self.attempts = []
        self.release_calls = 0

    def mem_get_info(self, device):
        return self.available, 1_000_000

    def memory_allocated(self, device):
        return self.resident

    def memory_reserved(self, device):
        return self.resident

    def max_memory_allocated(self, device):
        return self.peak

    def max_memory_reserved(self, device):
        return self.peak + 100

    def memory_stats(self, device):
        return {"inactive_split_bytes.all.current": 100}

    def reset_peak_memory_stats(self, device):
        self.peak = self.resident

    def synchronize(self, device):
        pass

    def empty_cache(self):
        self.release_calls += 1

    def infer(self, encoded):
        rows = encoded["input_ids"]
        amount, length = len(rows), max(map(len, rows))
        fits = amount * length <= self.capacity_tokens
        self.attempts.append((amount, length, fits))
        # Deliberately underestimates allocation feasibility, reproducing the
        # old bug: tensor-peak extrapolation kept attempting an oversized batch.
        self.peak = self.resident + amount * length * 50
        if not fits:
            raise self.OutOfMemoryError("fixture allocation cannot fit")
        return [row[0] / 1000 for row in rows]


class RerankerTests(unittest.TestCase):
    def test_packed_cuda_has_its_own_recipe_without_changing_embedding_recipe(self):
        embedding = r.recipe("cuda")
        identity = r.recipe_id(embedding)
        selected = r.reranker_recipe("cuda")
        self.assertEqual(selected["schema"], "rh-mathematical-reranker-v2")
        self.assertEqual(selected["attention_implementation"], "rh_qwen3_varlen_v1")
        self.assertEqual(selected["cuda_policy"]["causal_window"], [-1, 0])
        self.assertEqual(selected["cuda_policy"]["fallback"], "forbidden")
        self.assertNotIn("sdpa_backends", selected["cuda_policy"])
        self.assertEqual(embedding["attention_implementation"], "sdpa")
        self.assertIn("sdpa_backends", embedding["cuda_policy"])
        self.assertEqual(r.recipe_id(r.recipe("cuda")), identity)
        self.assertEqual(r.reranker_recipe("cpu")["schema"], "rh-mathematical-reranker-v1")

    def setUp(self):
        self.embedding = Embeddings()
        self.reranker = Reranker()
        self.runtime = r.Runtime(Path("/unused"), self.embedding, reranker_backend=self.reranker)
        self.request = {"operation": "rerank", "id": "exact", "recipe_id": self.runtime.recipe_id,
                        "dimensions": r.DIMENSIONS, "reranker_recipe_id": self.runtime.reranker_recipe_id,
                        "query": "Which representation supplies a positive measure?",
                        "texts": ["  f(x) = ∫ exp(-xt) μ(dt), x > 0.\n", "Only finite signed measures."]}

    def test_exact_identity_original_order_and_mathematical_bytes(self):
        result = self.runtime.handle(self.request)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["id"], "exact")
        self.assertEqual(result["scores"], [0.25, 0.5])
        self.assertEqual(result["token_counts"], [100, 100])
        self.assertEqual(result["truncated"], [False, False])
        self.assertEqual(result["recipe_id"], r.recipe_id(r.recipe()))
        for actual, original in zip(self.reranker.calls[0], self.request["texts"]):
            self.assertTrue(actual.endswith("\n<Document>: " + original))
            self.assertIn("\n<Query>: " + self.request["query"], actual)
        self.assertFalse(self.embedding.loaded)

    def test_missing_mismatched_and_extra_identity_never_score(self):
        for change in ({"reranker_recipe_id": None}, {"reranker_recipe_id": "wrong"},
                       {"recipe_id": None}, {"dimensions": 12}, {"model": "another"}):
            self.assertEqual(self.runtime.handle({**self.request, **change})["status"], "error")
        self.assertEqual(self.reranker.calls, [])

    def test_unconfigured_reranker_has_no_fallback(self):
        plain = r.Runtime(Path("/unused"), self.embedding)
        result = plain.handle(self.request)
        self.assertEqual(result["error"]["code"], "reranker_unavailable")
        self.assertFalse(self.embedding.loaded)

    def test_prewarm_binds_and_loads_both_models(self):
        request = {k: v for k, v in self.request.items() if k in ("id", "recipe_id", "dimensions", "reranker_recipe_id")}
        request["operation"] = "prewarm"
        wrong = self.runtime.handle({**request, "reranker_recipe_id": None})
        self.assertEqual(wrong["error"]["code"], "reranker_recipe_mismatch")
        self.assertFalse(self.embedding.loaded)
        result = self.runtime.handle(request)
        self.assertEqual(result["prewarm_state"], "warm")
        self.assertTrue(self.embedding.loaded)
        self.assertTrue(self.reranker.loaded)
        self.assertTrue(result["reranker_model_loaded"])
        self.assertEqual(self.reranker.calls, [])

    def test_partial_invalid_and_nonfinite_scores_are_rejected(self):
        for scores, counts in (([0.2], [100]), ([float("nan"), 0.4], [100, 100]),
                               ([1.2, 0.2], [100, 100]), ([True, 0.2], [100, 100]),
                               ([0.2, 0.4], [0, 100]), ([0.2, 0.4], [100, r.MAX_TOKENS + 1])):
            with patch.object(self.reranker, "rerank", return_value=(scores, counts)):
                self.assertEqual(self.runtime.handle(self.request)["error"]["code"], "invalid_scores")

    def test_private_exception_does_not_reflect_query_or_document(self):
        with patch.object(self.reranker, "rerank", side_effect=RuntimeError("private acquired source")):
            result = self.runtime.handle(self.request)
        self.assertEqual(result["error"]["code"], "inference_failed")
        self.assertNotIn("private acquired source", json.dumps(result))

    def test_tokenization_preserves_full_pair_and_rejects_oversize(self):
        backend = r.LocalReranker(Path("/unused"))
        backend.prefix_tokens, backend.suffix_tokens = [10, 11], [12]
        observed = []
        def tokenizer(texts, **kwargs):
            observed.append(kwargs)
            return {"input_ids": [[1] * len(text) for text in texts]}
        backend.tokenizer = tokenizer
        encoded, counts = backend.encode(["xyz", "a"])
        self.assertEqual(encoded["input_ids"], [[10, 11, 1, 1, 1, 12], [10, 11, 1, 12]])
        self.assertEqual(encoded["attention_mask"], [[1] * 6, [1] * 4])
        self.assertEqual(counts, [6, 4])
        self.assertFalse(observed[0]["truncation"])
        with self.assertRaises(r.EmbeddingError) as caught:
            backend.encode(["a" * r.MAX_TOKENS])
        self.assertEqual(caught.exception.code, "input_too_long")
        self.assertEqual(caught.exception.details["indices"], [0])
        self.assertFalse(backend.loaded)

    def test_length_sort_returns_scores_in_original_order(self):
        backend = r.LocalReranker(Path("/unused"), "cpu")
        backend.loaded = True
        backend.model = SimpleNamespace(config=SimpleNamespace(hidden_size=4, intermediate_size=8))
        encoded = {"input_ids": [[1], [2, 2, 2], [3, 3]], "attention_mask": [[1], [1, 1, 1], [1, 1]]}
        with patch.object(backend, "encode", return_value=(encoded, [1, 3, 2])), \
                patch.object(backend, "infer", side_effect=lambda batch: [row[0] / 10 for row in batch["input_ids"]]), \
                patch.object(r.sys, "stderr"):
            scores, counts = backend.rerank(["a", "bbb", "cc"])
        self.assertEqual(scores, [0.1, 0.2, 0.3])
        self.assertEqual(counts, [1, 3, 2])
        self.assertEqual(backend.last_metrics["batches"], 1)
        self.assertEqual(backend.last_metrics["padded_tokens"], 9)

    def fit_backend(self):
        backend = r.LocalReranker(Path("/unused"), "cuda")
        backend.loaded = True
        backend.model = SimpleNamespace(config=SimpleNamespace(hidden_size=4, intermediate_size=8))
        cuda = CUDAFitFixture()
        backend.torch = SimpleNamespace(cuda=cuda)
        return backend, cuda

    def run_fit_request(self, backend, cuda, counts):
        encoded = {"input_ids": [[i + 1] * count for i, count in enumerate(counts)],
                   "attention_mask": [[1] * count for count in counts]}
        log = io.StringIO()
        with patch.object(backend, "encode", return_value=(encoded, counts)), \
                patch.object(backend, "infer", side_effect=cuda.infer), \
                patch.object(r, "verify_cuda_precision"), patch.object(r.sys, "stderr", log):
            scores, observed = backend.rerank(["private mathematical source"] * len(counts))
        self.assertEqual(observed, counts)
        self.assertEqual(scores, [(i + 1) / 1000 for i in range(len(counts))])
        self.assertNotIn("private mathematical source", log.getvalue())
        return [json.loads(line) for line in log.getvalue().splitlines()]

    def test_failed_fit_survives_successful_retry_and_next_query(self):
        backend, cuda = self.fit_backend()
        events = self.run_fit_request(backend, cuda, [10] * 60)
        self.assertEqual(cuda.attempts[:4], [(10, 10, False), (5, 10, True),
                                           (7, 10, False), (6, 10, True)])
        self.assertEqual(backend.last_metrics["memory_retries"], 2)
        self.assertGreater(backend.last_metrics["batches"], 2)
        self.assertTrue(all(fits for _, _, fits in cuda.attempts[3:]))
        fit = backend.batch_fit
        cuda.attempts.clear()
        self.run_fit_request(backend, cuda, [10] * 60)
        self.assertIs(backend.batch_fit, fit)
        self.assertEqual(cuda.attempts[0], (6, 10, True))
        self.assertEqual(backend.last_metrics["memory_retries"], 0)
        batch_events = [e for e in events if e["event"] == "rerank_batch"]
        self.assertEqual(batch_events[0]["outcome"], "cuda_out_of_memory")
        self.assertEqual(batch_events[0]["padded_tokens"], 100)
        self.assertEqual(batch_events[0]["available_bytes"], 12_200)
        self.assertIn("peak_reserved_bytes", batch_events[0]["memory_after"])
        self.assertIn("inactive_split_bytes", batch_events[0]["memory_after"])
        self.assertIsNotNone(batch_events[-1]["failed_fit_load"])

    def test_rerank_releases_idle_cache_once_after_all_microbatches_without_forgetting_fit(self):
        backend, cuda = self.fit_backend()
        model = backend.model
        events = self.run_fit_request(backend, cuda, [10] * 60)
        fit = backend.batch_fit
        self.assertEqual(cuda.release_calls, backend.last_metrics["memory_retries"] + 1)
        releases = [event for event in events if event["event"] == "cuda_allocator_release"]
        self.assertEqual(len(releases), 1)
        self.assertEqual(events[-1]["event"], "cuda_allocator_release")
        self.assertEqual(releases[0]["status"], "complete")
        self.assertTrue(backend.loaded)
        self.assertIs(backend.model, model)
        cuda.attempts.clear()
        before = cuda.release_calls
        self.run_fit_request(backend, cuda, [10] * 60)
        self.assertIs(backend.batch_fit, fit)
        self.assertEqual(backend.last_metrics["memory_retries"], 0)
        self.assertEqual(cuda.release_calls, before + 1)

    def test_more_available_memory_grows_batches_without_fixed_limit(self):
        backend, cuda = self.fit_backend()
        self.run_fit_request(backend, cuda, [10] * 60)
        cuda.available *= 2
        cuda.capacity_tokens *= 2
        cuda.attempts.clear()
        self.run_fit_request(backend, cuda, [10] * 60)
        self.assertGreater(cuda.attempts[0][0], 6)
        self.assertGreater(max(amount for amount, _, fits in cuda.attempts if fits), 6)

    def test_shorter_inputs_grow_batches_and_shrinking_capacity_revises_fit(self):
        backend, cuda = self.fit_backend()
        self.run_fit_request(backend, cuda, [10] * 60)
        cuda.attempts.clear()
        self.run_fit_request(backend, cuda, [5] * 60)
        self.assertGreater(max(amount for amount, _, fits in cuda.attempts if fits), 6)
        cuda.capacity_tokens = 25  # New allocator/shape pressure can contradict a past fit.
        cuda.attempts.clear()
        self.run_fit_request(backend, cuda, [5] * 60)
        self.assertFalse(cuda.attempts[0][2])
        self.assertTrue(all(amount <= 5 for amount, _, fits in cuda.attempts if fits))
        self.assertTrue(cuda.attempts[-1][2])

    def test_indivisible_document_failure_is_explicit_and_does_not_retry(self):
        backend, cuda = self.fit_backend()
        with self.assertRaises(r.EmbeddingError) as caught:
            self.run_fit_request(backend, cuda, [61])
        self.assertEqual(caught.exception.code, "cuda_out_of_memory")
        self.assertEqual(caught.exception.details["phase"], "inference")
        self.assertEqual(caught.exception.details["token_counts"], [61])
        self.assertEqual(cuda.attempts, [(1, 61, False)])

    def test_new_contradictory_success_reopens_failed_estimate(self):
        fit = r.RerankBatchFit(100)
        fit.observe(10, 10, 11_000, succeeded=False)
        fit.observe(5, 10, 11_000, succeeded=True)
        self.assertIsNotNone(fit.failed_load)
        fit.observe(11, 10, 11_000, succeeded=True, allocated_peak=5_000)
        self.assertIsNone(fit.failed_load)
        self.assertGreater(fit.amount(100, 10, 22_000), 11)

    def test_packed_fit_uses_all_actual_tokens_instead_of_longest_input_padding(self):
        fit = r.RerankBatchFit(100, packed=True)
        self.assertEqual(fit.amount(3, 10, 1300, lengths=[10, 2, 1]), 3)
        self.assertEqual(fit.amount(3, 10, 1200, lengths=[10, 2, 1]), 2)
        self.assertEqual(fit.work(3, 10, tokens=13), 1300)
        fit.observe(3, 10, 1300, succeeded=False, tokens=13)
        self.assertLess(fit.amount(3, 10, 1300, lengths=[10, 2, 1]), 3)

    def test_packed_request_metrics_count_real_tokens_and_restore_original_score_order(self):
        backend, cuda = self.fit_backend()
        self.run_fit_request(backend, cuda, [1, 10, 2])
        self.assertEqual(backend.last_metrics["input_tokens"], 13)
        self.assertEqual(backend.last_metrics["padded_tokens"], 13)
        self.assertEqual(backend.last_metrics["execution_layout"], "packed_independent_sequences")


if __name__ == "__main__":
    unittest.main()
