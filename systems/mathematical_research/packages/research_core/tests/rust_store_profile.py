"""Authenticated journal and source reads for offline native Store qualification."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from research_core import workspace_store as store_module


@contextmanager
def graph_audit_snapshot(store):
    """Hold one read-only Store cut while the graph auditor uses SQLite TEMP."""
    with store.snapshot_connection() as connection:
        connection.execute("BEGIN")
        try:
            yield connection
        finally:
            connection.execute("ROLLBACK")


@contextmanager
def authenticated_source_scope(connection, *, project_id, verified_schema=None):
    """Reuse the existing full-audit proof only in this exact held snapshot.

    This authenticates the original journal, not the candidate index. It is
    conversion/qualification work, never an ordinary save-time cache or audit.
    """
    if not connection.in_transaction:
        raise store_module.WorkspaceIntegrityError("source qualification requires a held transaction")
    index = store_module._validated_journal_index(connection, project_id=project_id,
        verified_schema=verified_schema or store_module.verify_schema_contract(connection,
            schema_version=connection.execute("SELECT schema_version FROM workspace_metadata WHERE singleton=1").fetchone()[0]))
    tokens = []
    try:
        for variable, value in (
            (store_module._ACTIVE_AUDIT_JOURNAL_INDEX, index),
            (store_module._ACTIVE_EXPLICIT_HISTORY_READ_CACHE, (connection, {})),
            (store_module._ACTIVE_COMMIT_ENVELOPE_CACHE, (connection, {})),
        ):
            tokens.append((variable, variable.set(value)))
        yield
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)


def retained_epoch_writer(testcase):
    """Open an Epoch-authorized historical Mission with the native writer."""
    from historical_schema12_fixture import retained_transition_source

    scratch = TemporaryDirectory()
    testcase.addCleanup(scratch.cleanup)
    _helper, fixture, _witness = retained_transition_source(
        testcase, Path(scratch.name), project="project.rh", canonical_commit=None,
        close_epoch=None,
    )
    metadata = fixture.store.read_metadata()
    fixture.lease = fixture.store.claim_writer(
        owner="successor-writer-test", creation_basis="native writer test on retained Epoch",
        expected_project_commit=metadata["current_project_commit"],
        expected_root_digest=metadata["current_root_digest"],
        expected_canonical_authority_digest=metadata["canonical_authority_digest"],
    )
    return fixture
