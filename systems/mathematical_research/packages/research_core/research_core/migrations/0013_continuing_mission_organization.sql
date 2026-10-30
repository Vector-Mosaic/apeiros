-- Continuing responsibility is control state within the shared Store.  It is
-- not another scientific corpus, a native index family, or a replacement for
-- exact historical Executive Epochs and original authorship.
CREATE TABLE migration_v13_guard (
    violation_count INTEGER NOT NULL CHECK (violation_count = 0)
);
INSERT INTO migration_v13_guard(violation_count)
SELECT COUNT(*) FROM workspace_metadata
WHERE schema_version != 12
   OR operating_mode != 'mission_runtime'
   OR root_digest_version != 6
   OR current_writer_epoch IS NOT NULL
   OR lifecycle NOT IN ('offline', 'quiesced');
DROP TABLE migration_v13_guard;

-- Keep the verified-BackupSet lane's original values and meaning.  The bounded
-- stopped Store transition has different authority and must never fabricate a
-- backup manifest digest.  Rebuild only this small execution metadata owner so
-- the backup field can be NULL precisely in the explicitly typed new lane.
CREATE TABLE migration_execution_v13 (
    execution_id TEXT PRIMARY KEY,
    attempt_id TEXT NOT NULL UNIQUE,
    source_schema_version INTEGER NOT NULL CHECK (source_schema_version >= 1),
    target_schema_version INTEGER NOT NULL CHECK (target_schema_version > source_schema_version),
    verified_backup_manifest_sha256 TEXT CHECK (
        verified_backup_manifest_sha256 IS NULL OR
        length(verified_backup_manifest_sha256) = 64
    ),
    applied_history_sha256 TEXT NOT NULL CHECK (length(applied_history_sha256) = 64),
    plan_sha256 TEXT NOT NULL CHECK (length(plan_sha256) = 64),
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status = 'applied'),
    canonical_effect TEXT NOT NULL CHECK (canonical_effect = 'none'),
    authority_kind TEXT NOT NULL DEFAULT 'verified_backup' CHECK (
        authority_kind IN ('verified_backup', 'stopped_schema13')
    ),
    stopped_source_json TEXT,
    CHECK (
        (authority_kind = 'verified_backup'
         AND verified_backup_manifest_sha256 IS NOT NULL
         AND stopped_source_json IS NULL)
        OR
        (authority_kind = 'stopped_schema13'
         AND source_schema_version = 12 AND target_schema_version = 13
         AND verified_backup_manifest_sha256 IS NULL
         AND stopped_source_json IS NOT NULL AND length(stopped_source_json) > 2)
    )
);

INSERT INTO migration_execution_v13 (
    execution_id, attempt_id, source_schema_version, target_schema_version,
    verified_backup_manifest_sha256, applied_history_sha256, plan_sha256,
    started_at, completed_at, status, canonical_effect
)
SELECT
    execution_id, attempt_id, source_schema_version, target_schema_version,
    verified_backup_manifest_sha256, applied_history_sha256, plan_sha256,
    started_at, completed_at, status, canonical_effect
FROM migration_execution;
DROP TABLE migration_execution;
ALTER TABLE migration_execution_v13 RENAME TO migration_execution;
CREATE UNIQUE INDEX migration_execution_exact_attempt
    ON migration_execution(execution_id, attempt_id);
CREATE INDEX migration_execution_target_schema
    ON migration_execution(target_schema_version, execution_id);

CREATE TABLE mission_organization_revision (
    mission_id TEXT NOT NULL,
    record_kind TEXT NOT NULL CHECK (record_kind IN (
        'responsibility', 'assignment', 'participant', 'launch', 'maintenance_grant'
    )),
    record_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    predecessor_revision INTEGER,
    document_json TEXT NOT NULL,
    payload_digest TEXT NOT NULL CHECK (length(payload_digest) = 64),
    created_actor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    project_commit_no INTEGER NOT NULL,
    row_digest TEXT NOT NULL CHECK (length(row_digest) = 64),
    PRIMARY KEY (mission_id, record_kind, record_id, revision),
    UNIQUE (mission_id, record_kind, record_id, revision, payload_digest),
    FOREIGN KEY (mission_id, record_kind, record_id, predecessor_revision)
        REFERENCES mission_organization_revision(
            mission_id, record_kind, record_id, revision
        ),
    FOREIGN KEY (project_commit_no) REFERENCES project_commit(commit_no),
    CHECK (
        (revision = 1 AND predecessor_revision IS NULL)
        OR (revision > 1 AND predecessor_revision = revision - 1)
    )
);

CREATE INDEX mission_organization_revision_cut
ON mission_organization_revision(mission_id, project_commit_no, record_kind, record_id, revision);

-- Permission admission seeks only grants for the actual participant,
-- responsibility or assignment, then joins the exact immutable revision to its
-- current head.  It must not enumerate all organization heads on every save.
CREATE INDEX mission_organization_revision_grantee
ON mission_organization_revision(
    mission_id,
    json_extract(document_json, '$.grantee_kind'),
    json_extract(document_json, '$.grantee_id'),
    record_id,
    revision
)
WHERE record_kind = 'maintenance_grant';

CREATE INDEX mission_organization_assignment_parent
ON mission_organization_revision(
    mission_id,
    json_extract(document_json, '$.parent_assignment_id'),
    json_extract(document_json, '$.responsibility_id'),
    record_id, revision
)
WHERE record_kind = 'assignment';

CREATE INDEX mission_organization_assignment_responsibility
ON mission_organization_revision(
    mission_id, json_extract(document_json, '$.responsibility_id'), record_id, revision
)
WHERE record_kind = 'assignment';

CREATE INDEX mission_organization_participant_assignment
ON mission_organization_revision(
    mission_id, json_extract(document_json, '$.assignment_id'), record_id, revision
)
WHERE record_kind = 'participant';

CREATE INDEX mission_organization_participant_responsibility
ON mission_organization_revision(
    mission_id, json_extract(document_json, '$.responsibility_id'), record_id, revision
)
WHERE record_kind = 'participant';

CREATE INDEX mission_organization_launch_target
ON mission_organization_revision(
    mission_id,
    json_extract(document_json, '$.target_kind'),
    json_extract(document_json, '$.target_id'),
    record_id, revision
)
WHERE record_kind = 'launch';

CREATE INDEX mission_organization_participant_execution
ON mission_organization_revision(
    mission_id, json_extract(document_json, '$.execution_id'), record_id, revision
)
WHERE record_kind = 'participant';

CREATE INDEX mission_organization_participant_thread
ON mission_organization_revision(
    mission_id, json_extract(document_json, '$.native_thread_id'), record_id, revision
)
WHERE record_kind = 'participant';

CREATE TABLE mission_organization_head (
    mission_id TEXT NOT NULL,
    record_kind TEXT NOT NULL CHECK (record_kind IN (
        'responsibility', 'assignment', 'participant', 'launch', 'maintenance_grant'
    )),
    record_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    payload_digest TEXT NOT NULL CHECK (length(payload_digest) = 64),
    project_commit_no INTEGER NOT NULL,
    PRIMARY KEY (mission_id, record_kind, record_id),
    FOREIGN KEY (mission_id, record_kind, record_id, revision, payload_digest)
        REFERENCES mission_organization_revision(
            mission_id, record_kind, record_id, revision, payload_digest
        ),
    FOREIGN KEY (project_commit_no) REFERENCES project_commit(commit_no)
);

-- Extend only the closed transition's supported pair.  Existing rows and their
-- digests are copied byte-for-byte; no mathematical document or index is read.
CREATE TABLE workspace_root_contract_transition_v13 (
    transition_id TEXT PRIMARY KEY,
    command_id TEXT NOT NULL UNIQUE,
    writer_epoch INTEGER NOT NULL,
    migration_execution_id TEXT NOT NULL UNIQUE,
    migration_attempt_id TEXT NOT NULL UNIQUE,
    plan_sha256 TEXT NOT NULL CHECK (length(plan_sha256) = 64),
    verified_backup_manifest_sha256 TEXT CHECK (
        verified_backup_manifest_sha256 IS NULL OR
        length(verified_backup_manifest_sha256) = 64
    ),
    source_project_commit INTEGER NOT NULL CHECK (source_project_commit >= 0),
    source_root_digest TEXT NOT NULL CHECK (length(source_root_digest) = 64),
    source_transition_head_digest TEXT CHECK (
        source_transition_head_digest IS NULL OR
        length(source_transition_head_digest) = 64
    ),
    canonical_authority_digest TEXT NOT NULL CHECK (length(canonical_authority_digest) = 64),
    source_schema_version INTEGER NOT NULL,
    target_schema_version INTEGER NOT NULL UNIQUE,
    source_root_digest_version INTEGER NOT NULL,
    target_root_digest_version INTEGER NOT NULL,
    target_migration_set_digest TEXT NOT NULL CHECK (
        length(target_migration_set_digest) = 64
    ),
    target_schema_object_digest TEXT NOT NULL CHECK (
        length(target_schema_object_digest) = 64
    ),
    canonical_effect TEXT NOT NULL CHECK (canonical_effect = 'none'),
    created_at TEXT NOT NULL,
    row_digest TEXT NOT NULL CHECK (length(row_digest) = 64),
    CHECK (
        verified_backup_manifest_sha256 IS NOT NULL OR
        (source_schema_version = 12 AND target_schema_version = 13)
    ),
    CHECK (
        (source_schema_version = 6 AND target_schema_version = 7
         AND source_root_digest_version = 3 AND target_root_digest_version = 4)
        OR
        (source_schema_version = 9 AND target_schema_version = 10
         AND source_root_digest_version = 5 AND target_root_digest_version = 6)
        OR
        (source_schema_version = 10 AND target_schema_version = 12
         AND source_root_digest_version = 6 AND target_root_digest_version = 6)
        OR
        (source_schema_version = 12 AND target_schema_version = 13
         AND source_root_digest_version = 6 AND target_root_digest_version = 6)
    ),
    FOREIGN KEY (writer_epoch) REFERENCES writer_epoch(epoch),
    FOREIGN KEY (migration_execution_id, migration_attempt_id)
        REFERENCES migration_execution(execution_id, attempt_id),
    FOREIGN KEY (source_project_commit) REFERENCES project_commit(commit_no)
);
INSERT INTO workspace_root_contract_transition_v13
SELECT * FROM workspace_root_contract_transition;
DROP TABLE workspace_root_contract_transition;
ALTER TABLE workspace_root_contract_transition_v13
RENAME TO workspace_root_contract_transition;

-- A current participant is not a fabricated historical Executive Epoch.
-- Preserve existing annotation rows/digests exactly.  New NULL epoch origins
-- require the Store's authenticated participant authority in the original
-- command; nullability is not publication authority by itself.
CREATE TABLE capture_scope_annotation_revision_v13 (
    annotation_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    capture_id TEXT NOT NULL,
    annotation_kind TEXT NOT NULL CHECK (
        annotation_kind = 'reviewed-no-current-semantic-delta'
    ),
    exact_scope_json TEXT NOT NULL,
    lifecycle TEXT NOT NULL CHECK (lifecycle IN ('active', 'removed')),
    predecessor_revision INTEGER,
    created_actor TEXT NOT NULL,
    created_epoch_id TEXT,
    created_at TEXT NOT NULL,
    payload_digest TEXT NOT NULL CHECK (length(payload_digest) = 64),
    row_digest TEXT NOT NULL CHECK (length(row_digest) = 64),
    PRIMARY KEY (annotation_id, revision),
    UNIQUE (annotation_id, revision, capture_id),
    UNIQUE (annotation_id, revision, payload_digest),
    FOREIGN KEY (capture_id) REFERENCES raw_capture(capture_id),
    FOREIGN KEY (annotation_id, predecessor_revision, capture_id)
        REFERENCES capture_scope_annotation_revision(
            annotation_id, revision, capture_id
        ),
    CHECK (
        (revision = 1 AND predecessor_revision IS NULL)
        OR (revision > 1 AND predecessor_revision = revision - 1)
    )
);
INSERT INTO capture_scope_annotation_revision_v13
SELECT * FROM capture_scope_annotation_revision;
DROP TABLE capture_scope_annotation_revision;
ALTER TABLE capture_scope_annotation_revision_v13
RENAME TO capture_scope_annotation_revision;
CREATE INDEX capture_scope_annotation_capture_revision
ON capture_scope_annotation_revision(capture_id, annotation_id, revision);
CREATE INDEX capture_annotation_revision_history_seek
ON capture_scope_annotation_revision(annotation_id || '@' || CAST(revision AS TEXT));

-- Extend the existing authenticated current-dependency dictionary with one
-- closed control family.  The tree, node bytes and digests retain their exact
-- meanings; this copies current dependency metadata, not scientific documents
-- or native index pages.  Its authenticated entry_count supplies the size of
-- this finite migration phase before the stopped transition begins.
CREATE TABLE current_dependency_node_v13 (
    scope_key TEXT PRIMARY KEY CHECK (length(scope_key) = 64),
    family TEXT NOT NULL CHECK (family IN (
        'a2_scope',
        'security_evidence',
        'security_blob',
        'security_tombstone',
        'candidate_a1',
        'candidate_a1_mission',
        'mission_continuity',
        'inherited_current_head',
        'mission_organization'
    )),
    scope_json TEXT NOT NULL,
    state_json TEXT NOT NULL,
    state_digest TEXT NOT NULL CHECK (length(state_digest) = 64),
    left_scope_key TEXT,
    left_digest TEXT,
    left_height INTEGER NOT NULL CHECK (
        typeof(left_height) = 'integer' AND left_height >= 0
    ),
    right_scope_key TEXT,
    right_digest TEXT,
    right_height INTEGER NOT NULL CHECK (
        typeof(right_height) = 'integer' AND right_height >= 0
    ),
    height INTEGER NOT NULL CHECK (
        typeof(height) = 'integer' AND height > 0
    ),
    subtree_digest TEXT NOT NULL CHECK (length(subtree_digest) = 64),
    CHECK (
        (left_scope_key IS NULL AND left_digest IS NULL AND left_height = 0)
        OR
        (length(left_scope_key) = 64 AND length(left_digest) = 64 AND left_height > 0)
    ),
    CHECK (
        (right_scope_key IS NULL AND right_digest IS NULL AND right_height = 0)
        OR
        (length(right_scope_key) = 64 AND length(right_digest) = 64 AND right_height > 0)
    ),
    CHECK (left_scope_key IS NULL OR left_scope_key != scope_key),
    CHECK (right_scope_key IS NULL OR right_scope_key != scope_key)
);
INSERT INTO current_dependency_node_v13
SELECT * FROM current_dependency_node;
DROP TABLE current_dependency_node;
ALTER TABLE current_dependency_node_v13 RENAME TO current_dependency_node;
CREATE INDEX current_dependency_candidate_a1_mission
ON current_dependency_node(
    family,
    json_extract(scope_json, '$.mission_id'),
    scope_key
)
WHERE family = 'candidate_a1';
