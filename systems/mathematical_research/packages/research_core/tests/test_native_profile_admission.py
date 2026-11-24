"""Closed capability parsing/dispatch; loaded adoption is qualified separately.

Run on RH staging. These tests deliberately substitute the native configure
transport to exercise the Python boundary, not to claim native format behavior.
"""
from copy import deepcopy
import json
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from research_core import native_store as native
from research_core.owner_content_projection import projection_profile_digest
from test_native_reader_admission import admission_fixture


CURRENT_PROFILE = "5" * 64
LEGACY_PROFILE = "3" * 64


def upgrade_reader():
    return {**admission_fixture(), "schema": native.PROFILE_READER_ADMISSION_SCHEMA,
        "mode": "profile_upgrade_read_only", "format_id": native.FORMAT_ID,
        "projection_profile_digest": CURRENT_PROFILE, "legacy_format_id": native.LEGACY_FORMAT_ID,
        "legacy_projection_profile_digest": LEGACY_PROFILE}


def installed_upgrade():
    return native.validate_installed_compatibility({
        "mode": native.INSTALLED_PROFILE_UPGRADE_MODE, "producer_native_sha256": "1" * 64,
        "format_id": native.FORMAT_ID, "projection_digest": projection_profile_digest(),
        "projection_profile_digest": CURRENT_PROFILE, "legacy_format_id": native.LEGACY_FORMAT_ID,
        "legacy_projection_profile_digest": LEGACY_PROFILE, "qualification_sha256": "4" * 64,
    }, runtime_native_sha256="2" * 64)


class NativeProfileAdmissionTests(unittest.TestCase):
    def segment_configuration(self):
        return {**self.configured(), "format_id": native.POSTING_SEGMENT_FORMAT_ID,
            "projection_profile_digest": "7" * 64, "predecessor_format_id": native.PREDECESSOR_FORMAT_ID,
            "predecessor_projection_profile_digest": CURRENT_PROFILE,
            "readable_format_ids": [native.LEGACY_FORMAT_ID, native.PREDECESSOR_FORMAT_ID, native.POSTING_SEGMENT_FORMAT_ID],
            "writable_format_ids": [native.POSTING_SEGMENT_FORMAT_ID]}

    def segment_contract(self):
        config = self.segment_configuration()
        return {key: config[key] for key in ("format_id", "projection_profile_digest", "legacy_format_id",
            "legacy_projection_profile_digest", "predecessor_format_id", "predecessor_projection_profile_digest")} | {
            "mode": native.INSTALLED_SEGMENT_UPGRADE_MODE, "qualification_sha256": "4" * 64,
            "projection_digest": projection_profile_digest(), "producer_native_sha256": "1" * 64,
            "predecessor_native_sha256": "9" * 64}

    def test_segments_allow_two_historical_reads_and_only_v4_writes(self):
        binding = native.validate_installed_compatibility(self.segment_contract(), runtime_native_sha256="2" * 64)
        config = self.segment_configuration()
        bridge = self.connect(config, installed=binding)
        for fmt, profile in ((native.LEGACY_FORMAT_ID, LEGACY_PROFILE),
                (native.PREDECESSOR_FORMAT_ID, CURRENT_PROFILE), (native.POSTING_SEGMENT_FORMAT_ID, "7" * 64)):
            point = self.descriptor(profile)
            self.assertEqual(bridge.profile_digest_for_format(fmt), profile)
            self.assertEqual(bridge.admitted_profile_digest(point), profile)
            if fmt == native.POSTING_SEGMENT_FORMAT_ID:
                self.assertEqual(bridge.admitted_profile_digest(point, for_write=True), profile)
            else:
                for op in (lambda: bridge.admitted_profile_digest(point, for_write=True),
                           lambda: bridge.call("rhx_apply_delta", point, {}), lambda: bridge.save_content(point, {})):
                    with self.assertRaisesRegex(ValueError, "adoption before writes"):
                        op()
        for digest in ("1" * 64, "2" * 64):
            native.validate_reader_for_producer(bridge, digest)
        for other in ("9" * 64, "a" * 64):
            with self.assertRaisesRegex(ValueError, "producer differs"):
                native.validate_reader_for_producer(bridge, other)
        new_index = native.NativeIndex(bridge, self.descriptor("7" * 64))
        old_index = native.NativeIndex(bridge, self.descriptor(CURRENT_PROFILE))
        for probe in ("audit_graph_posting_roots", "audit_graph_posting_history"):
            request = {"op": probe, "limit": 1, "byte_limit": 4096}
            with patch.object(bridge, "call", return_value={}) as native_call:
                self.assertEqual(new_index.audit_graph_probe(request), {})
                native_call.assert_called_once_with("rhx_read", new_index.descriptor, request)
                with self.assertRaisesRegex(ValueError, "unknown native graph audit"):
                    old_index.audit_graph_probe(request)
        self.assertEqual(bridge.profile_adoption_qualification(source_format_id=native.PREDECESSOR_FORMAT_ID,
            target_format_id=native.POSTING_SEGMENT_FORMAT_ID), "4" * 64)
        for source, target in ((None, None), (native.LEGACY_FORMAT_ID, native.POSTING_SEGMENT_FORMAT_ID),
                               (native.PREDECESSOR_FORMAT_ID, native.LEGACY_FORMAT_ID)):
            with self.assertRaisesRegex(ValueError, "exact predecessor"):
                bridge.profile_adoption_qualification(source_format_id=source, target_format_id=target)
        previous = self.connect(config)
        with self.assertRaisesRegex(ValueError, "explicit qualified capability"):
            previous.admitted_profile_digest(self.descriptor(CURRENT_PROFILE))
        with self.assertRaises(ValueError):
            self.connect(config, installed=installed_upgrade())
        for change in ({"writable_format_ids": []}, {"writable_format_ids": [native.PREDECESSOR_FORMAT_ID]},
                       {"predecessor_format_id": native.LEGACY_FORMAT_ID},
                       {"predecessor_projection_profile_digest": LEGACY_PROFILE},
                       {"predecessor_projection_profile_digest": "8" * 64},
                       {"readable_format_ids": [native.PREDECESSOR_FORMAT_ID, native.POSTING_SEGMENT_FORMAT_ID]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.connect({**config, **change}, installed=binding)

    def test_segment_derivative_grant_revalidates_actual_writable_target(self):
        from test_native_writer_admission import NativeWriterAdmissionTests
        helper = NativeWriterAdmissionTests(methodName="runTest")
        self.addCleanup(helper.doCleanups)
        with tempfile.TemporaryDirectory() as directory:
            _, connection, old = helper.fixture(directory)
            grant = {**old, **self.segment_contract(), "schema": native.SEGMENT_WRITER_ADMISSION_SCHEMA,
                     "mode": "posting_segment_derivative_read_write"}
            cfg = self.segment_configuration()
            bridge = self.connect(cfg)
            bridge.connection, bridge.writer_admission = connection, grant
            source, target = native.PREDECESSOR_FORMAT_ID, native.POSTING_SEGMENT_FORMAT_ID
            self.assertEqual(bridge.profile_adoption_qualification(source_format_id=source, target_format_id=target), "4" * 64)
            native.validate_reader_for_producer(bridge, "1" * 64)
            for change in ({"writer_native_sha256": "a" * 64}, {"predecessor_projection_profile_digest": "e" * 64},
                           {"predecessor_native_sha256": "2" * 64}, {"target": {**grant["target"], "database_identity": [0, 0]}}):
                bridge.writer_admission = {**grant, **change}
                with self.subTest(change=change), self.assertRaises(ValueError):
                    bridge.profile_adoption_qualification(source_format_id=source, target_format_id=target)

    def configured(self, *, format_id=native.FORMAT_ID):
        if format_id == native.LEGACY_FORMAT_ID:
            return dict(prototype=native.DESCRIPTOR_TAG, configured=True,
                format_id=format_id, projection_profile_digest=LEGACY_PROFILE)
        return dict(prototype=native.DESCRIPTOR_TAG, configured=True, format_id=format_id,
            projection_profile_digest=CURRENT_PROFILE, legacy_format_id=native.LEGACY_FORMAT_ID,
            legacy_projection_profile_digest=LEGACY_PROFILE,
            readable_format_ids=[native.LEGACY_FORMAT_ID, native.FORMAT_ID],
            writable_format_ids=[native.FORMAT_ID])

    def connect(self, configured=None, *, reader=None, writer=None, installed=None):
        connection = SimpleNamespace(in_transaction=False,
            enable_load_extension=lambda _enabled: None, load_extension=lambda _path: None)
        calls = []
        def native_call(_bridge, name, *args):
            calls.append((name, args))
            if name != "rhx_configure":
                self.fail("connection admission attempted a native effect")
            return deepcopy(configured if configured is not None else self.configured())
        with patch.object(native, "admitted_library", return_value=("/fixture/library.so", "2" * 64)), \
                patch.object(native, "admitted_reader", return_value=reader), \
                patch.object(native, "admitted_writer", return_value=writer), \
                patch.object(native, "casefold_configuration", return_value={"test": "configure boundary"}), \
                patch.object(native.NativeConnection, "call", native_call), \
                native._installed_compatibility_scope(installed):
            bridge = native.NativeConnection(connection)
        self.assertEqual([call[0] for call in calls], ["rhx_configure"])
        return bridge

    @staticmethod
    def descriptor(profile):
        return dict(contract_version=1, prototype=native.DESCRIPTOR_TAG,
            projection_profile_digest=profile, generation=2, root_digest="6" * 64)

    def test_successor_configuration_is_explicit_and_never_adopts_on_open(self):
        bridge = self.connect()
        self.assertEqual((bridge.format_id, bridge.profile_digest, bridge.legacy_profile_digest),
            (native.FORMAT_ID, CURRENT_PROFILE, LEGACY_PROFILE))
        self.assertEqual(bridge.profile_digest_for_format(native.FORMAT_ID), CURRENT_PROFILE)
        current = self.descriptor(CURRENT_PROFILE)
        self.assertEqual(native.NativeIndex(bridge, current).descriptor, current)
        for action in (
                lambda: bridge.profile_digest_for_format(native.LEGACY_FORMAT_ID),
                lambda: native.NativeIndex(bridge, self.descriptor(LEGACY_PROFILE)),
                lambda: bridge.call("rhx_read", self.descriptor(LEGACY_PROFILE), {"op": "profile_adoption"}),
                bridge.profile_adoption_qualification):
            with self.assertRaisesRegex(ValueError, "explicit qualified capability"):
                action()
        for change in ({"legacy_format_id": "unknown"}, {"legacy_projection_profile_digest": CURRENT_PROFILE},
                {"legacy_projection_profile_digest": "bad"}, {"readable_format_ids": [native.FORMAT_ID]},
                {"writable_format_ids": [native.LEGACY_FORMAT_ID, native.FORMAT_ID]}, {"auto_adopt": True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.connect({**self.configured(), **change})
        missing = self.configured()
        missing.pop("legacy_projection_profile_digest")
        with self.assertRaises(ValueError):
            self.connect(missing)

    def test_legacy_runtime_keeps_exact_legacy_identity_and_no_upgrade(self):
        bridge = self.connect(self.configured(format_id=native.LEGACY_FORMAT_ID))
        self.assertEqual(bridge.profile_digest_for_format(native.LEGACY_FORMAT_ID), LEGACY_PROFILE)
        self.assertEqual(bridge.admitted_profile_digest(self.descriptor(LEGACY_PROFILE), for_write=True), LEGACY_PROFILE)
        with self.assertRaises(ValueError):
            bridge.profile_digest_for_format(native.FORMAT_ID)
        with self.assertRaises(ValueError):
            bridge.profile_adoption_qualification()

    def test_installed_upgrade_reads_both_but_writes_only_current_profile(self):
        bridge = self.connect(installed=installed_upgrade())
        legacy, current = self.descriptor(LEGACY_PROFILE), self.descriptor(CURRENT_PROFILE)
        self.assertEqual(bridge.profile_digest_for_format(native.LEGACY_FORMAT_ID), LEGACY_PROFILE)
        self.assertEqual(native.NativeIndex(bridge, legacy).descriptor, legacy)
        self.assertEqual(native.NativeIndex(bridge, current).descriptor, current)
        self.assertEqual(bridge.profile_adoption_qualification(), "4" * 64)
        for body in ({}, {"qualification_sha256": "8" * 64}):
            with self.assertRaisesRegex(ValueError, "qualification differs"):
                bridge.call("rhx_profile_adopt", body)
        native.validate_reader_for_producer(bridge, "1" * 64)
        with self.assertRaisesRegex(ValueError, "producer differs"):
            native.validate_reader_for_producer(bridge, "7" * 64)
        with self.assertRaisesRegex(ValueError, "explicit adoption before writes"):
            bridge.admitted_profile_digest(legacy, for_write=True)
        with self.assertRaisesRegex(ValueError, "explicit adoption before writes"):
            bridge.save_content(legacy, {})
        with self.assertRaisesRegex(ValueError, "explicit adoption before writes"):
            bridge.call("rhx_apply_delta", legacy, {})
        self.assertEqual(bridge.admitted_profile_digest(current, for_write=True), CURRENT_PROFILE)
        bridge._installed_read_only = True
        with self.assertRaisesRegex(ValueError, "does not admit native writes"):
            bridge.profile_adoption_qualification()
        with self.assertRaisesRegex(ValueError, "does not admit native writes"):
            bridge.call("rhx_profile_adopt", {})

    def test_reader_upgrade_record_cannot_be_legacy_or_implicit_writer_capability(self):
        record = upgrade_reader()
        def validate(value):
            return native.validate_reader_admission(value, reader_native_sha256="2" * 64,
                projection_profile_digest=CURRENT_PROFILE, legacy_projection_profile_digest=LEGACY_PROFILE,
                format_id=native.FORMAT_ID)
        self.assertEqual(validate(record), record)
        for change in ({"schema": native.READER_ADMISSION_SCHEMA}, {"mode": "read_only"},
                {"legacy_format_id": native.FORMAT_ID}, {"format_id": native.LEGACY_FORMAT_ID},
                {"legacy_projection_profile_digest": CURRENT_PROFILE}, {"legacy_projection_profile_digest": "8" * 64},
                {"projection_profile_digest": LEGACY_PROFILE}, {"allow_legacy_writes": True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate({**record, **change})
        with self.assertRaises(ValueError):
            validate({key: item for key, item in record.items() if key != "legacy_format_id"})
        with self.assertRaises(ValueError):
            validate(admission_fixture())
        # A mutable connection cannot borrow the genuine read-only admission.
        with self.assertRaisesRegex(ValueError, "genuine read-only"):
            self.connect(reader=record)

    def test_writer_upgrade_retains_exact_target_and_rejects_old_grant_on_new_runtime(self):
        from test_native_writer_admission import NativeWriterAdmissionTests
        helper = NativeWriterAdmissionTests(methodName="runTest")
        self.addCleanup(helper.doCleanups)
        with tempfile.TemporaryDirectory() as directory:
            _, connection, old = helper.fixture(directory)
            record = {**old, "schema": native.PROFILE_WRITER_ADMISSION_SCHEMA,
                "mode": "profile_upgrade_derivative_read_write", "format_id": native.FORMAT_ID,
                "projection_profile_digest": CURRENT_PROFILE, "legacy_format_id": native.LEGACY_FORMAT_ID,
                "legacy_projection_profile_digest": LEGACY_PROFILE}
            def validate(value):
                return native.validate_writer_admission(value, writer_native_sha256="2" * 64,
                    projection_profile_digest=CURRENT_PROFILE, legacy_projection_profile_digest=LEGACY_PROFILE,
                    format_id=native.FORMAT_ID)
            self.assertEqual(validate(record), record)
            native.validate_writer_target(connection, record)
            bridge = self.connect()
            bridge.connection, bridge.writer_admission = connection, record
            self.assertEqual(bridge.profile_adoption_qualification(), "4" * 64)
            native.validate_reader_for_producer(bridge, "1" * 64)
            bad_target = deepcopy(record)
            bad_target["target"]["database_identity"] = [0, 0]
            bridge.writer_admission = bad_target
            with self.assertRaisesRegex(ValueError, "incarnation differs"):
                bridge.profile_adoption_qualification()
            for changed in (old, {**record, "schema": native.WRITER_ADMISSION_SCHEMA},
                    {**record, "mode": "derivative_read_write"}, {**record, "format_id": native.LEGACY_FORMAT_ID},
                    {**record, "legacy_projection_profile_digest": CURRENT_PROFILE}, {**record, "target": None}):
                with self.subTest(changed=changed), self.assertRaises(ValueError):
                    validate(changed)
            connection.close()

    def test_old_installed_declaration_cannot_advertise_successor_compatibility(self):
        old = native.validate_installed_compatibility({
            "mode": native.INSTALLED_COMPATIBILITY_MODE, "producer_native_sha256": "1" * 64,
            "format_id": native.LEGACY_FORMAT_ID, "projection_digest": projection_profile_digest(),
            "projection_profile_digest": CURRENT_PROFILE, "qualification_sha256": "4" * 64,
        }, runtime_native_sha256="2" * 64)
        # Even a matching profile value is not a format-upgrade declaration.
        with self.assertRaisesRegex(ValueError, "loaded projection differs"):
            self.connect(installed=old)
        with self.assertRaisesRegex(ValueError, "loaded projection differs"):
            self.connect(self.configured(format_id=native.LEGACY_FORMAT_ID), installed=installed_upgrade())

    def test_retained_metadata_profile_selection_does_not_grant_store_reads(self):
        from research_core.retained_rebuild_native import configured_profile_digest
        from research_core.retained_rebuild_contract import RebuildContractError
        segment_bridge = self.connect(self.segment_configuration())
        segment_bridge.connection._native_store_bridge = segment_bridge
        for fmt, result in ((native.LEGACY_FORMAT_ID, LEGACY_PROFILE),
                            (native.PREDECESSOR_FORMAT_ID, CURRENT_PROFILE),
                            (native.POSTING_SEGMENT_FORMAT_ID, "7" * 64)):
            self.assertEqual(configured_profile_digest(segment_bridge.connection, fmt), result)
        with self.assertRaisesRegex(ValueError, "explicit qualified capability"):
            segment_bridge.admitted_profile_digest(self.descriptor(CURRENT_PROFILE))
        bridge = self.connect()
        bridge.connection._native_store_bridge = bridge
        self.assertEqual(configured_profile_digest(bridge.connection, native.LEGACY_FORMAT_ID), LEGACY_PROFILE)
        self.assertEqual(configured_profile_digest(bridge.connection, native.FORMAT_ID), CURRENT_PROFILE)
        with self.assertRaises(RebuildContractError):
            configured_profile_digest(bridge.connection, "unknown-format")
        with self.assertRaises(ValueError):
            native.NativeIndex(bridge, self.descriptor(LEGACY_PROFILE))

    def test_retained_construction_uses_exact_runtime_format_without_relabeling(self):
        from research_core.retained_rebuild_native import NativeConstruction
        from research_core.retained_rebuild_contract import RebuildContractError
        for selected in (native.LEGACY_FORMAT_ID, native.FORMAT_ID):
            with self.subTest(selected=selected):
                bridge = self.connect(self.configured(format_id=selected))
                connection = bridge.connection
                connection._native_store_bridge = bridge
                calls = []
                def execute(sql, values):
                    calls.append((sql, json.loads(values[0])))
                    return SimpleNamespace(fetchone=lambda: ["{}"])
                connection.execute = execute
                construction = NativeConstruction(connection, format_id=selected)
                connection.in_transaction = True
                for method in (construction.construct, construction.reduce, construction.manifest):
                    method({"action": "inspect"})
                construction.control({"action": "configure", "build_digest": "f" * 64})
                for _sql, request in calls:
                    if selected == native.LEGACY_FORMAT_ID:
                        self.assertNotIn("format_id", request)
                    else:
                        self.assertEqual(request["format_id"], selected)
                other = native.FORMAT_ID if selected == native.LEGACY_FORMAT_ID else native.LEGACY_FORMAT_ID
                with self.assertRaises(RebuildContractError):
                    NativeConstruction(connection, format_id=other)
                with self.assertRaises(RebuildContractError):
                    construction.construct({"action": "inspect", "format_id": other})


if __name__ == "__main__":
    unittest.main()
