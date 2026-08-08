CREATE TABLE workspace_metadata_v5 (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    project_id TEXT NOT NULL UNIQUE,
    application_version TEXT NOT NULL,
    schema_version INTEGER NOT NULL CHECK (schema_version > 0),
    root_identity TEXT NOT NULL CHECK (length(root_identity) = 64),
    lifecycle TEXT NOT NULL CHECK (lifecycle IN (
        'offline', 'recovering', 'verified_read_only', 'takeover_pending',
        'active', 'draining', 'quiesced', 'blocked_read_only'
    )),
    canonical_authority_json TEXT NOT NULL,
    canonical_authority_digest TEXT NOT NULL CHECK (length(canonical_authority_digest) = 64),
    current_writer_epoch INTEGER,
    current_project_commit INTEGER NOT NULL DEFAULT 0 CHECK (current_project_commit >= 0),
    current_root_digest TEXT NOT NULL CHECK (length(current_root_digest) = 64),
    transition_head_digest TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    operating_mode TEXT NOT NULL DEFAULT 'inactive_foundation' CHECK (
        operating_mode IN (
            'inactive_foundation',
            'pre_cutover_observer',
            'card13_nonsecret_qualification'
        )
    ),
    root_digest_version INTEGER NOT NULL DEFAULT 1 CHECK (
        root_digest_version IN (1, 2, 3)
    )
);

INSERT INTO workspace_metadata_v5(
    singleton, project_id, application_version, schema_version, root_identity,
    lifecycle, canonical_authority_json, canonical_authority_digest,
    current_writer_epoch, current_project_commit, current_root_digest,
    transition_head_digest, created_at, updated_at, operating_mode,
    root_digest_version
)
SELECT
    singleton, project_id, application_version, schema_version, root_identity,
    lifecycle, canonical_authority_json, canonical_authority_digest,
    current_writer_epoch, current_project_commit, current_root_digest,
    transition_head_digest, created_at, updated_at, operating_mode,
    root_digest_version
FROM workspace_metadata;

DROP TABLE workspace_metadata;
ALTER TABLE workspace_metadata_v5 RENAME TO workspace_metadata;

CREATE TABLE card13_shadow_qualification_binding (
    operation_id TEXT PRIMARY KEY,
    authorization_digest TEXT NOT NULL UNIQUE CHECK (length(authorization_digest) = 64),
    authorization_json TEXT NOT NULL,
    project_id TEXT NOT NULL,
    source_commit TEXT NOT NULL CHECK (length(source_commit) = 40),
    source_tree_sha256 TEXT NOT NULL CHECK (length(source_tree_sha256) = 64),
    configuration_digest TEXT NOT NULL CHECK (length(configuration_digest) = 64),
    qualification_plan_digest TEXT NOT NULL CHECK (length(qualification_plan_digest) = 64),
    provider_id TEXT NOT NULL,
    provider_profile TEXT NOT NULL,
    budget_digest TEXT NOT NULL CHECK (length(budget_digest) = 64),
    arm_keys_json TEXT NOT NULL,
    campaign_epoch_json TEXT NOT NULL,
    campaign_observation_sha256 TEXT NOT NULL CHECK (length(campaign_observation_sha256) = 64),
    canonical_authority_digest TEXT NOT NULL CHECK (length(canonical_authority_digest) = 64),
    root_identity TEXT NOT NULL,
    writer_epoch INTEGER NOT NULL UNIQUE CHECK (writer_epoch = 1),
    writer_owner TEXT NOT NULL,
    provisioning_capability_digest TEXT NOT NULL UNIQUE CHECK (length(provisioning_capability_digest) = 64),
    qualification_scope TEXT NOT NULL CHECK (qualification_scope = 'nonsecret'),
    provider_execution TEXT NOT NULL CHECK (provider_execution = 'fake_inert'),
    stage_ceiling TEXT NOT NULL CHECK (stage_ceiling = 'C13-F'),
    mission_effect TEXT NOT NULL CHECK (mission_effect = 'none'),
    strategy_effect TEXT NOT NULL CHECK (strategy_effect = 'none'),
    canonical_effect TEXT NOT NULL CHECK (canonical_effect = 'none'),
    mathematical_effect TEXT NOT NULL CHECK (mathematical_effect = 'none'),
    live_effects_permitted INTEGER NOT NULL CHECK (live_effects_permitted = 0),
    created_at TEXT NOT NULL,
    row_digest TEXT NOT NULL UNIQUE CHECK (length(row_digest) = 64),
    FOREIGN KEY (writer_epoch) REFERENCES writer_epoch(epoch)
);

CREATE TABLE card13_lifecycle_transition (
    operation_id TEXT NOT NULL,
    authorization_digest TEXT NOT NULL CHECK (length(authorization_digest) = 64),
    state_sequence INTEGER NOT NULL CHECK (state_sequence >= 1),
    transition_kind TEXT NOT NULL,
    transition_at TEXT NOT NULL,
    writer_epoch INTEGER NOT NULL CHECK (writer_epoch >= 1),
    control_snapshot_sha256 TEXT NOT NULL CHECK (length(control_snapshot_sha256) = 64),
    expected_project_commit INTEGER NOT NULL CHECK (expected_project_commit >= 0),
    expected_root_digest TEXT NOT NULL CHECK (length(expected_root_digest) = 64),
    expected_canonical_authority_digest TEXT NOT NULL CHECK (length(expected_canonical_authority_digest) = 64),
    previous_record_sha256 TEXT CHECK (
        previous_record_sha256 IS NULL OR length(previous_record_sha256) = 64
    ),
    previous_snapshot_sha256 TEXT CHECK (
        previous_snapshot_sha256 IS NULL OR length(previous_snapshot_sha256) = 64
    ),
    capability_digest TEXT CHECK (
        capability_digest IS NULL OR length(capability_digest) = 64
    ),
    capability_json TEXT,
    snapshot_json TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL CHECK (length(snapshot_sha256) = 64),
    record_sha256 TEXT NOT NULL UNIQUE CHECK (length(record_sha256) = 64),
    project_commit_no INTEGER NOT NULL,
    canonical_effect TEXT NOT NULL CHECK (canonical_effect = 'none'),
    mathematical_effect TEXT NOT NULL CHECK (mathematical_effect = 'none'),
    created_at TEXT NOT NULL,
    CHECK (
        (capability_digest IS NULL AND capability_json IS NULL) OR
        (capability_digest IS NOT NULL AND capability_json IS NOT NULL)
    ),
    PRIMARY KEY (operation_id, state_sequence),
    FOREIGN KEY (project_commit_no) REFERENCES project_commit(commit_no)
);

CREATE INDEX card13_lifecycle_transition_head
ON card13_lifecycle_transition(operation_id, state_sequence DESC);
