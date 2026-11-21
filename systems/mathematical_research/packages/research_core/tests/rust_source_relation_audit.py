"""Verify the native graph and its contents against authenticated Store projections."""
from research_core.native_store_profile import index as native_index
from research_core.owner_content_access import iter_authenticated_sources
from research_core.research_model import deep_thaw
from rust_store_profile import authenticated_source_scope, graph_audit_snapshot


def audit_native_source_relation(store):
    with graph_audit_snapshot(store) as connection:
        cut = connection.execute("SELECT current_project_commit FROM workspace_metadata WHERE singleton=1").fetchone()[0]
        index = native_index(connection, store_module_binding(connection, store.project_id, cut))
        with authenticated_source_scope(connection, project_id=store.project_id):
            return index.audit_sources(
                (scope, source) for scope in ("retained_history", "current_at_cut")
                for source in iter_authenticated_sources(connection, project_id=store.project_id,
                    source_project_commit=cut, revision_scope=scope)
            )


def store_module_binding(connection, project, cut):
    from research_core.workspace_store import _root6_transition_bindings_at_cut
    # Store owns and freezes this authenticated descriptor. Materialize its
    # small transport value once, not the source corpus or every audit request.
    return deep_thaw(_root6_transition_bindings_at_cut(connection, project_id=project,
        project_commit_no=cut).owner_content_index)
