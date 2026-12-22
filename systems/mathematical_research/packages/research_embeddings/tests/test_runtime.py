from __future__ import annotations

import hashlib
import base64
import io
import json
import struct
from pathlib import Path
import unittest
import tempfile
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from systems.mathematical_research.packages.research_embeddings import runtime as r


class FakeBackend:
    loaded = False

    def __init__(self):
        self.calls = []

    def embed(self, texts):
        self.calls.append(texts)
        self.loaded = True
        return [[1.0] + [0.0] * (r.DIMENSIONS - 1) for _ in texts], [10] * len(texts)

    def prewarm(self):
        self.loaded = True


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

    def test_serving_readers_share_one_checked_query_per_wire(self):
        requests = [{'id': reader, 'operation': 'embed', 'kind': 'query',
                     'texts': ['  recurrence ∩ residue classes\n'], 'recipe_id': self.runtime.recipe_id,
                     'dimensions': r.DIMENSIONS, 'vector_encoding': encoding}
                    for encoding in r.VECTOR_ENCODINGS for reader in ('project', 'shared', 'archive')]
        source = io.StringIO(''.join(json.dumps(req) + '\n' for req in requests))
        destination = io.StringIO()
        self.backend.last_metrics = {'cuda_memory': {'peak_allocated_bytes': 123}, 'inference_seconds': .05}
        with (patch.object(r, 'LocalModel', return_value=self.backend),
              patch.object(r.sys, 'stdin', source), patch.object(r.sys, 'stdout', destination),
              patch.object(r.sys, 'argv', ['runtime.py', 'serve', '--model-dir', '/unused'])):
            self.assertEqual(r.main(), 0)
        replies = [json.loads(line) for line in destination.getvalue().splitlines()]
        self.assertEqual([reply['id'] for reply in replies], [req['id'] for req in requests])
        self.assertEqual(len(self.backend.calls), len(r.VECTOR_ENCODINGS))
        for offset in range(0, len(requests), 3):
            first, second, third = replies[offset:offset + 3]
            self.assertEqual(first['metrics']['query_embedding_reuse'], 0)
            for result in (second, third):
                self.assertEqual(result['metrics']['query_embedding_reuse'], 1)
                self.assertEqual(result['metrics']['inference_seconds'], 0)
                self.assertEqual(result['metrics']['input_tokens'], 10)
                self.assertNotIn('cuda_memory', result['metrics'])
                self.assertEqual(result, {**first, 'id': result['id'], 'metrics': result['metrics']})

    def test_query_reuse_excludes_failures_and_revalidates_each_request(self):
        runtime = r.Runtime(Path('/unused'), self.backend, reuse_queries=True)
        request = {'operation': 'embed', 'kind': 'query', 'texts': ['private query'],
                   'recipe_id': runtime.recipe_id, 'dimensions': r.DIMENSIONS}
        self.backend.loaded = True
        with patch.object(self.backend, 'embed', side_effect=[([[1.0]], [2]), ([[1.0]], [0])]):
            self.assertEqual(runtime.handle(request)['error']['code'], 'invalid_vectors')
            self.assertEqual(runtime.handle(request)['error']['code'], 'invalid_token_counts')
        original = runtime.handle(request)
        self.assertEqual(original['metrics']['query_embedding_reuse'], 0)
        for change, code in (({'recipe_id': 'other'}, 'recipe_mismatch'), ({'recipe': {}}, 'recipe_mismatch'),
                             ({'dimensions': 2}, 'dimensions_mismatch'),
                             ({'vector_encoding': 'other'}, 'unsupported_vector_encoding')):
            self.assertEqual(runtime.handle({**request, **change})['error']['code'], code)
        for response in (original, runtime.handle(request)):
            response['vectors'][0][0] = 0
            response['token_counts'][0] = 0
            cached = runtime.handle(request)
            self.assertEqual(cached['vectors'][0][0], 1)
            self.assertEqual(cached['token_counts'], [10])
        self.assertEqual(len(self.backend.calls), 1)
        self.assertNotIn('private query', repr(runtime._queries))
        for extra in ({'kind': 'document'}, {'texts': ['private query', 'other']}, {'recipe_id': None}):
            for _ in range(2):
                self.assertNotIn('query_embedding_reuse', runtime.handle({**request, **extra})['metrics'])
        self.assertEqual(len(self.backend.calls), 7)
        # Direct qualification and profiling adapters do their own numerical work.
        self.assertNotIn('query_embedding_reuse', self.runtime.handle(request)['metrics'])
        self.assertNotIn('query_embedding_reuse', self.runtime.handle(request)['metrics'])
        self.assertEqual(len(self.backend.calls), 9)

    def test_query_lru_is_exact_and_dies_with_the_runtime(self):
        runtime = r.Runtime(Path('/unused'), self.backend, reuse_queries=True)
        request = {'operation': 'embed', 'kind': 'query', 'recipe_id': runtime.recipe_id, 'dimensions': r.DIMENSIONS}
        with patch.object(r, 'QUERY_REUSE_ENTRIES', 2):
            for text, hit in [('ab', 0), ('ab ', 0), ('ab', 1), ('AB', 0), ('ab ', 0)]:
                result = runtime.handle({**request, 'texts': [text]})
                self.assertEqual(result['metrics']['query_embedding_reuse'], hit)
            self.assertEqual(len(runtime._queries), 2)
        replacement = r.Runtime(Path('/unused'), self.backend, reuse_queries=True)
        result = replacement.handle({**request, 'texts': ['ab ']})
        self.assertEqual(result['metrics']['query_embedding_reuse'], 0)

    def test_cpu_recipe_identity_is_preserved_and_cuda_is_distinct(self):
        cpu, cuda = r.recipe(), r.recipe('cuda')
        self.assertEqual(r.recipe_id(cpu), '77e9a765f68a5eb57305f393e1287b98cbe20a7c6bdc2009a19a67b234aae313')
        self.assertNotEqual(r.recipe_id(cpu), r.recipe_id(cuda))
        self.assertEqual(cuda['libraries']['torch'], '2.11.0+cu128')
        self.assertEqual(cuda['cuda_policy']['compute_capability'], [12, 0])
        for key in ('model_revision', 'query_instruction', 'document_instruction', 'format', 'pooling',
                    'normalization', 'max_tokens_including_instruction_and_special_tokens', 'truncation'):
            self.assertEqual(cpu[key], cuda[key])
        with self.assertRaises(r.EmbeddingError):
            r.recipe('auto')

    def test_cuda_description_and_wrong_recipe_do_not_initialize_device(self):
        runtime = r.Runtime(Path('/absent'), self.backend, device='cuda')
        with patch.object(r, 'configure_cuda', side_effect=AssertionError('must not initialize')):
            described = runtime.handle({'operation':'describe'})
            rejected = runtime.handle({'operation':'embed', 'kind':'query', 'texts':['x'], 'recipe_id':r.recipe_id(r.recipe())})
        self.assertEqual(described['device'], 'cuda')
        self.assertIsNone(described['loaded_device'])
        self.assertFalse(described['model_loaded'])
        self.assertEqual(rejected['error']['code'], 'recipe_mismatch')
        self.assertEqual(self.backend.calls, [])

    def test_tokenize_uses_exact_input_without_loading_model(self):
        backend = r.LocalModel(Path('/unused'))
        seen = []
        def tokenize(texts, **options):
            seen.extend(texts)
            self.assertEqual(options, {'padding':False, 'truncation':False, 'add_special_tokens':True})
            return {'input_ids': [[1, 2], [1, 2, 3]]}
        backend.tokenizer = tokenize
        runtime = r.Runtime(Path('/unused'), backend)
        with patch.object(backend, 'load', side_effect=AssertionError('must not load model')):
            result = runtime.handle({'operation':'tokenize', 'kind':'document', 'texts':['A \\forall x', 'B']})
        self.assertEqual(result['token_counts'], [2, 3])
        self.assertEqual(result['metrics']['input_tokens'], 5)
        self.assertEqual(result['metrics']['padded_tokens'], 6)
        self.assertEqual(result['truncated'], [False, False])
        self.assertTrue(seen[0].endswith('\nQuery:A \\forall x'))
        self.assertFalse(backend.loaded)

    def test_description_reports_expected_and_actual_without_loading(self):
        result = self.runtime.handle({'operation':'describe'})
        self.assertEqual(result['recipe_id'], r.recipe_id(result['recipe']))
        self.assertEqual(result['dimensions'], 4096)
        self.assertEqual(result['supported_vector_encodings'], ['json', 'f32-le-base64'])
        self.assertFalse(result['model_loaded'])
        self.assertEqual(set(result['installed_libraries']), set(r.DEPENDENCIES))
        self.assertEqual(self.backend.calls, [])

    def test_prewarm_loads_exact_model_without_synthetic_text_or_vector(self):
        request = {'id':'warm', 'operation':'prewarm', 'recipe_id':self.runtime.recipe_id,
                   'dimensions':r.DIMENSIONS}
        result = self.runtime.handle(request)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['prewarm_state'], 'warm')
        self.assertIs(result['model_loaded'], True)
        self.assertEqual(result['recipe_id'], self.runtime.recipe_id)
        self.assertEqual(self.backend.calls, [])
        for field in ('vectors', 'vectors_base64', 'token_counts', 'truncated'):
            self.assertNotIn(field, result)
        self.assertEqual(self.runtime.handle(request)['prewarm_state'], 'warm')

    def test_prewarm_refuses_wrong_recipe_unbound_or_text_requests_before_load(self):
        bound = {'operation':'prewarm', 'recipe_id':self.runtime.recipe_id, 'dimensions':r.DIMENSIONS}
        for request in ({'operation':'prewarm'}, {**bound,'recipe_id':'wrong'},
                        {**bound,'dimensions':1}, {**bound,'texts':['synthetic']},
                        {**bound,'kind':'query'}, {**bound,'command':'arbitrary'}):
            with patch.object(self.backend, 'prewarm', side_effect=AssertionError('must not load')):
                result = self.runtime.handle(request)
            self.assertEqual(result['status'], 'error')
            self.assertNotEqual(result['error']['code'], 'inference_failed')
        self.assertFalse(self.backend.loaded)

    def test_nonfinite_wrong_dimension_and_unnormalized_outputs_are_rejected(self):
        for vector in ([1.0], [float('nan')] * r.DIMENSIONS, [2.0] + [0.0] * (r.DIMENSIONS - 1)):
            for encoding in r.VECTOR_ENCODINGS:
                with patch.object(self.backend, 'embed', return_value=([vector], [2])):
                    result = self.runtime.handle({'operation':'embed','kind':'query','texts':['secret query'], 'vector_encoding':encoding})
                self.assertEqual(result['error']['code'], 'invalid_vectors')

    def test_encoding_is_explicit_and_unsupported_choice_precedes_inference(self):
        for encoding in ('float64', '', None, 5):
            result = self.runtime.handle({'operation':'embed', 'kind':'query', 'texts':['x'], 'vector_encoding':encoding})
            self.assertEqual(result['error']['code'], 'unsupported_vector_encoding')
        self.assertEqual(self.backend.calls, [])
        request = {'operation':'embed', 'kind':'query', 'texts':['x']}
        default = self.runtime.handle(request)
        explicit = self.runtime.handle({**request, 'vector_encoding':'json'})
        compact = self.runtime.handle({**request, 'vector_encoding':'f32-le-base64'})
        self.assertEqual(default['vectors'], explicit['vectors'])
        self.assertEqual(default['vector_encoding'], 'json')
        self.assertNotIn('vectors_base64', default)
        self.assertNotIn('vectors', compact)
        self.assertEqual(compact['vector_count'], 1)
        self.assertEqual(compact['vector_bytes'], r.DIMENSIONS * 4)
        self.assertEqual(base64.b64decode(compact['vectors_base64'], validate=True), struct.pack('<4096f', *default['vectors'][0]))
        for key in ('recipe_id', 'model_revision', 'dimensions', 'token_counts', 'truncated'):
            self.assertEqual(default[key], compact[key])
        self.assertGreaterEqual(compact['metrics']['serialization_seconds'], 0)

    def test_compact_cpu_tensor_preserves_all_f32_bits_without_boxing(self):
        import torch
        # Unit-length rows with signed zero, minimum subnormal, largest
        # subnormal, minimum normal and a representable small finite component.
        bits = [0x3f800000, 0x80000000, 1, 0x80000001, 0x007fffff, 0x00800000, 0x33800000]
        row = struct.unpack('<7f', struct.pack('<7I', *bits))
        vectors = torch.tensor([row, tuple(-x for x in row)], dtype=torch.float32)
        array_result = r.serialize_vectors(vectors, 2, len(bits), 'json')
        with patch.object(torch.Tensor, 'tolist', side_effect=AssertionError('compact must not box floats')):
            compact = r.serialize_vectors(vectors, 2, len(bits), 'f32-le-base64')
        raw = base64.b64decode(compact['vectors_base64'], validate=True)
        expected = b''.join(struct.pack('<7f', *v) for v in array_result['vectors'])
        self.assertEqual(raw, expected)
        self.assertEqual(raw[:len(bits)*4], struct.pack('<7I', *bits))
        self.assertEqual(compact['vector_bytes'], len(raw))
        self.assertEqual(compact['vector_count'], 2)
        # Noncontiguous CPU tensors still encode logical row order.
        transpose = torch.tensor([[1., 0.], [0., 1.]], dtype=torch.float32).t()
        self.assertFalse(transpose.is_contiguous())
        result = r.serialize_vectors(transpose, 2, 2, 'f32-le-base64')
        self.assertEqual(base64.b64decode(result['vectors_base64']), struct.pack('<4f', 1., 0., 0., 1.))

    def test_compact_cpu_tensor_rejects_invalid_layout_and_values(self):
        import torch
        for vectors, count, dimensions in (
            (torch.tensor([[1., 0.]], dtype=torch.float64), 1, 2),
            (torch.tensor([[1., 0.]]), 2, 2),
            (torch.tensor([[1., 0.]]), 1, 3),
            (torch.tensor([[float('inf'), 0.]]), 1, 2),
            (torch.tensor([[float('nan'), 0.]]), 1, 2),
            (torch.tensor([[0., 0.]]), 1, 2),
            (torch.tensor([[2., 0.]]), 1, 2),
        ):
            with self.subTest(count=count, dimensions=dimensions, dtype=vectors.dtype):
                with self.assertRaises(r.EmbeddingError) as caught:
                    r.serialize_vectors(vectors, count, dimensions, 'f32-le-base64')
                self.assertEqual(caught.exception.code, 'invalid_vectors')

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


class CausalPrefixTests(unittest.TestCase):
    def test_full_decoder_preserves_positions_valid_states_and_last_pool(self):
        import torch
        from transformers import Qwen3Config, Qwen3Model

        # Exercise the actual pinned mask dispatch, RoPE, grouped heads and
        # residuals in an offline, tiny randomly initialized full decoder.
        config = Qwen3Config(vocab_size=64, hidden_size=32, intermediate_size=48,
                             num_hidden_layers=3, num_attention_heads=4, num_key_value_heads=2,
                             head_dim=8, pad_token_id=0, attn_implementation="sdpa")
        with torch.random.fork_rng(devices=[]), torch.inference_mode():
            torch.manual_seed(109)
            model = Qwen3Model(config).eval()
            self.assertEqual(model.config._attn_implementation, "sdpa")
            self.assertEqual(model.config.layer_types, ["full_attention"] * 3)
            # Nonzero placeholders and a real zero token test mask-based layout.
            ids = torch.tensor([[1, 2, 3, 4, 5], [42, 43, 44, 45, 9],
                                [58, 59, 6, 0, 8], [26, 27, 28, 3, 4]])
            lengths = [5, 1, 3, 2]
            mask = torch.tensor([[0] * (5 - n) + [1] * n for n in lengths])
            source = {"input_ids": ids, "attention_mask": mask}
            reference = model(**source, use_cache=False).last_hidden_state
            layout, visible = r.causal_prefix_layout(source, lengths, torch)
            actual = model(**layout, use_cache=False).last_hidden_state
            for row, n in enumerate(lengths):
                self.assertEqual(layout["position_ids"][row, :n].tolist(), list(range(5 - n, 5)))
                self.assertEqual(visible[row].tolist(), [1] * n + [0] * (5 - n))
                torch.testing.assert_close(actual[row, :n], reference[row, -n:], atol=2e-5, rtol=2e-5)
            torch.testing.assert_close(r.pool_and_normalize(actual, visible, torch),
                                       r.pool_and_normalize(reference, mask, torch))

    def test_ambiguous_layouts_are_rejected(self):
        import torch
        ids = torch.ones((2, 3), dtype=torch.long)
        for lengths, second in [([3, 2], [1, 0, 1]), ([3, 2], [1, 1, 0]), ([3, 2], [0, 0, 1]),
                                ([3, 0], [0, 0, 0]), ([2, 1], [0, 0, 1]), ([3], [1, 1, 1])]:
            with self.subTest(lengths=lengths, second=second), self.assertRaises(r.EmbeddingError):
                r.causal_prefix_layout({"input_ids": ids, "attention_mask": torch.tensor([[1]*3, second])},
                                       lengths, torch)


class CudaBoundaryTests(unittest.TestCase):
    def fake_torch(self):
        cuda_backend = SimpleNamespace(
            matmul=SimpleNamespace(fp32_precision='tf32', allow_bf16_reduced_precision_reduction=True),
            allow_fp16_bf16_reduction_math_sdp=Mock(),
            fp16_bf16_reduction_math_sdp_allowed=Mock(return_value=False),
        )
        cuda = SimpleNamespace(is_available=Mock(return_value=True), set_device=Mock(),
            get_device_capability=Mock(return_value=(12, 0)), is_bf16_supported=Mock(return_value=True),
            get_device_properties=Mock(return_value=SimpleNamespace(name='test CUDA device', total_memory=96000)),
            get_arch_list=Mock(return_value=['sm_120']), synchronize=Mock(), reset_peak_memory_stats=Mock(),
            mem_get_info=Mock(return_value=(60000, 96000)), memory_allocated=Mock(return_value=16000),
            memory_reserved=Mock(return_value=18000), max_memory_allocated=Mock(return_value=20000), empty_cache=Mock())
        return SimpleNamespace(version=SimpleNamespace(cuda='12.8'), cuda=cuda,
                               backends=SimpleNamespace(cuda=cuda_backend), inference_mode=nullcontext, device=lambda x:x,
                               bfloat16='bf16')

    def test_cuda_unavailability_or_architecture_mismatch_is_not_cpu_fallback(self):
        torch = self.fake_torch()
        torch.cuda.is_available.return_value = False
        with self.assertRaises(r.EmbeddingError) as caught:
            r.configure_cuda(torch)
        self.assertEqual(caught.exception.code, 'cuda_unavailable')
        torch.cuda.set_device.assert_not_called()
        torch.cuda.is_available.return_value = True
        torch.cuda.get_device_capability.return_value = (10, 0)
        with self.assertRaises(r.EmbeddingError) as caught:
            r.configure_cuda(torch)
        self.assertEqual(caught.exception.code, 'cuda_device_mismatch')

    def test_cuda_runtime_and_native_bf16_are_required(self):
        torch = self.fake_torch()
        torch.version.cuda = '13.0'
        with self.assertRaises(r.EmbeddingError) as caught:
            r.configure_cuda(torch)
        self.assertEqual(caught.exception.code, 'cuda_runtime_mismatch')
        torch.cuda.is_available.assert_not_called()
        torch.version.cuda = '12.8'
        torch.cuda.is_bf16_supported.return_value = False
        with self.assertRaises(r.EmbeddingError) as caught:
            r.configure_cuda(torch)
        self.assertEqual(caught.exception.code, 'cuda_dtype_unavailable')

    def test_precision_is_applied_read_back_and_checked_for_drift(self):
        torch = self.fake_torch()
        observed = r.configure_cuda(torch)
        self.assertEqual(observed['compute_capability'], [12, 0])
        self.assertEqual(torch.backends.cuda.matmul.fp32_precision, 'ieee')
        self.assertFalse(torch.backends.cuda.matmul.allow_bf16_reduced_precision_reduction)
        torch.backends.cuda.allow_fp16_bf16_reduction_math_sdp.assert_called_once_with(False)
        torch.backends.cuda.matmul.fp32_precision = 'tf32'
        with self.assertRaises(r.EmbeddingError) as caught:
            r.verify_cuda_precision(torch)
        self.assertEqual(caught.exception.code, 'cuda_precision_mismatch')

    def test_cuda_inference_moves_every_input_and_keeps_gpu_output(self):
        torch = self.fake_torch()
        backend = r.LocalModel(Path('/unused'), 'cuda')
        backend.torch = torch
        tokens = {name:Mock() for name in ('input_ids', 'attention_mask')}
        moved = {name:object() for name in tokens}
        for name, token in tokens.items():
            token.to.return_value = moved[name]
        backend.tokenizer = SimpleNamespace(pad=Mock(return_value=tokens))
        backend.model = Mock(return_value=SimpleNamespace(last_hidden_state=SimpleNamespace(device='cuda:0', dtype='bf16')))
        vectors = Mock()
        with patch('torch.nn.attention.sdpa_kernel', return_value=nullcontext()) as kernels, patch.object(r, 'pool_and_normalize', return_value=vectors):
            self.assertIs(backend.infer({'input_ids':[[1]]}), vectors.cpu.return_value)
        vectors.cpu.return_value.tolist.assert_not_called()
        for token in tokens.values():
            token.to.assert_called_once_with('cuda:0')
        backend.model.assert_called_once_with(**moved, use_cache=False)
        self.assertEqual(len(kernels.call_args.args[0]), 4)
        torch.cuda.synchronize.assert_called_once_with(0)

    def test_cuda_oom_is_bounded_sanitized_and_does_not_retry(self):
        class OOM(Exception):
            pass
        torch = self.fake_torch()
        torch.cuda.OutOfMemoryError = OOM
        r.configure_cuda(torch)
        backend = r.LocalModel(Path('/unused'), 'cuda')
        backend.torch = torch
        backend.loaded = True
        backend.encode = Mock(return_value=({}, [5, 7]))
        backend.infer = Mock(side_effect=OOM('private mathematical input'))
        runtime = r.Runtime(Path('/unused'), backend, 'cuda')
        result = runtime.handle({'operation':'embed', 'kind':'document', 'texts':['A', 'B']})
        self.assertEqual(result['error']['code'], 'cuda_out_of_memory')
        self.assertEqual(result['error']['phase'], 'inference')
        self.assertTrue(result['error']['retryable'])
        self.assertEqual(result['error']['token_counts'], [5, 7])
        self.assertEqual(result['error']['padded_tokens'], 14)
        self.assertNotIn('private mathematical', json.dumps(result))
        self.assertNotIn('vectors', result)
        backend.infer.assert_called_once()
        self.assertEqual(backend.device, 'cuda')
        torch.cuda.empty_cache.assert_called_once()

    def test_success_releases_idle_buffers_after_forward_but_keeps_cpu_output_and_model(self):
        torch = self.fake_torch()
        r.configure_cuda(torch)
        state = {'reserved': 62000, 'forward_active': False}
        events = []
        torch.cuda.memory_reserved.side_effect = lambda _: state['reserved']
        torch.cuda.mem_get_info.side_effect = lambda _: (96000 - state['reserved'], 96000)
        torch.cuda.synchronize.side_effect = lambda _: events.append('synchronize')
        def release():
            self.assertFalse(state['forward_active'])
            events.append('release')
            state['reserved'] = 16000
        torch.cuda.empty_cache.side_effect = release
        backend = r.LocalModel(Path('/unused'), 'cuda')
        backend.torch, backend.loaded, backend.model = torch, True, object()
        original_model = backend.model
        backend.encode = Mock(return_value=({}, [5]))
        output = [[1.0] + [0.0] * (r.DIMENSIONS - 1)]
        def infer(encoded):
            state['forward_active'] = True
            try:
                return output
            finally:
                state['forward_active'] = False
                events.append('forward_return')
        backend.infer = Mock(side_effect=infer)
        with patch.object(r.sys, 'stderr') as log:
            vectors, counts = backend.embed(['private input'])
        self.assertIs(vectors, output)
        self.assertEqual(counts, [5])
        self.assertIs(backend.model, original_model)
        self.assertTrue(backend.loaded)
        self.assertEqual(events[-3:], ['forward_return', 'synchronize', 'release'])
        torch.cuda.empty_cache.assert_called_once()
        self.assertEqual(backend.last_metrics['cuda_memory']['reserved_bytes'], 16000)
        self.assertEqual(backend.last_metrics['cuda_memory']['allocated_bytes'], 16000)
        self.assertEqual(backend.last_metrics['cuda_memory']['peak_allocated_bytes'], 20000)
        event = json.loads(log.write.call_args.args[0])
        self.assertEqual(event['released_reserved_bytes'], 46000)
        self.assertNotIn('private input', json.dumps(event))

    def test_prewarm_releases_allocator_cache_without_unloading_either_model_or_fit(self):
        torch = self.fake_torch()
        r.configure_cuda(torch)
        state = {'reserved': 62000}
        torch.cuda.memory_reserved.side_effect = lambda _: state['reserved']
        torch.cuda.empty_cache.side_effect = lambda: state.update(reserved=16000)
        embedding = r.LocalModel(Path('/unused'), 'cuda')
        reranker = r.LocalReranker(Path('/unused'), 'cuda')
        for backend in (embedding, reranker):
            backend.torch, backend.loaded, backend.model = torch, True, object()
        models = (embedding.model, reranker.model)
        fit = reranker.batch_fit = r.RerankBatchFit(100)
        fit.observe(4, 10, 10000, succeeded=False)
        runtime = r.Runtime(Path('/unused'), embedding, 'cuda', reranker_backend=reranker)
        request = {'operation':'prewarm', 'recipe_id':runtime.recipe_id, 'dimensions':r.DIMENSIONS,
                   'reranker_recipe_id':runtime.reranker_recipe_id}
        with patch.object(r.sys, 'stderr'):
            first = runtime.handle(request)
            state['reserved'] = 32000
            second = runtime.handle(request)
        self.assertEqual(first['status'], 'ok')
        self.assertEqual(second['prewarm_state'], 'warm')
        self.assertTrue(second['all_models_loaded'])
        self.assertIs(embedding.model, models[0])
        self.assertIs(reranker.model, models[1])
        self.assertIs(reranker.batch_fit, fit)
        self.assertIsNotNone(fit.failed_load)
        self.assertEqual(torch.cuda.empty_cache.call_count, 4)
        self.assertEqual(second['reranker_metrics']['cuda_memory']['reserved_bytes'], 16000)

    def test_allocator_release_failure_is_sanitized_and_never_reported_as_success(self):
        torch = self.fake_torch()
        r.configure_cuda(torch)
        torch.cuda.empty_cache.side_effect = RuntimeError('private mathematical material')
        backend = r.LocalModel(Path('/unused'), 'cuda')
        backend.torch, backend.loaded, backend.model = torch, True, object()
        model = backend.model
        backend.encode = Mock(return_value=({}, [5]))
        backend.infer = Mock(return_value=[[1.0] + [0.0] * (r.DIMENSIONS - 1)])
        # Model-library OOM remains distinct from this operational cleanup failure.
        torch.cuda.OutOfMemoryError = type('OOM', (Exception,), {})
        runtime = r.Runtime(Path('/unused'), backend, 'cuda')
        with patch.object(r.sys, 'stderr') as log:
            result = runtime.handle({'operation':'embed', 'kind':'query', 'texts':['private query']})
        self.assertEqual(result['error']['code'], 'cuda_allocator_release_failed')
        self.assertEqual(result['status'], 'error')
        self.assertNotIn('vectors', result)
        self.assertNotIn('private', json.dumps(result))
        self.assertNotIn('private', log.write.call_args.args[0])
        self.assertIs(backend.model, model)
        self.assertTrue(backend.loaded)
        backend.infer.assert_called_once()
        torch.cuda.empty_cache.assert_called_once()

    def test_cpu_requests_do_not_touch_cuda_allocator(self):
        backend = r.LocalModel(Path('/unused'), 'cpu')
        backend.torch, backend.loaded = self.fake_torch(), True
        backend.encode = Mock(return_value=({}, [5]))
        backend.infer = Mock(return_value=[[1.0] + [0.0] * (r.DIMENSIONS - 1)])
        backend.prewarm()
        backend.embed(['input'])
        backend.torch.cuda.empty_cache.assert_not_called()


if __name__ == '__main__':
    unittest.main()
