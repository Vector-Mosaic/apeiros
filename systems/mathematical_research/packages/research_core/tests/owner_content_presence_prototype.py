"""Disposable, test-only short-gram presence representation experiment.

This is NOT a production codec, migration or compatibility reader. The separate
experimental profile cannot be opened as the runtime profile. Existing build,
delta, inverse, page, lifetime and trigram algorithms remain the real engine's.
Full short-gram offset derivation deliberately remains in the measured writer;
this conservative first comparison isolates representation and downstream work.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any, Mapping

from research_core import owner_content_index as index_module
from research_core import owner_content_pages as pages_module
from research_core.json_support import canonical_json_bytes
from research_core.owner_content_projection import PROFILE_SHA256, PROJECTION_PROFILE
from research_core.research_model import deep_thaw


EXPERIMENTAL_PROFILE = deep_thaw(PROJECTION_PROFILE)
EXPERIMENTAL_PROFILE["schema_version"] = "test.owner_content_short_presence.v1"
EXPERIMENTAL_PROFILE["index_codec"]["positions"] = (
    "normalized_1_2_gram_presence_and_3_gram_sorted_unique_codepoint_offsets"
)
EXPERIMENTAL_PROFILE_SHA256 = hashlib.sha256(canonical_json_bytes(EXPERIMENTAL_PROFILE)).hexdigest()


@dataclass(frozen=True)
class ShortGramPresencePosting:
    """Truthful experimental posting: no fabricated or implied offsets."""

    key: tuple[Any, ...]
    reference: str
    payload_digest: str
    origin_commit: int
    field_length: int
    source_origin_commit: int
    metadata: Mapping[str, Any]
    present: bool = True


class ShortGramPresenceIndex(pages_module.OccurrenceIndex):
    """Only owner-local short vectors and their consumers change."""

    def _tree(self, scope, items):
        # Bootstrap currently omits directory when choosing inline vectors.
        # Normalize its map input here rather than copy its entire algorithm.
        if scope[:1] == ("occurrence-field-map",):
            items = ((key, {"present": True} if len(key[1]) <= 2 else value)
                     for key, value in items)
        return super()._tree(scope, items)

    def _occurrence_position_payload(self, positions, *, previous=None,
                                     directory=None, previous_field_length=None):
        if directory is not None and len(directory[-1]) <= 2:
            return {"present": True}
        return super()._occurrence_position_payload(
            positions, previous=previous, directory=directory,
            previous_field_length=previous_field_length,
        )

    def _check_short_presence(self, payload, directory, field_length):
        index_module._validate_directory_key(directory)
        if (directory[0] != "lexical" or len(directory[-1]) not in (1, 2)
                or type(payload) is not dict or set(payload) != {"present"}
                or payload["present"] is not True
                or not index_module._integer(field_length, len(directory[-1]))):
            raise self.integrity_error("presence prototype: invalid short-gram presence or field bound")

    def _joined_occurrence(self, prepared, directory, key, *, required=False):
        if len(directory[-1]) == 3:
            return super()._joined_occurrence(prepared, directory, key, required=required)
        owner = self._owner(directory, key)
        if owner + (key[2],) != prepared.identity:
            raise self.integrity_error("presence prototype: prepared occurrence scope differs")
        value = prepared.value
        flag = "current" if directory[3] == "current_at_cut" else "retained"
        if not value[flag]:
            if required:
                raise self.integrity_error("presence prototype: inverse points at absent occurrence")
            return None
        payload = self._get(value["map"], self._map_scope(owner), directory[6:])
        if payload is None:
            if required:
                raise self.integrity_error("presence prototype: inverse disagrees with field map")
            return None
        length = value["lengths"].get(directory[6])
        self._check_short_presence(payload, directory, length)
        # Reuse the existing source/key/metadata checks in their truthful
        # nonlexical inventory form, not with a fake lexical position.
        qualified = index_module._posting_from_value(key, {
            **prepared.source, "positions": [], "field_length": None,
        }, ("owner_inventory",) + directory[1:6])
        return ShortGramPresencePosting(
            qualified.key, qualified.reference, qualified.payload_digest,
            qualified.origin_commit, length, qualified.source_origin_commit,
            qualified.metadata,
        )

    def search_field(self, root, prefix, query, *, after=None, origin_commit_at_most=None):
        normalized = query.casefold()
        if len(normalized) >= 3:
            # Preserve the exact real positional intersection, including
            # repeated trigrams and source/field qualification checks.
            yield from super().search_field(root, prefix, query, after=after,
                                           origin_commit_at_most=origin_commit_at_most)
            return
        if not normalized:
            raise ValueError("empty presence prototype query")
        if origin_commit_at_most is not None and not index_module._integer(origin_commit_at_most):
            raise ValueError("origin cut must be a nonnegative integer")
        directory = prefix + (normalized,)
        index_module._validate_directory_key(directory)
        with self._operation():
            roots = self._roots(root)
            key = self._seek_lexical(roots, directory, after, strict=after is not None)
            while key is not None:
                posting = self._joined(roots, directory, key, required=True)
                if origin_commit_at_most is None or posting.origin_commit <= origin_commit_at_most:
                    yield posting
                key = self._seek_lexical(roots, directory, key, strict=True)

    def _assert_source_fields(self, prepared, fields, selected, *, reason="source audit"):
        # Source-derived check, not acceptance merely because a marker hashes.
        # Deliberately retain the same complete derivation as the control;
        # avoiding short offset extraction is a later, unmeasured opportunity.
        identity, binding = prepared.identity, prepared.value
        expected_lengths, lexical_count = {}, 0
        for field, length, grams in index_module._field_gram_positions(fields):
            if grams:
                expected_lengths[field] = length
            for gram, wanted in grams.items():
                directory = ("lexical", identity[0], identity[1], selected,
                             identity[2], identity[3], field, gram)
                index_module._validate_directory_key(directory)
                payload = prepared.facts.get((field, gram))
                if payload is None:
                    raise self.integrity_error(f"presence prototype: {reason} omitted a source gram")
                if len(gram) <= 2:
                    self._check_short_presence(payload, directory, length)
                else:
                    positions = self._vector_positions(payload, directory, length)
                    if (not isinstance(positions, list) or len(positions) != len(wanted)
                            or any(type(found) is not int or found != required
                                   for found, required in zip(positions, wanted))):
                        raise self.integrity_error(f"presence prototype: {reason} positions differ")
                lexical_count += 1
            del grams
        if (lexical_count != len(prepared.facts)
                or canonical_json_bytes(binding["lengths"]) != canonical_json_bytes(expected_lengths)):
            raise self.integrity_error(f"presence prototype: {reason} field coverage differs")
        return lexical_count

    def iter_entries(self, root):
        # The runtime complete iterator promises full positional Postings.
        # Do not pretend this experimental relation fulfills that contract.
        # audit_sources uses the shared complete structural/inverse audit plus
        # the explicit new source relation above, without this iterator.
        raise NotImplementedError("presence prototype uses source audit, not legacy positional iteration")


class PrototypeIndex(index_module.OwnerContentIndex):
    """Test facade; ordinary runtime construction remains unchanged."""

    def __init__(self, connection, descriptor=None, *, experimental=False, live=True):
        profile = EXPERIMENTAL_PROFILE_SHA256 if experimental else PROFILE_SHA256
        super().__init__(connection, profile, descriptor,
                         compressed_storage=True, current_root_storage=live)
        if experimental:
            self._engine = ShortGramPresenceIndex(
                self._engine.packed, page_bytes=4096, compact_page_keys=True,
                cache_items_limit=1024, cache_bytes_limit=8 * 1024 * 1024,
            )
