"""Reuse the genuine publication lifecycle after a real two-library handoff.

Select the inherited publication method explicitly. This does not rerun the
inherited seed/importer cases or invent an alternate publication fixture.
"""
import os

from test_retained_migration_publication import RetainedMigrationPublicationTests as _Fixture


class RetainedMigrationExecutorPublicationTests(_Fixture):
    def _caught_up(self):
        paths, backup, binding, result = self._caught_up_replaced()
        self.assertEqual(binding["executor_native_sha256"], os.environ["RH_NATIVE_INDEX_PREVIOUS_TEST_SHA256"])
        self.assertEqual(result["executor_native_sha256"], os.environ["RH_NATIVE_INDEX_WRITER_TEST_SHA256"])
        self.assertEqual(len(result["execution"]["segments"]), 1)
        return paths, backup, binding, result
