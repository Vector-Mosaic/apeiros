"""Scope the separately installed literature reader through the ordinary Discovery API."""

import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from research_core import mission_discovery as discovery
from research_core.mission_interface import MissionInterfaceError
from research_core.workspace_store import WorkspaceIntegrityError


class SharedLibraryReadTests(unittest.TestCase):
    handle = "rd1:" + "a" * 64 + ":p1"
    query = {"mode": "discover", "purpose": "Find an elliptic curve", "query": "Selmer", "page_size": 1}
    read = {"mode": "source_read", "purpose": "Read the original", "handle": handle}

    def retrieve(self, selection, **kwargs):
        # The already-authenticated caller supplies its cut. The shared index has no
        # access to the caller's private Mission or scientific Store.
        return discovery.retrieve(object(), selection, cut=0, position=kwargs.get("position"),
                                  shared_library=True)

    def test_no_project_socket_fallback_or_internal_scope(self):
        with mock.patch.dict(discovery.os.environ, {"RH_RESEARCH_DISCOVERY_SOCKET": "/project.sock"}, clear=True), \
             mock.patch.object(discovery.socket, "socket") as connection:
            with self.assertRaises(MissionInterfaceError) as error:
                self.retrieve(self.query)
            self.assertEqual(error.exception.code, "research_discovery_unavailable")
            with self.assertRaises(MissionInterfaceError) as error:
                self.retrieve({**self.query, "corpora": ["internal", "external"]})
            self.assertEqual(error.exception.code, "research_discovery_request_invalid")
            connection.assert_not_called()

    def test_search_continuation_and_original_use_same_external_socket(self):
        source = {"corpus": "external", "source_id": "a-paper", "original": {"sha256": "a" * 64}}
        hit = {"source": source, "handle": self.handle, "passage": {"text": "2-Selmer rank"}}
        search = {"status": "ok", "index_id": "library", "snapshot": 12, "items": [hit],
                  "next_offset": 1, "coverage": {"declared_inputs": [{"corpus": "external"}]}}
        exact = {"status": "ok", "index_id": "library", "snapshot": 12, **hit,
                 "passages": [hit["passage"], {"text": "The conditions on E"}]}
        connection = mock.MagicMock()
        connection.__enter__.return_value = connection
        wire = [search, {**search, "items": [], "next_offset": None}, exact]
        connection.makefile.side_effect = [io.BytesIO(json.dumps(x).encode() + b"\n") for x in wire]
        with mock.patch.dict(discovery.os.environ, {"RESEARCH_SHARED_LIBRARY_SOCKET": "/shared.sock",
                                                   "RH_RESEARCH_DISCOVERY_SOCKET": "/project.sock"}), \
             mock.patch.object(discovery.socket, "socket", return_value=connection):
            first, cursor = self.retrieve(self.query)
            self.assertEqual(first["items"][0]["read"]["handle"], self.handle)
            self.assertEqual(cursor, {"index_id": "library", "snapshot": 12, "offset": 1, "recipe_id": None})
            self.assertEqual(self.retrieve(self.query, position=cursor)[0]["state"], "none")
            exact_result, _ = self.retrieve({**first["items"][0]["read"], "after": 1})
        self.assertEqual(connection.connect.call_args_list, [mock.call("/shared.sock")] * 3)
        sent = [json.loads(call.args[0]) for call in connection.sendall.call_args_list]
        self.assertEqual(sent[0]["corpora"], ["external"])
        self.assertNotIn("mission_id", sent[0])
        self.assertEqual((sent[1]["snapshot"], sent[1]["index_id"], sent[1]["offset"]), (12, "library", 1))
        self.assertEqual(exact_result["items"][0]["context_passages"], [{"text": "The conditions on E"}])

    def test_foreign_handle_and_image_never_deliver_private_source(self):
        foreign = {"status": "ok", "index_id": "library", "snapshot": 12,
                   "handle": self.handle, "source": {"corpus": "internal"},
                   "passage": {"text": "private passage"}, "passages": [{"text": "private neighbor"}]}
        for representation in ("text", "page_image", "original_info"):
            selection = {**self.read, "representation": representation, "page_number": 1}
            with self.subTest(representation=representation), mock.patch.object(discovery, "_request", return_value=foreign) as req:
                result, cursor = self.retrieve(selection)
                self.assertEqual(result["items"], [])
                self.assertEqual(result["state"], "unavailable")
                self.assertIsNone(cursor)
                self.assertNotIn("private", json.dumps(result))
                req.assert_called_once()
        external = {**foreign, "source": {"corpus": "external"}}
        with mock.patch.object(discovery, "_request", side_effect=[external, {**foreign, "page_images": ["private image"]}]):
            result, _ = self.retrieve({**self.read, "representation": "page_image", "page_number": 1})
            self.assertEqual(result["state"], "unavailable")
            self.assertNotIn("page_images", result)

    def test_library_status_search_and_notice_followups_do_not_reveal_other_missions(self):
        with mock.patch.object(discovery, "_request", return_value={"status": "ok", "coverage": [{"corpus": "internal"}]}) as req:
            with self.assertRaises(WorkspaceIntegrityError):
                self.retrieve({"mode": "discovery_status", "purpose": "Measure library coverage"})
            req.assert_called_once_with({"operation": "status", "corpora": ["external"]}, source_read=False, shared_library=True)
        with mock.patch.object(discovery, "_request", return_value={"status": "ok", "items": [{"source": {"corpus": "internal"}}]}):
            with self.assertRaises(WorkspaceIntegrityError):
                self.retrieve(self.query)
        resolution = {"state": "indexed", "observed_generation": 12, "read": {"handle": self.handle}}
        exact = {"status": "ok", "snapshot": 12, "index_id": "library", "source": {"corpus": "external"},
                 "passage": {"text": "A public paper"}, "known_notices": [{"target_source_id": "erratum",
                 "target_resolution": resolution}]}
        target = {"status": "ok", "source": {"corpus": "internal", "source_id": "erratum"}}
        with mock.patch.object(discovery, "_request", side_effect=[exact, target]):
            result, _ = self.retrieve(self.read)
        self.assertEqual(result["items"][0]["known_notices"], [{"target_source_id": "erratum"}])

    def test_scored_fragment_and_notice_link_use_the_selected_collection(self):
        paper = {"corpus": "external", "source_id": "paper", "metadata": {"owner_handle": "context:other@1"}}
        target_handle = "rd1:" + "b" * 64 + ":erratum"
        notice = {"target_source_id": "erratum", "target_resolution": {
            "state": "indexed", "observed_index_id": "library", "observed_generation": 13,
            "read": {"handle": target_handle}}}
        hit = {"status": "ok", "source": paper, "handle": self.handle,
               "passage": {"text": "A ranked fragment."},
               "match_basis": [{"scored_representations": [{"handle": self.handle}]}],
               "known_notices": [notice]}
        page = {"status": "ok", "index_id": "library", "snapshot": 12,
                "items": [hit], "next_offset": None}
        erratum = {"status": "ok", "source": {"corpus": "external", "source_id": "erratum"},
                   "handle": target_handle, "passage": {"text": "Corrected bound."}}
        with mock.patch.object(discovery, "_request", side_effect=[page, erratum, erratum]) as reader:
            result, _ = self.retrieve({**self.query, "matching": "combined"})
            item = result["items"][0]
            self.assertNotIn("complete_record_read", item)
            self.assertEqual(item["match_basis"][0]["scored_representations"][0]["read"], item["read"])
            target = item["known_notices"][0]["target_resolution"]["read"]
            self.assertEqual(target["collection"], "shared-library")
            self.assertEqual(self.retrieve(target)[0]["items"][0]["passage"]["text"], "Corrected bound.")
        self.assertTrue(all(call.kwargs["shared_library"] for call in reader.call_args_list))

    def test_project_notice_preserves_source_relation_when_target_is_in_another_mission(self):
        case = SimpleNamespace(_mission_id="mission.bsd", project_id="project.bsd")
        local = {"source": {"corpus": "external", "source_id": "paper"}, "handle": self.handle,
                 "known_notices": [{"target_source_id": "target", "target_resolution": {
                     "state": "indexed", "observed_index_id": "project-index", "observed_generation": 3,
                     "read": {"handle": "rd1:" + "b" * 64 + ":foreign"}}}]}
        foreign = {"status": "ok", "source": {"corpus": "internal", "source_id": "target",
                                               "mission_id": "mission.other"}}
        with mock.patch.object(discovery, "_request", return_value=foreign) as reader:
            discovery._qualify_source(case, local, cut=9, purpose="Check a correction", cache={})
        self.assertEqual(local["known_notices"], [{"target_source_id": "target"}])
        self.assertFalse(reader.call_args.kwargs["shared_library"])


if __name__ == "__main__":
    unittest.main()
