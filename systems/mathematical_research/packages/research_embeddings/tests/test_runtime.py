from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import unittest
import tempfile
from unittest.mock import patch

from systems.mathematical_research.packages.research_embeddings import runtime as r


class FakeBackend:
    loaded = False

    def __init__(self):
        self.calls = []

    def embed(self, texts):
        self.calls.append(texts)
        self.loaded = True
        return [[1.0] + [0.0] * (r.DIMENSIONS - 1) for _ in texts], [10] * len(texts)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeBackend()
        self.runtime = r.Runtime(Path('/not-a-model'), self.backend)

    def test_math_bytes_survive_distinct_query_and_document_instructions(self):
        text = '  For every n: \\sum_{k=0}^{n} a_k x^k ≥ 0; only x∈ℝ.\n'
        for kind in ('query', 'document'):
            result = self.runtime.handle({'id':kind, 'operation':'embed', 'kind':kind, 'texts':[text]})
            self.assertEqual(result['status'], 'ok')
            self.assertEqual(result['id'], kind)
            self.assertEqual(result['truncated'], [False])
            self.assertTrue(self.backend.calls[-1][0].endswith('\nQuery:' + text))
        self.assertNotEqual(self.backend.calls[0][0], self.backend.calls[1][0])

    def test_recipe_mismatch_prevents_inference(self):
        for expected in ({'recipe_id':'wrong'}, {'recipe':{}}, {'dimensions':17}):
            result = self.runtime.handle({'operation':'embed', 'kind':'query', 'texts':['positive kernel'], **expected})
            self.assertEqual(result['status'], 'error')
        self.assertEqual(self.backend.calls, [])

    def test_description_reports_expected_and_actual_without_loading(self):
        result = self.runtime.handle({'operation':'describe'})
        self.assertEqual(result['recipe_id'], r.recipe_id(result['recipe']))
        self.assertEqual(result['dimensions'], 4096)
        self.assertFalse(result['model_loaded'])
        self.assertEqual(set(result['installed_libraries']), set(r.DEPENDENCIES))
        self.assertEqual(self.backend.calls, [])

    def test_nonfinite_wrong_dimension_and_unnormalized_outputs_are_rejected(self):
        for vector in ([1.0], [float('nan')] * r.DIMENSIONS, [2.0] + [0.0] * (r.DIMENSIONS - 1)):
            with patch.object(self.backend, 'embed', return_value=([vector], [2])):
                result = self.runtime.handle({'operation':'embed','kind':'query','texts':['secret query']})
            self.assertEqual(result['error']['code'], 'invalid_vectors')

    def test_library_exception_cannot_reflect_private_input(self):
        with patch.object(self.backend, 'embed', side_effect=RuntimeError('secret query tokens')):
            result = self.runtime.handle({'operation':'embed','kind':'query','texts':['secret query tokens']})
        self.assertEqual(result['error']['code'], 'inference_failed')
        self.assertNotIn('secret query', json.dumps(result))
        self.assertEqual(self.backend.calls, [])

    def test_bad_request_does_not_desynchronize_stream(self):
        source = io.StringIO('not-json\n{"operation":"describe","id":NaN}\n{"operation":"describe","id":"good"}\n')
        target = io.StringIO()
        r.serve(self.runtime, source, target)
        lines = [json.loads(line) for line in target.getvalue().splitlines()]
        self.assertEqual([line['status'] for line in lines], ['error','error','ok'])
        self.assertEqual(lines[-1]['id'], 'good')

    def test_invalid_inputs_never_reach_model(self):
        for texts in ([], [''], ['  '], ['valid', 123], 'not a list'):
            result = self.runtime.handle({'operation':'embed','kind':'document','texts':texts})
            self.assertEqual(result['error']['code'], 'invalid_texts')
        self.assertEqual(self.backend.calls, [])

    def test_oversize_input_rejected_before_tensor_inference(self):
        backend = r.LocalModel(Path('/unused'))
        backend.loaded = True
        backend.tokenizer = lambda *args, **kwargs: {'input_ids': [[1] * (r.MAX_TOKENS + 1)]}
        # No model or torch exists: rejection must happen before either is used.
        with self.assertRaises(r.EmbeddingError) as caught:
            backend.embed(['text'])
        self.assertEqual(caught.exception.code, 'input_too_long')
        self.assertEqual(caught.exception.details['token_counts'], [r.MAX_TOKENS + 1])

    def test_model_absence_cannot_trigger_download(self):
        with self.assertRaises(r.EmbeddingError) as caught:
            r.verify_model_files(Path('/missing-rh-embedding-model'))
        self.assertEqual(caught.exception.code, 'model_unavailable')

    def test_equal_size_local_model_tampering_is_detected(self):
        original = b'{"value":1}'
        pin = {'model_id':r.MODEL_ID, 'revision':r.MODEL_REVISION, 'files':[
            {'path':'config.json', 'bytes':len(original), 'sha256':hashlib.sha256(original).hexdigest()}]}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'config.json'
            target.write_bytes(original)
            with patch.object(Path, 'read_text', return_value=json.dumps(pin)):
                self.assertEqual(r.verify_model_files(root), pin)
                target.write_bytes(b'{"value":2}')
                with self.assertRaises(r.EmbeddingError) as caught:
                    r.verify_model_files(root)
            self.assertEqual(caught.exception.code, 'model_file_mismatch')

    def test_last_unmasked_pooling_and_l2_normalization(self):
        import torch
        hidden = torch.tensor([[[9., 9.], [7., 7.], [3., 4.]], [[6., 8.], [50., 0.], [50., 0.]]])
        mask = torch.tensor([[0, 1, 1], [1, 0, 0]])
        result = r.pool_and_normalize(hidden, mask, torch)
        self.assertTrue(torch.allclose(result, torch.tensor([[.6, .8], [.6, .8]])))
        with self.assertRaises(r.EmbeddingError):
            r.pool_and_normalize(torch.zeros_like(hidden), mask, torch)


if __name__ == '__main__':
    unittest.main()
