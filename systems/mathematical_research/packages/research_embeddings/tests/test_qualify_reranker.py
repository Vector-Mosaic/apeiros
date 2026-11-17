from __future__ import annotations

import hashlib
import json
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from systems.mathematical_research.packages.research_embeddings import qualify_reranker as q
from systems.mathematical_research.packages.research_embeddings import runtime as r


class Backend:
    def __init__(self, name, calls):
        self.name, self.calls = name, calls
        self.recipe = {"name": name, "context": "unchanged"}
        self.loaded = False
        self.loaded_device = None
        self.batch_fit = None
        self.last_metrics = {}
        self.loads = 0

    def load(self):
        if self.loaded:
            return
        self.loads += 1
        self.loaded = True
        self.loaded_device = {"device": "fixture"}
        self.model = SimpleNamespace(selected=self.name)
        self.tokenizer = object()
        self.torch = SimpleNamespace(cuda=SimpleNamespace(synchronize=lambda _: None))
        self.prefix_tokens, self.suffix_tokens = [5], [7]
        self.no_token, self.yes_token = [11], [13]

    def encode(self, texts):
        ids = [[5] + [ord(c) for c in text] + [7] for text in texts]
        return {"input_ids": ids, "attention_mask": [[1] * len(row) for row in ids]}, list(map(len, ids))

    def infer(self, encoded):
        self.calls.append((self.name, "infer", [len(row) for row in encoded["input_ids"]]))
        return [(sum(row) % 900) / 1000 for row in encoded["input_ids"]]

    def rerank(self, texts):
        self.load()
        self.calls.append((self.name, "rerank", list(texts)))
        if self.batch_fit is None:
            self.batch_fit = {"calls": 0}
        self.batch_fit["calls"] += 1
        encoded, counts = self.encode(texts)
        self.last_metrics = {"total_seconds": 0.1, "inference_seconds": 0.09, "name": self.name}
        return self.infer(encoded), counts


class PairFixture(q.PairedReranker):
    def select(self, arm):
        backend = self.baseline if arm == "baseline" else self.candidate
        backend.model.selected = arm
        return backend

    def memory(self):
        return {"free_bytes": 100000, "total_bytes": 200000, "allocated_bytes": 50000,
                "reserved_bytes": 50000, "peak_allocated_bytes": 60000}


class QualificationRerankerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name) / "private"
        self.binding = {"candidate": "exact-candidate", "baseline": "exact-historical"}
        self.store = q.EvidenceStore(self.directory, self.binding)
        self.calls = []
        self.candidate, self.baseline = Backend("candidate", self.calls), Backend("baseline", self.calls)
        self.paired = PairFixture(self.candidate, self.baseline, self.store, self.binding, None)
        self.runtime = q.QualificationRuntime(Path("/unused"), self.paired,
                                               backend=SimpleNamespace(loaded=False, loaded_device=None))
        self.request = {"id": "first", "operation": "rerank", "recipe_id": self.runtime.recipe_id,
                        "reranker_recipe_id": self.runtime.reranker_recipe_id, "dimensions": r.DIMENSIONS,
                        "query": "Private mathematical question μ?", "texts": ["short", "preserve every character\n∑ n⁻²", "final"]}

    def tearDown(self):
        self.store.close()
        self.temporary.cleanup()

    def records(self):
        return sorted((json.loads(p.read_text()) for p in self.directory.glob("pair-*.json")),
                      key=lambda value: value["sequence"])

    def run_request(self, request=None):
        with patch.object(q.sys, "stderr"):
            return self.runtime.handle(self.request if request is None else request)

    def test_shared_weights_exact_inputs_independent_fit_alternating_order_and_candidate_result(self):
        first = self.run_request()
        self.assertEqual(first["status"], "ok")
        prepared = r.prepare_rerank_texts(self.request["query"], self.request["texts"])
        self.assertIs(self.baseline.model, self.candidate.model)
        self.assertIs(self.baseline.tokenizer, self.candidate.tokenizer)
        self.assertEqual((self.candidate.loads, self.baseline.loads), (1, 0))
        self.assertIsNot(self.baseline.batch_fit, self.candidate.batch_fit)
        self.assertEqual(first["metrics"]["name"], "candidate")
        self.assertEqual(first["truncated"], [False] * 3)
        second = self.run_request({**self.request, "id": "second", "query": "Another exact question"})
        self.assertEqual(second["status"], "ok")
        records = self.records()
        self.assertEqual([x["order"] for x in records], [["baseline", "candidate"], ["candidate", "baseline"]])
        self.assertEqual(records[0]["prepared_texts"], prepared)
        self.assertEqual(records[0]["prepared_texts_sha256"], q.digest(prepared))
        self.assertEqual(records[0]["source_query_sha256"], hashlib.sha256(self.request["query"].encode()).hexdigest())
        self.assertEqual(records[0]["arms"]["candidate"]["scores"], first["scores"])
        self.assertIn("warmup", records[0]["excluded_initialization"])
        self.assertNotIn("warmup", records[1]["excluded_initialization"])
        timed = [x for x in self.calls if x[1] == "rerank"]
        self.assertEqual([x[0] for x in timed], ["baseline", "candidate", "candidate", "baseline"])
        self.assertEqual(timed[0][2], prepared)
        self.assertEqual(timed[1][2], prepared)
        self.assertEqual(self.candidate.model.selected, "candidate")

    def test_completed_pair_is_explicitly_refused_even_with_new_request_id(self):
        self.assertEqual(self.run_request()["status"], "ok")
        calls = list(self.calls)
        refused = self.run_request({**self.request, "id": "different-envelope-id"})
        self.assertEqual(refused["error"]["code"], "qualification_already_recorded")
        self.assertEqual(refused["error"]["recorded_state"], "complete")
        self.assertEqual(self.calls, calls)
        self.assertEqual(len(self.records()), 1)

    def test_completed_arm_survives_failure_without_private_error_text_and_halts(self):
        with patch.object(self.candidate, "rerank", side_effect=RuntimeError("PRIVATE MATERIAL MUST NOT LEAK")):
            failed = self.run_request()
        self.assertEqual(failed["error"]["code"], "qualification_failed")
        self.assertEqual(failed["error"]["stage"], "timed_candidate")
        self.assertEqual(failed["error"]["exception_type"], "RuntimeError")
        self.assertNotIn("PRIVATE MATERIAL", json.dumps(failed))
        record = self.records()[0]
        self.assertEqual(record["state"], "failed")
        self.assertIn("baseline", record["arms"])
        self.assertNotIn("candidate", record["arms"])
        refused = self.run_request({**self.request, "query": "Another question"})
        self.assertEqual(refused["error"]["code"], "qualification_halted")
        self.assertEqual(len(self.records()), 1)

    def test_different_token_sequences_fail_before_any_inference(self):
        with patch.object(self.baseline, "encode", return_value=({"input_ids": [[7]], "attention_mask": [[1]]}, [1])):
            failed = self.run_request()
        self.assertEqual(failed["error"]["stage"], "compare_tokenization")
        self.assertEqual(self.records()[0]["failure"]["code"], "qualification_token_mismatch")
        self.assertEqual(self.calls, [])

    def test_actual_transformers_batch_encoding_preserves_complete_token_digest(self):
        from transformers.tokenization_utils_base import BatchEncoding

        prepared = r.prepare_rerank_texts(self.request["query"], self.request["texts"])
        plain, counts = self.candidate.encode(prepared)
        # Exercise the real tokenizer return container, including another
        # encoded field, without loading a tokenizer, weights or CUDA.
        plain["token_type_ids"] = [[0] * count for count in counts]
        candidate_encoded = BatchEncoding(plain)
        baseline_encoded = BatchEncoding({key: [list(row) for row in rows]
                                          for key, rows in plain.items()})
        with patch.object(self.candidate, "encode", return_value=(candidate_encoded, counts)), \
                patch.object(self.baseline, "encode", return_value=(baseline_encoded, counts)):
            result = self.run_request()
        self.assertEqual(result["status"], "ok")
        record = self.records()[0]
        self.assertEqual(record["state"], "complete")
        self.assertEqual(record["token_sequences_sha256"], q.digest(plain))
        self.assertEqual(record["token_counts"], counts)
        self.assertEqual(dict(candidate_encoded), plain)
        self.assertEqual(record["last_token_ids"], [row[-1] for row in plain["input_ids"]])
        changed = {key: [list(row) for row in rows] for key, rows in plain.items()}
        changed["input_ids"][0][1] += 1
        self.assertNotEqual(record["token_sequences_sha256"], q.digest(changed))

    def test_private_modes_safe_describe_and_rejected_identity_do_not_load_or_record(self):
        described = self.runtime.handle({"operation": "describe"})
        self.assertTrue(described["qualification"]["only"])
        self.assertFalse(described["qualification"]["historical_is_fallback"])
        self.assertFalse(self.paired.loaded)
        wrong = self.run_request({**self.request, "reranker_recipe_id": "wrong"})
        self.assertEqual(wrong["error"]["code"], "reranker_recipe_mismatch")
        self.assertEqual(self.records(), [])
        self.assertIsNone(self.paired.request)
        self.run_request()
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        for path in self.directory.glob("*.json"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        with self.assertRaises(r.EmbeddingError) as busy:
            q.EvidenceStore(self.directory, self.binding)
        self.assertEqual(busy.exception.code, "qualification_output_busy")

    def test_untimed_diagnostics_cover_short_long_final_and_are_saved_before_timed_pair(self):
        self.paired.diagnostic_query = hashlib.sha256(self.request["query"].encode()).hexdigest()
        profiles = []
        def profile(arm, encoded, indices):
            profiles.append((arm, indices))
            self.assertFalse(any(call[1] == "rerank" for call in self.calls))
            return {"indices": indices, "excluded_from_timing": True, "cuda_kernels": []}
        with patch.object(self.paired, "profile", side_effect=profile):
            result = self.run_request()
        self.assertEqual(result["status"], "ok")
        record = self.records()[0]
        diagnostics = record["diagnostics"]
        self.assertEqual(diagnostics["indices"], [0, 1, 2])
        self.assertTrue(diagnostics["excluded_from_timing"])
        for arm in ("baseline", "candidate"):
            self.assertEqual(diagnostics["arms"][arm]["alone_vs_batch"]["max_absolute_delta"], 0)
            self.assertEqual(diagnostics["arms"][arm]["permuted_indices"], [2, 1, 0])
            self.assertEqual(diagnostics["arms"][arm]["batch_vs_permuted_restored"]["max_absolute_delta"], 0)
        self.assertEqual(profiles, [("baseline", [0]), ("baseline", [1, 0]),
                                    ("candidate", [0]), ("candidate", [1, 0])])

    def test_historical_file_digest_checked_before_executing_exact_bytes(self):
        source = Path(self.temporary.name) / "historical.py"
        source.write_text("VALUE = 42\n")
        with self.assertRaises(r.EmbeddingError) as mismatch:
            q.load_historical(source, "0" * 64)
        self.assertEqual(mismatch.exception.code, "qualification_source_mismatch")
        loaded = q.load_historical(source, q.file_digest(source))
        self.assertEqual(loaded.VALUE, 42)


if __name__ == "__main__":
    unittest.main()
