"""Canonical-byte parity for fast ordinary-container normalization."""
from __future__ import annotations

import json
import sys
import unittest
from collections import UserDict
from dataclasses import asdict, dataclass, is_dataclass
from enum import Enum, IntEnum, StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Mapping
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import json_support  # noqa: E402


def _prior_normalize(value):
    """Frozen normalization order before the exact-container dispatch."""
    if value is None or type(value) in (str, int, float, bool):
        return value
    if isinstance(value, Enum):
        return _prior_normalize(value.value)
    if isinstance(value, Mapping):
        return {str(key): _prior_normalize(item) for key, item in value.items()}
    if is_dataclass(value) and not isinstance(value, type):
        return _prior_normalize(asdict(value))
    if isinstance(value, (list, tuple)):
        return [_prior_normalize(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(
            [_prior_normalize(item) for item in value],
            key=lambda item: json.dumps(item, ensure_ascii=False, allow_nan=False,
                                        sort_keys=True, separators=(",", ":")),
        )
    return value


def _prior_bytes(value):
    return json.dumps(_prior_normalize(value), ensure_ascii=False, allow_nan=False,
                      sort_keys=True, separators=(",", ":")).encode("utf-8")


class JsonNormalizationTests(unittest.TestCase):
    def test_builtin_containers_bypass_domain_dispatch_without_aliasing(self):
        value = {True: [None, False, 2 ** 80, -0.0, ("Σ", {7: "é"})]}
        expected = {"True": [None, False, 2 ** 80, -0.0, ["Σ", {"7": "é"}]]}
        # These objects are intentionally not types. Entering either generic
        # isinstance route for an ordinary JSON container would raise TypeError.
        with mock.patch.object(json_support, "Enum", object()), \
             mock.patch.object(json_support, "Mapping", object()), \
             mock.patch.object(json_support, "is_dataclass", side_effect=AssertionError):
            actual = json_support.json_compatible(value)
        self.assertEqual(actual, expected)
        self.assertIsNot(actual, value)
        self.assertIsNot(actual["True"], value[True])
        self.assertEqual(json_support.canonical_json_bytes(value), _prior_bytes(value))

    def test_nested_domain_values_and_container_subclasses_keep_prior_bytes(self):
        class Label(StrEnum):
            TEXT = "Straße Σ"

        class Number(IntEnum):
            ONE = 1

        class Domain(Enum):
            PAIR = ("α", 10)

        @dataclass
        class Record:
            label: object
            members: object

        @dataclass
        class TaggedInt(int):
            tag: int

        class DictSubclass(dict):
            def items(self):
                return (("from-items", Label.TEXT),)

        class ListSubclass(list):
            def __iter__(self):
                return iter((Number.ONE, Domain.PAIR))

        class TupleSubclass(tuple):
            pass

        values = [
            {True: Label.TEXT, "sequence": [Domain.PAIR, Number.ONE, TaggedInt(7)]},
            Record(Label.TEXT, frozenset({2, 10})),
            MappingProxyType({7: (Record("β", {"α", "γ"}),)}),
            UserDict({False: {"nested": [Label.TEXT, Domain.PAIR]}}),
            DictSubclass(ignored="input"), ListSubclass(["ignored"]),
            TupleSubclass((Label.TEXT, MappingProxyType({True: Number.ONE}))),
            {1: "earlier", "1": "later"}, {"1": "earlier", 1: "later"},
            [None, True, False, -0.0, 1.25, 2 ** 100, "\0\"\\😀"],
        ]
        for value in values:
            with self.subTest(value_type=type(value).__name__):
                self.assertEqual(json_support.canonical_json_bytes(value), _prior_bytes(value))

    def test_invalid_nested_values_keep_encoding_failures(self):
        for invalid in (float("nan"), float("inf"), float("-inf"), "\ud800", object()):
            for value in (invalid, {"nested": [invalid]}, (MappingProxyType({"v": invalid}),)):
                with self.subTest(value_type=type(invalid).__name__):
                    try:
                        _prior_bytes(value)
                    except (TypeError, ValueError, UnicodeEncodeError) as expected:
                        with self.assertRaises(type(expected)):
                            json_support.canonical_json_bytes(value)
                    else:
                        self.fail("invalid reference input unexpectedly encoded")


if __name__ == "__main__":
    unittest.main()
