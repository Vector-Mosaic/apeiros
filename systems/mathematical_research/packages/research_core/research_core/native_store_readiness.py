"""Check the Store's authenticated serving root against its selected index writer."""

from . import native_store, native_store_profile
from .workspace_store import WorkspaceIntegrityError, _owner_content_binding_at_cut


def require_writable_native_descriptor(connection, descriptor):
    """Check an already authenticated descriptor on its owning physical connection."""
    if not native_store.is_native_descriptor(descriptor) or not native_store_profile.has_profile(connection):
        raise WorkspaceIntegrityError(
            "this Mission requires a native owner-content index; the selected Store uses an ordinary index"
        )
    bridge = native_store.bridge_for(connection)
    if bridge.reader_admission is not None:
        raise WorkspaceIntegrityError("a read-only native compatibility admission cannot launch a Mission writer")
    bridge.admitted_profile_digest(descriptor, for_write=True)
    return bridge


def read_native_index_readiness(store):
    """Prove persisted physical mode and current serving format without acquiring a writer."""
    with store.direct_recovery_read_scope():
        metadata = store.read_metadata()
        with store._connection(read_only=True) as connection:
            binding = _owner_content_binding_at_cut(
                connection,
                project_id=store.project_id,
                source_project_commit=metadata["current_project_commit"],
            )
            descriptor = binding["owner_content_index"]
            bridge = require_writable_native_descriptor(connection, descriptor)
            # The witness authenticates its original producer against this runtime.
            introduction = native_store_profile.witness(connection)
            return {
                "project_id": store.project_id,
                "current_project_commit": metadata["current_project_commit"],
                "current_root_digest": metadata["current_root_digest"],
                "profile": introduction["profile"],
                "witness_version": introduction["contract_version"],
                "producer_native_sha256": introduction["native_sha256"],
                "native_sha256": bridge.library_sha256,
                "format_id": bridge.format_id,
                "projection_profile_digest": bridge.profile_digest,
                "descriptor": descriptor,
            }
