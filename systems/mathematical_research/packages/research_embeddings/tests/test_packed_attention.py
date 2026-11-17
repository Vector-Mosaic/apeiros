"""Packed-input structure, without loading tensors, weights or a GPU.

These tests establish token/boundary custody. Real kernel and score equivalence
remain part of the separate staging numerical qualification.
"""
from __future__ import annotations

import builtins
from copy import deepcopy
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from systems.mathematical_research.packages.research_embeddings import packed_attention as p


class PackedLayoutTests(unittest.TestCase):
    def test_unequal_sequences_preserve_tokens_order_boundaries_and_final_indices(self):
        # Deliberately not length-sorted: ordering belongs to the caller.
        encoded = {"input_ids": [[10, 11, 12, 13, 14], [20], [30, 31, 32]],
                   "attention_mask": [[1] * 5, [1], [1] * 3]}
        layout = p.pack_layout(encoded)
        self.assertEqual(layout["input_ids"], [10, 11, 12, 13, 14, 20, 30, 31, 32])
        self.assertEqual(layout["position_ids"], [0, 1, 2, 3, 4, 0, 0, 1, 2])
        self.assertEqual(layout["cu_seqlens"], [0, 5, 6, 9])
        self.assertEqual(layout["last_indices"], [4, 5, 8])
        self.assertEqual(layout["lengths"], [5, 1, 3])
        self.assertEqual(layout["max_length"], 5)
        self.assertEqual([layout["input_ids"][i] for i in layout["last_indices"]], [14, 20, 32])

    def test_each_boundary_reconstructs_only_its_original_sequence(self):
        encoded = {"input_ids": [[0], [8, 8, 0], [4, 5]],
                   "attention_mask": [[1], [1, 1, 1], [1, 1]]}
        layout = p.pack_layout(encoded)
        for index, row in enumerate(encoded["input_ids"]):
            start, end = layout["cu_seqlens"][index:index + 2]
            self.assertEqual(layout["input_ids"][start:end], row)
            self.assertEqual(layout["position_ids"][start:end], list(range(len(row))))
            self.assertEqual(layout["last_indices"][index], end - 1)
        self.assertEqual(layout["cu_seqlens"][-1], len(layout["input_ids"]))

    def test_packing_does_not_mutate_the_tokenizer_output(self):
        encoded = {"input_ids": [[100, 101], [200]], "attention_mask": [[1, 1], [1]]}
        original = deepcopy(encoded)
        layout = p.pack_layout(encoded)
        self.assertEqual(encoded, original)
        layout["input_ids"][0] = 999
        self.assertEqual(encoded, original)

    def test_single_maximum_length_input_is_complete_and_not_truncated(self):
        row = list(range(32768))
        layout = p.pack_layout({"input_ids": [row], "attention_mask": [[1] * len(row)]})
        self.assertEqual(layout["input_ids"], row)
        self.assertEqual(layout["position_ids"], list(range(len(row))))
        self.assertEqual(layout["cu_seqlens"], [0, 32768])
        self.assertEqual(layout["last_indices"], [32767])
        self.assertEqual(layout["lengths"], [32768])
        self.assertEqual(layout["max_length"], 32768)

    def test_empty_sequences_and_missing_boundaries_are_rejected(self):
        for encoded in ({}, {"input_ids": [], "attention_mask": []},
                        {"input_ids": [[]], "attention_mask": [[]]},
                        {"input_ids": [[1], []], "attention_mask": [[1], []]}):
            with self.subTest(encoded=encoded), self.assertRaises(ValueError):
                p.pack_layout(encoded)

    def test_mismatched_and_padded_masks_are_rejected(self):
        invalid = [
            {"input_ids": [[1, 2]], "attention_mask": [[1]]},
            {"input_ids": [[1]], "attention_mask": [[1, 1]]},
            {"input_ids": [[1], [2]], "attention_mask": [[1]]},
            {"input_ids": [[1]], "attention_mask": [[1], [1]]},
            {"input_ids": [[0, 2]], "attention_mask": [[0, 1]]},
            {"input_ids": [[1, 0]], "attention_mask": [[1, 0]]},
            {"input_ids": [[1, 2, 3]], "attention_mask": [[1, 0, 1]]},
            {"input_ids": [[1]], "attention_mask": [[2]]},
        ]
        for encoded in invalid:
            with self.subTest(encoded=encoded), self.assertRaises(ValueError):
                p.pack_layout(encoded)

    def test_invalid_token_id_values_are_rejected(self):
        for token in (-1, True, 1.0, "1"):
            with self.subTest(token=token), self.assertRaises(ValueError):
                p.pack_layout({"input_ids": [[token]], "attention_mask": [[1]]})

    def test_import_and_layout_do_not_import_tensor_or_model_libraries(self):
        real_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name.split(".", 1)[0] in ("torch", "transformers"):
                raise AssertionError("Packed layout imported a numerical dependency")
            return real_import(name, *args, **kwargs)

        name = "rh_packed_attention_import_fixture"
        path = Path(__file__).parents[1] / "packed_attention.py"
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {name: module}), patch.object(builtins, "__import__", guarded_import):
            spec.loader.exec_module(module)
            layout = module.pack_layout({"input_ids": [[7]], "attention_mask": [[1]]})
        self.assertEqual(layout["input_ids"], [7])
        self.assertEqual(layout["last_indices"], [0])


class ShapeTensor:
    """Only shape/custody operations; supplies no pretend numerical result."""

    def __init__(self, shape, dtype="bf16", device="cuda:0"):
        self.shape, self.dtype, self.device = tuple(shape), dtype, device
        self.ndim = len(self.shape)

    def __getitem__(self, index):
        if index != 0:
            raise AssertionError("Unexpected tensor slice in adapter fixture")
        return ShapeTensor(self.shape[1:], self.dtype, self.device)

    def transpose(self, left, right):
        shape = list(self.shape)
        shape[left], shape[right] = shape[right], shape[left]
        return ShapeTensor(shape, self.dtype, self.device)

    def contiguous(self):
        return self

    def unsqueeze(self, axis):
        shape = list(self.shape)
        shape.insert(axis, 1)
        return ShapeTensor(shape, self.dtype, self.device)


class PackedAttentionAdapterTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def kernel(*args, **kwargs):
            self.calls.append((args, kwargs))
            return ShapeTensor(args[0].shape)

        torch = ModuleType("torch")
        torch.device, torch.bfloat16, torch.int32 = lambda name: name, "bf16", "int32"
        varlen = ModuleType("torch.nn.attention.varlen")
        varlen.varlen_attn = kernel
        self.varlen = varlen
        self.imports = {"torch": torch, "torch.nn": ModuleType("torch.nn"),
                        "torch.nn.attention": ModuleType("torch.nn.attention"),
                        "torch.nn.attention.varlen": varlen}
        self.query = ShapeTensor((1, 32, 9, 128))
        self.key = ShapeTensor((1, 8, 9, 128))
        self.value = ShapeTensor((1, 8, 9, 128))
        self.boundaries = ShapeTensor((4,), "int32")
        self.options = {"scaling": 128 ** -0.5, "rh_cu_seqlens": self.boundaries,
                        "rh_max_seqlen": 5, "rh_total_tokens": 9}

    def invoke(self, *, module=None, attention_mask=None, query=None, **overrides):
        with patch.dict(sys.modules, self.imports):
            return p.attention_forward(module or SimpleNamespace(training=False),
                self.query if query is None else query, self.key, self.value,
                attention_mask, **{**self.options, **overrides})

    def test_native_kv_heads_and_same_document_boundaries_reach_causal_kernel(self):
        output, weights = self.invoke()
        self.assertEqual(output.shape, (1, 9, 32, 128))
        self.assertIsNone(weights)
        self.assertEqual(len(self.calls), 1)
        args, kwargs = self.calls[0]
        self.assertEqual([tensor.shape for tensor in args[:3]], [(9, 32, 128), (9, 8, 128), (9, 8, 128)])
        self.assertIs(args[3], self.boundaries)
        self.assertIs(args[4], self.boundaries)
        self.assertEqual(args[5:], (5, 5))
        self.assertEqual(kwargs, {"scale": 128 ** -0.5, "window_size": (-1, 0)})

    def test_incompatible_attention_modes_fail_before_kernel(self):
        invalid = ({"module": SimpleNamespace(training=True)}, {"dropout": 0.1},
                   {"sliding_window": 64}, {"attention_mask": object()},
                   {"use_cache": True}, {"rh_cu_seqlens": None},
                   {"rh_max_seqlen": None}, {"rh_total_tokens": None})
        for options in invalid:
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.invoke(**options)
        self.assertEqual(self.calls, [])

    def test_wrong_device_dtype_or_grouped_query_shape_fails_before_kernel(self):
        invalid = (ShapeTensor((1, 32, 9, 128), device="cpu"),
                   ShapeTensor((1, 32, 9, 128), dtype="fp32"),
                   ShapeTensor((2, 32, 9, 128)), ShapeTensor((1, 32, 8, 128)),
                   ShapeTensor((1, 30, 9, 128)), ShapeTensor((1, 32, 9, 64)))
        for query in invalid:
            with self.subTest(shape=query.shape, dtype=query.dtype, device=query.device), self.assertRaises(ValueError):
                self.invoke(query=query)
        self.assertEqual(self.calls, [])

    def test_kernel_failure_is_not_replaced_with_another_attention_path(self):
        failure = RuntimeError("fixture kernel unavailable")
        with patch.object(self.varlen, "varlen_attn", side_effect=failure) as kernel:
            with self.assertRaises(RuntimeError) as caught:
                self.invoke()
        self.assertIs(caught.exception, failure)
        kernel.assert_called_once()
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
