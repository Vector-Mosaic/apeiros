from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from systems.mathematical_research.packages.research_embeddings import qualify_cuda as q


class NumericalComparisonTests(unittest.TestCase):
    def test_normalization_rejects_nonfinite_or_changed_magnitude(self):
        unit = np.zeros((2, q.DIMENSIONS))
        unit[:, 0] = 1
        self.assertTrue(np.array_equal(q.normalize(unit), unit))
        unit[1, 0] = 2
        with self.assertRaises(ValueError):
            q.normalize(unit)
        unit[1, 0] = float('nan')
        with self.assertRaises(ValueError):
            q.normalize(unit)

    def test_rank_changes_use_exact_passages_and_keep_missing_cpu_query_limit(self):
        cpu = np.eye(12, q.DIMENSIONS)
        gpu = cpu.copy()
        # Swap two mathematical passage representations deliberately; the
        # comparison must expose this, even though every vector is unit length.
        gpu[[0, 1]] = gpu[[1, 0]]
        query = np.zeros((1, q.DIMENSIONS))
        query[0, :2] = [.8, .6]
        rows = [{"id": i, "record_id": f"record-{i}", "passage_id": f"passage-{i}",
                 "ordinal": 0, "text_sha256": str(i)} for i in range(12)]
        archived = {"query_id": "fixed", "request": {"matching": "description"}, "response": {"items": [
            {"record_id": f"record-{i}", "passage": {"passage_id": f"passage-{i}"},
             "match_basis": [{"channel": "description", "cosine_similarity": float(query[0, i])}]}
            for i in range(10)]}}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'query-results.jsonl').write_text(json.dumps(archived) + '\n')
            (root / 'mathematical-retrieval-assessment.json').write_text(json.dumps({"assessments": [
                {"query_id": "fixed", "intended_target_rank": 1, "important_context": "actual hypotheses"}]}))
            report, _ = q.compare(rows, cpu, gpu, query, [{"id": "fixed"}], root)
        self.assertEqual([v["id"] for v in report["screening_cosine_below_0_99"]], [0, 1])
        result = report["queries"][0]
        self.assertEqual(result["exact_retained_target_id"], 0)
        self.assertEqual(result["exact_retained_target_rank"], 2)
        self.assertAlmostEqual(result["archived_top10_comparison"][0]["total_score_change"], -.2)
        self.assertIn("No retained CPU query vectors", report["limits"][0])

    def test_adjacent_context_does_not_cross_a_source_revision(self):
        rows = [{"id": 1, "record_id": "a", "ordinal": 5}, {"id": 2, "record_id": "a", "ordinal": 6},
                {"id": 3, "record_id": "b", "ordinal": 6}, {"id": 4, "record_id": "a", "ordinal": 7}]
        self.assertEqual([row["id"] for row in q.source_neighbors(rows, 0)], [1, 2])


if __name__ == '__main__':
    unittest.main()
