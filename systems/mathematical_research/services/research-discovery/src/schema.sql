PRAGMA foreign_keys=ON;
PRAGMA journal_mode=WAL;
PRAGMA synchronous=FULL;
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO meta VALUES ('schema_version','1'),('generation','0');
CREATE TABLE IF NOT EXISTS sources (
 record_id TEXT PRIMARY KEY,
 source_id TEXT NOT NULL,
 corpus TEXT NOT NULL CHECK(corpus IN ('internal','external')),
 mission_id TEXT,
 source_commit INTEGER,
 generation INTEGER NOT NULL,
 manifest TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS source_identity ON sources(source_id,generation);
CREATE INDEX IF NOT EXISTS source_cut ON sources(corpus,mission_id,source_commit,generation);
CREATE TABLE IF NOT EXISTS source_state (
 source_id TEXT NOT NULL,
 generation INTEGER NOT NULL,
 availability TEXT NOT NULL,
 notices TEXT NOT NULL,
 PRIMARY KEY(source_id,generation)
);
CREATE TABLE IF NOT EXISTS source_current (
 source_id TEXT NOT NULL,
 project_commit INTEGER NOT NULL,
 generation INTEGER NOT NULL,
 current INTEGER NOT NULL CHECK(current IN (0,1)),
 PRIMARY KEY(source_id,project_commit,generation)
);
-- Derived lookup of exact representation defects in source_state.notices.
-- The state generation owns these entries; this table is not another authority.
CREATE TABLE IF NOT EXISTS source_passage_fidelity (
 source_id TEXT NOT NULL,
 generation INTEGER NOT NULL,
 passage_id TEXT NOT NULL,
 text_sha256 TEXT NOT NULL,
 PRIMARY KEY(source_id,generation,passage_id,text_sha256),
 FOREIGN KEY(source_id,generation) REFERENCES source_state(source_id,generation)
);
CREATE TABLE IF NOT EXISTS passages (
 id INTEGER PRIMARY KEY,
 record_id TEXT NOT NULL REFERENCES sources(record_id),
 passage_id TEXT NOT NULL,
 ordinal INTEGER NOT NULL,
 text TEXT NOT NULL,
 folded TEXT NOT NULL,
 text_sha256 TEXT NOT NULL,
 representation TEXT NOT NULL,
 descriptor TEXT NOT NULL,
 UNIQUE(record_id,passage_id),
 UNIQUE(record_id,ordinal)
);
CREATE INDEX IF NOT EXISTS passage_vector_lookup ON passages(text_sha256,record_id);
DROP INDEX IF EXISTS passage_text;
CREATE VIRTUAL TABLE IF NOT EXISTS literal_index USING fts5(folded, content='passages', content_rowid='id', tokenize='trigram case_sensitive 1');
CREATE TRIGGER IF NOT EXISTS passage_insert AFTER INSERT ON passages BEGIN
 INSERT INTO literal_index(rowid,folded) VALUES(new.id,new.folded);
END;
CREATE TABLE IF NOT EXISTS vectors (
 recipe_id TEXT NOT NULL,
 text_sha256 TEXT NOT NULL,
 dimensions INTEGER NOT NULL,
 generation INTEGER NOT NULL,
 signature BLOB NOT NULL,
 vector BLOB NOT NULL,
 PRIMARY KEY(recipe_id,text_sha256)
);
-- Cover the scan without visiting the much larger float-vector payload table.
CREATE INDEX IF NOT EXISTS vector_signature_lookup ON vectors(recipe_id,text_sha256,generation,dimensions,signature);
DROP INDEX IF EXISTS vector_signature_scan;
DROP INDEX IF EXISTS vectors_snapshot;
CREATE TABLE IF NOT EXISTS embedding_recipes (
 recipe_id TEXT PRIMARY KEY,
 dimensions INTEGER NOT NULL,
 generation INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS embedding_pending (
 recipe_id TEXT NOT NULL REFERENCES embedding_recipes(recipe_id),
 text_sha256 TEXT NOT NULL,
 passage_id INTEGER NOT NULL REFERENCES passages(id),
 text_bytes INTEGER NOT NULL DEFAULT 0 CHECK(text_bytes>=0),
 PRIMARY KEY(recipe_id,text_sha256)
);
CREATE TABLE IF NOT EXISTS coverage (
 scope TEXT NOT NULL,
 generation INTEGER NOT NULL,
 document TEXT NOT NULL,
 PRIMARY KEY(scope,generation)
);

-- Explicit finite populations. This is computation state, not scientific authority.
CREATE TABLE IF NOT EXISTS embedding_populations (
 population_id TEXT PRIMARY KEY,
 recipe_id TEXT NOT NULL REFERENCES embedding_recipes(recipe_id),
 dimensions INTEGER NOT NULL,
 snapshot INTEGER NOT NULL,
 scope TEXT NOT NULL,
 upper_passage_id INTEGER NOT NULL,
 cursor INTEGER NOT NULL DEFAULT 0,
 phase TEXT NOT NULL DEFAULT 'preparing',
 eligible_passages INTEGER NOT NULL DEFAULT 0,
 target_texts INTEGER NOT NULL DEFAULT 0,
 completed_texts INTEGER NOT NULL DEFAULT 0,
 target_bytes INTEGER NOT NULL DEFAULT 0,
 completed_bytes INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS embedding_population_items (
 population_id TEXT NOT NULL REFERENCES embedding_populations(population_id),
 text_sha256 TEXT NOT NULL,
 passage_id INTEGER NOT NULL REFERENCES passages(id),
 text_bytes INTEGER NOT NULL,
 done INTEGER NOT NULL CHECK(done IN(0,1)),
 PRIMARY KEY(population_id,text_sha256)
);
CREATE INDEX IF NOT EXISTS population_queue ON embedding_population_items(population_id,done,text_bytes,text_sha256);

-- Only finite root-bound populations have this binding. Earlier scopes retain
-- their existing identities, serialized records, and scheduler checkpoints.
CREATE TABLE IF NOT EXISTS embedding_mission_populations (
 population_id TEXT PRIMARY KEY REFERENCES embedding_populations(population_id),
 index_id TEXT NOT NULL, project_id TEXT NOT NULL, mission_id TEXT NOT NULL, root_identity TEXT NOT NULL,
 project_commit_cut INTEGER NOT NULL CHECK(project_commit_cut>=0),
 base_generation INTEGER NOT NULL, base_commit INTEGER NOT NULL,
 withdrawn_texts INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS embedding_population_root ON embedding_mission_populations(index_id,project_id,mission_id,root_identity,project_commit_cut);

-- A derived description belongs to *all* of its authenticated inputs. Keep
-- independent dispositions of the description separate from member holds.
CREATE TABLE IF NOT EXISTS capture_projections (
 source_id TEXT PRIMARY KEY,
 record_id TEXT NOT NULL UNIQUE REFERENCES sources(record_id),
 generation INTEGER NOT NULL,
 own_availability TEXT NOT NULL,
 own_notices TEXT NOT NULL,
 profile TEXT NOT NULL,
 encoded_bytes INTEGER NOT NULL,
 encoded_passages INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS capture_projection_members (
 projection_id TEXT NOT NULL REFERENCES capture_projections(source_id),
 source_id TEXT NOT NULL,
 record_id TEXT NOT NULL REFERENCES sources(record_id),
 carrier INTEGER NOT NULL CHECK(carrier IN (0,1)),
 PRIMARY KEY(projection_id,source_id)
);
CREATE INDEX IF NOT EXISTS capture_projection_input ON capture_projection_members(source_id);
CREATE INDEX IF NOT EXISTS capture_projection_carrier ON capture_projection_members(record_id,carrier);
-- Important for routine incremental cohorts: seek newly ingested internal
-- sources and changed custody records without visiting historical passage text.
CREATE INDEX IF NOT EXISTS internal_source_generation ON sources(mission_id,generation) WHERE corpus='internal';
CREATE INDEX IF NOT EXISTS source_state_changes ON source_state(generation,source_id);
CREATE INDEX IF NOT EXISTS mission_population_pending ON embedding_populations(recipe_id,dimensions,snapshot,population_id)
 WHERE scope='internal_mission_retained' AND phase!='complete';
